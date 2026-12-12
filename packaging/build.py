"""Build the self-contained Apple Silicon and Windows x64 distributions on macOS."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import gzip
import hashlib
import json
from pathlib import Path
import plistlib
import re
import shutil
import struct
import subprocess
import tarfile
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parent.parent
PACKAGING = ROOT / "packaging"
DIST = ROOT / "dist"
BUILD = ROOT / "build"
VERSION = (ROOT / "VERSION").read_text(encoding="ascii").strip()
TITLE = "貝爾中文配音工具"
ASSETS = json.loads((PACKAGING / "downloads.json").read_text(encoding="utf-8"))
SHARED = ("ggml-small-q5_1.bin", "whisper-src.tar.gz")
WINDOWS_RUNTIME = ("msvcp140.dll", "vcomp140.dll", "vcruntime140.dll", "vcruntime140_1.dll")


def run(*args):
    subprocess.run(args, check=True)


def file_digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def get_asset(cache, name):
    asset = ASSETS[name]
    path = cache / name
    if path.exists():
        if file_digest(path) != asset["sha256"]:
            raise ValueError(f"Cached file has an unexpected SHA-256: {path}")
        return path
    staged = path.with_suffix(path.suffix + ".part")
    run("curl", "--fail", "--location", "--silent", "--show-error", "--retry", "2",
        "--output", str(staged), asset["url"])
    if file_digest(staged) != asset["sha256"]:
        raise ValueError(f"Unexpected SHA-256 for {name}")
    staged.replace(path)
    return path


def read_assets(cache, platforms):
    names = [name for name in ASSETS if name in SHARED or name.split("-", 1)[0] in platforms]
    with ThreadPoolExecutor(max_workers=6) as pool:
        paths = pool.map(lambda name: get_asset(cache, name), names)
        return dict(zip(names, paths))


def extract_tar(path, destination):
    with tarfile.open(path) as archive:
        archive.extractall(destination, filter="data")


def install_ffmpeg(assets, platform, bins, licenses):
    suffix = ".exe" if platform == "windows" else ""
    for name in ("ffmpeg", "ffprobe"):
        binary = bins / (name + suffix)
        with gzip.open(assets[f"{platform}-{name}.gz"], "rb") as source, binary.open("wb") as out:
            shutil.copyfileobj(source, out)
        binary.chmod(0o755)
    shutil.copyfile(assets[f"{platform}-ffmpeg-LICENSE"], licenses / "ffmpeg.txt")


def install_node(assets, platform, bins, licenses):
    if platform == "mac":
        with tarfile.open(assets["mac-node.tar.gz"]) as archive:
            prefix = "node-v24.4.1-darwin-arm64/"
            for name, path in [("bin/node", bins / "node"), ("LICENSE", licenses / "node.txt")]:
                with archive.extractfile(prefix + name) as source:
                    path.write_bytes(source.read())
            (bins / "node").chmod(0o755)
    else:
        with zipfile.ZipFile(assets["windows-node.zip"]) as archive:
            prefix = "node-v24.4.1-win-x64/"
            (bins / "node.exe").write_bytes(archive.read(prefix + "node.exe"))
            (licenses / "node.txt").write_bytes(archive.read(prefix + "LICENSE"))


def whisper_source(path, work):
    extract_tar(path, work)
    return work / "whisper.cpp-1.8.3"


def build_mac_whisper(source, work, bins):
    build = work / "whisper-build"
    cmake = ("uvx", "--from", "cmake==4.2.1", "cmake")
    run(*cmake, "-S", str(source), "-B", str(build), "-DCMAKE_OSX_DEPLOYMENT_TARGET=13.0",
        "-DCMAKE_BUILD_TYPE=Release", "-DBUILD_SHARED_LIBS=OFF", "-DGGML_NATIVE=OFF",
        "-DGGML_METAL_EMBED_LIBRARY=ON", "-DWHISPER_BUILD_TESTS=OFF", "-DWHISPER_BUILD_SERVER=OFF")
    run(*cmake, "--build", str(build), "--config", "Release", "--target", "whisper-cli", "-j", "8")
    shutil.copy2(build / "bin" / "whisper-cli", bins / "whisper-cli")


def install_windows_whisper(assets, work, bins):
    with zipfile.ZipFile(assets["windows-whisper.zip"]) as archive:
        for name in ("whisper-cli.exe", "whisper.dll", "ggml.dll", "ggml-base.dll", "ggml-cpu.dll"):
            (bins / name).write_bytes(archive.read("Release/" + name))
    redist = assets["windows-vc-redist.exe"].read_bytes()
    # This pinned WiX bundle contains an attached CAB with the x64 minimum runtime CAB.
    for hit in re.finditer(b"MSCF", redist):
        offset = hit.start()
        if offset + 32 > len(redist):
            continue
        length = struct.unpack_from("<I", redist, offset + 8)[0]
        if 20_000_000 <= length <= len(redist) - offset:
            attached = work / "redist.cab"
            attached.write_bytes(redist[offset:offset + length])
            run("bsdtar", "-xf", str(attached), "-C", str(work), "a12")
            names = [f"{name}_amd64" for name in WINDOWS_RUNTIME]
            run("bsdtar", "-xf", str(work / "a12"), "-C", str(work), *names)
            for name, entry in zip(WINDOWS_RUNTIME, names):
                shutil.copyfile(work / entry, bins / name)
            return
    raise ValueError("Could not find the x64 Visual C++ runtime cabinet")


def configure_windows_python(runtime):
    paths = ["python312.zip", ".", "DLLs", "Lib", "Lib/site-packages", "..", "import site"]
    (runtime / "python312._pth").write_bytes(("\r\n".join(paths) + "\r\n").encode("ascii"))
    stdlib = runtime / "Lib"
    excluded = {"site-packages", "test", "__pycache__"}
    with zipfile.ZipFile(runtime / "python312.zip", "w", compression=zipfile.ZIP_STORED) as archive:
        for path in sorted(stdlib.rglob("*")):
            relative = path.relative_to(stdlib)
            if path.is_file() and not excluded.intersection(relative.parts):
                archive.write(path, relative.as_posix())


def populate_app(platform, assets, source, work, app):
    shutil.copytree(ROOT / "app", app, ignore=shutil.ignore_patterns("__pycache__"))
    bins = app / "bin"
    models = app / "models"
    licenses = app / "licenses"
    for folder in (bins, models, licenses):
        folder.mkdir()
    shutil.copyfile(assets["ggml-small-q5_1.bin"], models / "ggml-small-q5_1.bin")
    shutil.copyfile(source / "LICENSE", licenses / "whisper.cpp.txt")
    shutil.copyfile(PACKAGING / "THIRD-PARTY.txt", licenses / "THIRD-PARTY.txt")
    install_ffmpeg(assets, platform, bins, licenses)
    install_node(assets, platform, bins, licenses)
    extract_tar(assets[f"{platform}-python.tar.gz"], app)
    runtime = app / "python"
    if platform == "mac":
        build_mac_whisper(source, work, bins)
        site_packages = runtime / "lib" / "python3.12" / "site-packages"
        target = "aarch64-apple-darwin"
    else:
        install_windows_whisper(assets, work, bins)
        configure_windows_python(runtime)
        site_packages = runtime / "Lib" / "site-packages"
        target = "x86_64-pc-windows-msvc"
    run("uv", "pip", "install", "--no-compile", "--target", str(site_packages),
        "--python-version", "3.12", "--python-platform", target,
        "-r", str(PACKAGING / "requirements.txt"))


def build(platform, assets, source, work, build_number):
    windows = platform == "windows"
    bundle = work / ("Bel-Dub" if windows else f"{TITLE}-Mac")
    bundle.mkdir()
    shutil.copyfile(ROOT / "README.md", bundle / "README.md")
    if windows:
        launch = (PACKAGING / "launchers" / "Start.cmd").read_text(encoding="ascii")
        (bundle / "Start.cmd").write_bytes(launch.replace("\n", "\r\n").encode("ascii"))
        populate_app(platform, assets, source, work, bundle / "app")
    else:
        mac = bundle / f"{TITLE}.app"
        contents = mac / "Contents"
        launchers = contents / "MacOS"
        launchers.mkdir(parents=True)
        launcher = launchers / "Launch"
        run("xcrun", "swiftc", "-O", "-target", "arm64-apple-macos13",
            str(PACKAGING / "launchers" / "Launch.swift"), "-o", str(launcher))
        plist = plistlib.loads((PACKAGING / "launchers" / "Info.plist").read_bytes())
        plist["CFBundleShortVersionString"] = VERSION
        plist["CFBundleVersion"] = str(5 + build_number)
        (contents / "Info.plist").write_bytes(plistlib.dumps(plist))
        populate_app(platform, assets, source, work, contents / "Resources")
        run("codesign", "--force", "--deep", "--sign", "-", str(mac))
        run("codesign", "--verify", "--deep", "--strict", str(mac))

    suffix = f"-build.{build_number}" if build_number else ""
    output = DIST / f"Bel-Dub-{'Windows' if windows else 'Mac'}-v{VERSION}{suffix}.zip"
    staged = output.with_suffix(".partial.zip")
    staged.unlink(missing_ok=True)
    if windows:
        with zipfile.ZipFile(staged, "w", zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(bundle.rglob("*")):
                if path.is_file():
                    archive.write(path, path.relative_to(bundle.parent).as_posix())
    else:
        run("ditto", "-c", "-k", "--keepParent", str(bundle), str(staged))
    with zipfile.ZipFile(staged, metadata_encoding="utf-8") as archive:
        if archive.testzip() is not None:
            raise ValueError(f"Archive verification failed: {staged}")
    staged.replace(output)
    print(output, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("platform", choices=("mac", "windows", "all"))
    parser.add_argument("--build-number", type=int, default=0, help="Use a unique version for CI ZIPs")
    args = parser.parse_args()
    if args.build_number < 0:
        parser.error("--build-number must be non-negative")
    platforms = {"mac", "windows"} if args.platform == "all" else {args.platform}
    cache = BUILD / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    DIST.mkdir(exist_ok=True)
    assets = read_assets(cache, platforms)
    with tempfile.TemporaryDirectory(prefix="package-", dir=BUILD) as directory:
        work = Path(directory)
        source = whisper_source(assets["whisper-src.tar.gz"], work)
        for platform in sorted(platforms):
            build(platform, assets, source, work, args.build_number)


if __name__ == "__main__":
    main()
