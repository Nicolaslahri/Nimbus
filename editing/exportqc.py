"""Post-export QC: look at the exported FILE (not the timeline) with ffprobe and ffmpeg and say what is wrong with it.

    check(path, expect=None, quick=False) -> {ok, file, checks:[{name, status pass|warn|fail, detail, at:[seconds]}],
                                              seconds_taken, ...}

expect = {width, height, fps, duration, lufs, platform, web, audio, channels}. When `platform` names a key of
editing.platforms.PLATFORMS (P12; optional import) the missing width/height/fps/lufs come from there.

Checks: file exists / not empty / moov atom (a truncated export) / decodes to the end / container+codec+pixel format+
bitrate / size and SAR / fps and VFR / duration / frame count / audio stream, channels, sample rate / integrated
loudness and true peak / black frames / frozen frames (2 s or more) / silence (2 s or more) / audio-video length
mismatch / first and last frame black / faststart (web).

Speed: ONE ffprobe + ONE ffmpeg run. The ffmpeg run decodes once, scales to 320 px wide, and runs blackdetect,
freezedetect, silencedetect and ebur128 in the same filter graphs, writing to the null muxer. `quick` probes and looks
only at the first and last 10 seconds (no loudness: a part is not the whole).

Limits, said honestly: freezedetect cannot tell a still title card from a freeze, so it only reports 2 s or more and
never where black covers the same stretch; loudness is EBU R128 integrated (gated), not what a platform measures;
the decode check compares how far ffmpeg got with the duration in the header.

Phrases: "check the export", "check the last export", "check <file>", "quick check the export", "is the export ok",
"export check ho gaya kya", "mark export problems" (red markers at the problem times, needs Premiere).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import struct
import subprocess
import time
from pathlib import Path

from .core import SkillError, command, tool

VIDEO_EXT = (".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi", ".mxf", ".mpg", ".mpeg", ".wmv", ".ts", ".m2ts")
ATOM_EXT = (".mp4", ".mov", ".m4v", ".m4a", ".3gp")
FREEZE_MIN = 2.0              # frozen picture shorter than this is ignored
SILENCE_MIN = 2.0             # silence shorter than this is ignored
BLACK_MIN = 0.08              # black picture shorter than this is ignored (2 frames at 25 fps)
SILENCE_DB = -50
LUFS_WARN, LUFS_FAIL = 2.0, 5.0
PEAK_WARN, PEAK_FAIL = -1.0, 0.0       # dBTP
AV_MISMATCH = 0.25            # seconds
EDGE_SECONDS = 10.0
ANALYSIS_WIDTH = 320
MAX_AT = 12                   # times listed per check
MARK_PREFIX = "Export: "
MARK_RED = 1                  # editing.markers.COLORS["red"]

LAST: dict = {}               # the newest result, so "mark export problems" has something to mark
_tools: dict = {}


# ================================================================ finding the tools

def _ffmpeg() -> str | None:
    if "ffmpeg" not in _tools:
        p = None
        try:
            import video
            p = video.ffmpeg_path()
        except Exception:  # noqa: BLE001
            p = shutil.which("ffmpeg")
        _tools["ffmpeg"] = p
    return _tools["ffmpeg"]


def _ffprobe() -> str | None:
    if "ffprobe" not in _tools:
        ff = _ffmpeg()
        p = None
        if ff:
            cand = os.path.join(os.path.dirname(ff), "ffprobe" + (".exe" if ff.lower().endswith(".exe") else ""))
            p = cand if os.path.isfile(cand) else None
        _tools["ffprobe"] = p or shutil.which("ffprobe")
    return _tools["ffprobe"]


def _run(args: list[str], timeout: float = 900.0) -> subprocess.CompletedProcess:
    kw = {}
    if os.name == "nt":
        kw["creationflags"] = 0x08000000      # CREATE_NO_WINDOW
    # utf-8, not the Windows code page: ffmpeg/ffprobe print file names and JSON as UTF-8
    return subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, **kw)


# ================================================================ small helpers

def tc(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s:04.1f}" if h else f"{int(m)}:{s:04.1f}"


def _fnum(v, default=None):
    try:
        x = float(v)
        return x if x == x else default
    except (TypeError, ValueError):
        return default


def _rate(s: str | None) -> float | None:
    """'30000/1001' -> 29.97; '0/0' -> None."""
    if not s:
        return None
    if "/" in str(s):
        a, _, b = str(s).partition("/")
        a, b = _fnum(a), _fnum(b)
        return a / b if a is not None and b else None
    return _fnum(s)


def _row(name: str, status: str, detail: str, at: list[float] | None = None) -> dict:
    return {"name": name, "status": status, "detail": detail, "at": [round(float(t), 2) for t in (at or [])][:MAX_AT]}


def _merge(spans: list[tuple[float, float]], gap: float = 0.0) -> list[tuple[float, float]]:
    out: list[list[float]] = []
    for a, b in sorted(spans):
        if out and a <= out[-1][1] + gap:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(a, b) for a, b in out]


def _covered(span: tuple[float, float], by: list[tuple[float, float]]) -> float:
    a, b = span
    got = sum(max(0.0, min(b, y) - max(a, x)) for x, y in by)
    return got / (b - a) if b > a else 1.0


def _expectations(expect: dict | None) -> dict:
    e = dict(expect or {})
    key = e.get("platform")
    if key:
        try:
            from .platforms import PLATFORMS
            p = PLATFORMS.get(str(key).lower())
        except Exception:  # noqa: BLE001
            p = None
        if p:
            for k_src, k_dst in (("width", "width"), ("height", "height"), ("fps", "fps"), ("lufs", "lufs"),
                                 ("max_seconds", "max_seconds")):
                if e.get(k_dst) is None and p.get(k_src) is not None:
                    e[k_dst] = p[k_src]
        e.setdefault("web", True)
    return e


# ================================================================ the file itself

def atoms(path: str) -> list[tuple[str, int, int]]:
    """Top-level MP4/MOV atoms: [(type, offset, size)]. Reads headers only (a few seeks), never the media data."""
    out = []
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        pos = 0
        while pos + 8 <= size and len(out) < 64:
            f.seek(pos)
            head = f.read(16)
            if len(head) < 8:
                break
            n, kind = struct.unpack(">I4s", head[:8])
            if n == 1 and len(head) >= 16:
                n = struct.unpack(">Q", head[8:16])[0]
            elif n == 0:
                n = size - pos
            if n < 8:
                break
            out.append((kind.decode("latin-1"), pos, n))
            pos += n
    return out


def probe(path: str) -> dict:
    """ffprobe JSON (format + streams), or raises SkillError with the reason."""
    fp = _ffprobe()
    if not fp:
        raise SkillError("ffprobe is not installed")
    r = _run([fp, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path], timeout=60)
    if r.returncode != 0 or not r.stdout.strip():
        raise SkillError((r.stderr or "ffprobe could not read the file").strip().splitlines()[-1][:200])
    return json.loads(r.stdout)


# ================================================================ parsing ffmpeg output (pure, tested on real output)

_BLACK = re.compile(r"black_start:(-?[\d.]+)\s+black_end:(-?[\d.]+)")
_SIL_START = re.compile(r"silence_start:\s*(-?[\d.]+)")
_SIL_END = re.compile(r"silence_end:\s*(-?[\d.]+)")
_FRZ_START = re.compile(r"freeze_start:\s*(-?[\d.]+)")
_FRZ_END = re.compile(r"freeze_end:\s*(-?[\d.]+)")


def parse_log(text: str, offset: float = 0.0, vdur: float | None = None, adur: float | None = None) -> dict:
    """ffmpeg stderr -> {black, freeze, silence: [(start, end)], lufs, true_peak, lra}. Times shifted by offset;
    a stretch still open at the end runs to the end of the stream (vdur / adur)."""
    black = [(float(a) + offset, float(b) + offset) for a, b in _BLACK.findall(text)]
    freeze, f_open = [], None
    silence, s_open = [], None
    for line in text.splitlines():
        m = _FRZ_START.search(line)
        if m:
            f_open = float(m.group(1)) + offset
            continue
        m = _FRZ_END.search(line)
        if m and f_open is not None:
            freeze.append((f_open, float(m.group(1)) + offset))
            f_open = None
            continue
        m = _SIL_START.search(line)
        if m:
            s_open = float(m.group(1)) + offset
            continue
        m = _SIL_END.search(line)
        if m and s_open is not None:
            silence.append((s_open, float(m.group(1)) + offset))
            s_open = None
    if f_open is not None and vdur is not None and vdur > f_open:
        freeze.append((f_open, vdur))
    if s_open is not None and adur is not None and adur > s_open:
        silence.append((s_open, adur))
    out = {"black": black, "freeze": freeze, "silence": silence, "lufs": None, "true_peak": None, "lra": None}
    tail = text.rsplit("Summary:", 1)[-1] if "Summary:" in text else ""
    m = re.search(r"\bI:\s+(-?[\d.]+|-inf)\s+LUFS", tail)
    if m:
        out["lufs"] = float("-inf") if m.group(1) == "-inf" else float(m.group(1))
    m = re.search(r"LRA:\s+(-?[\d.]+)\s+LU", tail)
    if m:
        out["lra"] = float(m.group(1))
    m = re.search(r"True peak:\s*\n\s*Peak:\s+(-?[\d.]+|-inf)\s+dBFS", tail)
    if m:
        out["true_peak"] = float("-inf") if m.group(1) == "-inf" else float(m.group(1))
    return out


def _progress(text: str) -> tuple[float | None, int | None]:
    """-progress output -> (seconds decoded, frames decoded) from the LAST block."""
    secs = frames = None
    for line in text.splitlines():
        if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
            v = _fnum(line.split("=", 1)[1])
            if v is not None and v >= 0:
                secs = v / 1e6
        elif line.startswith("frame="):
            v = _fnum(line.split("=", 1)[1])
            if v is not None:
                frames = int(v)
    return secs, frames


def _analyse(path: str, info: dict, start: float = 0.0, length: float | None = None, loudness: bool = True,
             timeout: float = 900.0) -> dict:
    """One ffmpeg run over [start, start+length). Returns parse_log() plus decoded seconds/frames."""
    ff = _ffmpeg()
    if not ff:
        raise SkillError("ffmpeg is not installed")
    cmd = [ff, "-hide_banner", "-nostdin", "-loglevel", "info", "-nostats", "-progress", "pipe:1", "-threads", "0"]
    if start > 0:
        cmd += ["-ss", f"{start:.3f}"]
    if length is not None:
        cmd += ["-t", f"{length:.3f}"]
    cmd += ["-i", path, "-sn", "-dn"]
    if info.get("video"):
        cmd += ["-vf", f"scale={ANALYSIS_WIDTH}:-2:flags=fast_bilinear,blackdetect=d={BLACK_MIN}:pix_th=0.10,"
                       f"freezedetect=n=-60dB:d={FREEZE_MIN}"]
    else:
        cmd += ["-vn"]
    if info.get("audio"):
        af = f"silencedetect=n={SILENCE_DB}dB:d={SILENCE_MIN}"
        if loudness:
            af = "ebur128=peak=true:framelog=quiet," + af
        cmd += ["-af", af]
    else:
        cmd += ["-an"]
    cmd += ["-f", "null", "-"]
    r = _run(cmd, timeout=timeout)
    vdur = (length if length is not None else info.get("vdur"))
    adur = (length if length is not None else info.get("adur"))
    got = parse_log(r.stderr, offset=start, vdur=(start + vdur) if vdur else None, adur=(start + adur) if adur else None)
    secs, frames = _progress(r.stdout)
    got["decoded"] = (secs + start) if secs is not None else None
    got["frames"] = frames
    got["returncode"] = r.returncode
    got["errors"] = [l.strip() for l in r.stderr.splitlines()
                     if re.search(r"(?i)invalid data|corrupt|truncat|error while|moov atom|non-existing|partial file", l)][:3]
    return got


# ================================================================ the checks

def _summary(streams: list[dict], fmt: dict) -> dict:
    v = next((s for s in streams if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")), None)
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    d = _fnum(fmt.get("duration"))
    vdur = _fnum((v or {}).get("duration")) or d
    adur = _fnum((a or {}).get("duration")) or d
    return {"video": v, "audio": a, "duration": d, "vdur": vdur, "adur": adur}


def check(path: str, expect: dict | None = None, quick: bool = False) -> dict:
    """Check an exported file. Never raises for a bad file: problems become checks. Raises SkillError only when
    ffmpeg/ffprobe are missing."""
    t0 = time.perf_counter()
    path = str(path)
    e = _expectations(expect)
    checks: list[dict] = []
    add = checks.append

    def done(extra: dict | None = None) -> dict:
        res = {"ok": not any(c["status"] == "fail" for c in checks), "file": path, "checks": checks,
               "seconds_taken": round(time.perf_counter() - t0, 3), "quick": bool(quick)}
        res.update(extra or {})
        res["summary"] = summarize(res)
        LAST.clear()
        LAST.update(res)
        return res

    # ---- the file
    try:
        size = os.path.getsize(path)
    except OSError:
        add(_row("exists", "fail", "the file is not there"))
        return done()
    add(_row("exists", "pass", path))
    if size <= 0:
        add(_row("size", "fail", "the file is empty (0 bytes)"))
        return done()
    add(_row("size", "pass", f"{size / 1e6:.1f} MB" if size >= 1e6 else f"{size / 1e3:.0f} KB"))

    ext = os.path.splitext(path)[1].lower()
    at = []
    if ext in ATOM_EXT:
        try:
            at = atoms(path)
        except OSError as ex:
            add(_row("moov", "fail", f"cannot read the file: {ex}"))
            return done()
        kinds = [a[0] for a in at]
        if "moov" not in kinds:
            add(_row("moov", "fail", "no moov atom: the export was cut off before Premiere finished writing it"))
            return done()
        add(_row("moov", "pass", "moov atom present"))

    try:
        data = probe(path)
    except SkillError as ex:
        add(_row("moov" if ext in ATOM_EXT else "readable", "fail", f"ffprobe cannot read it: {ex}"))
        return done()
    streams, fmt = data.get("streams", []), data.get("format", {})
    s = _summary(streams, fmt)
    v, a = s["video"], s["audio"]
    fps_nom = _rate((v or {}).get("r_frame_rate")) if v else None
    fps_avg = _rate((v or {}).get("avg_frame_rate")) if v else None
    dur = s["vdur"] if v else s["duration"]

    # ---- container / codec / pixel format / bitrate
    if v:
        br = _fnum(fmt.get("bit_rate"))
        w, h = int(v.get("width") or 0), int(v.get("height") or 0)
        bits = f"{(br or 0) / 1e6:.1f} Mb/s" if br else "unknown bitrate"
        pix = v.get("pix_fmt") or "?"
        detail = f"{(fmt.get('format_name') or '?').split(',')[0]} / {v.get('codec_name')} {pix} / {bits}"
        status = "pass"
        if e.get("web"):
            if v.get("codec_name") not in ("h264", "hevc", "av1", "vp9"):
                status, detail = "warn", detail + ": web platforms want h264, hevc, av1 or vp9"
            elif pix not in ("yuv420p", "yuvj420p", "yuv420p10le"):
                status, detail = "warn", detail + ": web platforms want 4:2:0"
            elif br and w and h and fps_nom and br / (w * h * fps_nom) < 0.02:
                status, detail = "warn", detail + ": very low bitrate for the picture size"
        add(_row("codec", status, detail))
    else:
        add(_row("video", "fail", "no video stream in the file"))

    # ---- size and SAR
    if v:
        w, h = int(v.get("width") or 0), int(v.get("height") or 0)
        sar = str(v.get("sample_aspect_ratio") or "1:1")
        sar_ok = sar in ("1:1", "0:1", "N/A", "1/1")
        ew, eh = e.get("width"), e.get("height")
        if ew and eh and (w, h) != (int(ew), int(eh)):
            add(_row("dimensions", "fail", f"{w}x{h}, wanted {int(ew)}x{int(eh)}"))
        else:
            add(_row("dimensions", "pass", f"{w}x{h}"))
        add(_row("sar", "pass" if sar_ok else "warn", f"pixel aspect {sar}" + ("" if sar_ok else ": not square pixels, players will stretch it")))

        # ---- fps and VFR
        efps = _fnum(e.get("fps"))
        vfr = bool(fps_nom and fps_avg and abs(fps_nom - fps_avg) / fps_nom > 0.01)
        if efps and fps_nom and abs(fps_nom - efps) > 0.01 * efps:
            add(_row("fps", "fail", f"{fps_nom:.3f} fps, wanted {efps:g}"))
        else:
            add(_row("fps", "pass", f"{fps_nom:.3f} fps" if fps_nom else "unknown"))
        add(_row("vfr", "warn" if vfr else "pass",
                 f"variable frame rate: nominal {fps_nom:.2f}, average {fps_avg:.2f}" if vfr else "constant frame rate"))

        # ---- duration and frame count
        fr = 1.0 / (efps or fps_nom or 30.0)
        ed = _fnum(e.get("duration"))
        if dur is None:
            add(_row("duration", "fail", "the file has no duration"))
        elif ed is not None and abs(dur - ed) > fr + 1e-3:
            add(_row("duration", "fail", f"{dur:.2f} s, wanted {ed:.2f} s ({(dur - ed) / fr:+.0f} frames)"))
        else:
            add(_row("duration", "pass", f"{dur:.2f} s"))
        ms = _fnum(e.get("max_seconds"))
        if ms and dur and dur > ms + 0.5:
            add(_row("length", "warn", f"{dur:.0f} s is over the {ms:.0f} s limit for this platform"))
        nb = _fnum(v.get("nb_frames"))
        if vfr:
            add(_row("frames", "pass", "variable frame rate: count not compared"))
        elif nb is not None and dur and fps_nom:
            want = ed * (efps or fps_nom) if ed is not None else dur * fps_nom
            bad = abs(nb - want) > 1.5
            add(_row("frames", "fail" if bad else "pass", f"{int(nb)} frames" + (f", expected about {want:.0f}" if bad else "")))
        else:
            add(_row("frames", "pass", "frame count not stored in this container"))
    elif s["duration"] is not None:
        ed = _fnum(e.get("duration"))
        if ed is not None and abs(s["duration"] - ed) > 0.05:
            add(_row("duration", "fail", f"{s['duration']:.2f} s, wanted {ed:.2f} s"))

    # ---- audio stream
    if a:
        ch, sr = int(a.get("channels") or 0), int(_fnum(a.get("sample_rate"), 0) or 0)
        ech = e.get("channels")
        bad_ch = bool(ech and ch != int(ech))
        add(_row("audio", "warn" if bad_ch or sr not in (44100, 48000, 96000) else "pass",
                 f"{a.get('codec_name')} {ch} ch {sr} Hz" + (f", wanted {ech} channels" if bad_ch else "")
                 + ("" if sr in (44100, 48000, 96000) else ", unusual sample rate")))
    elif e.get("audio") is False:
        add(_row("audio", "pass", "no audio stream (not expected)"))
    else:
        add(_row("audio", "fail", "no audio stream in the file"))

    # ---- faststart
    if ext in (".mp4", ".mov", ".m4v") and at:
        kinds = [x[0] for x in at]
        fast = "mdat" not in kinds or kinds.index("moov") < kinds.index("mdat")
        if fast:
            add(_row("faststart", "pass", "moov before media data: plays while downloading"))
        elif e.get("web"):
            add(_row("faststart", "warn", "moov atom is at the end: web players wait for the whole file (fix: ffmpeg -i in.mp4 -c copy -movflags +faststart out.mp4)"))
        else:
            add(_row("faststart", "pass", "moov atom at the end (fine for local files)"))

    if not (v or a):
        return done()

    # ---- the analysis run
    info = {"video": bool(v), "audio": bool(a), "vdur": s["vdur"], "adur": s["adur"]}
    total = s["duration"] or dur or 0.0
    parts: list[dict] = []
    try:
        if quick and total > 2 * EDGE_SECONDS + 1:
            parts.append(_analyse(path, info, 0.0, EDGE_SECONDS, loudness=False))
            tail = _analyse(path, info, total - EDGE_SECONDS, EDGE_SECONDS, loudness=False)
            parts.append(tail)
        else:
            parts.append(_analyse(path, info, loudness=not quick))
    except subprocess.TimeoutExpired:
        add(_row("analysis", "fail", "ffmpeg took too long to read the file"))
        return done()
    where = " (first and last 10 s only)" if quick and len(parts) == 2 else ""
    black = _merge([x for p in parts for x in p["black"]], 0.05)
    freeze = [x for x in _merge([x for p in parts for x in p["freeze"]], 0.05) if x[1] - x[0] >= FREEZE_MIN]
    silence = [x for x in _merge([x for p in parts for x in p["silence"]], 0.05) if x[1] - x[0] >= SILENCE_MIN]
    first = parts[0]
    frame = 1.0 / (fps_nom or 25.0)
    vend = s["vdur"] or total

    # decode completeness (full runs only: a quick run stops early by design)
    if not (quick and len(parts) == 2):
        dec = first.get("decoded")
        if first.get("errors") and (dec is None or total and dec < total - 1.0):
            add(_row("complete", "fail", "ffmpeg hit damaged data: " + first["errors"][0][:140]))
        elif dec is not None and total and dec < total - max(1.0, 0.02 * total):
            add(_row("complete", "fail", f"decodes only to {tc(dec)} of {tc(total)}: the file is cut off", [dec]))
        else:
            add(_row("complete", "pass", "decodes to the end"))

    if v:
        edge_start = [x for x in black if x[0] <= 2 * frame]
        edge_end = [x for x in black if x[1] >= vend - 2 * frame] if vend else []
        mid = [x for x in black if x not in edge_start and x not in edge_end]
        add(_row("black", "warn" if mid else "pass",
                 (f"{len(mid)} black stretch(es), {sum(b - a_ for a_, b in mid):.1f} s in all" + where) if mid else "no black frames" + where,
                 [a_ for a_, _ in mid]))
        add(_row("first_frame", "warn" if edge_start else "pass",
                 f"starts on black for {edge_start[0][1] - edge_start[0][0]:.1f} s" if edge_start else "first frame has picture",
                 [edge_start[0][0]] if edge_start else []))
        add(_row("last_frame", "warn" if edge_end else "pass",
                 f"ends on black for {edge_end[0][1] - edge_end[0][0]:.1f} s" if edge_end else "last frame has picture",
                 [edge_end[0][0]] if edge_end else []))
        fz = [x for x in freeze if _covered(x, black) < 0.9]
        add(_row("frozen", "warn" if fz else "pass",
                 f"{len(fz)} frozen stretch(es) of {FREEZE_MIN:g} s or more, longest {max(b - a_ for a_, b in fz):.1f} s" + where if fz
                 else "no frozen picture" + where, [a_ for a_, _ in fz]))
    if a:
        add(_row("silence", "warn" if silence else "pass",
                 f"{len(silence)} silent stretch(es) of {SILENCE_MIN:g} s or more, {sum(b - a_ for a_, b in silence):.1f} s in all" + where if silence
                 else "no long silences" + where, [a_ for a_, _ in silence]))
        if not quick:
            lufs, tp = first.get("lufs"), first.get("true_peak")
            el = _fnum(e.get("lufs"))
            if lufs is None:
                add(_row("loudness", "warn", "ffmpeg did not report loudness"))
            elif lufs == float("-inf") or lufs <= -69.9:
                add(_row("loudness", "warn" if el is not None else "pass", "the audio is silent"))
            elif el is not None and abs(lufs - el) > LUFS_FAIL:
                add(_row("loudness", "fail", f"{lufs:.1f} LUFS, wanted {el:g} ({lufs - el:+.1f} LU)"))
            elif el is not None and abs(lufs - el) > LUFS_WARN:
                add(_row("loudness", "warn", f"{lufs:.1f} LUFS, wanted {el:g} ({lufs - el:+.1f} LU)"))
            else:
                add(_row("loudness", "pass", f"{lufs:.1f} LUFS" + (f" (wanted {el:g})" if el is not None else "")))
            if tp is None:
                add(_row("true_peak", "warn", "ffmpeg did not report the true peak"))
            elif tp > PEAK_FAIL:
                add(_row("true_peak", "fail", f"true peak {tp:+.1f} dBTP: the audio clips"))
            elif tp > PEAK_WARN:
                add(_row("true_peak", "warn", f"true peak {tp:+.1f} dBTP: over the -1 dBTP safety margin"))
            else:
                add(_row("true_peak", "pass", f"true peak {tp:+.1f} dBTP"))
    if v and a and s["vdur"] and s["adur"]:
        d = s["adur"] - s["vdur"]
        add(_row("av_length", "warn" if abs(d) > AV_MISMATCH else "pass",
                 f"audio is {abs(d):.2f} s {'longer' if d > 0 else 'shorter'} than the picture" if abs(d) > AV_MISMATCH
                 else "audio and picture are the same length", [min(s['vdur'], s['adur'])] if abs(d) > AV_MISMATCH else []))
    return done()


# ================================================================ words

_ORDER = {"fail": 0, "warn": 1, "pass": 2}


def summarize(res: dict) -> str:
    name = Path(res["file"]).name
    bad = [c for c in res["checks"] if c["status"] != "pass"]
    if not bad:
        return f"{name} looks fine: {len(res['checks'])} checks passed in {res['seconds_taken']:.1f} s."
    bad.sort(key=lambda c: _ORDER[c["status"]])
    lines = []
    for c in bad[:8]:
        when = f" at {', '.join(tc(t) for t in c['at'][:4])}" if c["at"] else ""
        lines.append(f"{'FAIL' if c['status'] == 'fail' else 'warn'}: {c['name']}: {c['detail']}{when}")
    fails = sum(c["status"] == "fail" for c in bad)
    head = f"{name}: {fails} problem(s), {len(bad) - fails} warning(s)." if fails else f"{name} is usable with {len(bad)} warning(s)."
    return head + "\n" + "\n".join(lines)


def last_export() -> str | None:
    """The newest export Nimbus knows: export.py's job record when present, else the newest video in the export folder."""
    try:
        from . import export as ex
        jobs = list(getattr(ex, "JOBS", []) or [])
        for j in reversed(jobs):
            p = j.get("path")
            if p and os.path.isfile(p):
                return p
        root = ex.out_root()
    except Exception:  # noqa: BLE001
        root = Path.home() / "Videos" / "Nimbus" / "Exports"
    best = None
    try:
        for f in Path(root).rglob("*"):
            if f.suffix.lower() in VIDEO_EXT and f.is_file():
                m = f.stat().st_mtime
                if best is None or m > best[0]:
                    best = (m, str(f))
    except OSError:
        pass
    return best[1] if best else None


