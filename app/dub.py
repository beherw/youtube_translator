import argparse
from array import array
import asyncio
import hashlib
import json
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


async def synthesize(cues, voice, progress=None):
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

    texts = list(dict.fromkeys(text for _, _, text in cues))
    completed = 0

    async def generate(text):
        nonlocal completed
        path = await save(text)
        completed += 1
        if progress:
            progress(completed, len(texts))
        return text, path

    return dict(await asyncio.gather(*(generate(text) for text in texts)))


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


def timed_audio(cues, files, duration, progress=None, adjusted=None, variants=None, chosen=None):
    too_long = []
    variants = variants or {}
    for index, (start, _, text) in enumerate(cues):
        next_start = cues[index + 1][0] if index + 1 < len(cues) else duration
        start_sample = round(start * SAMPLE_RATE)
        slot_samples = round(next_start * SAMPLE_RATE) - start_sample
        timecode = stamp(start)
        shortest = None
        for candidate in (text, *variants.get(timecode, [])):
            pcm, was_adjusted = fit_audio(files[candidate], slot_samples)
            samples = len(pcm) // 2
            if 0 < samples <= slot_samples:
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


def align(cues, files, duration, wav_path, progress=None, adjusted=None, variants=None, chosen=None):
    aligned = []
    with wave.open(str(wav_path), "wb") as track:
        track.setparams((1, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
        for start_sample, pcm, text in timed_audio(cues, files, duration, progress, adjusted, variants, chosen):
            track.writeframes(b"\x00\x00" * (start_sample - track.tell()))
            track.writeframes(pcm)
            aligned.append((start_sample / SAMPLE_RATE, track.tell() / SAMPLE_RATE, text))
        track.writeframes(b"\x00\x00" * (round(duration * SAMPLE_RATE) - track.tell()))
    return aligned


def read_narration(args):
    settings = json.loads((JOB / "video.json").read_text(encoding="utf-8"))
    return settings, read_srt(args.subtitles, settings["duration"])


def check(args):
    settings, cues = read_narration(args)
    files = asyncio.run(synthesize(cues, args.voice))
    for _ in timed_audio(cues, files, settings["duration"]):
        pass
    print(f"{len(cues)} 段配音時間皆符合，可執行 render。")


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
    candidate_cues = [(0, 0, text) for options in variants.values() for text in options]
    files = asyncio.run(synthesize(cues + candidate_cues, args.voice, speech_progress))
    if report:
        report("validate", 0, "正在實測配音時長…")
    duration = settings["duration"]
    destination = RESULT
    destination.mkdir(exist_ok=True)
    adjusted = []
    chosen = []
    with tempfile.TemporaryDirectory(prefix=".render-", dir=destination) as directory:
        wav_path = Path(directory) / "dub.wav"
        srt_path = Path(directory) / "中文配音.srt"
        mp4_path = Path(directory) / "中文配音.mp4"
        write_srt(srt_path, align(cues, files, duration, wav_path, align_progress, adjusted, variants, chosen))
        if report:
            report("video", 0, "正在合成影片…")
        command = [
            "ffmpeg", "-v", "error", "-ss", str(settings["start"]), "-i", settings["source"],
            "-i", str(wav_path), "-i", str(srt_path), "-t", str(duration),
            "-map", "0:v:0", "-map", "1:a:0", "-map", "2:s:0",
            "-c:v", "copy", "-c:a", "aac", "-b:a", "128k", "-c:s", "mov_text",
            "-avoid_negative_ts", "disabled", "-use_editlist", "1",
            "-metadata:s:a:0", "language=zho", "-metadata:s:s:0", "language=zho",
            "-disposition:s:0", "0", "-movflags", "+faststart", str(mp4_path),
        ]
        if mux:
            mux(command, duration)
        else:
            run(*command)
        for path in (mp4_path, srt_path):
            path.replace(destination / path.name)
    return adjusted, chosen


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
