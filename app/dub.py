import argparse
from array import array
import asyncio
import hashlib
import json
import math
import re
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

VOICE = "zh-TW-HsiaoChenNeural"
SAMPLE_RATE = 24000
MAX_SPEED = 1.40
AUTO_SPEED_LIMIT = 1.46
AUTO_OVERFLOW_SECONDS = 0.08
AUTO_OVERFLOW_RATIO = 0.04
CONTINUATION_PAUSE = 0.22
MIN_PAUSE_TO_CLOSE = 0.50
MAX_PAUSE_TO_CLOSE = 2.75
MAX_CLAUSE_ADVANCE = 1.10
MAX_FRAGMENT_ADVANCE = 1.60
MAX_CUE_EXTENSION = 0.80
MAX_CUE_EXTENSION_RATIO = 0.30
MAX_VIDEO_EXTENSION_RATIO = 0.05
EXTENSION_BREATH = 0.04

DANGLING_END = re.compile(r"(?:因為|如果|由於|之所以|只要|不管|無論|除非|例如|像是|另外還要|還要一[把條件個]|需要一[把條件個]|取決於|主要是|包括|包含|透過|藉由)[，、, ]*$")
TRAILING_LINK = re.compile(r"^(.+?)(因為|如果|由於|但是|而且|所以|因此|只要|除非|例如|另外)[，、, ]*$")
CAUSE_START = re.compile(r"^(?:因為|如果|由於|但是|而且|所以|因此|只要|除非|例如|另外)")
CONTINUATION_START = re.compile(r"^(?:和|或|跟|與|以及|而且|同時|再加上|換成|才能|才會|就會|也能|也會|但(?:是|實際|要)|所以|因此)")
TIMED_INSTRUCTION = re.compile(r"^(?:此時|這時|等到|等[^，。]{1,8}後|看到|聽到|倒數|立刻|馬上|現在|第[一二三四五六七八九十0-9]+次判定|[0-9]+(?:\.[0-9]+)?秒(?:後|前))")
SENTENCE_END = re.compile(r"(?:[。！？!?：:…]|\.{3}|—)[」』”’）)\]]*$")
JOB = Path("job")
RESULT = Path("result")


def run(*command, **kwargs):
    if sys.platform == "win32":
        kwargs.setdefault("creationflags", subprocess.CREATE_NO_WINDOW)
    return subprocess.run(command, check=True, **kwargs)


def seconds(value):
    fields = [float(part) for part in value.replace(",", ".").split(":")]
    if len(fields) > 3 or any(part < 0 for part in fields):
        raise ValueError(f"無法解析時間：{value}")
    return sum(part * 60**i for i, part in enumerate(reversed(fields)))


def stamp(value):
    milliseconds = round(value * 1000)
    minutes, milliseconds = divmod(milliseconds, 60000)
    hours, minutes = divmod(minutes, 60)
    secs, milliseconds = divmod(milliseconds, 1000)
    return f"{hours:02}:{minutes:02}:{secs:02},{milliseconds:03}"


def write_srt(path, cues):
    blocks = (
        f"{index}\n{stamp(start)} --> {stamp(end)}\n{line}"
        for index, (start, end, line) in enumerate(cues, 1)
    )
    path.write_text("\n\n".join(blocks) + "\n", encoding="utf-8")


def read_srt(path, duration):
    cues = []
    content = path.read_text(encoding="utf-8-sig").strip()
    for block in re.split(r"\n\s*\n", content):
        lines = block.splitlines()
        timing = re.fullmatch(
            r"(\d+:\d\d:\d\d[,.]\d{3})\s+-->\s+(\d+:\d\d:\d\d[,.]\d{3})",
            lines[1].strip() if len(lines) > 1 else "",
        )
        text = " ".join(line.strip() for line in lines[2:]).strip()
        if not timing or not text:
            raise ValueError(f"SRT 格式錯誤，請查看第 {len(cues) + 1} 段。")
        start, end = map(seconds, timing.groups())
        if not 0 <= start < end <= duration + 0.001 or (cues and start < cues[-1][1]):
            raise ValueError(f"字幕超出片長或互相重疊，請查看 {stamp(start)}。")
        cues.append((start, end, text))
    return cues