def _expect_for(path: str) -> dict:
    """What the last Nimbus export for this file promised, when export.py recorded it."""
    try:
        from . import export as ex
        for j in reversed(list(getattr(ex, "JOBS", []) or [])):
            if j.get("path") == path:
                # export.py records the range length as "seconds" (not "duration"); the rest only if a job carries it
                out = {k: j[k] for k in ("width", "height", "fps", "duration", "platform", "lufs") if j.get(k) is not None}
                if out.get("duration") is None and _fnum(j.get("seconds")):
                    out["duration"] = float(j["seconds"])
                return out
    except Exception:  # noqa: BLE001
        pass
    return {}


def _resolve(ctx, spec: str | None) -> str:
    if spec:
        p = spec.strip().strip("\"'")
        m = re.search(re.escape(p), getattr(ctx, "text", "") or "", re.I)    # commands see lower-case text
        if m:
            p = ctx.text[m.start():m.end()]
        return os.path.expanduser(p)
    p = last_export()
    if not p:
        raise SkillError("I do not know of any export yet: say 'check <file>' or export first")
    return p


def _job_for(path: str) -> dict | None:
    try:
        from . import export as ex
        for j in reversed(list(getattr(ex, "JOBS", []) or [])):
            if j.get("path") == path:
                return j
    except Exception:  # noqa: BLE001
        pass
    return None


