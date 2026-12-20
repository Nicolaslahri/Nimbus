"""Native video editing for Nimbus: ffmpeg for the picture and sound, faster-whisper (the voice model) for words.

Every operation reads one file and writes a new one next to it ("talk (trimmed).mp4"); the source is never changed.
The output of one step is the input of the next, so "cut the silences", then "add captions", then "make it vertical"
works on the same recording.

Run as a script for the transcription worker (it needs the voice venv's faster-whisper):
    python video.py _transcribe <media> <out.json>
"""
from __future__ import annotations

import contextlib
import difflib
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time

import win_store

WIN = sys.platform == "win32"
MAC = sys.platform == "darwin"
HERE = os.path.dirname(os.path.abspath(__file__))
VIDEO_EXT = (".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi", ".mts", ".m2ts", ".wmv", ".flv", ".3gp")
AUDIO_EXT = (".mp3", ".m4a", ".wav", ".aac", ".flac", ".ogg", ".opus", ".wma")
NO_WINDOW = 0x08000000 if WIN else 0  # CREATE_NO_WINDOW: no console flashes on Windows


class VideoError(Exception):
    """A user-facing reason an edit could not be done."""


# ================================================================ tools

_ffmpeg_found: list = []


def _win_ffmpeg_candidates() -> list[str]:
    """Where Windows package managers leave ffmpeg.exe (the daemon's PATH may predate the install)."""
    env = os.environ.get
    local, prog = env("LOCALAPPDATA", ""), env("ProgramFiles", r"C:\Program Files")
    out = [os.path.join(local, "Microsoft", "WinGet", "Links", "ffmpeg.exe")]
    out += sorted(glob.glob(os.path.join(local, "Microsoft", "WinGet", "Packages", "*FFmpeg*", "**", "bin", "ffmpeg.exe"),
                            recursive=True), reverse=True)
    out += [os.path.join(env("USERPROFILE", ""), "scoop", "shims", "ffmpeg.exe"),
            os.path.join(env("ChocolateyInstall", r"C:\ProgramData\chocolatey"), "bin", "ffmpeg.exe"),
            r"C:\ffmpeg\bin\ffmpeg.exe", os.path.join(prog, "ffmpeg", "bin", "ffmpeg.exe")]
    return [c for c in out if c]


def ffmpeg_path() -> str:
    if _ffmpeg_found and os.path.isfile(_ffmpeg_found[0]):  # found once: do not search the disk on every call
        return _ffmpeg_found[0]
    path = _find_ffmpeg()
    _ffmpeg_found[:] = [path]
    return path


def _find_ffmpeg() -> str:
    from media_tools import installed
    local = installed("ffmpeg")
    if local:
        return str(local)
    p = shutil.which("ffmpeg")
    if p:
        return p
    for c in (_win_ffmpeg_candidates() if WIN else ["/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg"]):
        if os.path.isfile(c):
            return c
    try:  # pip's imageio-ffmpeg carries its own build
        import imageio_ffmpeg  # type: ignore
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # noqa: BLE001
        pass
    raise VideoError("ffmpeg is not installed" + (" (winget install Gyan.FFmpeg)" if WIN else ""))


def user_folder(name: str) -> str:
    """Videos / Downloads / Desktop / Pictures: on Windows wherever the shell put it (OneDrive moves them)."""
    import known_folders  # winfix-r2:onedrive
    return known_folders.get(name)


@contextlib.contextmanager
def _child(cmd, stopped, binary=False, env=None):
    """Drain stderr separately so an encoder or transcriber cannot block on a full pipe."""
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace") as err:
        with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err, text=not binary,
                              encoding=None if binary else "utf-8", errors=None if binary else "replace",
                              creationflags=NO_WINDOW, env=env) as p:
            done = threading.Event()
            def watch():
                while not done.wait(.15):
                    if stopped() and p.poll() is None:
                        p.kill()
                        return
            if stopped:
                threading.Thread(target=watch, daemon=True).start()
            try:
                yield p, err
            finally:
                done.set()
                if p.poll() is None:
                    p.kill()
                p.wait()


def _run(args: list[str], timeout: float | None = None, stopped=None) -> subprocess.CompletedProcess:
    with _child(args, stopped) as (p, err):
        stdout, _ = p.communicate(timeout=timeout)
        if stopped and stopped():
            raise VideoError("stopped")
        err.seek(0)
        return subprocess.CompletedProcess(args, p.returncode, stdout, err.read())


_enc: dict = {}


def video_codec() -> list[str]:
    """H.264 on the GPU when it works (NVENC), else x264. Checked once with a tiny encode."""
    if "args" not in _enc:
        _enc["args"] = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20"]
        if os.environ.get("NIMBUS_NO_NVENC") != "1":
            try:
                r = _run([ffmpeg_path(), "-hide_banner", "-f", "lavfi", "-i", "color=s=320x240:d=0.2", "-c:v", "h264_nvenc",
                          "-f", "null", "-"], timeout=20)
                if r.returncode == 0:
                    _enc["args"] = ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "21", "-b:v", "0"]
            except Exception:  # noqa: BLE001
                pass
    return list(_enc["args"])


COMMON_OUT = ["-pix_fmt", "yuv420p", "-movflags", "+faststart"]
AUDIO_OUT = ["-c:a", "aac", "-b:a", "192k"]


# ================================================================ what a file is

def probe(path: str, stopped=None, *, stream_details=False) -> dict:
    """Duration, size, frame rate and whether there is sound, read from ffmpeg's own report (no ffprobe needed)."""
    if not os.path.isfile(path):
        raise VideoError(f"no such file: {path}")
    r = _run([ffmpeg_path(), "-hide_banner", "-i", path], timeout=15 if stopped else 60, stopped=stopped)
    t = r.stderr
    m = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", t)
    if not m:
        raise VideoError(f"not a video or audio file ffmpeg can read: {os.path.basename(path)}")
    dur = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    info = {"path": path, "duration": round(dur, 3), "has_video": False, "has_audio": " Audio: " in t,
            "width": 0, "height": 0, "fps": 0.0, "audio_codec": ""}
    v = re.search(r"Stream #\S+.*?: Video: (\w+).*?, (\d{2,5})x(\d{2,5})", t)
    if v and "attached pic" not in t[v.start():t.find("\n", v.start())]:
        info.update(has_video=True, video_codec=v.group(1), width=int(v.group(2)), height=int(v.group(3)))
        f = re.search(r"([\d.]+) fps", t[v.start():t.find("\n", v.start())])
        if f:
            info["fps"] = float(f.group(1))
        rot = re.search(r"rotation of (-?[\d.]+) degrees", t)
        if rot and abs(abs(float(rot.group(1))) - 90) < 1:  # a phone video stored sideways: ffmpeg turns it upright
            info["width"], info["height"] = info["height"], info["width"]
    a = re.search(r"Audio: (\w+)", t)
    if a:
        info["audio_codec"] = a.group(1)
    if stream_details:
        streams = [line for line in t.splitlines() if "Stream #" in line]
        info["video_streams"] = sum(" Video: " in line for line in streams)
        audio = [line for line in streams if " Audio: " in line]
        layouts = [re.search(r"(\d+) Hz, ([^,]+),",line) for line in audio]
        info["audio_known"] = all(layouts)
        info["audio_layouts"] = [m.groups() for m in layouts if m]
    return info


PHOTO_EXT = (".png", ".jpg", ".jpeg", ".webp")


def is_photo(path):
    return str(path or "").lower().endswith(PHOTO_EXT)


def photo_source(file, title):
    """Require an explicit photo or a unique match to the active viewer."""
    from pathlib import Path
    if file:
        path = Path(file).expanduser()
        if path.is_file() and is_photo(path):
            return str(path.absolute())
        if path.parent != Path("."):
            raise VideoError("Cannot open photo: " + str(path))
    for m in PATH_IN_TEXT.finditer(title):
        path = Path(next(g for g in m.groups() if g)).expanduser()
        if not file and is_photo(path) and path.is_file():
            return str(path.absolute())
    matches = set()
    pics = user_folder("Pictures")  # winfix-r2:onedrive
    for folder in (pics, os.path.join(pics, "Screenshots"), user_folder("Downloads"), user_folder("Desktop")):
        try:
            for path in Path(folder).iterdir():
                if not is_photo(path):
                    continue
                if (path.name == file if file else path.name.casefold() in title.casefold()) and path.is_file():
                    matches.add(str(path))
        except OSError:
            continue
    if len(matches) != 1:
        raise VideoError("Which photo? Say color correct followed by the full image path.")
    return matches.pop()


