"""Name-only, user-local media dependencies. No caller-supplied URLs, paths or commands."""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import platform
import re
import shutil
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

import video
import win_store

ROOT = (Path(win_store.tools_dir()) if win_store.data_root() else
        Path((os.getenv("LOCALAPPDATA") or Path.home()/"AppData/Local") if video.WIN else
             os.getenv("XDG_DATA_HOME") or Path.home()/".local/share") / "nimbus" / "media-tools")
EXE = ".exe" if video.WIN else ""
TOOLS = {"ffmpeg": "ffmpeg"+EXE, "yt-dlp": "yt-dlp"+EXE, "anton": "Anton-Regular.ttf",
         "whisper-small": "model.bin", "opencv": "cv2", "stockfish": "stockfish"+EXE}
MONTH = 30*86400
RETRIES = 6  # Windows antivirus and the search indexer briefly lock fresh files; renames then fail.


def tmpdir(**kw):
    """TemporaryDirectory whose cleanup never raises (Windows keeps just-written files locked for a moment)."""
    try:
        return tempfile.TemporaryDirectory(ignore_cleanup_errors=True, **kw)
    except TypeError:  # Python < 3.10
        return tempfile.TemporaryDirectory(**kw)


def settle(fn, *args):
    """Run a rename/replace, retrying briefly when Windows reports the file as in use."""
    for attempt in range(RETRIES):
        try:
            return fn(*args)
        except PermissionError:
            if not video.WIN or attempt == RETRIES-1:
                raise
            time.sleep(.2*(attempt+1))


def fetch(url):
    """Small JSON lookups, retried once on a network blip."""
    for attempt in (0, 1):
        try:
            return metadata(url)
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if attempt:
                raise
            time.sleep(1)


def installed(name):
    if name not in TOOLS:
        return None
    root = ROOT/name
    try:
        version = (root/"current").read_text("utf-8").strip()
        if not re.fullmatch("[a-f0-9]{64}", version):
            return None
        p = root/version/TOOLS[name]
        return p if p.exists() else None
    except OSError:
        return None


def metadata(url):
    with urllib.request.urlopen(url, timeout=20) as response:
        return json.load(response)


def release(name):
    """(url, filename, size, published checksum). Git blob IDs include the type and length."""
    if name not in TOOLS:
        raise video.VideoError("Unknown tool. Only approved names can be installed.")
    if not video.WIN and not sys.platform.startswith("linux"):
        raise video.VideoError("Nimbus media tools require Windows or Linux.")
    if name == "anton":
        entries = fetch("https://api.github.com/repos/google/fonts/contents/ofl/anton")
        return [(x["download_url"], x["name"], x["size"], "blob:"+x["sha"])
                for x in entries if x["name"] in ("OFL.txt", TOOLS[name])]
    if name == "whisper-small":
        model = "Systran/faster-whisper-small"
        info = fetch("https://huggingface.co/api/models/"+model+"?blobs=true")
        return [(f"https://huggingface.co/{model}/resolve/{info['sha']}/{x['rfilename']}", x["rfilename"],
                 x["size"], "sha256:"+x["lfs"]["sha256"] if "lfs" in x else "blob:"+x["blobId"])
                for x in info["siblings"] if x["rfilename"] in ("config.json","model.bin","tokenizer.json","vocabulary.txt")]
    if name == "opencv":
        wheels = fetch("https://pypi.org/pypi/opencv-python-headless/json")["urls"]
        # Let pip's platform tags select a wheel, without running an installer from the network.
        from packaging.tags import sys_tags
        from packaging.utils import parse_wheel_filename
        tags = set(sys_tags())
        for wheel in wheels:
            if wheel["filename"].endswith(".whl") and parse_wheel_filename(wheel["filename"])[3] & tags:
                return [(wheel["url"], wheel["filename"], wheel["size"], "sha256:"+wheel["digests"]["sha256"])]
        raise video.VideoError("No published OpenCV wheel matches this Python.")
    arm = platform.machine().lower() in ("arm64", "aarch64")
    if name == "stockfish":
        # Official builds only (GPL, run as a separate process). avx2 build when the CPU has it, else the basic one.
        if arm:
            raise video.VideoError("No official Stockfish build for this CPU. Install one and put it on PATH.")
        avx2 = True
        if not video.WIN:
            try:
                avx2 = " avx2" in Path("/proc/cpuinfo").read_text(encoding="utf-8")
            except OSError:
                pass
        want = ("stockfish-windows-x86-64-" if video.WIN else "stockfish-ubuntu-x86-64-") + ("avx2" if avx2 else "sse41-popcnt")
        data = metadata("https://api.github.com/repos/official-stockfish/Stockfish/releases/latest")
        for x in data["assets"]:
            if x["name"].startswith(want) and x["name"].endswith((".zip", ".tar")):
                return [(x["browser_download_url"], x["name"], x["size"], x.get("digest") or "")]
        raise video.VideoError("No matching published release.")
    if name == "ffmpeg":
        project = "BtbN/FFmpeg-Builds"
        suffix = ("win" if video.WIN else "linux") + ("arm64" if arm else "64") + "-gpl." + ("zip" if video.WIN else "tar.xz")
    else:
        project = "yt-dlp/yt-dlp"
        suffix = ("yt-dlp_arm64.exe" if arm else "yt-dlp.exe") if video.WIN else (
            "yt-dlp_linux_aarch64" if arm else "yt-dlp_linux")
    data = fetch(f"https://api.github.com/repos/{project}/releases/latest")
    for x in data["assets"]:
        if x["name"] == suffix or (name == "ffmpeg" and x["name"].endswith("-"+suffix)):
            return [(x["browser_download_url"], x["name"], x["size"], x.get("digest") or "")]
    raise video.VideoError("No matching published release.")