def _still_writing(path: str) -> bool:
    """A Nimbus export that is not marked done and whose file changed in the last few seconds: Media Encoder or
    Premiere is still writing it, and checking it now would report a truncated file."""
    j = _job_for(path)
    if not j or j.get("state") == "done":
        return False
    try:
        age = time.time() - os.path.getmtime(path)
    except OSError:
        return False
    return age < 8.0


def run_check(ctx, spec=None, quick=False, expect=None):
    path = _resolve(ctx, spec)
    if not os.path.exists(path) and spec:
        raise SkillError(f"{path} does not exist")
    if _still_writing(path):
        raise SkillError(f"{Path(path).name} is still being exported: ask again when 'export status' says it is done")
    res = check(path, {**_expect_for(path), **(expect or {})}, quick=quick)
    return res


# ================================================================ marking problems in Premiere (optional)

def problem_times(res: dict) -> list[dict]:
    rows = []
    for c in res.get("checks", []):
        if c["status"] == "pass" or not c.get("at"):
            continue
        for t in c["at"]:
            rows.append({"time": float(t), "name": f"{MARK_PREFIX}{c['name']}", "comment": c["detail"][:200]})
    return sorted(rows, key=lambda r: r["time"])


def _range_offset(ctx, res: dict) -> float:
    """Seconds from the sequence start to the first frame of the file: the in point when it was an in-out export."""
    j = _job_for(res.get("file", ""))
    if j and str(j.get("label", "")).endswith("(in-out)"):
        try:
            return max(0.0, float(ctx.timeline().get("inPoint") or 0.0))
        except (SkillError, TypeError, ValueError):
            return 0.0
    return 0.0