def is_media(path: str) -> bool:
    return path.lower().endswith(VIDEO_EXT + AUDIO_EXT)


# ================================================================ which file "this" is

state = {"last": "", "t": 0.0}  # the file Nimbus last worked on (an edit's output is the next edit's input)


def remember(path: str) -> None:
    state["last"], state["t"] = path, time.time()


def media_folders() -> list[str]:
    h = os.path.expanduser("~")
    vid = user_folder("Videos")
    out = [os.path.join(h, "Videos"), vid, os.path.join(h, "Movies"), user_folder("Downloads"), user_folder("Desktop"),
           os.path.join(vid, "Captures"), os.path.join(vid, "Screencasts"), os.path.join(vid, "OBS"),
           os.path.join(user_folder("Pictures"), "Screenshots"), os.path.join(h, "Recordings")]
    try:
        out += [os.path.join(vid, d) for d in os.listdir(vid) if os.path.isdir(os.path.join(vid, d))][:20]
    except OSError:
        pass
    return [d for d in dict.fromkeys(out) if os.path.isdir(d)]


_recent: dict = {}


def recent_media(limit: int = 8, days: float = 14) -> list[dict]:
    """The newest videos (and audio) in the usual folders, newest first. Remembered for 20 s: a task asks on every
    turn it needs it, and scanning the folders is the slow part."""
    hit = _recent.get((limit, days))
    if hit and time.time() - hit[0] < 20:
        return hit[1]
    out = _recent_media(limit, days)
    _recent[(limit, days)] = (time.time(), out)
    return out


def _recent_media(limit: int, days: float) -> list[dict]:
    now, seen = time.time(), []
    for d in media_folders():
        try:
            for e in os.scandir(d):
                if e.is_file() and is_media(e.name):
                    st = e.stat()
                    if now - st.st_mtime < days * 86400 and st.st_size > 10_000:
                        seen.append((st.st_mtime, e.path, st.st_size))
        except OSError:
            continue
    seen.sort(reverse=True)
    out, names = [], set()
    for mt, p, size in seen:
        if p in names:
            continue
        names.add(p)
        out.append({"path": p, "name": os.path.basename(p), "mb": round(size / 1e6, 1),
                    "age_min": int((now - mt) / 60)})
        if len(out) >= limit:
            break
    return out


PATH_IN_TEXT = re.compile(r"""(?:"([^"]+\.\w{2,4})"|'([^']+\.\w{2,4})'|((?:[A-Za-z]:\\|~|/)[^\s"']+\.\w{2,4}))""")


def resolve(text: str = "", window_title: str = "") -> str:
    """The file a request means: a path in it, a name in it, the file a player window shows, what Nimbus last
    edited, else the newest recording in the usual folders."""
    for m in PATH_IN_TEXT.finditer(text or ""):
        p = os.path.expanduser(next(g for g in m.groups() if g))
        if os.path.isfile(p) and is_media(p):
            return p
    recent = recent_media(30, days=60)
    low = (text or "").lower()
    for r in recent:  # a file named in the request ("trim interview.mp4", "the interview video")
        stem = os.path.splitext(r["name"])[0].lower()
        if len(stem) >= 4 and (r["name"].lower() in low or re.search(r"\b" + re.escape(stem) + r"\b", low)):
            return r["path"]
    if window_title:  # a player shows the file's name in its title
        wt = window_title.lower()
        for r in recent:
            if r["name"].lower() in wt or (len(os.path.splitext(r["name"])[0]) >= 4 and os.path.splitext(r["name"])[0].lower() in wt):
                return r["path"]
    if state["last"] and os.path.isfile(state["last"]) and time.time() - state["t"] < 3600:
        return state["last"]
    vids = [r for r in recent_media(8, days=2) if r["path"].lower().endswith(VIDEO_EXT)]
    if vids:
        return vids[0]["path"]
    raise VideoError("which video? Say its name, or put it in Videos, Downloads or the Desktop")


def out_path(src: str, tag: str, ext: str | None = None) -> str:
    """'talk.mp4' + 'trimmed' -> 'talk (trimmed).mp4' beside it (or in Videos/Nimbus if that folder is read-only)."""
    if not re.fullmatch(r"[\w -]+",tag):
        raise VideoError("Invalid output name")
    stem, e = os.path.splitext(os.path.basename(src))
    m = re.match(r"^(.*) \(((?:trimmed|cut|no silences|captioned|vertical|square|4x5|4x3|wide|loud|whatsapp|youtube|shorts|reels|"
                 r"tiktok|edited|short|no retakes)(?:, [\w ]+)*)(?: \d+)?\)$", stem)
    if m:  # an edit of an edit: "talk (no silences)" + "captioned" -> "talk (no silences, captioned)"
        stem, tag = m.group(1), m.group(2) + ", " + tag
    ext = ext or (e if e.lower() in (".mp4", ".mov", ".m4v") else ".mp4")
    folder = os.path.dirname(os.path.abspath(src))
    if not os.access(folder, os.W_OK):
        folder = os.path.join(user_folder("Videos"), "Nimbus")
        os.makedirs(folder, exist_ok=True)
    p = os.path.join(folder, f"{stem} ({tag}){ext}")
    n = 2
    while os.path.lexists(p) or (tag.endswith("captioned") and os.path.lexists(os.path.splitext(p)[0]+".srt")):
        p = os.path.join(folder, f"{stem} ({tag} {n}){ext}")
        n += 1
    return p


# ================================================================ running ffmpeg with progress and Esc

def _publish(part, out):
    """Publish a completed file without replacing anything created since the job started."""
    try:
        os.link(part, out)
    except FileExistsError as e:
        raise VideoError("Output already exists") from e
    except OSError:  # e.g. removable drives without hard link support
        with open(part, "rb") as source, open(out, "xb") as dest:
            shutil.copyfileobj(source, dest)


def ffmpeg(args: list[str], duration: float, progress=None, stopped=None, what: str = "Working") -> None:
    """Run one ffmpeg job; progress(text) gets 'Working… 40%'; stopped() true kills it."""
    out = os.path.abspath(args[-1])
    # Keep half-encoded files out of recent media, and never overwrite another job.
    with tempfile.TemporaryDirectory(dir=os.path.dirname(out), prefix=".nimbus-") as tmp:
        part = os.path.join(tmp, "render" + os.path.splitext(out)[1])
        _encode([*args[:-1], part], duration, progress, stopped, what)
        if stopped and stopped():
            raise VideoError("stopped")
        _publish(part, out)


def still(src, path, at, vf="", width=640):
    filters = ",".join(x for x in [vf, f"scale={width}:-2" if width else ""] if x)
    device = ["-init_hw_device","opencl=ocl:0.0","-filter_hw_device","ocl"] if "tonemap_opencl=" in vf else []
    r = _run([ffmpeg_path(), *device, "-loglevel", "error", "-nostdin", "-y", "-ss", str(max(0, at)),
              "-i", str(src), "-vf", filters, "-frames:v", "1", "-update", "1", "-atomic_writing", "1", str(path)], 20)
    if r.returncode or not os.path.isfile(path):
        raise VideoError("Preview failed: " + r.stderr[-200:])


def _live_output(args, folder):
    """Tap the final video filter output, sampling by wall time even on very fast encodes."""
    if "-c:v" not in args or args[args.index("-c:v")+1] == "copy":
        return args
    args = list(args)
    if "-filter_complex" in args or "-filter_complex_script" in args:
        mapped = args.index("-map")+1
        video_label = args[mapped]
        args[mapped] = "[main]"
        idx = args.index("-filter_complex" if "-filter_complex" in args else "-filter_complex_script")+1
        script = args[idx-1] == "-filter_complex_script"
        if script:
            with open(args[idx],encoding="utf-8") as f:
                graph = f.read()
        else:
            graph = args[idx]
        graph += ";" + video_label
    else:
        script = False
        graph = "[0:v:0]"
        if "-vf" in args:
            idx = args.index("-vf")
            graph += args[idx+1]+","
            del args[idx:idx+2]
        if "-map" in args:
            args[args.index("-map")+1] = "[main]"
        else:
            args[-1:-1] = ["-map","[main]","-map","0:a:0?"]
        idx = args.index("-i")+3
        args[idx-1:idx-1] = ["-filter_complex",""]
    graph += "split[main][sample];[sample]select='if(gt(time(0)-ld(0),2),st(0,time(0)),0)',scale=384:-2[thumb]"
    if script:
        with open(args[idx],"w",encoding="utf-8") as f:
            f.write(graph)
    else:
        args[idx] = graph
    return args + ["-map","[thumb]","-fps_mode","vfr","-threads","1","-update","1",
                   "-atomic_writing","1",str(folder/"frame.jpg")]