def transcribe(args):
    source = args.video.resolve(strict=True)
    duration = float(run(
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=nw=1:nk=1", str(source), capture_output=True, text=True,
    ).stdout)
    start = seconds(args.start)
    end = seconds(args.end) if args.end else duration
    if not 0 <= start < end <= duration + 0.001:
        raise ValueError(f"裁切時間須在影片範圍內（影片長度 {stamp(duration)}）。")
    duration = round(min(end, duration) - start, 3)
    JOB.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="dub-") as directory:
        audio = Path(directory) / "source.wav"
        run(
            "ffmpeg", "-v", "error", "-ss", str(start), "-i", str(source),
            "-t", str(duration), "-vn", "-ac", "1", "-ar", "16000", str(audio),
        )
        run(
            "uvx", "--python", "3.12", "--from", "mlx-whisper", "mlx_whisper",
            str(audio), "--language", args.language, "--model", args.model,
            "--output-dir", directory, "--output-format", "json", "--verbose", "False",
            "--condition-on-previous-text", "False",
        )
        segments = json.loads(audio.with_suffix(".json").read_text())["segments"]
    cues = []
    for segment in segments:
        previous_end = cues[-1][1] if cues else 0
        start_at = max(previous_end, round(segment["start"], 3))
        end_at = min(duration, round(segment["end"], 3))
        text = " ".join(segment["text"].split())
        if text and end_at > start_at:
            cues.append((start_at, end_at, text))
    if not cues:
        raise ValueError("本機轉錄沒有偵測到語音。")
    write_srt(JOB / "original.srt", cues)
    (JOB / "video.json").write_text(json.dumps({
        "source": str(source), "start": start, "duration": duration,
    }, ensure_ascii=False))
    print("日文或原語字幕已輸出至 job/original.srt")


async def synthesize(cues, voice, progress=None, extra_texts=()):
    import edge_tts

    cache = JOB / "speech"
    cache.mkdir(exist_ok=True)
    semaphore = asyncio.Semaphore(4)

    async def save(text):
        key = hashlib.sha256(f"{voice}\n{text}".encode()).hexdigest()
        target = cache / f"{key}.mp3"
        if target.is_file() and target.stat().st_size:
            return target
        async with semaphore:
            for attempt in range(3):
                with tempfile.TemporaryDirectory(dir=cache) as directory:
                    staging = Path(directory) / "speech.mp3"
                    try:
                        await edge_tts.Communicate(
                            text, voice, connect_timeout=15, receive_timeout=30,
                        ).save(str(staging))
                        if not staging.stat().st_size:
                            raise RuntimeError("收到空白 TTS 音檔")
                        staging.replace(target)
                        return target
                    except Exception as error:
                        if attempt == 2:
                            excerpt = text[:50]
                            raise RuntimeError(f"Edge TTS 失敗：{excerpt}（{error}）") from error
                        await asyncio.sleep(2 ** attempt)

    required = set(text for _, _, text in cues)
    texts = list(dict.fromkeys([*(text for _, _, text in cues), *extra_texts]))
    completed = 0

    async def generate(text):
        nonlocal completed
        try:
            path = await save(text)
        except RuntimeError:
            if text in required:
                raise
            path = None
        completed += 1
        if progress:
            progress(completed, len(texts))
        return text, path

    return {text: path for text, path in await asyncio.gather(*(generate(text) for text in texts)) if path is not None}


def decode(path, speed=1.0):
    command = ["ffmpeg", "-v", "error", "-i", str(path)]
    if speed > 1:
        command += ["-af", f"atempo={speed:.6f}"]
    return run(
        *command, "-ar", str(SAMPLE_RATE), "-ac", "1", "-f", "s16le", "pipe:1",
        capture_output=True,
    ).stdout


class TimingError(ValueError):
    def __init__(self, cues):
        self.cues = cues
        lines = [
            f"{cue['time']}（可用 {cue['available']:.2f} 秒，試配 {cue['actual']:.2f} 秒）：{cue['text']}"
            for cue in cues
        ]
        super().__init__("以下配音超出可用時間。請縮短句子或合併相鄰字幕後重跑：\n" + "\n".join(lines))