def mark_problems(ctx, res: dict | None = None) -> str:
    res = res or (dict(LAST) if LAST else None)
    if not res:
        res = run_check(ctx)
    rows = problem_times(res)
    if not rows:
        return "Nothing to mark: the export check found no problem with a time."
    try:
        tl = ctx.timeline()
        offset = _range_offset(ctx, res)
    except SkillError as ex:
        return f"Premiere is not reachable, so I cannot add markers: {ex}"
    end = _fnum(tl.get("seconds"))
    for r in rows:
        r["time"] += offset                      # file time -> sequence time (all in seconds; the host converts to ticks)
    rows = [r for r in rows if not end or r["time"] <= end + 1e-3]
    have = set()
    try:                                         # running it twice must not stack duplicate markers
        have = {(m.get("name"), round(float(m.get("start", -1)), 1))
                for m in ctx.pp("nimbusMarkersList", {}).get("markers", []) if str(m.get("name", "")).startswith(MARK_PREFIX)}
    except Exception:  # noqa: BLE001
        pass
    rows = [r for r in rows if (r["name"], round(ctx.snap(r["time"]), 1)) not in have]
    if not rows:
        return "Nothing new to mark: those problems already have export markers (or fall outside the sequence)."
    markers = [{"time": ctx.snap(r["time"]), "duration": 0, "name": r["name"], "comment": r["comment"],
                "color": MARK_RED, "kind": "comment"} for r in rows]
    with ctx.group("Mark export problems"):
        r = ctx.change("nimbusMarkersAdd", {"markers": markers}, undo_steps=len(markers))
    r = r if isinstance(r, dict) else {}
    made = r.get("created", 0)
    bad = [x.get("error") for x in r.get("results", []) if isinstance(x, dict) and not x.get("ok") and x.get("error")]
    if not r.get("verified", True) or made != len(markers) or bad:
        why = f" ({bad[0]})" if bad else ""
        return f"Added {made} of {len(markers)} red markers; Premiere's readback did not match{why}, so check the sequence."
    return f"Added {made} red marker(s) at the problem times of {Path(res['file']).name}."