def _encode(args, duration, progress, stopped, what):
    if hasattr(progress, "folder"):
        args = _live_output(args, progress.folder)
    if "-filter_complex_script" in args:
        version = _run([ffmpeg_path(), "-version"], 10).stdout
        major = re.search(r"ffmpeg version n?(\d+)\.", version)
        if not major or int(major[1]) >= 7:
            args[args.index("-filter_complex_script")] = "-/filter_complex"
    cmd = [ffmpeg_path(), "-hide_banner", "-nostdin", "-y", "-progress", "pipe:1", "-nostats", *args]
    with _child(cmd, stopped) as (p, err):
        last = 0.0
        seconds_done = 0.0
        for line in p.stdout:
            if line.startswith("speed=") and duration and hasattr(progress, "frame"):
                m = re.search(r"([0-9.]+)x", line)
                if not stopped or not stopped():
                    progress.frame(seconds_done, duration, float(m[1]) if m else 0)
            if line.startswith("out_time_us=") and duration > 0 and progress:
                try:
                    seconds_done = max(0, int(line.split("=")[1]) / 1e6)
                    pct = min(99, int(seconds_done / duration * 100))
                except ValueError:
                    continue
                if not hasattr(progress, "frame") and time.time() - last > 0.7:
                    last = time.time()
                    progress(f"{what}… {pct}%")
        p.wait()
        if stopped and stopped():
            raise VideoError("stopped")
        if p.returncode != 0:
            err.seek(0)
            tail = [l for l in err.read().splitlines() if l.strip() and not l.startswith(("  ", "frame=", "size="))][-3:]
            raise VideoError("ffmpeg failed: " + " / ".join(tail)[-400:])



def _finish(out: str, src: str, what: str, **extra) -> dict:
    if not os.path.isfile(out) or os.path.getsize(out) < 1000:
        raise VideoError("the output came out empty")
    remember(out)
    info = probe(out)
    return {"ok": True, "out": out, "name": os.path.basename(out), "from": os.path.basename(src), "what": what,
            "seconds": info["duration"], "mb": round(os.path.getsize(out) / 1e6, 1), **extra}


# ================================================================ time

def seconds(v) -> float:
    """12, "12.5", "1:30", "01:02:03", "2m5s", "2 minutes 5 seconds", "90 sec"."""
    if isinstance(v, (int, float)):
        return float(v)
    t = str(v).strip().lower()
    if re.fullmatch(r"\d+(?:\.\d+)?", t):
        return float(t)
    m = re.fullmatch(r"(?:(\d+):)?(\d+):(\d+(?:\.\d+)?)", t)
    if m:
        return int(m.group(1) or 0) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    total, found = 0.0, False
    for n, u in re.findall(r"(\d+(?:\.\d+)?)\s*(h|hours?|hrs?|m|mins?|minutes?|s|secs?|seconds?)\b", t):
        total += float(n) * (3600 if u.startswith("h") else 60 if u.startswith("m") else 1)
        found = True
    if found:
        return total
    raise VideoError(f"not a time: {v!r} (try 1:30 or 90)")


def fmt_time(s: float) -> str:
    """1:05 or 1:05.5 (tenths only when there are some), 1:02:03 past an hour."""
    s = round(max(0.0, s), 1)
    m, sec = divmod(s, 60)
    sec_s = f"{int(sec):02d}" if abs(sec - round(sec)) < 0.05 else f"{sec:04.1f}"
    return f"{int(m)}:{sec_s}" if s < 3600 else f"{int(m // 60)}:{int(m % 60):02d}:{sec_s}"


# ================================================================ keeping parts of a file

def _keep_graph(keep: list[tuple[float, float]], has_video: bool, has_audio: bool, vf: str = "", af: str = "") -> tuple[str, list[str]]:
    """A filter graph that keeps these time ranges, joined, with 8 ms sound fades at each join (no clicks)."""
    n = len(keep)
    parts = []
    if has_video:
        parts.append(f"[0:v]split={n}" + "".join(f"[vi{i}]" for i in range(n)) if n > 1 else "[0:v]null[vi0]")
    if has_audio:
        parts.append(f"[0:a]asplit={n}" + "".join(f"[ai{i}]" for i in range(n)) if n > 1 else "[0:a]anull[ai0]")
    cat = ""
    for i, (a, b) in enumerate(keep):
        if has_video:
            parts.append(f"[vi{i}]trim=start={a:.3f}:end={b:.3f},setpts=PTS-STARTPTS[v{i}]")
            cat += f"[v{i}]"
        if has_audio:
            fade = min(0.008, (b - a) / 3)
            parts.append(f"[ai{i}]atrim=start={a:.3f}:end={b:.3f},asetpts=PTS-STARTPTS,"
                         f"afade=t=in:d={fade:.3f},afade=t=out:st={max(0, b - a - fade):.3f}:d={fade:.3f}[a{i}]")
            cat += f"[a{i}]"
    vo, ao = ("[vc]" if has_video else ""), ("[ac]" if has_audio else "")
    parts.append(f"{cat}concat=n={n}:v={int(has_video)}:a={int(has_audio)}{vo}{ao}")
    maps = []
    if has_video:
        if vf:
            parts.append(f"[vc]{vf}[vout]")
            maps += ["-map", "[vout]"]
        else:
            maps += ["-map", "[vc]"]
    if has_audio:
        if af:
            parts.append(f"[ac]{af}[aout]")
            maps += ["-map", "[aout]"]
        else:
            maps += ["-map", "[ac]"]
    return ";".join(parts), maps


def keep_ranges(src: str, keep: list[tuple[float, float]], tag: str, what: str, progress=None, stopped=None, **extra) -> dict:
    info = probe(src)
    keep = [(max(0.0, a), min(info["duration"], b)) for a, b in keep if b - a > 0.04]
    if not keep:
        raise VideoError("that would leave nothing")
    out = out_path(src, tag, None if info["has_video"] else os.path.splitext(src)[1])
    graph, maps = _keep_graph(keep, info["has_video"], info["has_audio"])
    script = None
    if len(graph) > 6000:  # long graphs go in a file (command lines have limits, most of all on Windows)
        fd, script = tempfile.mkstemp(suffix=".txt")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(graph)
        fg = ["-filter_complex_script", script]
    else:
        fg = ["-filter_complex", graph]
    total = sum(b - a for a, b in keep)
    venc = (video_codec() + COMMON_OUT) if info["has_video"] else []
    aenc = AUDIO_OUT if info["has_audio"] and out.lower().endswith((".mp4", ".mov", ".m4v", ".m4a")) else []
    try:
        ffmpeg(["-i", src, *fg, *maps, *venc, *aenc, out], total, progress, stopped, what)
    finally:
        if script:
            os.remove(script)
    return _finish(out, src, what, kept=round(total, 1), removed=round(info["duration"] - total, 1), **extra)


def trim(src: str, start, end=None, progress=None, stopped=None) -> dict:
    """Keep only start..end."""
    info = probe(src)
    a = seconds(start)
    b = seconds(end) if end not in (None, "") else info["duration"]
    if a >= info["duration"]:  # winfix-r2:tests-premiere: check first, else a start past the end reads "end before start"
        raise VideoError(f"the video is only {fmt_time(info['duration'])} long")
    if b <= a:
        raise VideoError("the end is before the start")
    b = min(b, info["duration"])
    out = out_path(src, "trimmed")
    venc = (video_codec() + COMMON_OUT) if info["has_video"] else []
    ffmpeg(["-ss", f"{a:.3f}", "-to", f"{b:.3f}", "-i", src, *venc, *(AUDIO_OUT if info["has_audio"] else []),
            "-map", "0:v:0?", "-map", "0:a:0?", out], b - a, progress, stopped, "Trimming")
    return _finish(out, src, f"Trimmed to {fmt_time(a)}–{fmt_time(b)}")


