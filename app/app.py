import argparse
from collections import deque
from dataclasses import dataclass, field
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, quote, urlsplit
import webbrowser

import dub
import session

BASE = Path(__file__).resolve().parent
BIN = BASE / "bin"
MODEL = BASE / "models" / "ggml-small-q5_1.bin"
LANGUAGES = {"ja": "日文", "en": "英文", "ko": "韓文", "zh": "中文", "fr": "法文",
             "de": "德文", "es": "西班牙文", "it": "義大利文", "th": "泰文",
             "vi": "越南文", "ru": "俄文", "id": "印尼文"}
QUALITY_LIMITS = {360, 480, 720, 1080}
DEFAULT_QUALITY = 720
IDLE_SECONDS = 180
MAX_SUBTITLE_BYTES = 4 * 1024 * 1024
VIDEO_ID = re.compile(r"[\w-]{11}", re.ASCII)
SETTINGS = "video.json"
OUTPUTS = {"中文配音.mp4", "中文配音.srt"}
os.environ["PATH"] = str(BIN) + os.pathsep + os.environ.get("PATH", "")


def tool(name):
    return str(BIN / (name + (".exe" if os.name == "nt" else "")))


def write_json(target, value):
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    temporary.replace(target)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def run(command, cwd=None):
    kwargs = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            encoding="utf-8", errors="replace", cwd=cwd, **kwargs)
    if result.returncode:
        raise ValueError(result.stderr.strip()[-1800:] or result.stdout.strip()[-1800:] or
                         f"工具結束碼：{result.returncode}")
    return result.stdout


def run_progress(command, on_line, cwd=None):
    kwargs = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    tail = deque(maxlen=16)
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          encoding="utf-8", errors="replace", cwd=cwd, **kwargs) as proc:
        for line in proc.stdout:
            tail.append(line)
            on_line(line)
        if proc.wait():
            raise ValueError("".join(tail).strip()[-2000:] or f"工具結束碼：{proc.returncode}")


def ffmpeg_fraction(line, duration):
    match = re.search(r"out_time_us=(\d+)", line)
    if match:
        return int(match[1]) / 1_000_000 / duration
    match = re.search(r"\btime=(\d+:\d\d:\d\d(?:\.\d+)?)", line)
    return dub.seconds(match[1]) / duration if match else None


def subtitle_hash(job):
    translated = job / "zh-TW.srt"
    try:
        return hashlib.sha256(translated.read_bytes()).hexdigest()
    except FileNotFoundError:
        return ""


def matches_subtitle(marker, digest):
    return bool(digest and marker.is_file() and read_json(marker).get("sha256") == digest)


def repair_options(job, digest):
    try:
        plan = read_json(job / "repairs.json")
    except (FileNotFoundError, ValueError):
        return {}
    return plan.get("options", {}) if plan.get("revision") == digest else {}