# ================================================================ commands and tool

_EXT_RX = r"(?:mp4|mov|m4v|mkv|webm|avi|mxf|mpg|mpeg|wmv|ts)"


@command("exportqc_quick",
         r"quick (?:check|qc|scan)(?: of| on)?(?: the| my)?(?: last| latest)? export",
         r"quick check (?:the )?(?:last |latest )?(?:export|render)",
         examples=["quick check the export", "quick check the last export"])
def exportqc_quick(ctx):
    return summarize(run_check(ctx, quick=True))


@command("exportqc_file",
         rf"(?:please )?(?:check|qc|inspect|scan) (?:the )?(?:file )?(?P<file>\S.*\.{_EXT_RX})",
         examples=["check final_cut.mp4", "check /home/me/Videos/out.mov"])
def exportqc_file(ctx, file):
    return summarize(run_check(ctx, file))


@command("exportqc_last",
         r"(?:check|qc|inspect|scan|verify|test) (?:the |my )?(?:last |latest |new |final )?(?:export|render|exported (?:file|video))",
         r"(?:is|was) (?:the |my )?(?:last |latest )?(?:export|render) (?:ok|okay|fine|good|alright|clean|correct)",
         r"(?:did|has) (?:the |my )?(?:last |latest )?(?:export|render) (?:go|come out|turn out) (?:ok|okay|fine|well|right)",
         r"export check ho gaya(?: kya)?",
         r"export (?:ka )?check (?:ho gaya|hua) kya",
         examples=["check the export", "check the last export", "is the export ok", "export check ho gaya kya"])