def cut(src: str, start, end, progress=None, stopped=None) -> dict:
    """Remove start..end and join what is left."""
    info = probe(src)
    a, b = seconds(start), min(seconds(end), info["duration"])
    if b <= a:
        raise VideoError("the end is before the start")
    return keep_ranges(src, [(0, a), (b, info["duration"])], "cut", f"Cut out {fmt_time(a)}–{fmt_time(b)}", progress, stopped)


# ================================================================ silence

SENSITIVITY = {"low": (-42, 1.0), "normal": (-35, 0.6), "high": (-30, 0.4)}


def silences(src: str, noise_db: float = -35, min_len: float = 0.6, stopped=None) -> list[tuple[float, float]]:
    info = probe(src)
    if not info["has_audio"]:
        raise VideoError("this file has no sound to find silences in")
    r = _run([ffmpeg_path(), "-hide_banner", "-nostdin", "-i", src, "-vn", "-af",
              f"silencedetect=n={noise_db}dB:d={min_len}", "-f", "null", "-"], timeout=3600, stopped=stopped)
    out, start = [], None
    for line in r.stderr.splitlines():
        m = re.search(r"silence_start: (-?[\d.]+)", line)
        if m:
            start = max(0.0, float(m.group(1)))
        m = re.search(r"silence_end: ([\d.]+)", line)
        if m and start is not None:
            out.append((start, float(m.group(1))))
            start = None
    if start is not None:
        out.append((start, info["duration"]))
    return out


def remove_silence(src: str, sensitivity: str = "normal", pad: float = 0.15, dry_run: bool = False,
                   progress=None, stopped=None) -> dict:
    """Cut the pauses out. pad: how much of each pause stays on both sides (so words are not clipped)."""
    db, mn = SENSITIVITY.get(sensitivity, SENSITIVITY["normal"])
    info = probe(src)
    if progress:
        progress("Finding the pauses…")
    gaps = [(a + pad, b - pad) for a, b in silences(src, db, mn, stopped) if b - a > 2 * pad + 0.1]
    if not gaps:
        return {"ok": True, "out": "", "what": "No pauses long enough to cut", "removed": 0, "cuts": 0}
    keep, t = [], 0.0
    for a, b in gaps:
        if a > t:
            keep.append((t, a))
        t = b
    if t < info["duration"]:
        keep.append((t, info["duration"]))
    removed = info["duration"] - sum(b - a for a, b in keep)
    if dry_run:
        return {"ok": True, "out": "", "what": f"Would cut {len(gaps)} pauses, {removed:.1f} s in all",
                "cuts": len(gaps), "removed": round(removed, 1), "pauses": [[round(a, 2), round(b, 2)] for a, b in gaps[:60]]}
    return keep_ranges(src, keep, "no silences", f"Cut {len(gaps)} pauses ({removed:.1f} s)", progress, stopped,
                       cuts=len(gaps))


# ================================================================ words (local transcription)

def venv_python() -> str:
    """A Python with faster-whisper: the voice venv the bar uses, else this one."""
    cands = [os.environ.get("NIMBUS_VENV", ""), win_store.venv_dir()]
    if WIN:
        cands += [os.path.join(os.environ.get("LOCALAPPDATA", ""), "Nimbus", "venv"), os.path.join(os.environ.get("APPDATA", ""), "nimbus", "venv")]
    else:
        cands += [os.path.expanduser("~/.local/share/nimbus/venv"), os.path.expanduser("~/AI/caller/.venv")]
    for v in cands:
        py = os.path.join(v, "Scripts", "python.exe") if WIN else os.path.join(v, "bin", "python")
        if v and os.path.isfile(py):
            return py
    exe = sys.executable  # the bar runs under pythonw.exe, which has no stdout for the worker's progress lines
    if WIN and os.path.basename(exe).lower() == "pythonw.exe" and os.path.isfile(os.path.join(os.path.dirname(exe), "python.exe")):
        return os.path.join(os.path.dirname(exe), "python.exe")
    return exe


def _cache_dir() -> str:
    if win_store.data_root():
        d = os.path.join(win_store.cache_dir(), "transcripts")
    else:
        base = os.environ.get("LOCALAPPDATA") if WIN else os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
        d = os.path.join(base or os.path.expanduser("~"), "nimbus", "transcripts")
    os.makedirs(d, exist_ok=True)
    return d


def transcribe(src: str, progress=None, stopped=None, language: str = "") -> list[dict]:
    """Word-level transcript [{w, s, e}] in the file's own time, from faster-whisper on this machine. Cached."""
    st = os.stat(src)
    key = hashlib.sha1(f"{os.path.abspath(src)}|{st.st_size}|{int(st.st_mtime)}|{language}".encode()).hexdigest()[:20]
    cache = os.path.join(_cache_dir(), key + ".json")
    if os.path.isfile(cache):
        with open(cache, encoding="utf-8") as f:
            return json.load(f)["words"]
    if not probe(src)["has_audio"]:
        raise VideoError("this file has no sound to transcribe")
    if progress:
        progress("Listening to the recording…")
    with tempfile.TemporaryDirectory(dir=_cache_dir()) as folder:
        tmp = os.path.join(folder, "words.json")
        cmd = [venv_python(), os.path.abspath(__file__), "_transcribe", src, tmp, language]
        with _child(cmd, stopped, env={**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}) as (p, err):
            for line in p.stdout:
                if line.startswith("progress ") and progress:
                    progress("Listening to the recording… " + line.split()[1] + "%")
            p.wait()
            if stopped and stopped():
                raise VideoError("stopped")
            if p.returncode == 42:
                if not hasattr(progress,"install_model"):
                    raise VideoError("Install whisper-small in Nimbus before transcribing")
                progress.install_model()
                return transcribe(src,progress,stopped,language)
            if p.returncode != 0 or not os.path.isfile(tmp):
                err.seek(0)
                lines = err.read().strip().splitlines()
                raise VideoError("transcription failed: " + (lines[-1] if lines else f"exit {p.returncode}"))
        os.replace(tmp, cache)
    with open(cache, encoding="utf-8") as f:
        return json.load(f)["words"]


def _cuda_libs() -> None:
    """pip's nvidia-cublas/cudnn wheels: make them findable for ctranslate2 (as voice/listen.py does)."""
    v = sys.prefix
    if WIN:
        for d in glob.glob(os.path.join(v, "Lib", "site-packages", "nvidia", "*", "bin")):
            try:
                os.add_dll_directory(d)
                os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")
            except OSError:
                pass
        return
    import ctypes
    for pat in ("*/site-packages/nvidia/cublas/lib/libcublasLt.so.12", "*/site-packages/nvidia/cublas/lib/libcublas.so.12",
                "*/site-packages/nvidia/cudnn/lib/libcudnn*.so.9"):
        for f in sorted(glob.glob(os.path.join(v, "lib", pat))):
            try:
                ctypes.CDLL(f, mode=ctypes.RTLD_GLOBAL)
            except OSError:
                pass