def fit_small_overflow(path, pcm, slot_samples):
    samples = len(pcm) // 2
    overflow = samples - slot_samples
    if not 0 < overflow <= min(SAMPLE_RATE * AUTO_OVERFLOW_SECONDS,
                              slot_samples * AUTO_OVERFLOW_RATIO):
        return pcm
    tail = array("h", pcm[slot_samples * 2:])
    if sys.byteorder != "little":
        tail.byteswap()
    if all(abs(sample) <= 16 for sample in tail):
        return pcm[:slot_samples * 2]
    for speed in (min(AUTO_SPEED_LIMIT, MAX_SPEED * samples / slot_samples * 1.004),
                  AUTO_SPEED_LIMIT):
        trial = decode(path, speed)
        if 0 < len(trial) // 2 <= slot_samples:
            return trial
    return pcm


def fit_audio(path, slot_samples):
    pcm = decode(path)
    target_samples = max(1, slot_samples - round(0.06 * SAMPLE_RATE))
    speed = len(pcm) / (2 * target_samples)
    if speed > 1:
        pcm = decode(path, min(MAX_SPEED, speed * 1.02))
    fitted = fit_small_overflow(path, pcm, slot_samples)
    return fitted, fitted is not pcm


def extension_samples(samples, slot, used, duration):
    overflow = samples - slot
    limit = min(round(MAX_CUE_EXTENSION * SAMPLE_RATE),
                int(slot * MAX_CUE_EXTENSION_RATIO))
    budget = round(max(MAX_CUE_EXTENSION, duration * MAX_VIDEO_EXTENSION_RATIO) * SAMPLE_RATE)
    available = min(limit, budget - used)
    if not 0 < overflow <= available:
        return 0
    # Quantize the inserted time to milliseconds so MP4, WAV, and SRT share a clock.
    step = SAMPLE_RATE // 1000
    wanted = min(available, overflow + round(EXTENSION_BREATH * SAMPLE_RATE))
    rounded = (wanted // step) * step
    return rounded if rounded >= overflow else 0


def timed_audio(cues, files, duration, progress=None, adjusted=None, variants=None, chosen=None, holds=None):
    too_long = []
    variants = variants or {}
    added = 0
    for index, (start, _, text) in enumerate(cues):
        next_start = cues[index + 1][0] if index + 1 < len(cues) else duration
        anchor = round(start * SAMPLE_RATE)
        end = round(next_start * SAMPLE_RATE)
        start_sample = anchor + added
        slot_samples = end - anchor
        timecode = stamp(start)
        shortest = None
        for candidate in (text, *variants.get(timecode, [])):
            pcm, was_adjusted = fit_audio(files[candidate], slot_samples)
            samples = len(pcm) // 2
            extension = extension_samples(samples, slot_samples, added, duration) if holds is not None else 0
            if 0 < samples <= slot_samples + extension:
                if extension:
                    holds.append((end / SAMPLE_RATE, extension / SAMPLE_RATE))
                    added += extension
                if was_adjusted and adjusted is not None:
                    adjusted.append(timecode)
                if candidate != text and chosen is not None:
                    chosen.append(timecode)
                yield start_sample, pcm, candidate
                break
            if samples and (shortest is None or samples < shortest[0]):
                shortest = (samples, candidate)
        else:
            samples, tested = shortest or (0, text)
            too_long.append({"time": timecode, "available": slot_samples / SAMPLE_RATE,
                             "actual": samples / SAMPLE_RATE, "text": text, "testedText": tested})
        if progress:
            progress(index + 1, len(cues))
    if too_long:
        raise TimingError(too_long)


def smooth_start(start, previous_end, previous_text, text):
    """Bring a clear continuation closer to the previous voice without moving the video."""
    gap = start - previous_end
    if not MIN_PAUSE_TO_CLOSE <= gap <= MAX_PAUSE_TO_CLOSE:
        return start
    previous_text = previous_text.rstrip()
    text = text.lstrip("「『“（ ")
    if SENTENCE_END.search(previous_text) or TIMED_INSTRUCTION.match(text):
        return start
    if DANGLING_END.search(previous_text) or (previous_text.endswith(("，", ",")) and CAUSE_START.match(text)):
        advance = MAX_FRAGMENT_ADVANCE
    elif previous_text.endswith(("，", "、", ",", "；", ";")) or CONTINUATION_START.match(text):
        advance = MAX_CLAUSE_ADVANCE
    else:
        return start
    return max(previous_end + CONTINUATION_PAUSE, start - advance)


def connective_pairs(cues, variants):
    """Prepare equivalent wording that keeps a dangling connector with its clause."""
    pairs = []
    last = -1
    for index, ((start, end, text), (next_start, _, following)) in enumerate(zip(cues, cues[1:])):
        if index == last or next_start - end > MAX_PAUSE_TO_CLOSE:
            continue
        if stamp(start) in variants or stamp(next_start) in variants or TIMED_INSTRUCTION.match(following):
            continue
        match = TRAILING_LINK.fullmatch(text.rstrip())
        if not match:
            continue
        prefix, link = match[1].rstrip(), match[2]
        if len(prefix) < 3 or prefix.endswith(("是", "之所以", "可能", "想", "我認為")) or following.startswith(link):
            continue
        pairs.append((index, prefix, link + following))
        last = index + 1
    return pairs


def apply_connective_pairs(cues, files, duration, pairs):
    revised = list(cues)
    moved = []
    for index, prefix, following in pairs:
        if prefix not in files or following not in files:
            continue
        start, end, _ = cues[index]
        next_start, next_end, _ = cues[index + 1]
        after = cues[index + 2][0] if index + 2 < len(cues) else duration
        limits = (round(next_start * SAMPLE_RATE) - round(start * SAMPLE_RATE),
                  round(after * SAMPLE_RATE) - round(next_start * SAMPLE_RATE))
        if all(0 < len(fit_audio(files[text], available)[0]) // 2 <= available
               for text, available in zip((prefix, following), limits)):
            revised[index] = (start, end, prefix)
            revised[index + 1] = (next_start, next_end, following)
            moved.append(stamp(next_start))
    return revised, moved


def align(cues, files, duration, wav_path, progress=None, adjusted=None, variants=None, chosen=None, joined=None, holds=None):
    aligned = []
    with wave.open(str(wav_path), "wb") as track:
        track.setparams((1, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
        for start_sample, pcm, text in timed_audio(cues, files, duration, progress, adjusted, variants, chosen, holds):
            original_start = start_sample
            if aligned:
                _, previous_end, previous_text = aligned[-1]
                start = smooth_start(start_sample / SAMPLE_RATE, previous_end, previous_text, text)
                start_sample = round(start * SAMPLE_RATE)
                if start_sample < original_start and joined is not None:
                    joined.append(stamp(original_start / SAMPLE_RATE))
            track.writeframes(b"\x00\x00" * (start_sample - track.tell()))
            track.writeframes(pcm)
            aligned.append((start_sample / SAMPLE_RATE, track.tell() / SAMPLE_RATE, text))
        output_duration = duration + sum(seconds for _, seconds in (holds or []))
        track.writeframes(b"\x00\x00" * (round(output_duration * SAMPLE_RATE) - track.tell()))
    return aligned


def read_narration(args):
    settings = json.loads((JOB / "video.json").read_text(encoding="utf-8"))
    return settings, read_srt(args.subtitles, settings["duration"])


def check(args):
    settings, cues = read_narration(args)
    files = asyncio.run(synthesize(cues, args.voice))
    for _ in timed_audio(cues, files, settings["duration"], holds=[]):
        pass
    print(f"{len(cues)} 段配音時間皆符合，可執行 render。")


def video_encoding(holds, duration, directory):
    if not holds:
        return ["-c:v", "copy"]
    internal = [(at, extra) for at, extra in holds if at < duration - 0.001]
    extension_at_end = sum(extra for at, extra in holds if at >= duration - 0.001)
    filters = [f"trim=duration={duration:.6f}"]
    # Delaying the next frame keeps the preceding frame visible until it arrives.
    expression = "PTS-STARTPTS"
    for at, seconds in internal:
        expression += f"+gte((PTS-STARTPTS)*TB,{at:.6f})*{seconds:.6f}/TB"
    filters.append(f"setpts='{expression}'")
    if extension_at_end:
        filters.append(f"tpad=stop_mode=clone:stop_duration={extension_at_end:.3f}")
    script = directory / "holds.ffscript"
    script.write_text(",".join(filters), encoding="ascii")
    help_text = run("ffmpeg", "-hide_banner", "-h", "full", capture_output=True).stdout
    filter_option = "-filter_script:v" if b"-filter_script " in help_text else "-/filter:v"
    return [
        filter_option, str(script), "-fps_mode", "vfr", "-enc_time_base", "1:1000",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
    ]


def render(args, report=None, mux=None, variants=None):
    settings, cues = read_narration(args)
    variants = variants or {}
    if report:
        report("audio", 0, "正在生成台灣國語配音…")
    def speech_progress(done, total):
        if report:
            report("audio", done / total, f"已備妥 {done}／{total} 組語音")
    def align_progress(done, total):
        if report:
            report("validate", done / total, f"已核對 {done}／{total} 段配音時間")
    pairs = connective_pairs(cues, variants)
    candidate_cues = [(0, 0, text) for options in variants.values() for text in options]
    extra_texts = (text for _, prefix, following in pairs for text in (prefix, following))
    files = asyncio.run(synthesize(cues + candidate_cues, args.voice, speech_progress, extra_texts))
    if report:
        report("validate", 0, "正在實測配音時長…")
    duration = settings["duration"]
    cues, joined = apply_connective_pairs(cues, files, duration, pairs)
    destination = RESULT
    destination.mkdir(exist_ok=True)
    adjusted = []
    chosen = []
    holds = []
    with tempfile.TemporaryDirectory(prefix=".render-", dir=destination) as directory:
        temp = Path(directory)
        wav_path = temp / "dub.wav"
        srt_path = temp / "中文配音.srt"
        mp4_path = temp / "中文配音.mp4"
        write_srt(srt_path, align(cues, files, duration, wav_path, align_progress, adjusted, variants, chosen, joined, holds))
        output_duration = duration + sum(extra for _, extra in holds)
        if report:
            message = "正在合成影片並延長畫面…" if holds else "正在合成影片…"
            report("video", 0, message)
        command = [
            "ffmpeg", "-v", "error", "-ss", str(settings["start"]), "-i", settings["source"],
            "-i", str(wav_path), "-i", str(srt_path), "-t", str(output_duration),
            "-map", "0:v:0", "-map", "1:a:0", "-map", "2:s:0",
            *video_encoding(holds, duration, temp), "-c:a", "aac", "-b:a", "128k", "-c:s", "mov_text",
            "-avoid_negative_ts", "disabled", "-use_editlist", "1",
            "-metadata:s:a:0", "language=zho", "-metadata:s:s:0", "language=zho",
            "-disposition:s:0", "0", "-movflags", "+faststart", str(mp4_path),
        ]
        if mux:
            mux(command, output_duration)
        else:
            run(*command)
        for path in (mp4_path, srt_path):
            path.replace(destination / path.name)
    return adjusted, chosen, sorted(set(joined)), holds


def main():
    parser = argparse.ArgumentParser(description="本機轉錄、台灣國語配音以及字幕合成")
    commands = parser.add_subparsers(dest="command", required=True)
    transcribe_parser = commands.add_parser("transcribe", help="從本機 MP4 轉錄原語 SRT")
    transcribe_parser.add_argument("video", type=Path)
    transcribe_parser.add_argument("--start", default="0")
    transcribe_parser.add_argument("--end")
    transcribe_parser.add_argument("--language", default="ja")
    transcribe_parser.add_argument("--model", default="mlx-community/whisper-large-v3-turbo")
    render_parser = commands.add_parser("render", help="從繁中 SRT 產生 MP4 和 SRT")
    check_parser = commands.add_parser("check", help="試配並檢查字幕時長")
    for narration_parser in (render_parser, check_parser):
        narration_parser.add_argument("subtitles", type=Path)
        narration_parser.add_argument("--voice", default=VOICE)
    args = parser.parse_args()
    try:
        if args.command == "transcribe":
            transcribe(args)
        elif args.command == "check":
            check(args)
        else:
            render(args)
            print("已輸出 result/中文配音.mp4 和 result/中文配音.srt")
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