def exportqc_last(ctx):
    return summarize(run_check(ctx))


@command("exportqc_mark",
         r"(?:mark|flag|show) (?:the )?(?:export|render) (?:problems|issues|errors)(?: in (?:premiere|the timeline))?",
         r"mark (?:the )?problems from the (?:export|render) check",
         examples=["mark export problems", "flag the export issues"])
def exportqc_mark(ctx):
    return mark_problems(ctx)


@tool("export_qc",
      "Check an exported video file with ffprobe/ffmpeg: truncated file, size/fps/duration vs expected, VFR, audio, "
      "loudness and true peak, black/frozen/silent stretches, first/last frame black, faststart. Returns checks with times.",
      {"path": "file to check (default: the last export)", "quick": "true to probe plus the first and last 10 s only",
       "expect": "optional {width,height,fps,duration,lufs,platform}", "mark": "true to add red markers in Premiere"},
      keywords=["export", "check", "qc", "loudness", "black frames", "truncated", "faststart"])
def export_qc_tool(ctx, path=None, quick=False, expect=None, mark=False):
    res = run_check(ctx, path, quick=bool(quick), expect=expect if isinstance(expect, dict) else None)
    if mark:
        try:
            res["marked"] = mark_problems(ctx, res)
        except SkillError as ex:                  # the QC result is still worth returning
            res["marked"] = f"could not add markers: {ex}"
    return res