def _transcribe_worker(src: str, out: str, language: str = "") -> None:
    _cuda_libs()
    from faster_whisper import WhisperModel  # type: ignore

    from media_tools import installed
    small = installed("whisper-small")

    def cpu_model():
        path = os.environ.get("NIMBUS_WHISPER_CPU", str(small.parent) if small else "small")
        try:
            return WhisperModel(path, device="cpu", compute_type="int8", local_files_only=True)
        except Exception:
            if not small and path == "small":
                raise SystemExit(42)
            raise
    model = None
    try:
        import ctranslate2  # type: ignore
        if ctranslate2.get_cuda_device_count() > 0:
            model = WhisperModel(os.environ.get("NIMBUS_WHISPER", "large-v3-turbo"), device="cuda", compute_type="float16", local_files_only=True)
    except Exception as e:  # noqa: BLE001
        print(f"GPU failed, using the CPU: {e}", file=sys.stderr)
    if model is None:
        model = cpu_model()
    import numpy as np  # decode with ffmpeg: faster-whisper's own decoder (PyAV) breaks across versions
    raw = subprocess.run([ffmpeg_path(), "-nostdin", "-v", "error", "-i", src, "-vn", "-ac", "1", "-ar", "16000",
                          "-f", "f32le", "-"], capture_output=True, creationflags=NO_WINDOW).stdout
    audio = np.frombuffer(raw, dtype=np.float32)
    if audio.size == 0:
        raise SystemExit("no sound could be read")
    def run(m):
        segs, info = m.transcribe(audio, word_timestamps=True, vad_filter=True, language=language or None,
                                  condition_on_previous_text=False)
        return iter(segs), info
    segs, info = run(model)
    try:  # the GPU libraries load on the first segment: fall back to the CPU if they are missing
        first = [next(segs)]
    except StopIteration:
        first = []
    except RuntimeError as e:
        print(f"GPU failed, using the CPU: {e}", file=sys.stderr)
        segs, info = run(cpu_model())
        first = []
    import itertools
    segs = itertools.chain(first, segs)
    words, last = [], -1
    for s in segs:
        for w in s.words or []:
            t = w.word.strip()
            if t:
                words.append({"w": t, "s": round(w.start, 3), "e": round(w.end, 3)})
        pct = int(min(99, s.end / max(info.duration, 0.1) * 100))
        if pct >= last + 5:
            last = pct
            print(f"progress {pct}", flush=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"language": info.language, "duration": info.duration, "words": words}, f, ensure_ascii=False)


def _norm(w: str) -> str:
    return re.sub(r"[^\w']", "", w.lower())


def find_words(words: list[dict], phrase: str) -> tuple[int, int]:
    """Index range of the closest match to a phrase in the transcript (fuzzy, so small mishearings still match)."""
    want = [_norm(x) for x in phrase.split() if _norm(x)]
    if not want:
        raise VideoError("which words?")
    toks = [_norm(w["w"]) for w in words]
    best, at = 0.0, (-1, -1)
    n = len(want)
    for i in range(len(toks)):
        for m in (n - 1, n, n + 1):
            if m < 1 or i + m > len(toks):
                continue
            r = difflib.SequenceMatcher(None, want, toks[i:i + m]).ratio()
            if r > best:
                best, at = r, (i, i + m - 1)
    if best < 0.7:
        raise VideoError(f"couldn't find “{phrase}” in what is said")
    return at


def cut_words(src: str, phrase: str, progress=None, stopped=None) -> dict:
    """Edit by transcript: remove the words said (the closest match), with the pause before them."""
    words = transcribe(src, progress, stopped)
    i, j = find_words(words, phrase)
    a = words[i - 1]["e"] if i > 0 else 0.0
    a = max(a, words[i]["s"] - 0.25)
    b = words[j]["e"] + 0.02
    if j + 1 < len(words):
        b = min(words[j + 1]["s"] - 0.03, b + 0.15)
    said = " ".join(w["w"] for w in words[i:j + 1])
    info = probe(src)
    return keep_ranges(src, [(0, a), (b, info["duration"])], "cut", f"Cut “{said}”", progress, stopped)


def phrases(words: list[dict], gap: float = 0.6) -> list[list[dict]]:
    """Split the transcript where the speaker pauses or a sentence ends."""
    out, cur = [], []
    for w in words:
        if cur and (w["s"] - cur[-1]["e"] > gap or re.search(r"[.?!]$", cur[-1]["w"])):
            out.append(cur)
            cur = []
        cur.append(w)
    if cur:
        out.append(cur)
    return out


def retakes(words: list[dict]) -> list[tuple[float, float, str]]:
    """Phrases said again right after: the earlier take (start, end, text). A retake starts the same way."""
    ph, found = phrases(words), []
    for k in range(len(ph) - 1):
        a, b = [_norm(w["w"]) for w in ph[k]], [_norm(w["w"]) for w in ph[k + 1]]
        if len(a) < 3:
            continue
        head = b[:len(a)]
        r = difflib.SequenceMatcher(None, a, head).ratio()
        starts_same = a[:3] == b[:3] or difflib.SequenceMatcher(None, a[:4], b[:4]).ratio() >= 0.75
        if starts_same and r >= 0.6:
            found.append((ph[k][0]["s"], ph[k + 1][0]["s"] - 0.05, " ".join(w["w"] for w in ph[k])))
    return found


def remove_retakes(src: str, dry_run: bool = False, progress=None, stopped=None) -> dict:
    words = transcribe(src, progress, stopped)
    takes = retakes(words)
    if not takes:
        return {"ok": True, "out": "", "what": "No repeated takes found", "cuts": 0}
    if dry_run:
        return {"ok": True, "out": "", "what": f"Would cut {len(takes)} earlier takes",
                "takes": [{"at": fmt_time(a), "text": t[:80]} for a, _, t in takes]}
    info = probe(src)
    keep, t = [], 0.0
    for a, b, _ in takes:
        if a > t:
            keep.append((t, a))
        t = b
    keep.append((t, info["duration"]))
    return keep_ranges(src, keep, "no retakes", f"Cut {len(takes)} earlier takes", progress, stopped, cuts=len(takes))


# ================================================================ captions

CAPTION_STYLES = {
    # name: (font colour, outline colour, back colour, border style 1=outline 3=box, bold, highlight colour or "")
    "yellow": ("&H0000E5FF", "&H00000000", "&H80000000", 1, 1, ""),
    "white": ("&H00FFFFFF", "&H00000000", "&H80000000", 1, 1, ""),
    "box": ("&H00FFFFFF", "&H00000000", "&H99000000", 3, 1, ""),
    "highlight": ("&H00FFFFFF", "&H00000000", "&H80000000", 1, 1, "&H0000E5FF"),
    "highlight-green": ("&H00FFFFFF", "&H00000000", "&H80000000", 1, 1, "&H0055FF55"),
    "pop": ("&H00FFFFFF", "&H00000000", "&H80000000", 1, 1, ""),
}


def _ass_time(s: float) -> str:
    s = max(0.0, s)
    h, r = divmod(s, 3600)
    m, sec = divmod(r, 60)
    return f"{int(h)}:{int(m):02d}:{sec:05.2f}"


def _ass_text(t: str) -> str:
    return t.replace("\\", "\\\\").replace("{", "(").replace("}", ")").replace("\n", " ")


def caption_groups(words: list[dict], max_words: int = 3, max_chars: int = 22) -> list[list[dict]]:
    """Short phrases for short-form captions: break on pauses, sentence ends, and length."""
    out, cur = [], []
    for w in words:
        if cur and (len(cur) >= max_words or len(" ".join(x["w"] for x in cur + [w])) > max_chars
                    or w["s"] - cur[-1]["e"] > 0.45 or re.search(r"[.?!,]$", cur[-1]["w"])):
            out.append(cur)
            cur = []
        cur.append(w)
    if cur:
        out.append(cur)
    return out