def download(entry, folder, job, offset, total, start):
    url, filename, size, checksum = entry
    if (not re.fullmatch(r"[A-Za-z0-9._+-]+", filename) or filename in (".", "..") or
            urllib.parse.urlsplit(url).scheme != "https" or
            urllib.parse.urlsplit(url).hostname not in {"github.com", "raw.githubusercontent.com",
                                                       "huggingface.co", "files.pythonhosted.org"}):
        raise video.VideoError("Unapproved download source")
    if not re.fullmatch(r"(sha256:[a-f0-9]{64}|blob:[a-f0-9]{40})", checksum):
        raise video.VideoError("No published checksum. Download blocked.")
    h = hashlib.sha256() if checksum.startswith("sha256:") else hashlib.sha1(f"blob {size}\0".encode())
    dest = folder/filename
    count = last = 0
    with urllib.request.urlopen(url, timeout=30) as response, dest.open("xb") as f:
        while chunk := response.read(256*1024):
            job.check()
            count += len(chunk)
            if count > size:
                raise video.VideoError("Unexpected file size")
            f.write(chunk)
            h.update(chunk)
            now = time.monotonic()
            if now-last > .25:
                last = now
                job.update(percent=int(100*(offset+count)/total),
                           speed=f"{(offset+count)/1e6/max(.01,now-start):.1f} MB/s")
    if count != size or h.hexdigest() != checksum.split(":")[1]:
        raise video.VideoError("Checksum mismatch. Nothing installed.")
    return dest


def unpack(archive, folder):
    with contextlib.ExitStack() as stack:
        if archive.suffix == ".zip":
            src = stack.enter_context(zipfile.ZipFile(archive))
            member = next(m for m in src.namelist() if m.lower().endswith("/bin/ffmpeg.exe"))
            stream = stack.enter_context(src.open(member))
        else:
            src = stack.enter_context(tarfile.open(archive, "r:xz"))
            member = next(m for m in src if m.isfile() and m.name.endswith("/bin/ffmpeg"))
            stream = stack.enter_context(src.extractfile(member))
        with (folder/TOOLS["ffmpeg"]).open("xb") as dest:
            shutil.copyfileobj(stream, dest)
    archive.unlink()


def unpack_stockfish(archive, folder):
    """The release holds the engine binary plus docs and sources. Take the one binary, nothing else."""
    def pick(items, size, is_file):
        files = [m for m in items if is_file(m) and size(m) > 1_000_000 and
                 Path(m if isinstance(m, str) else m.name).name.lower().startswith("stockfish") and
                 not Path(m if isinstance(m, str) else m.name).suffix.lower() in (".md", ".txt", ".cpp", ".h", ".nnue")]
        if not files:
            raise video.VideoError("The Stockfish archive has no engine binary")
        return max(files, key=size)
    with contextlib.ExitStack() as stack:
        if archive.suffix == ".zip":
            src = stack.enter_context(zipfile.ZipFile(archive))
            member = pick(src.namelist(), lambda n: src.getinfo(n).file_size, lambda n: not n.endswith("/"))
            stream = stack.enter_context(src.open(member))
        else:
            src = stack.enter_context(tarfile.open(archive, "r:"))
            member = pick(src.getmembers(), lambda m: m.size, lambda m: m.isfile())
            stream = src.extractfile(member)
        with (folder/TOOLS["stockfish"]).open("xb") as dest:
            shutil.copyfileobj(stream, dest)
    archive.unlink()