def render_digest(digest, options):
    if not options:
        return digest
    encoded = json.dumps(options, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(f"{digest}\n{encoded}".encode("utf-8")).hexdigest()


def result_current(job, digest=None):
    if digest is None:
        digest = subtitle_hash(job)
    return (matches_subtitle(job / "result.json", render_digest(digest, repair_options(job, digest)))
            and all((job / "result" / name).exists() for name in OUTPUTS))


def youtube_id(url):
    p = urlsplit(url.strip())
    if p.scheme not in {"http", "https"} or p.username or p.password:
        raise ValueError("請輸入 YouTube 影片網址。")
    host = (p.hostname or "").lower()
    path = p.path.strip("/").split("/")
    if host == "youtu.be":
        value = path[0]
    elif host in {"www.youtube.com", "youtube.com", "m.youtube.com", "music.youtube.com"}:
        value = (parse_qs(p.query).get("v") or [""])[0] if p.path == "/watch" else (
            path[1] if len(path) == 2 and path[0] in {"shorts", "live", "embed"} else ""
        )
    else:
        value = ""
    if not VIDEO_ID.fullmatch(value):
        raise ValueError("請輸入單支 YouTube 影片網址。")
    return value


def youtube_url(video):
    return f"https://www.youtube.com/watch?v={video}"


def ytdlp(*args):
    return [sys.executable, "-I", "-B", "-X", "utf8", "-m", "yt_dlp", "--ignore-config",
            "--no-playlist", "--js-runtimes", f"node:{tool('node')}",
            "--ffmpeg-location", str(BIN), *args]


def language_code(value):
    base = re.split(r"[-_]", (value or "").lower(), maxsplit=1)[0]
    return "" if base in {"und", "mul", "zxx", "unknown"} else base


def audio_formats(formats):
    groups = {}
    format_id = re.compile(r"[A-Za-z0-9_.-]+")
    for item in formats:
        identifier = item.get("format_id") or ""
        if not item.get("acodec") or item["acodec"] == "none" or not format_id.fullmatch(identifier):
            continue
        language = language_code(item.get("language"))
        group = groups.setdefault(language, {})
        if item.get("vcodec") == "none":
            if item.get("ext") == "m4a" or "audio" not in group or not group["m4a"]:
                group["audio"] = identifier
                group["m4a"] = item.get("ext") == "m4a"
        elif item.get("ext") == "mp4" and 0 < (item.get("height") or 0) <= 1080:
            group.setdefault("muxed", {})[str(item["height"])] = identifier
    return {key: group for key, group in groups.items() if group}


def choose_download(info, language, quality=DEFAULT_QUALITY):
    tracks = info["audioFormats"]
    group = tracks.get(language)
    labeled = bool(group)
    if not group:
        group = tracks.get("")
    if not group:
        known = [LANGUAGES.get(code, code) for code in sorted(tracks) if code]
        if known:
            available = "、".join(known)
            raise ValueError(f"找到的 YouTube 音軌為 {available}，其中沒有{LANGUAGES[language]}音軌。請改選原語，或確認影片的音軌設定。")
        raise ValueError("YouTube 沒有提供可用的原音，請確認這支影片在瀏覽器能播放。")
    choices = []
    if "audio" in group:
        audio = group["audio"]
        choices.extend(f"{video}[height<={quality}]+{audio}" for video in [
            "bv[vcodec^=avc1]", "bv[ext=mp4]", "bv"
        ])
    muxed = group.get("muxed", {})
    for height in sorted((height for height in muxed if int(height) <= quality), key=int, reverse=True):
        choices.append(muxed[height])
    if not choices:
        raise ValueError(f"此音軌沒有 {quality}p 以下的影片格式，請提高畫質上限。")
    return "/".join(choices), labeled


def extract_info(url):
    video = youtube_id(url)
    raw = run(ytdlp("--skip-download", "--dump-single-json", youtube_url(video)))
    data = json.loads(raw)
    duration = data.get("duration")
    if not duration or data.get("is_live"):
        raise ValueError("這支影片目前沒有可選取的固定片長，請使用已結束的影片。")
    formats = audio_formats(data.get("formats", []))
    original_audio = next((item.get("language") for item in reversed(data.get("formats", []))
                           if "(default)" in (item.get("format_note") or "") and item.get("language")), "")
    preferred = language_code(data.get("language") or original_audio)
    if preferred not in LANGUAGES:
        known = [code for code in formats if code]
        preferred = known[0] if len(known) == 1 and known[0] in LANGUAGES else ""
    return {"id": video, "title": data["title"], "duration": float(duration),
            "audioFormats": formats, "audioLanguages": sorted(code for code in formats if code),
            "defaultLanguage": preferred, "defaultQuality": DEFAULT_QUALITY}


def media_length(path):
    raw = run([tool("ffprobe"), "-v", "error", "-show_entries", "format=duration",
               "-of", "default=nw=1:nk=1", str(path)])
    return float(raw.strip())


def whisper_srt(raw_path, duration):
    raw = raw_path.read_text(encoding="utf-8-sig")
    cues = []
    for block in re.split(r"\n\s*\n", raw.strip()):
        lines = block.splitlines()
        if len(lines) < 3 or " --> " not in lines[1]:
            continue
        a, b = map(dub.seconds, lines[1].strip().split(" --> ", 1))
        a = max(a, cues[-1][1] if cues else 0)
        b = min(duration, b)
        text = " ".join(" ".join(lines[2:]).split())
        if b > a and text and not re.fullmatch(r"(\[.*?\]|\(.*?\)|♪+)", text):
            cues.append((a, b, text))
    if not cues:
        raise ValueError("這段沒有辨識出可用語音。請換一段含旁白的範圍。")
    return cues


def prompts(directory, info):
    original = directory / "original.srt"
    translated = directory / "zh-TW.srt"
    reference = f"影片：{info['title']}\n參考網址：{youtube_url(info['id'])}"
    common = f"""請把附的語音辨識 SRT 校正後翻成可直接配音的台灣繁體中文。
{reference}

1. 先校術語，再開始翻譯。從標題與原文確認主題、作品／副本和影片段落。用「作品或副本名稱＋原文關鍵詞」找 2～3 份獨立文字資料，優先採正式繁中用語，再參考台灣社群寫法和日／英文攻略。用表格列出原詞／辨識誤寫、採用譯名、來源或待確認。來源衝突時以原作者上下文為準，外部攻略只拿來確認名詞與機制，不能拿別的打法蓋掉原作者的站位、數字、方位、標記或分工。若無法查網頁，請明說並保留可信的日／英原詞，別假稱查過。
2. 專名固定，普通口語自然。避免直譯外語簡稱。例如攻略裡日文「頭割り」可以是台灣常說的「分攤」，「黄色の子」可說「黃標玩家」。如果原文講圈的邊緣，保留「前緣」等位置資訊，勿簡化成可能改變位置的「圈前」。只修有上下文支持的辨識錯誤。繁中有明確共識時，同一名詞全片統一。
3. 逐段估配音時長。可用秒數＝下一句開始－本句開始，末句只用它自己的範圍。初稿以每秒約 4 個實際讀音估算，2 秒約 8 字、3 秒約 12 字、6 秒約 24 字，標點停頓、英文字母、長專名、數字都要留空間。先刪「接著、請注意、如圖」等可省的語助詞，保留判定條件和差異。不夠就合併語意相連、畫面不換段的相鄰字幕，沿用第一句起點和末句終點，不能把兩次不同機制合成一次。配音時長要讓程式實測。
4. 先把中文當作連續的旁白讀一遍，再切字幕。每段盡量以完整分句或有自然停頓的位置收尾。把「因為、如果、但是、所以、另外」放在它所帶出的句子開頭，別留在上一段尾端。「一把」和它修飾的名詞、技能名和後面接續的成分也不要拆開。可參考相鄰的原文字幕，把句子重新分配到相鄰時間窗；有連續實戰判定的段落仍要保留動作的時點。若原文刻意停頓、轉場或換主題，保留停頓。
5. 交付完整 UTF-8 繁中 SRT，保持片段原本時間基準、順序、不重疊、不漏段。術語表、來源網址和待確認項目另外交付，不能混進 SRT。用文字資料核對即可。長稿可按章節分批翻，後續沿用同一份詞表，最後合併成一份。
"""
    local = f"{common}\n原始字幕：{original}\n請把繁中 SRT 寫到：{translated}\n請保留 original.srt。"
    web = f"""{common}
我會附上 original.srt。請交付可下載的 zh-TW.srt 或完整 SRT 純文字。
網頁版的配音準備：逐句算下一句起點到這一句起點的秒數。抓重要資料及動作，把不影響意思的開頭、贅詞、重複主語移除。短句優先把約四個實際讀音／秒的估算再留約兩成餘裕，技能名、外語、連續數字和停頓另外留時間。時間戳往後拖不能增加同一句的空間。輸出前重新掃過最密的段落，尤其是三秒內的句子。時間壓縮不可改動原作者的意思。實際長度由配音工具測量。"""
    repair = {
        "local": f"請原地修正 {translated}。原語字幕可對照 {original}。",
        "web": "以下清單已有原句和實測結果。可依我附上的繁中字幕檔理解前後文。",
    }
    return {"local": local, "web": web, "repair": repair}


@dataclass
class ActiveTask:
    running: bool = False
    stage: str = ""
    message: str = ""
    progress: float | None = None
    started: float = 0
    error: str = ""
    issues: list = field(default_factory=list)


class App:
    def __init__(self, root):
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        self.token = secrets.token_urlsafe(24)
        self.lock = threading.Lock()
        self.task = ActiveTask()
        self.last_contact = time.monotonic()
        self.exiting = False
        self.transfers = 0
        self.info = None
        self.project = None
        self.revision = 0
        previous = root / "current.json"
        if previous.exists():
            try:
                state = read_json(previous)
                if state["job"]:
                    self.reopen(state["job"], state.get("info"))
            except (OSError, ValueError, KeyError):
                pass

    def manifest(self, job):
        settings = read_json(job / SETTINGS)
        if "info" in settings:
            return settings
        # Older bundles stored the selected video's info only in current.json.
        match = re.fullmatch(r"\d{8}-\d{6}-(.{11})-[a-f0-9]{4}", job.name)
        if match:
            video = match[1]
            settings["info"] = {"id": video, "title": f"YouTube · {video}",
                                "duration": settings["end_original"], "partial": True}
        return settings

    def history(self):
        projects = []
        for job in sorted(self.root.iterdir(), reverse=True):
            if not (job / SETTINGS).is_file():
                continue
            try:
                settings = self.manifest(job)
                projects.append({"id": job.name, "title": settings["info"]["title"],
                                 "range": [settings["start_original"], settings["end_original"]]})
            except (OSError, ValueError, KeyError):
                continue
        return projects

    def snapshot(self):
        with self.lock:
            task = self.task
            data = {"busy": task.running, "stage": task.stage, "message": task.message,
                    "progress": task.progress, "elapsed": max(0, time.monotonic() - task.started),
                    "error": task.error, "issues": task.issues, "revision": self.revision,
                    "info": self.info, "job": None}
            if self.project:
                job = self.project
                settings = self.manifest(job)
                digest = subtitle_hash(job)
                marker = job / "result.json"
                current = result_current(job, digest)
                result_meta = read_json(marker) if current else {}
                data["job"] = {
                    "id": job.name, "folder": str(job),
                    "range": [settings["start_original"], settings["end_original"]],
                    "language": settings.get("language", "ja"), "quality": settings.get("quality", 1080),
                    "original": (job / "original.srt").exists(),
                    "translated": bool(digest), "result": current,
                    "subtitleRevision": digest[:12],
                    "alternativesReady": bool(repair_options(job, digest)),
                    "selectedVariants": result_meta.get("variants", []),
                    "adjusted": result_meta.get("adjusted", []),
                    "joined": result_meta.get("joined", []),
                    "extension": result_meta.get("extension", 0),
                    "prompts": prompts(job, settings.get("info", self.info))
                               if (job / "original.srt").exists() else None,
                }
            return data

    def update(self, stage, progress, message):
        with self.lock:
            if self.task.stage != stage:
                self.task.started = time.monotonic()
                self.task.progress = None
            self.task.stage = stage
            if progress is not None:
                progress = max(0, min(progress, 0.995)) if self.task.running else progress
                self.task.progress = max(self.task.progress or 0, progress)
            self.task.message = message

    def contact(self):
        with self.lock:
            if self.exiting:
                return False
            self.last_contact = time.monotonic()
            return True

    def begin_exit(self, idle_seconds=None):
        with self.lock:
            if self.exiting or self.task.running or self.transfers:
                return False
            if idle_seconds is not None and time.monotonic() - self.last_contact < idle_seconds:
                return False
            self.exiting = True
            return True

    def start(self, function, stage, message):
        with self.lock:
            if self.exiting:
                raise ValueError("程式正在結束，請重新開啟。")
            if self.task.running:
                raise ValueError("目前有作業正在執行。")
            self.task = ActiveTask(running=True, stage=stage, message=message, started=time.monotonic())
        def execute():
            try:
                function()
            except Exception as error:
                with self.lock:
                    self.task.error = str(error) or error.__class__.__name__
                    self.task.message = ""
                    if isinstance(error, dub.TimingError):
                        self.task.issues = error.cues
                        self.task.stage = "validate"
            finally:
                with self.lock:
                    self.task.running = False
                    self.last_contact = time.monotonic()
        threading.Thread(target=execute, daemon=True).start()

    def reset(self):
        self.project = None
        self.info = None
        self.revision += 1
        self.task = ActiveTask()
        write_json(self.root / "current.json", {"job": None})

    def reopen(self, name, info=None):
        candidate = self.root / name
        if candidate.parent != self.root or not (candidate / SETTINGS).is_file():
            raise ValueError("找不到這個專案。")
        settings = self.manifest(candidate)
        if info and "info" not in read_json(candidate / SETTINGS):
            settings["info"] = info
            write_json(candidate / SETTINGS, settings)
        if "info" not in settings:
            raise ValueError("無法讀取這個專案的影片資訊。")
        self.project = candidate
        self.info = settings["info"]
        self.revision += 1
        self.task = ActiveTask()
        write_json(self.root / "current.json", {"job": candidate.name, "info": self.info})

    def load(self, url):
        info = extract_info(url)
        with self.lock:
            self.project = None
            self.info = info
            self.revision += 1
            write_json(self.root / "current.json", {"job": None})
        self.update("select", None, "")

    def transcribe(self, start, end, language, quality):
        info = self.info
        if not info or not 0 <= start < end <= info["duration"] or language not in LANGUAGES:
            raise ValueError("請先載入影片，並選取有效的區間與語言。")
        if quality not in QUALITY_LIMITS:
            raise ValueError("請選擇 360p、480p、720p 或 1080p。")
        duration = round(end - start, 3)
        if duration < 1:
            raise ValueError("片段至少要有一秒。")
        if "defaultQuality" not in info:
            info = extract_info(youtube_url(info["id"]))
        download_format, labeled = choose_download(info, language, quality)
        work = self.root / f"{time.strftime('%Y%m%d-%H%M%S')}-{info['id']}-{secrets.token_hex(2)}"
        work.mkdir()
        source = work / "clip.mp4"
        with self.lock:
            self.project = None
            self.info = info
            write_json(self.root / "current.json", {"job": None})
        full = start == 0 and end == info["duration"]
        section = [] if full else ["--download-sections", f"*{start:.3f}-{end:.3f}",
                                   "--force-keyframes-at-cuts"]
        def download_progress(line):
            portion = ffmpeg_fraction(line, duration)
            if portion is not None:
                self.update("download", portion, "正在下載影片片段")
        run_progress(ytdlp(
            "-f", download_format,
            "--downloader", "ffmpeg", "--downloader-args", "ffmpeg:-nostats -progress pipe:1",
            "--merge-output-format", "mp4", "-o", str(source), *section,
            youtube_url(info["id"]),
        ), download_progress)
        duration = min(round(media_length(source), 3), duration)
        self.transcribe_file(work, source, duration, language, labeled)
        write_json(work / SETTINGS, {"source": str(source), "start": 0, "duration": duration,
                                     "start_original": start, "end_original": end,
                                     "language": language, "quality": quality, "info": info})
        with self.lock:
            self.project = work
            write_json(self.root / "current.json", {"job": work.name, "info": info})
        self.update("translate", None, "")

    def transcribe_file(self, work, source, duration, language, labeled):
        self.update("transcribe", None, "正在準備原音")
        audio = work / "source.wav"
        raw = work / "whisper.srt"
        local_model = work / "model.bin"
        try:
            run([tool("ffmpeg"), "-v", "error", "-i", str(source), "-t", str(duration),
                 "-vn", "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(audio)])
            model_argument = str(MODEL)
            if os.name == "nt":
                try:
                    os.link(MODEL, local_model)
                except OSError:
                    shutil.copyfile(MODEL, local_model)
                model_argument = local_model.name
            whisper = [tool("whisper-cli"), "-m", model_argument, "-f", audio.name]
            if not labeled:
                self.check_unlabeled_audio(whisper, work, language)
            self.update("transcribe", 0, f"正在本機辨識{LANGUAGES[language]}")
            def whisper_progress(line):
                progress = re.search(r"progress\s*=\s*(\d+)%", line)
                if progress:
                    self.update("transcribe", int(progress[1]) / 100, f"正在本機辨識{LANGUAGES[language]}")
            run_progress([*whisper, "-l", language,
                          "-osrt", "-of", raw.stem, "-pp"], whisper_progress, cwd=work)
            dub.write_srt(work / "original.srt", whisper_srt(raw, duration))
        finally:
            audio.unlink(missing_ok=True)
            raw.unlink(missing_ok=True)
            local_model.unlink(missing_ok=True)

    def check_unlabeled_audio(self, whisper, work, language):
        self.update("transcribe", None, "音軌未標語言，正在辨識語言")
        detected = None
        def capture(line):
            nonlocal detected
            match = re.search(r"auto-detected language:\s+(\w+)\s+\(p\s*=\s*([0-9.]+)\)", line)
            if match:
                detected = (match[1], float(match[2]))
        run_progress([*whisper, "-l", "auto", "-dl"], capture, cwd=work)
        if detected and detected[0] != language and detected[1] >= 0.90:
            heard = LANGUAGES.get(detected[0], detected[0])
            wanted = LANGUAGES[language]
            raise ValueError(f"這段音軌沒標語言，開頭聽起來像{heard}，與選的{wanted}不同。請確認原音，或選一段含主要旁白的範圍重試。")

    def import_srt(self, subtitle):
        job = self.project
        if not job:
            raise ValueError("請先完成原語轉錄。")
        tmp = job / "upload.srt"
        tmp.write_text(subtitle, encoding="utf-8")
        try:
            dub.read_srt(tmp, self.manifest(job)["duration"])
            tmp.replace(job / "zh-TW.srt")
            (job / "repairs.json").unlink(missing_ok=True)
        finally:
            tmp.unlink(missing_ok=True)

    def import_repair(self, content):
        job = self.project
        digest = subtitle_hash(job) if job else ""
        if not digest:
            raise ValueError("請先匯入繁中字幕檔。")
        raw = content.lstrip("\ufeff").strip()
        fence = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", raw, re.DOTALL | re.IGNORECASE)
        try:
            plan = json.loads(fence[1] if fence else raw)
        except ValueError as error:
            raise ValueError("無法讀取修正方案，請貼上完整 JSON 或選擇 .json 檔。") from error
        if not isinstance(plan, dict) or plan.get("revision") != digest[:12]:
            raise ValueError("修正方案與目前字幕版本不符，請用這個專案的修正提示詞重新整理。")

        cues = dub.read_srt(job / "zh-TW.srt", self.manifest(job)["duration"])
        originals = {dub.stamp(start): text for start, _, text in cues}
        targets = {issue["time"] for issue in self.task.issues} or originals.keys()
        entries = plan.get("repairs")
        if not isinstance(entries, list) or not entries or len(entries) > len(cues):
            raise ValueError("修正方案需要包含 repairs 清單。")
        updates = {}
        for item in entries:
            if not isinstance(item, dict):
                raise ValueError("每個修正項目需要 time 與 options。")
            timecode = item.get("time")
            alternatives = item.get("options")
            if not isinstance(timecode, str) or timecode not in targets or timecode in updates:
                raise ValueError("修正時間碼不符或重複，請沿用清單中的原始時間碼。")
            if not isinstance(alternatives, list) or not 1 <= len(alternatives) <= 2:
                raise ValueError(f"{timecode} 請提供一至兩種短版。")
            if any(not isinstance(text, str) or not text.strip() or len(text) > 300 or "\n" in text or "\r" in text
                   for text in alternatives):
                raise ValueError(f"{timecode} 的短版須為一行字幕文字。")
            unique = list(dict.fromkeys(text.strip() for text in alternatives if text.strip() != originals[timecode]))
            if not unique:
                raise ValueError(f"{timecode} 的短版需與原句不同。")
            updates[timecode] = unique
        options = repair_options(job, digest)
        options.update(updates)
        write_json(job / "repairs.json", {"revision": digest, "options": options})

    def narration(self):
        job = self.project
        path = job / "zh-TW.srt" if job else None
        if not path or not path.is_file():
            raise ValueError("請先匯入繁中 SRT，或讓 Codex 儲存到提示詞指定的位置。")
        dub.JOB = job
        dub.RESULT = job / "result"
        original = path.read_bytes()
        digest = hashlib.sha256(original).hexdigest()
        options = repair_options(job, digest)
        with tempfile.TemporaryDirectory(prefix=".narration-", dir=job) as directory:
            frozen = Path(directory) / "zh-TW.srt"
            frozen.write_bytes(original)
            def mux(command, duration):
                def progress(line):
                    portion = ffmpeg_fraction(line, duration)
                    if portion is not None:
                        self.update("video", portion, "正在合成影片與字幕")
                run_progress([tool("ffmpeg"), "-nostats", "-progress", "pipe:1", *command[1:]], progress)
                if path.read_bytes() != original:
                    raise ValueError("字幕在合成途中有變更，請再按一次輸出。")
            adjusted, chosen, joined, holds = dub.render(SimpleNamespace(subtitles=frozen, voice=dub.VOICE), self.update, mux, options)
        write_json(job / "result.json", {"sha256": render_digest(digest, options), "adjusted": adjusted,
                                         "variants": chosen, "joined": joined,
                                         "extension": sum(extra for _, extra in holds)})
        self.update("done", None, "")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def send(self, data, code=200, media="application/json"):
        body = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", media)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(body)

    def serve_file(self, path, media):
        if not path.is_file():
            self.send({"error": "檔案尚未就緒。"}, 404)
            return
        self.send_response(200)
        self.send_header("Content-Type", media)
        self.send_header("Content-Length", str(path.stat().st_size))
        self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + quote(path.name))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        app = self.server.app
        with app.lock:
            app.transfers += 1
        try:
            with path.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    self.wfile.write(chunk)
        finally:
            with app.lock:
                app.transfers -= 1
                app.last_contact = time.monotonic()


    def route(self):
        if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
            return None
        path = urlsplit(self.path).path
        prefix = "/" + self.server.app.token + "/"
        return path[len(prefix):] if path.startswith(prefix) else None

    def do_GET(self):
        route = self.route()
        app = self.server.app
        if route is not None and not app.contact():
            self.send({"error": "程式正在結束。"}, 503)
            return
        if route == "api/session":
            self.send({"session": True})
        elif route in {"", "app.js", "style.css"}:
            mime = {"": "text/html", "app.js": "text/javascript", "style.css": "text/css"}[route]
            self.send((BASE / (route or "index.html")).read_bytes(), media=mime + "; charset=utf-8")
        elif route == "api/status":
            self.send(app.snapshot())
        elif route == "api/history":
            self.send(app.history())
        elif app.project and route in {"download/original", "download/translated", "download/mp4", "download/srt"}:
            job = app.project
            if route in {"download/mp4", "download/srt"} and not result_current(job):
                self.send({"error": "字幕已更新，請先重新輸出目前的版本。"}, 409)
                return
            file, mime = {
                "download/original": ("original.srt", "application/x-subrip"),
                "download/translated": ("zh-TW.srt", "application/x-subrip"),
                "download/mp4": ("result/中文配音.mp4", "video/mp4"),
                "download/srt": ("result/中文配音.srt", "application/x-subrip"),
            }[route]
            self.serve_file(job / file, mime)
        else:
            self.send({"error": "找不到這個頁面。"}, 404)

    def do_POST(self):
        actions = {"api/load", "api/transcribe", "api/import", "api/render", "api/folder", "api/exit", "api/new", "api/reopen"}
        route = self.route()
        if route not in actions:
            self.send({"error": "找不到這項操作。"}, 404)
            return
        origin = self.headers.get("Origin")
        if origin is not None and origin != f"http://127.0.0.1:{self.server.server_port}":
            self.send({"error": "此操作必須從本機介面開始。"}, 403)
            return
        app = self.server.app
        if not app.contact():
            self.send({"error": "程式正在結束。"}, 503)
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
            if length > MAX_SUBTITLE_BYTES or length < 0:
                raise ValueError("字幕超過 4 MB 或無法讀取。")
            body = json.loads(self.rfile.read(length))
            if route == "api/load":
                app.start(lambda: app.load(body["url"]), "select", "正在讀取影片片長")
            elif route == "api/transcribe":
                start, end = float(body["start"]), float(body["end"])
                quality = int(body.get("quality", DEFAULT_QUALITY))
                app.start(lambda: app.transcribe(start, end, body["language"], quality),
                          "download", f"正在取得最高 {quality}p 的影片片段")
            elif route == "api/import":
                with app.lock:
                    if app.task.running:
                        raise ValueError("請等待目前作業完成後再匯入。")
                    if "repair" in body:
                        app.import_repair(body["repair"])
                        app.task = ActiveTask(stage="validate")
                    else:
                        app.import_srt(body["subtitle"])
                        was_repairing = app.task.stage == "validate"
                        app.task = ActiveTask(stage="validate" if was_repairing else "")
            elif route == "api/render":
                app.start(app.narration, "audio", "正在準備生成語音")
            elif route in {"api/new", "api/reopen"}:
                with app.lock:
                    if app.task.running:
                        raise ValueError("請等待目前作業完成。")
                    if route == "api/new":
                        app.reset()
                    else:
                        app.reopen(body["id"])
            elif route == "api/folder":
                target = app.project or app.root
                if os.name == "nt":
                    os.startfile(target)
                else:
                    subprocess.Popen(["open", str(target)])
            elif route == "api/exit":
                if not app.begin_exit():
                    raise ValueError("請等待目前作業或下載完成。")
                self.send({"ok": True})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return
            self.send({"ok": True})
        except (ValueError, KeyError, OSError, TypeError) as error:
            self.send({"error": str(error)}, 400)


def serve(root, address_file, open_page, idle_seconds):
    app = App(root)
    stop = threading.Event()
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.app = app
        address = f"http://127.0.0.1:{server.server_port}/{app.token}/"

        def expire_when_idle():
            while not stop.wait(min(idle_seconds, 1)):
                if app.begin_exit(idle_seconds):
                    server.shutdown()
                    return

        session.publish(address_file, address)
        try:
            open_page(address)
            if idle_seconds:
                threading.Thread(target=expire_when_idle, daemon=True).start()
            server.serve_forever()
        finally:
            stop.set()
            address_file.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, default=Path.home() / "Documents" / "中文配音工作室")
    parser.add_argument("--no-browser", action="store_true")
    options = parser.parse_args()
    root = options.data.resolve()

    def open_page(address):
        if options.no_browser:
            print(address, flush=True)
        elif not webbrowser.open(address):
            raise RuntimeError("無法開啟預設瀏覽器。請確認系統的預設瀏覽器設定後再啟動。")

    session.launch(root, lambda path: serve(root, path, open_page,
                                          None if options.no_browser else IDLE_SECONDS),
                   open_page)


if __name__ == "__main__":
    main()