def build_ass(words: list[dict], width: int, height: int, style: str = "yellow", mode: str = "phrase",
              caps: bool = False, font: str = "", offset: float = 0.0) -> str:
    """An .ass subtitle file sized to the video. offset: seconds to subtract (captions for a cut-out part)."""
    style = style if style in CAPTION_STYLES else "yellow"
    colour, outline, back, border, bold, hi = CAPTION_STYLES[style]
    vertical = height > width
    size = int(min(width, height) * (0.085 if vertical else 0.065) * (1.5 if style == "pop" or mode == "word" else 1))
    margin_v = int(height * (0.26 if vertical else 0.08))
    font = font or ("Arial Black" if WIN else "Helvetica Neue" if MAC else "DejaVu Sans")
    ol = max(2, size // 12) if border == 1 else max(4, size // 6)
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{font},{size},{colour},&H000000FF,{outline},{back},{-1 if bold else 0},0,0,0,100,100,0,0,{border},{ol},{2 if border == 1 else 0},2,{int(width * 0.06)},{int(width * 0.06)},{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = []
    tx = (lambda s: s.upper()) if caps else (lambda s: s)
    words = [dict(w, s=w["s"] - offset, e=w["e"] - offset) for w in words if w["e"] - offset > 0]
    if mode == "word" or style == "pop":
        for i, w in enumerate(words):
            end = min(w["e"] + 0.25, words[i + 1]["s"]) if i + 1 < len(words) else w["e"] + 0.4
            anim = r"{\fscx120\fscy120\t(0,90,\fscx100\fscy100)}" if style == "pop" else ""
            lines.append(f"Dialogue: 0,{_ass_time(w['s'])},{_ass_time(max(end, w['s'] + 0.12))},Cap,,0,0,0,,{anim}{_ass_text(tx(w['w']))}")
    else:
        groups = caption_groups(words)
        for g, grp in enumerate(groups):
            g_end = grp[-1]["e"] + 0.3
            if g + 1 < len(groups):
                g_end = min(g_end, groups[g + 1][0]["s"])
            if hi:  # the phrase stays up, the word being said lights up
                for i, w in enumerate(grp):
                    s = w["s"] if i else grp[0]["s"]
                    e = grp[i + 1]["s"] if i + 1 < len(grp) else g_end
                    txt = " ".join((r"{\c" + hi + "}" + _ass_text(tx(x["w"])) + r"{\c" + colour + "}") if k == i else _ass_text(tx(x["w"]))
                                   for k, x in enumerate(grp))
                    lines.append(f"Dialogue: 0,{_ass_time(s)},{_ass_time(max(e, s + 0.05))},Cap,,0,0,0,,{txt}")
            else:
                lines.append(f"Dialogue: 0,{_ass_time(grp[0]['s'])},{_ass_time(g_end)},Cap,,0,0,0,,"
                             + _ass_text(tx(" ".join(x["w"] for x in grp))))
    return head + "\n".join(lines) + "\n"


def build_srt(words: list[dict], offset: float = 0.0) -> str:
    def t(s):
        s = max(0.0, s)
        h, r = divmod(s, 3600)
        m, sec = divmod(r, 60)
        return f"{int(h):02d}:{int(m):02d}:{int(sec):02d},{int(round((sec % 1) * 1000)) % 1000:03d}"
    words = [dict(w, s=w["s"] - offset, e=w["e"] - offset) for w in words if w["e"] - offset > 0]
    out = []
    for n, g in enumerate(caption_groups(words, max_words=8, max_chars=42), 1):
        out.append(f"{n}\n{t(g[0]['s'])} --> {t(g[-1]['e'] + 0.2)}\n{' '.join(w['w'] for w in g)}\n")
    return "\n".join(out)


def win_fonts() -> str:
    return os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "Fonts")


def _filter_path(p: str) -> str:
    """A path inside an ffmpeg filter argument (colons and backslashes escaped, Windows drive letters too)."""
    p = os.path.abspath(p).replace("\\", "/")
    return "'" + p.replace(":", r"\:").replace("'", r"\'") + "'"


def captions(src: str, style: str = "yellow", mode: str = "phrase", caps: bool = False, font: str = "",
             progress=None, stopped=None) -> dict:
    """Burned-in captions timed to the words, and an .srt beside the output."""
    info = probe(src)
    if not info["has_video"]:
        raise VideoError("captions need a video")
    words = transcribe(src, progress, stopped)
    if not words:
        raise VideoError("no speech found to caption")
    out = out_path(src, "captioned")
    ass = os.path.join(progress.folder if hasattr(progress, "folder") else _cache_dir(), hashlib.sha1(out.encode()).hexdigest()[:12] + ".ass")
    with open(ass, "w", encoding="utf-8") as f:
        f.write(build_ass(words, info["width"], info["height"], style, mode, caps, font))
    vf = f"ass={_filter_path(ass)}"
    if font.lower() == "anton":
        from media_tools import installed
        face = installed("anton")
        if face:
            vf += ":fontsdir=" + _filter_path(str(face.parent))
    elif WIN and os.path.isdir(win_fonts()):  # some Windows ffmpeg builds have no system font provider
        vf += ":fontsdir=" + _filter_path(win_fonts())
    ffmpeg(["-i", src, "-vf", vf, *video_codec(), *COMMON_OUT,
            *(["-c:a", "copy"] if info["has_audio"] else []), out], info["duration"], progress, stopped, "Adding captions")
    srt = os.path.splitext(out)[0] + ".srt"
    with open(srt, "x", encoding="utf-8") as f:
        f.write(build_srt(words))
    return _finish(out, src, f"Added captions ({style})", srt=srt, words=len(words))


# ================================================================ shape (reframe)

ASPECTS = {"9:16": (1080, 1920), "1:1": (1080, 1080), "4:5": (1080, 1350), "16:9": (1920, 1080), "4:3": (1440, 1080)}
TAGS = {"9:16": "vertical", "1:1": "square", "4:5": "4x5", "16:9": "wide", "4:3": "4x3"}


def reframe_filter(info: dict, aspect: str = "9:16", fit: str = "auto", x: float = 0.0, zoom: float = 1.0) -> tuple[str, int, int]:
    """Filter for a new frame shape. fit: crop (fill the frame, choosing the part that shows: x from -1 left to 1
    right), blur (the whole picture over a blurred, darkened copy of itself), auto (crop unless that loses most of
    the picture). Returns (filter, width, height)."""
    if aspect not in ASPECTS:
        raise VideoError(f"unknown shape {aspect!r}: use 9:16, 1:1, 4:5 or 16:9")
    W, H = ASPECTS[aspect]
    sw, sh = info["width"], info["height"]
    if fit == "auto":  # cropping a landscape shot to 9:16 keeps under a third of it: a talking head survives that
        fit = "crop" if (sw / sh) / (W / H) < 2.2 else "blur"
    x = max(-1.0, min(1.0, float(x or 0)))
    zoom = max(1.0, float(zoom or 1))
    if fit == "crop":
        cover = f"scale={W * zoom:.0f}:{H * zoom:.0f}:force_original_aspect_ratio=increase"
        f = f"{cover},crop={W}:{H}:(iw-{W})/2+({x:.3f})*(iw-{W})/2:(ih-{H})/2,setsar=1"
    elif fit == "blur":
        w4, h4 = W // 4 // 2 * 2, H // 4 // 2 * 2  # blur at a quarter size: same look, a fraction of the work
        f = (f"split=2[bgsrc][fgsrc];[bgsrc]scale={w4}:{h4}:force_original_aspect_ratio=increase,crop={w4}:{h4},"
             f"boxblur=luma_radius=10:luma_power=2,scale={W}:{H},eq=brightness=-0.12:saturation=1.1[bg];"
             f"[fgsrc]scale={W}:{H}:force_original_aspect_ratio=decrease[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1")
    elif fit == "bars":
        f = f"scale={W}:{H}:force_original_aspect_ratio=decrease,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:black,setsar=1"
    else:
        raise VideoError("fit is crop, blur or bars")
    return f, W, H


def reframe(src: str, aspect: str = "9:16", fit: str = "auto", x: float = 0.0, zoom: float = 1.0,
            progress=None, stopped=None) -> dict:
    info = probe(src)
    if not info["has_video"]:
        raise VideoError("that file has no picture")
    f, W, H = reframe_filter(info, aspect, fit, x, zoom)
    out = out_path(src, TAGS[aspect])
    ffmpeg(["-i", src, "-filter_complex", f"[0:v]{f}[v]", "-map", "[v]", "-map", "0:a:0?", *video_codec(), *COMMON_OUT,
            *(["-c:a", "copy"] if info["has_audio"] else []), out], info["duration"], progress, stopped, "Reframing")
    return _finish(out, src, f"Made it {aspect} ({'blurred fill' if 'boxblur' in f else 'cropped' if 'crop=' in f else 'bars'})")


# ================================================================ sound

def measure_loudness(src: str, target: float = -14, start: float | None = None, end: float | None = None, stopped=None) -> dict:
    rng = (["-ss", f"{start:.3f}"] if start is not None else []) + (["-to", f"{end:.3f}"] if end is not None else [])
    r = _run([ffmpeg_path(), "-hide_banner", "-nostdin", *rng, "-i", src, "-vn", "-af",
              f"loudnorm=I={target}:TP=-1.0:LRA=11:print_format=json", "-f", "null", "-"], timeout=3600, stopped=stopped)
    m = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", r.stderr, re.S)
    if not m:
        raise VideoError("could not measure the loudness")
    return json.loads(m.group(0))


def loudnorm_filter(m: dict, target: float = -14) -> str:
    def ok(v, dflt):
        try:
            f = float(v)
            return f if f == f and abs(f) != float("inf") else dflt
        except (TypeError, ValueError):
            return dflt
    return (f"loudnorm=I={target}:TP=-1.0:LRA=11:measured_I={ok(m.get('input_i'), -24)}:measured_TP={ok(m.get('input_tp'), -2)}:"
            f"measured_LRA={ok(m.get('input_lra'), 7)}:measured_thresh={ok(m.get('input_thresh'), -34)}:"
            f"offset={ok(m.get('target_offset'), 0)}:linear=true,aresample=48000")


def loudness(src: str, target: float = -14, progress=None, stopped=None) -> dict:
    """Even out the volume to a target in two passes (-14 LUFS for YouTube, Shorts, Reels, TikTok; -16 podcasts)."""
    info = probe(src)
    if not info["has_audio"]:
        raise VideoError("this file has no sound")
    if progress:
        progress("Measuring the loudness…")
    m = measure_loudness(src, target, stopped=stopped)
    out = out_path(src, "loud", None if info["has_video"] else ".m4a")
    ffmpeg(["-i", src, "-af", loudnorm_filter(m, target), *(["-c:v", "copy"] if info["has_video"] else ["-vn"]),
            *AUDIO_OUT, out], info["duration"], progress, stopped, "Evening out the sound")
    return _finish(out, src, f"Loudness {float(m['input_i']):.0f} → {target:.0f} LUFS")


def extract_audio(src: str, fmt: str = "mp3", progress=None, stopped=None) -> dict:
    info = probe(src)
    if not info["has_audio"]:
        raise VideoError("this video has no sound")
    fmt = fmt.lower().lstrip(".")
    if fmt not in ("mp3", "m4a", "wav", "flac"):
        fmt = "mp3"
    stem = os.path.splitext(os.path.basename(src))[0]
    out = os.path.join(os.path.dirname(os.path.abspath(src)), f"{stem}.{fmt}")
    n = 2
    while os.path.exists(out):
        out = os.path.join(os.path.dirname(os.path.abspath(src)), f"{stem} ({n}).{fmt}")
        n += 1
    codec = {"mp3": ["-c:a", "libmp3lame", "-q:a", "2"], "wav": ["-c:a", "pcm_s16le"], "flac": ["-c:a", "flac"],
             "m4a": ["-c:a", "copy"] if info["audio_codec"] == "aac" else AUDIO_OUT}[fmt]
    ffmpeg(["-i", src, "-vn", "-map", "0:a:0", *codec, out], info["duration"], progress, stopped, "Taking out the sound")
    res = _finish(out, src, f"Saved the sound as {fmt.upper()}")
    state["last"] = src  # the next edit is still about the video
    return res


# ================================================================ sharing

def compress(src: str, max_mb: float = 15.5, max_side: int = 1280, progress=None, stopped=None, tag: str = "whatsapp") -> dict:
    """Fit under a size (WhatsApp sends videos up to 16 MB as video): bitrate from the length, 720p, 30 fps max."""
    info = probe(src)
    if not info["has_video"]:
        raise VideoError("that file has no picture")
    dur = max(info["duration"], 1)
    abr = 96_000 if dur < 600 else 64_000
    vbr = int(max_mb * 8 * 1024 * 1024 * 0.96 / dur - abr)
    side = max_side
    if vbr < 600_000:
        side = 854
    if vbr < 250_000:
        side = 640
    if vbr < 120_000:
        raise VideoError(f"{fmt_time(dur)} is too long to fit in {max_mb:.0f} MB; trim it or send it as a document")
    # the long side at most `side` pixels, the other kept in proportion (even)
    scale = f"scale='min({side},iw)':-2" if info["width"] >= info["height"] else f"scale=-2:'min({side},ih)'"
    fps = ["-r", "30"] if info["fps"] > 31 else []
    out = out_path(src, tag)
    with tempfile.TemporaryDirectory(dir=os.path.dirname(out),prefix=".nimbus-") as folder:
        for attempt in range(3):
            attempt_path = os.path.join(folder, str(attempt)+'.mp4')
            ffmpeg(["-i", src, "-vf", f"{scale},setsar=1", *fps, "-c:v", "libx264", "-preset", "medium", "-profile:v", "high",
                    "-b:v", str(vbr), "-maxrate", str(int(vbr * 1.4)), "-bufsize", str(int(vbr * 2)),
                    *COMMON_OUT, "-c:a", "aac", "-b:a", str(abr), "-ac", "2", attempt_path], dur, progress, stopped, "Compressing")
            mb = os.path.getsize(attempt_path) / 1024 / 1024
            if mb <= max_mb or attempt == 2:
                _publish(attempt_path,out)
                break
            os.unlink(attempt_path)
            vbr = int(vbr * max_mb / mb * 0.92)
    return _finish(out, src, f"Compressed to {os.path.getsize(out) / 1e6:.1f} MB" + (" for WhatsApp" if tag == "whatsapp" else ""))


PLATFORMS = {  # canvas, loudness, longest it takes (s), frame rate cap
    "youtube": {"aspect": "16:9", "lufs": -14, "max_s": None, "fps": 60, "name": "YouTube"},
    "shorts": {"aspect": "9:16", "lufs": -14, "max_s": 180, "fps": 60, "name": "YouTube Shorts"},
    "reels": {"aspect": "9:16", "lufs": -14, "max_s": 180, "fps": 60, "name": "Instagram Reels"},
    "tiktok": {"aspect": "9:16", "lufs": -14, "max_s": 600, "fps": 60, "name": "TikTok"},
    "instagram": {"aspect": "4:5", "lufs": -14, "max_s": 3600, "fps": 60, "name": "Instagram feed"},
}


def target(src: str, platform: str = "youtube", fit: str = "auto", progress=None, stopped=None) -> dict:
    """Ready a video for a platform in one pass: its frame shape, how the picture fills it, frame rate, -14 LUFS."""
    pl = PLATFORMS.get(platform.lower().replace(" ", "").replace("youtubeshorts", "shorts"))
    if not pl:
        raise VideoError("platform is youtube, shorts, reels, tiktok or instagram")
    info = probe(src)
    if not info["has_video"]:
        raise VideoError("that file has no picture")
    W, H = ASPECTS[pl["aspect"]]
    same_shape = abs(info["width"] / info["height"] - W / H) < 0.02
    vf = (f"scale={W}:{H},setsar=1" if same_shape else reframe_filter(info, pl["aspect"], fit)[0])
    if info["fps"] > pl["fps"] + 1:
        vf += f",fps={pl['fps']}"
    af = []
    if info["has_audio"]:
        if progress:
            progress("Measuring the loudness…")
        af = ["-af", loudnorm_filter(measure_loudness(src, pl["lufs"], stopped=stopped), pl["lufs"])]
    out = out_path(src, platform.lower() if platform.lower() in ("youtube", "shorts", "reels", "tiktok") else "edited")
    quality = ["-c:v", "libx264", "-preset", "medium", "-crf", "18"] if "libx264" in video_codec() else \
        ["-c:v", "h264_nvenc", "-preset", "p6", "-rc", "vbr", "-cq", "19", "-b:v", "0"]
    ffmpeg(["-i", src, "-filter_complex", f"[0:v]{vf}[v]", "-map", "[v]", *(["-map", "0:a:0"] if info["has_audio"] else []),
            *af, *quality, *COMMON_OUT, *(["-c:a", "aac", "-b:a", "256k"] if info["has_audio"] else []), out],
           info["duration"], progress, stopped, f"Rendering for {pl['name']}")
    warn = ""
    if pl["max_s"] and info["duration"] > pl["max_s"]:
        warn = f"It is {fmt_time(info['duration'])} long; {pl['name']} takes up to {fmt_time(pl['max_s'])}."
    return _finish(out, src, f"Ready for {pl['name']}", warning=warn)


def short(src: str, start=None, end=None, words: str = "", fit: str = "auto", style: str = "highlight",
          caps: bool = True, captioned: bool = True, progress=None, stopped=None) -> dict:
    """A vertical short from part of a long recording: cut, 9:16, captions on the words, -14 LUFS, one encode.
    The part: start/end times, or words from the transcript ("from 'so here's the trick' to 'and that's it'")."""
    info = probe(src)
    if not info["has_video"]:
        raise VideoError("that file has no picture")
    ws: list[dict] = []
    if words:
        ws = transcribe(src, progress, stopped)
        parts = re.split(r"\s+(?:to|until|through|…|\.\.\.)\s+", words.strip(), maxsplit=1)
        i, j = find_words(ws, parts[0])
        if len(parts) > 1:
            _, j = find_words(ws[i:], parts[1])
            j += i
        a, b = max(0.0, ws[i]["s"] - 0.15), ws[j]["e"] + 0.3
    else:
        a = seconds(start) if start not in (None, "") else 0.0
        b = seconds(end) if end not in (None, "") else min(info["duration"], a + 60)
    b = min(b, info["duration"])
    if b <= a:
        raise VideoError("the end is before the start")
    if b - a > 180:
        raise VideoError(f"that part is {fmt_time(b - a)}; Shorts and Reels take up to 3 minutes")
    vf = reframe_filter(info, "9:16", fit)[0]
    ass = ""
    if captioned and info["has_audio"]:
        ws = ws or transcribe(src, progress, stopped)
        inside = [w for w in ws if w["s"] >= a - 0.05 and w["e"] <= b + 0.05]
        if inside:
            ass = os.path.join(progress.folder if hasattr(progress, "folder") else _cache_dir(), hashlib.sha1(f"{src}{a}{b}{style}".encode()).hexdigest()[:12] + ".ass")
            with open(ass, "w", encoding="utf-8") as f:
                f.write(build_ass(inside, 1080, 1920, style, "phrase", caps, offset=a))
            vf += f",ass={_filter_path(ass)}"
    af = []
    if info["has_audio"]:
        if progress:
            progress("Measuring the loudness…")
        af = ["-af", loudnorm_filter(measure_loudness(src, -14, a, b, stopped), -14)]
    out = out_path(src, "short")
    ffmpeg(["-ss", f"{a:.3f}", "-to", f"{b:.3f}", "-i", src, "-filter_complex", f"[0:v]{vf}[v]", "-map", "[v]",
            *(["-map", "0:a:0"] if info["has_audio"] else []), *af, *video_codec(), *COMMON_OUT,
            *(AUDIO_OUT if info["has_audio"] else []), out], b - a, progress, stopped, "Making the short")
    return _finish(out, src, f"Short from {fmt_time(a)}–{fmt_time(b)}" + (" with captions" if ass else ""))


def info_text(src: str) -> dict:
    i = probe(src)
    return {"ok": True, "out": "", "what": f"{os.path.basename(src)}: {fmt_time(i['duration'])}"
            + (f", {i['width']}x{i['height']}, {i['fps']:g} fps" if i["has_video"] else ", sound only"), **i}


# ================================================================ one entry point for the daemon

OPS = {
    "trim": trim, "cut": cut, "remove_silence": remove_silence, "cut_words": cut_words, "remove_retakes": remove_retakes,
    "captions": captions, "reframe": reframe, "loudness": loudness, "extract_audio": extract_audio,
    "compress": compress, "target": target, "short": short, "info": info_text,
}
LABELS = {"premiere_sync": "Sync by waveform", "premiere_proxies": "Premiere proxies", "sequence_grade": "Premiere sequence", "scene_grade": "Scene by scene", "grade": "Color grade", "recipe": "Video recipe", "install_tool": "Install tool", "trim": "Trim", "cut": "Cut out a part", "remove_silence": "Cut the silences", "cut_words": "Cut words",
          "remove_retakes": "Remove repeated takes", "captions": "Add captions", "reframe": "Change the shape",
          "loudness": "Even out the sound", "extract_audio": "Take out the sound", "compress": "Compress",
          "target": "Render", "short": "Make a short", "info": "Look at the video", "transcript": "Transcript"}


def source(file, text="", window_title=""):
    src = file or ""
    src = os.path.expanduser(src) if src else resolve(text, window_title)
    if not os.path.isfile(src):
        if os.path.dirname(src):
            raise VideoError("Source file unavailable: " + src)
        found = resolve(src + " " + text, window_title)  # a bare name ("interview.mp4") in the usual folders
        src = found
    return os.path.abspath(src)


def run(op: str, args: dict, progress=None, stopped=None, window_title: str = "", text: str = "") -> dict:
    """Do one edit. args may name the file ("file"); else it is worked out from the request."""
    args = dict(args or {})
    src = source(args.pop("file", ""), text, window_title)
    if op == "transcript":
        ws = transcribe(src, progress, stopped)
        remember(src)
        lines = [f"[{fmt_time(p[0]['s'])}] " + " ".join(w["w"] for w in p) for p in phrases(ws)]
        if args.get("save"):
            out = out_path(src,"transcript",".txt")
            with open(out,"x",encoding="utf-8") as f:
                f.write("\n".join(lines))
            return {"ok":True,"out":out}
        return {"ok": True, "out": "", "what": f"Transcript of {os.path.basename(src)}", "text": "\n".join(lines)[:6000]}
    fn = OPS.get(op)
    if not fn:
        raise VideoError(f"unknown video edit {op!r}")
    allowed = fn.__code__.co_varnames[1:fn.__code__.co_argcount]
    kw = {k: v for k, v in args.items() if k in allowed and k not in ("progress", "stopped")}
    remember(src)
    return fn(src, **kw, progress=progress, stopped=stopped) if "progress" in fn.__code__.co_varnames else fn(src, **kw)


GUIDE = """Video and audio files are edited directly on this computer (ffmpeg + local speech recognition), no editor app:
  {"do":"edit_video","op":"<op>","file":"<path, optional>", ...args}
The file: give a path from recent_videos, or leave it out for the one the user means (what Nimbus last edited, else the newest recording).
Each edit writes a new file beside the original ("name (trimmed).mp4") and the next edit continues from it.
Long edits queue in the background. Request one job per turn. Wait for completion before editing its output.
  sequence_grade   preview the active Premiere sequence by edit. Use scope one for “this video” in Premiere. Set detect_cuts true only for explicit scene detection. The user must click Grade copy.
  scene_grade   detect cuts and grade an SDR file by scene. Both support built-in look, strength 0..100.
          Use sequence_grade for whole Premiere timelines. Never call the internal nimbusGradeCopy directly.
  grade   For a single photo give file (PNG, JPEG or WebP). Output is PNG. auto (default true), exposure (stops), temperature/tint (-1..1), contrast/saturation (1 neutral), curve (evenly spaced levels 0..1)
          look (teal-orange, warm, cool, film fade, bleach bypass, b&w, matte), strength (0..100), lut (.cube/.3dl file or library name)
          input (auto/sdr/pq/hlg/s-log3/apple log/d-log/v-log/f-log/blackmagic), input_lut (user-supplied camera conversion file)
          match (local reference image or video), export_lut (boolean). Wait for user approval on preview. Premiere uses selected clip.
  recipe  optional zoom (push-in/pull-out/punch-in), hook (opening title), name (lower third), end_card (closing text).
          Optionally remove start to end with cut_type J, L or straight and offset in seconds. cut_check true reports clipped words only.
          project true exports cuts-only FCP 7 XML for Premiere/Resolve. No titles/zoom in XML.
  install_tool   name (only ffmpeg, yt-dlp, anton, whisper-small, opencv). Never provide URLs or install other tools.
  info                                       length, size, frame rate
  transcript  save true for a standalone text file, omit for the words with times (read it before cutting by words or picking a short)
  trim  start, end                           keep only that part ("1:30", 90, "2m5s")
  cut  start, end                            remove that part
  remove_silence  sensitivity low|normal|high, dry_run true|false
  cut_words  phrase                          remove those spoken words
  remove_retakes  dry_run                    cut the earlier take of each phrase said twice in a row
  captions  style yellow|white|box|highlight|highlight-green|pop, mode phrase|word, caps true|false, font
  reframe  aspect 9:16|1:1|4:5|16:9, fit auto|crop|blur|bars, x -1..1 (which part shows when cropping), zoom
  loudness  target -14 (YouTube/Shorts/Reels/TikTok) or -16 (podcasts)
  extract_audio  fmt mp3|m4a|wav|flac
  compress  max_mb 15.5 (WhatsApp)
  target  platform youtube|shorts|reels|tiktok|instagram, fit           render ready to upload
  short  start, end or words "first words to last words", style, caps, fit    a captioned vertical short from part of a long video
Long jobs have a Cancel button. Never claim an output has been saved until the job finishes."""


if __name__ == "__main__":
    if len(sys.argv) >= 4 and sys.argv[1] == "_transcribe":
        _transcribe_worker(sys.argv[2], sys.argv[3], sys.argv[4] if len(sys.argv) > 4 else "")
    else:
        print(__doc__)