def ensure(name, job):
    if name not in TOOLS:
        raise video.VideoError("Only approved media tools can be installed.")
    root = ROOT/name
    existing = installed(name)
    if existing and time.time()-(root/"current").stat().st_mtime < MONTH:
        return existing
    job.update(label=name, stages=["Download", "Checking", "Installed"], stage="Checking release", index=0)
    try:
        entries = release(name)
    except (OSError, ValueError, KeyError) as e:
        if existing and not isinstance(e, PermissionError):
            return existing  # Offline or rate-limited: the installed copy still works.
        raise
    if not entries:
        raise video.VideoError("No approved files published")
    required = {"anton": {"OFL.txt", TOOLS["anton"]},
                "whisper-small": {"model.bin","config.json","tokenizer.json","vocabulary.txt"}}
    if name in required and {x[1] for x in entries} != required[name]:
        raise video.VideoError("The publisher's file list is incomplete")
    size = sum(x[2] for x in entries)
    version = hashlib.sha256(json.dumps(entries).encode()).hexdigest()
    root.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(root).free
    if free < size*2.5 and not (root/version).exists():  # archive plus its unpacked copy
        raise video.VideoError(f"Not enough disk space: {size*2.5/1e9:.1f} GB needed, {free/1e9:.1f} GB free.")
    detail = f"{urllib.parse.urlsplit(entries[0][0]).hostname}  ·  {size/1e6:.1f} MB"
    job.update(stage="Downloading", detail=detail, percent=0)
    with tmpdir(dir=root) as tmp:
        folder = Path(tmp)/"payload"
        folder.mkdir()
        if not (root/version).exists():
            start = time.monotonic()
            offset = 0
            for item in entries:
                archive = download(item, folder, job, offset, size, start)
                offset += item[2]
            job.check()
            job.update(index=1, stage="Checking", percent=100, speed="")
            if name == "ffmpeg":
                unpack(archive, folder)
            elif name == "stockfish":
                unpack_stockfish(archive, folder)
            elif name == "yt-dlp":
                archive.replace(folder/TOOLS[name])
            elif name == "opencv":
                # The headless OpenCV wheel is relocatable. Keep its adjacent native libraries.
                with zipfile.ZipFile(archive) as wheel:
                    for member in wheel.infolist():
                        job.check()
                        if (":" in member.filename or "\\" in member.filename or
                                not (folder/member.filename).resolve().is_relative_to(folder.resolve())):
                            raise video.VideoError("Invalid wheel path")
                        wheel.extract(member,folder)
                archive.unlink()
            if not (folder/TOOLS[name]).exists():
                raise video.VideoError("Incomplete media tool")
            if name in ("ffmpeg", "yt-dlp", "stockfish") and not video.WIN:
                (folder/TOOLS[name]).chmod(0o700)
            job.check()
            settle(folder.rename, root/version)
        job.check()
        pointer = Path(tmp)/"current"
        pointer.write_text(version, "utf-8")
        settle(os.replace, pointer, root/"current")
    job.update(stage="Installed", index=2, percent=100, speed="")
    return installed(name)


def require_ffmpeg(job, color=False):
    try:
        exe = video.ffmpeg_path()
        listing = video._run([exe, "-hide_banner", "-filters"], 10).stdout
        needed = {"split","scale","select"}
        if job.op == "scene_grade" or (job.op == "sequence_grade" and job.args.get("detect_cuts")):
            needed.add("scdet")
        if color:
            needed.update(("lut3d","zscale","tonemap"))
        if job.op in ("short","captions") or (job.op == "recipe" and any(job.args.get(k) for k in ("name","end_card","hook"))):
            needed.add("ass")
        if job.op == "recipe" and job.args.get("zoom"):
            needed.add("zoompan")
        if all(f" {f} " in listing for f in needed):
            return
    except (OSError, video.VideoError):
        pass
    ensure("ffmpeg", job)
    video._enc.clear()


def install(name, job):
    """Front door for the approved names in TOOLS. Goes through the universal installer's entry point so there is
    one path for "install something"; the download itself is still ensure() above (name-only, checksummed, no root)."""
    if name not in TOOLS:
        raise video.VideoError("Only approved media tools can be installed.")
    from installer.api import install_media_tool
    install_media_tool(name, job)
    return installed(name)
