"""Export: YouTube 1080p/4K, Shorts/Reels 1080x1920, ProRes master, audio-only WAV/MP3, frame grab.

Design
- One round trip gathers the timeline, the export presets on this machine and the offline media
  (nimbusTimeline + nimbusExportPrepare in host/nimbus/export.jsx). Everything else is plain Python we can test.
- A pre-export check runs every time: empty range, offline or missing media, gaps (black frames), vertical presets on
  a horizontal sequence, disk space. Blockers stop the export (force=True overrides the ones that are only risky).
- Direct export blocks Premiere until it is done, so Nimbus polls the growing output file for progress. Media Encoder
  export queues the job and returns; "export status" watches the file.
- Output goes to Videos/Nimbus/Exports, never over an existing file ("name (2).mp4").
- We pick Premiere's own .epr presets by name (YouTube 1080p Full HD, Match Source - High bitrate, ProRes, Waveform
  Audio). Put your own .epr files in Videos/Nimbus/Presets to override a choice (name them youtube_1080.epr etc).
Exporting changes no clips, so there is no undo group. A frame grab at a given time moves the playhead and restores it.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
from pathlib import Path

from .core import SkillError, command, num, tool

# ================================================================ settings (module level so tests can patch them)

POLL_SECONDS = 1.5          # how often we look at the output file while exporting
AME_WAIT_LIMIT = 6 * 3600   # longest we wait for a Media Encoder job when asked to wait
STABLE_AGE = 8.0            # a file untouched this long (seconds) is finished


def out_root() -> Path:
    return Path.home() / "Videos" / "Nimbus" / "Exports"


def frames_root() -> Path:
    return Path.home() / "Videos" / "Nimbus" / "Frames"


def user_presets_dir() -> Path:
    return Path.home() / "Videos" / "Nimbus" / "Presets"


def _exists(path: str) -> bool:
    return os.path.exists(path)


def _stat(path: str):
    """(size in bytes, seconds since last write) or None when the file is not there."""
    try:
        st = os.stat(path)
        return st.st_size, max(0.0, time.time() - st.st_mtime)
    except OSError:
        return None


def _free_bytes(folder: str):
    try:
        return shutil.disk_usage(folder).free
    except OSError:
        return None


# ================================================================ presets we know how to pick

# key -> what we look for among Premiere's .epr files. must: all regexes must match "name dir".
# prefer: (regex, points). avoid: each match costs 5 points. fallback: used when nothing matches `must`.
PRESETS: dict[str, dict] = {
    "youtube_1080": {"label": "YouTube 1080p", "ext": "mp4", "kind": "video", "mbps": 16, "width": 1920,
                     "must": [r"youtube.*1080"], "prefer": [(r"full hd", 3)], "avoid": [r"2160|4k|vertical|shorts"],
                     "fallback": "match_source"},
    "youtube_4k": {"label": "YouTube 4K", "ext": "mp4", "kind": "video", "mbps": 45, "width": 3840,
                   "must": [r"youtube.*(2160|4k)"], "prefer": [(r"ultra hd", 3)], "avoid": [r"vertical|shorts"],
                   "fallback": "match_source"},
    "vertical": {"label": "Vertical 9x16", "ext": "mp4", "kind": "video", "mbps": 16, "width": 1080,
                 "must": [r"match source"], "prefer": [(r"high bitrate", 4), (r"h\.?264", 2)],
                 "avoid": [r"vbr 1 pass|low|prores|hevc|h\.?265|dnx|cineform|mpeg|avi|proxy|gif|adaptive"], "fallback": None},
    "match_source": {"label": "Match Source", "ext": "mp4", "kind": "video", "mbps": 16, "width": 1920,
                     "must": [r"match source"], "prefer": [(r"high bitrate", 4), (r"h\.?264", 2)],
                     "avoid": [r"vbr 1 pass|low|prores|hevc|h\.?265|dnx|cineform|mpeg|avi|proxy|gif|adaptive"], "fallback": None},
    "prores_hq": {"label": "ProRes 422 HQ", "ext": "mov", "kind": "video", "mbps": 220, "width": 1920,
                  "must": [r"pro\s?res", r"422.*hq|hq.*422"], "prefer": [(r"match source", 2)], "avoid": [r"proxy|\blt\b"],
                  "fallback": None},
    "prores_422": {"label": "ProRes 422", "ext": "mov", "kind": "video", "mbps": 147, "width": 1920,
                   "must": [r"pro\s?res", r"422"], "prefer": [(r"match source", 2)], "avoid": [r"hq|proxy|\blt\b"],
                   "fallback": None},
    "prores_lt": {"label": "ProRes 422 LT", "ext": "mov", "kind": "video", "mbps": 102, "width": 1920,
                  "must": [r"pro\s?res", r"422.*lt|\blt\b"], "prefer": [(r"match source", 2)], "avoid": [r"proxy|hq"],
                  "fallback": None},
    "prores_4444": {"label": "ProRes 4444", "ext": "mov", "kind": "video", "mbps": 330, "width": 1920,
                    "must": [r"pro\s?res", r"4444"], "prefer": [(r"match source", 2)], "avoid": [r"xq"], "fallback": None},
    "wav": {"label": "WAV audio", "ext": "wav", "kind": "audio", "mbps": 2.3, "width": 0,
            "must": [r"wav|waveform"], "prefer": [(r"48\s?k", 3), (r"24", 2)], "avoid": [r"mono"], "fallback": None},
    "mp3": {"label": "MP3 audio", "ext": "mp3", "kind": "audio", "mbps": 0.32, "width": 0,
            "must": [r"mp3"], "prefer": [(r"256|320", 2), (r"high", 1)], "avoid": [r"64|96"], "fallback": None},
}

# What people say -> preset key.
_ALIASES = [
    (r"(?:youtube )?(?:4k|2160p?|uhd|ultra hd)(?: youtube)?", "youtube_4k"),
    (r"youtube(?: (?:1080p?|full hd|hd))?|1080p?|full hd|hd|h\.?264|mp4|web", "youtube_1080"),
    (r"(?:youtube |instagram )?shorts?|reels?|tik ?tok|vertical|9[:x]16|portrait|stories", "vertical"),
    (r"pro\s?res(?: 422)? ?hq|master|prores master|mezzanine", "prores_hq"),
    (r"pro\s?res 4444|4444", "prores_4444"),
    (r"pro\s?res(?: 422)? ?lt", "prores_lt"),
    (r"pro\s?res(?: 422)?", "prores_422"),
    (r"wav|audio only|audio|stems?|bounce", "wav"),
    (r"mp3", "mp3"),
    (r"match source|source", "match_source"),
]


def canon_preset(text) -> str | None:
    """'YouTube 4K', 'shorts', 'prores master', 'wav' -> a key of PRESETS; None when it names something else."""
    t = re.sub(r"\s+", " ", str(text or "").strip().lower().replace("_", " "))
    if not t:
        return None
    if t.replace(" ", "_") in PRESETS:
        return t.replace(" ", "_")
    for rx, key in _ALIASES:
        if re.fullmatch(rx, t):
            return key
    return None


def score_preset(spec: dict, name: str, folder: str = "") -> int | None:
    """None when the preset is not a candidate, else points (higher is better)."""
    hay = f"{name} {folder}".lower()
    for rx in spec["must"]:
        if not re.search(rx, hay):
            return None
    pts = sum(p for rx, p in spec["prefer"] if re.search(rx, hay))
    pts -= 5 * sum(1 for rx in spec["avoid"] if re.search(rx, hay))
    return pts - len(name) // 20        # of equals, the plainer name wins


def _is_user_preset(path: str) -> bool:
    try:
        return os.path.normcase(os.path.abspath(path)).startswith(os.path.normcase(str(user_presets_dir())) + os.sep)
    except (OSError, ValueError):
        return False


def pick_preset(key: str, presets: list[dict]) -> dict | None:
    """The best .epr for a key: {name, path, label, ext, kind, key, fallback_from?}. A file you put in
    Videos/Nimbus/Presets whose name holds the key (youtube_1080.epr) always wins."""
    spec = PRESETS[key]
    norm = lambda s: re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")  # noqa: E731
    for p in presets:
        if _is_user_preset(p["path"]) and key in norm(p["name"]):
            return dict(p, key=key, label=spec["label"], ext=spec["ext"], kind=spec["kind"], user=True)
    best, best_score = None, None
    for p in presets:
        s = score_preset(spec, p["name"], p.get("dir", ""))
        if s is not None and (best_score is None or s > best_score):
            best, best_score = p, s
    if best:
        return dict(best, key=key, label=spec["label"], ext=spec["ext"], kind=spec["kind"])
    if spec.get("fallback"):
        got = pick_preset(spec["fallback"], presets)
        if got:
            return dict(got, key=key, label=spec["label"], ext=spec["ext"], kind=spec["kind"], fallback_from=got["name"])
    return None


def resolve_preset(arg, presets: list[dict], flavor: str | None = None) -> dict:
    """A key or phrase ('youtube 4k', 'shorts'), a preset name, or a path to an .epr -> one preset dict."""
    arg = str(arg or "youtube_1080").strip()
    if flavor and canon_preset(arg) == "prores_hq":
        arg = "prores " + flavor
    if arg.lower().endswith(".epr") and os.path.isfile(arg):
        return {"name": Path(arg).stem, "path": arg, "key": "custom", "label": Path(arg).stem,
                "ext": guess_ext(Path(arg).stem), "kind": "audio" if guess_ext(Path(arg).stem) in ("wav", "mp3", "aac") else "video"}
    key = canon_preset(arg)
    if key:
        got = pick_preset(key, presets)
        if not got:
            raise SkillError(f"I can't find a {PRESETS[key]['label']} export preset in Premiere (looked through "
                             f"{len(presets)} presets). Save one as {key}.epr in {user_presets_dir()} and try again")
        return got
    low = arg.lower()
    hits = sorted([p for p in presets if low in p["name"].lower()], key=lambda p: len(p["name"]))
    if not hits:
        raise SkillError(f"no export preset called {arg!r}: say 'list export presets' to see what is installed")
    p = hits[0]
    ext = guess_ext(p["name"])
    return dict(p, key="custom", label=p["name"], ext=ext, kind="audio" if ext in ("wav", "mp3", "aac") else "video")


def guess_ext(name: str) -> str:
    n = name.lower()
    for rx, ext in ((r"pro\s?res|quicktime|animation|cineform", "mov"), (r"wav|waveform", "wav"), (r"mp3", "mp3"),
                    (r"aac", "aac"), (r"dnx|mxf", "mxf"), (r"gif", "gif")):
        if re.search(rx, n):
            return ext
    return "mp4"


# ================================================================ names, sizes, time

def safe_name(s: str) -> str:
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", str(s or "")).strip(" .")
    return re.sub(r"\s+", " ", s) or "Sequence"


def unique_path(folder: str, stem: str, ext: str, exists=None) -> str:
    """folder/stem.ext, or folder/stem (2).ext when taken: never overwrites."""
    exists = exists or os.path.exists
    n, name = 1, f"{stem}.{ext}"
    while exists(os.path.join(folder, name)):
        n += 1
        name = f"{stem} ({n}).{ext}"
    return os.path.join(folder, name)


def fmt_dur(s: float) -> str:
    s = max(0.0, float(s))
    if s < 60:
        return f"{s:.1f} s".replace(".0 s", " s")
    m, sec = divmod(int(round(s)), 60)
    h, m = divmod(m, 60)
    return f"{h}h {m:02d}m" if h else f"{m}m {sec:02d}s"


def fmt_size(b: float) -> str:
    b = float(b)
    for unit, div in (("GB", 1e9), ("MB", 1e6), ("KB", 1e3)):
        if b >= div:
            return f"{b / div:.1f} {unit}" if unit != "KB" else f"{b / div:.0f} KB"
    return f"{int(b)} B"


def estimate_bytes(key: str, seconds: float, width: int = 0, height: int = 0) -> int:
    """A rough output size so we can check disk space and show a progress guess. Scales with frame size for video."""
    spec = PRESETS.get(key, PRESETS["youtube_1080"])
    mbps = spec["mbps"]
    if spec["kind"] == "video" and width and height and key not in ("youtube_1080", "youtube_4k"):
        mbps = mbps * max(0.25, min(4.0, (width * height) / (1920 * 1080)))
    return int(mbps * 1e6 / 8 * max(0.0, seconds))


def frame_tag(seconds: float, fps: float) -> str:
    f = int(round(seconds * fps))
    fpsi = max(1, int(round(fps)))
    s, ff = divmod(f, fpsi)
    m, s = divmod(s, 60)
    h, m = divmod(m, 60)
    return f"{h:02d}-{m:02d}-{s:02d}-{ff:02d}"


# ================================================================ the range being exported

def marked(tl: dict) -> bool:
    """Are in and out points set (not the whole sequence)?"""
    i, o, end = float(tl.get("inPoint") or 0), float(tl.get("outPoint") or 0), float(tl.get("seconds") or 0)
    return o > i + 1e-3 and (i > 1e-3 or o < end - 1e-3)


def pick_range(tl: dict, scope: str = "auto") -> tuple[str, float, float]:
    """(kind, start, end): kind 'all' or 'inout'. auto = the marked range when there is one."""
    scope = str(scope or "auto").lower()
    if scope in ("inout", "in-out", "in/out", "marked", "in to out"):
        if not marked(tl):
            raise SkillError("no in and out points are set: mark them first, or export the whole sequence")
        return "inout", float(tl["inPoint"]), float(tl["outPoint"])
    if scope in ("workarea", "work area"):
        raise SkillError("work-area export is not supported here: set in and out points instead")
    if scope == "auto" and marked(tl):
        return "inout", float(tl["inPoint"]), float(tl["outPoint"])
    end = timeline_end(tl)
    return "all", 0.0, end


def timeline_end(tl: dict) -> float:
    ends = [c["end"] for k in ("video", "audio") for t in tl["tracks"][k] for c in t["clips"] if c.get("enabled", True)]
    return max(ends + [0.0]) if ends else float(tl.get("seconds") or 0)


def clips_in(tl: dict, kind: str, start: float, end: float) -> list[dict]:
    """Enabled clips on unmuted tracks that overlap [start, end]."""
    out = []
    for t in tl["tracks"][kind]:
        if t.get("muted"):
            continue
        for c in t["clips"]:
            if c.get("enabled", True) and c["end"] > start + 1e-6 and c["start"] < end - 1e-6:
                out.append(dict(c, track=t["index"], trackKind=kind))
    return out


def video_gaps(tl: dict, start: float, end: float) -> list[tuple[float, float]]:
    """Stretches of [start, end] with no video on any visible track (they export as black)."""
    fps = float(tl.get("fps") or 30)
    spans = sorted((max(start, c["start"]), min(end, c["end"])) for c in clips_in(tl, "video", start, end))
    gaps, cur = [], start
    for s, e in spans:
        if s > cur + 0.5 / fps:
            gaps.append((cur, s))
        cur = max(cur, e)
    if end > cur + 0.5 / fps:
        gaps.append((cur, end))
    return gaps


# ================================================================ the pre-export check (pure)

def check(tl: dict, prep: dict, preset: dict, start: float, end: float, folder: str | None = None,
          exists=None, free: int | None = None, est: int = 0) -> tuple[list[str], list[str]]:
    """(blockers, warnings). Blockers are things that make the export wrong or impossible."""
    exists = exists or _exists
    blockers, warnings = [], []
    audio_only = preset["kind"] == "audio"
    v, a = clips_in(tl, "video", start, end), clips_in(tl, "audio", start, end)
    anything = any(c.get("enabled", True) for k in ("video", "audio") for t in tl["tracks"][k] for c in t["clips"])
    if not anything:
        blockers.append("the sequence is empty: there is nothing to export")
    elif end - start <= 1e-3:
        blockers.append("the range to export has no length")
    elif audio_only and not a:
        blockers.append("there is no audio in the range")
    elif not audio_only and not v and not a:
        blockers.append("nothing in the range to export (the clips are outside it or disabled)")
    elif not audio_only and not v:
        warnings.append("there is no video in the range, so the picture will be black (audio only)")

    # offline media: what Premiere reports, plus files that are gone from disk
    names = []
    for o in prep.get("offline", []):
        names.append(o.get("name") or o.get("path") or "?")
    seen = set(names)
    for c in v + a:
        p = c.get("mediaPath") or ""
        if p and os.path.isabs(p) and re.search(r"\.[A-Za-z0-9]{2,5}$", p) and not exists(p):
            label = c.get("name") or p
            if label not in seen:
                seen.add(label)
                names.append(label)
    if names:
        shown = ", ".join(names[:4]) + (f" and {len(names) - 4} more" if len(names) > 4 else "")
        blockers.append(f"offline or missing media would export as red frames: {shown}")

    if not audio_only and v:
        gaps = video_gaps(tl, start, end)
        if gaps:
            shown = ", ".join(f"{g0:.1f}-{g1:.1f} s" for g0, g1 in gaps[:3]) + (" ..." if len(gaps) > 3 else "")
            warnings.append(f"{len(gaps)} gap{'s' if len(gaps) != 1 else ''} with no video (black frames): {shown}")
    if not audio_only and not v and tl["tracks"]["video"] and any(t.get("muted") for t in tl["tracks"]["video"]) \
            and any(c for t in tl["tracks"]["video"] for c in t["clips"]):
        warnings.append("every video track is hidden or muted")
    if not audio_only and a == [] and v:
        warnings.append("no audio in the range: the file will be silent")

    w, h = int(tl.get("width") or 0), int(tl.get("height") or 0)
    if preset["key"] == "vertical" and w and h and abs(w / h - 9 / 16) > 0.02:
        warnings.append(f"the sequence is {w}x{h}, not vertical 9x16: Nimbus makes a 9x16 copy and reframes it for the export")
    if preset["key"] in ("youtube_1080", "youtube_4k") and w and h and h > w:
        warnings.append(f"the sequence is vertical ({w}x{h}) but this is a horizontal YouTube preset: it will letterbox")
    if preset["key"] == "youtube_4k" and w and w < 3000:
        warnings.append(f"the sequence is only {w}x{h}: 4K export will upscale it")
    if preset.get("fallback_from"):
        warnings.append(f"no {preset['label']} preset found, used '{preset['fallback_from']}' (sequence size {w}x{h})")
    dur = end - start
    if preset["key"] == "vertical" and dur > 180:
        warnings.append(f"{fmt_dur(dur)} is longer than the 3 minutes Shorts/Reels allow")
    if free is not None and est and free < est * 1.2 + 50e6:
        blockers.append(f"not enough disk space for the export: about {fmt_size(est)} needed, "
                        f"{fmt_size(free)} free in {folder}")
    return blockers, warnings


# ================================================================ jobs we started (for "export status")

JOBS: list[dict] = []
_jobs_lock = threading.Lock()


def _remember(job: dict) -> dict:
    with _jobs_lock:
        JOBS.append(job)
        del JOBS[:-20]
    return job


def classify(job: dict, st) -> str:
    """queued | rendering | done | missing, from the output file's size and age (st from _stat)."""
    if job.get("mode") == "direct":
        return "done" if job.get("state") == "done" else ("failed" if job.get("state") == "failed" else "rendering")
    if st is None:
        return "queued" if job.get("mode") == "ame" else "missing"
    size, age = st
    last = job.get("last_size")
    job["last_size"] = size
    if size <= 0:
        return "queued"
    if job.get("mode") == "ame" and (age < STABLE_AGE or (last is not None and size != last)):
        return "rendering"
    return "done"


# ================================================================ running an export

def _prepare(ctx):
    """Timeline plus presets plus offline media in ONE bridge round trip."""
    extra = [str(user_presets_dir())] if user_presets_dir().is_dir() else []
    tl, prep = ctx.batch([("nimbusTimeline", {}),
                          ("nimbusExportPrepare", {"extraDirsJson": json.dumps(extra), "wantPresets": True})])
    ctx.set_timeline(tl)     # so ctx.frames()/ctx.fps need no second trip
    return tl, prep


def _out_folder(folder, default: Path) -> str:
    p = Path(os.path.expanduser(str(folder))) if folder else default
    try:
        p.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise SkillError(f"I can't write to {p}: {e.strerror or e}") from e
    return str(p)


def _watch(ctx, fn, path: str, est: int, label: str):
    """Run fn() (a blocking bridge call) on a thread and report the growing output file until it returns."""
    box: dict = {}

    def work():
        try:
            box["r"] = fn()
        except Exception as e:  # noqa: BLE001
            box["e"] = e

    t0 = time.time()
    th = threading.Thread(target=work, daemon=True)
    th.start()
    last_note = 0.0
    while th.is_alive():
        th.join(POLL_SECONDS)
        if not th.is_alive():
            break
        if ctx.stopped():
            raise SkillError("stopped listening: Premiere is still exporting in the background")
        st = _stat(path)
        now = time.time()
        if now - last_note >= POLL_SECONDS:
            last_note = now
            written = st[0] if st else 0
            pct = f", about {min(99, int(100 * written / est))}%" if est and written else ""
            ctx.progress(f"Exporting {label}: {fmt_size(written)} written{pct}, {fmt_dur(now - t0)} in")
    if "e" in box:
        raise box["e"]
    return box["r"], time.time() - t0


def _wait_for_ame(ctx, job: dict, est: int, label: str):
    t0 = time.time()
    done_checks = 0
    while time.time() - t0 < AME_WAIT_LIMIT:
        if ctx.stopped():
            raise SkillError("stopped waiting: the job keeps rendering in Media Encoder")
        st = _stat(job["path"])
        state = classify(job, st)
        if state == "done":
            done_checks += 1
            if done_checks >= 2:
                return st[0], time.time() - t0
        else:
            done_checks = 0
            written = st[0] if st else 0
            pct = f", about {min(99, int(100 * written / est))}%" if est and written else ""
            ctx.progress(f"Media Encoder {label}: " + (f"{fmt_size(written)} written{pct}" if written else "waiting to start"))
        time.sleep(POLL_SECONDS)
    raise SkillError("Media Encoder has not finished after a long wait: it keeps going, ask 'export status' later")


def run_export(ctx, preset="youtube_1080", scope="auto", mode="auto", filename=None, folder=None, wait=False,
               force=False, flavor=None, dry_run=False) -> str:
    tl, prep = _prepare(ctx)
    if not (prep.get("direct") or prep.get("ame")):
        raise SkillError("this Premiere version has no scripted export: use File > Export > Media")
    pr = resolve_preset(preset, prep.get("presets", []), flavor)
    w0, h0 = int(tl.get("width") or 0), int(tl.get("height") or 0)
    if pr["key"] == "vertical" and not dry_run and w0 and h0 and abs(w0 / h0 - 9 / 16) > 0.02:
        # A horizontal sequence is not a reason to stop: make a properly sized 9x16 copy and export that.
        from . import deliverables
        return deliverables.single_vertical(ctx, scope, mode, filename, folder, wait, force)
    kind, start, end = pick_range(tl, scope)
    mode = str(mode or "auto").lower()
    if mode in ("ame", "media encoder", "queue", "encoder"):
        mode = "ame"
    elif mode in ("direct", "now", "premiere"):
        mode = "direct"
    else:
        mode = "direct" if prep.get("direct") else "ame"
    if mode == "ame" and not prep.get("ame"):
        raise SkillError("Adobe Media Encoder export is not available here: ask for a direct export instead")
    if mode == "direct" and not prep.get("direct"):
        raise SkillError("direct export is not available in this Premiere version: ask for Media Encoder instead")

    dest = _out_folder(folder, out_root())
    w, h = int(tl.get("width") or 0), int(tl.get("height") or 0)
    est = estimate_bytes(pr["key"], end - start, w, h)
    blockers, warnings = check(tl, prep, pr, start, end, dest, free=_free_bytes(dest), est=est)
    if blockers and not force:
        raise SkillError("Not exporting: " + "; ".join(blockers))
    if blockers:
        warnings = [f"forced past: {b}" for b in blockers] + warnings
    if dry_run:
        return _check_report(tl, pr, kind, start, end, [], warnings, est)

    label = pr["label"] + (" (in-out)" if kind == "inout" else "")
    stem = f"{safe_name(filename) if filename else safe_name(tl['name']) + ' - ' + label}"
    stem = re.sub(rf"\.{pr['ext']}$", "", stem, flags=re.I)
    path = unique_path(dest, stem, pr["ext"], _exists)
    spec = {"mode": mode, "outputPath": path, "presetPath": pr["path"], "range": kind, "removeOnDone": True}
    job = _remember({"path": path, "mode": mode, "key": pr["key"], "label": label, "started": time.time(), "est": est,
                     "seconds": end - start, "state": "running", "last_size": None})
    notes = ("  Heads-up: " + "; ".join(warnings) + ".") if warnings else ""
    where = f"{Path(path).name} in {dest}"
    timeout = min(4 * 3600.0, max(300.0, (end - start) * 4 + 180))

    if mode == "ame":
        r = ctx.pp("nimbusExportRun", {"specJson": json.dumps(spec)}, timeout=120)
        job.update(state="queued", jobID=r.get("jobID"))
        if wait:
            size, took = _wait_for_ame(ctx, job, est, label)
            job["state"] = "done"
            return f"Media Encoder finished {where}: {label}, {fmt_dur(end - start)} of video, {fmt_size(size)}, took {fmt_dur(took)}.{notes}"
        return (f"Queued {label} in Media Encoder as {Path(path).name} (job {r.get('jobID')}). It renders in the background, "
                f"so you can keep editing. Ask 'export status' to check it.{notes}")

    ctx.progress(f"Exporting {label} to {Path(path).name}")
    try:
        r, took = _watch(ctx, lambda: ctx.pp("nimbusExportRun", {"specJson": json.dumps(spec)}, timeout=timeout),
                         path, est, label)
    except SkillError as e:
        job["state"] = "failed"
        raise SkillError(f"Export failed: {e}") from e
    if not r.get("verified"):
        job["state"] = "failed"
        raise SkillError("Premiere did not confirm the exported file: check " + path)
    job.update(state="done", last_size=r.get("bytes"))
    return (f"Exported {where}: {label}, {fmt_dur(end - start)}"
            f"{' (in to out)' if kind == 'inout' else ''}, {fmt_size(r.get('bytes', 0))}, took {fmt_dur(took)}.{notes}")


def _check_report(tl, pr, kind, start, end, blockers, warnings, est) -> str:
    head = f"{tl['name']}: {fmt_dur(end - start)}{' (in to out)' if kind == 'inout' else ''} as {pr['label']} ({pr['name']})"
    bits = [f"about {fmt_size(est)}"]
    if blockers:
        return f"{head}. NOT ready: " + "; ".join(blockers) + (". Also: " + "; ".join(warnings) if warnings else "")
    return f"{head} is ready to export ({bits[0]})." + (" Heads-up: " + "; ".join(warnings) + "." if warnings else "")


def run_check(ctx, preset="youtube_1080", scope="auto") -> str:
    tl, prep = _prepare(ctx)
    pr = resolve_preset(preset, prep.get("presets", []))
    kind, start, end = pick_range(tl, scope)
    dest = _out_folder(None, out_root())
    est = estimate_bytes(pr["key"], end - start, int(tl.get("width") or 0), int(tl.get("height") or 0))
    blockers, warnings = check(tl, prep, pr, start, end, dest, free=_free_bytes(dest), est=est)
    return _check_report(tl, pr, kind, start, end, blockers, warnings, est)


def run_frame(ctx, fmt="png", seconds=None, folder=None, filename=None) -> str:
    fmt = "jpg" if str(fmt or "png").lower() in ("jpg", "jpeg") else "png"
    tl = ctx.timeline()
    at = tl.get("playhead", 0.0) if seconds in (None, "") else num(seconds)
    if at is None:
        raise SkillError(f"I couldn't read {seconds!r} as a time in seconds")
    end = timeline_end(tl)
    if at < 0 or (end and at > end + 1e-6):
        raise SkillError(f"{at:.1f} s is outside the sequence (0 to {end:.1f} s)")
    at = ctx.snap(at)
    dest = _out_folder(folder, frames_root())
    stem = re.sub(r"\.(?:png|jpe?g)$", "", safe_name(filename), flags=re.I) if filename else \
        f"{safe_name(tl['name'])} - frame {frame_tag(at, ctx.fps)}"
    path = unique_path(dest, stem, fmt, _exists)
    spec = {"outputPath": path, "format": fmt, "seconds": None if seconds in (None, "") else at}
    r = ctx.pp("nimbusExportFrame", {"specJson": json.dumps(spec)}, timeout=60)
    if not r.get("verified"):
        raise SkillError("Premiere did not confirm the frame file: check " + path)
    note = ""
    if not ctx.clip_at(at, "video"):
        note = " Nothing was on video at that moment, so it is a black frame."
    got = r.get("outputPath") or path
    shown = (r.get("format") or fmt).upper()
    return f"Saved frame at {at:.2f} s as {Path(got).name} ({shown}, {fmt_size(r.get('bytes', 0))}) in {Path(got).parent}.{note}"


def run_status(ctx=None, path=None) -> str:
    with _jobs_lock:
        jobs = list(JOBS)
    if path:
        jobs = [j for j in jobs if j["path"] == path or Path(j["path"]).name == Path(path).name]
    if not jobs:
        if path and _stat(path):
            return f"{Path(path).name} exists ({fmt_size(_stat(path)[0])}); Nimbus did not start it, so I cannot tell if it is finished."
        return "No exports started by Nimbus in this session."
    j = jobs[-1]
    st = _stat(j["path"])
    state = classify(j, st)
    name = Path(j["path"]).name
    if state == "failed":
        return f"{name}: the export failed."
    if j.get("mode") == "direct" and state == "rendering":
        got = f" ({fmt_size(st[0])} written so far)" if st else ""
        return f"{name} is still exporting in Premiere{got}."
    if state == "done":
        j["state"] = "done"
        size = st[0] if st else j.get("last_size") or 0
        return f"{name} is done: {fmt_size(size)} in {Path(j['path']).parent}."
    if state == "rendering":
        pct = f", about {min(99, int(100 * st[0] / j['est']))}%" if j.get("est") else ""
        return f"{name} is rendering in Media Encoder: {fmt_size(st[0])} written{pct}."
    if state == "queued":
        return f"{name} is queued in Media Encoder and has not started writing yet ({fmt_dur(time.time() - j['started'])} ago)."
    return f"{name}: no output file yet."


def list_presets(ctx, query: str | None = None) -> str:
    _, prep = _prepare(ctx)
    found = prep.get("presets", [])
    out = []
    for key in PRESETS:
        if key == "match_source":
            continue
        got = pick_preset(key, found)
        out.append(f"{PRESETS[key]['label']}: " + (got["name"] + (" (yours)" if got.get("user") else "") if got else "not found"))
    extra = [p["name"] for p in found if not query or query.lower() in p["name"].lower()]
    if query:
        return f"{len(extra)} presets match {query!r}: " + ", ".join(extra[:25]) + (" ..." if len(extra) > 25 else "")
    return f"{len(found)} export presets installed. Picked for: " + "; ".join(out)


# ================================================================ instant commands

_INOUT = r"(?P<inout> (?:from )?in to out| (?:from|between) (?:the )?in and out(?: points?)?| (?:just )?(?:the )?(?:marked|in/out) (?:range|part|section))?"
_AME = r"(?P<ame> (?:via|in|with|using|to|through) (?:adobe )?(?:media encoder|ame))?"
_THIS = r"(?: this| it| the sequence| the video| the timeline)?"
_VERB = r"(?:export|render|deliver)"


def _opts(inout, ame) -> dict:
    return {"scope": "inout" if inout else "auto", "mode": "ame" if ame else "auto"}


@command("export_youtube",
         rf"{_VERB}{_THIS}(?: (?:for|to|as|in|on))?(?: a)? youtube(?: (?P<res>1080p?|4k|2160p?|uhd|full hd|hd))?{_INOUT}{_AME}",
         rf"{_VERB}{_THIS}(?: (?:for|to|as|in))? (?P<res2>4k|1080p?|2160p?|uhd)(?: youtube)?{_INOUT}{_AME}",
         examples=["export for youtube", "export youtube 4k", "render this for youtube 1080p", "export to youtube in to out",
                   "export this in 4k"])
def export_youtube(ctx, res=None, res2=None, inout=None, ame=None):
    r = (res or res2 or "1080").lower()
    return run_export(ctx, "youtube_4k" if r.startswith(("4k", "2160", "uhd")) else "youtube_1080", **_opts(inout, ame))


@command("export_vertical",
         rf"{_VERB}{_THIS}(?: (?:for|to|as|in))?(?: a)?(?: youtube| instagram)? (?:shorts?|reels?|tik ?tok|vertical|9[:x]16|stories|portrait)(?: video)?{_INOUT}{_AME}",
         examples=["export for shorts", "export this for reels", "export for tiktok", "export vertical", "render for youtube shorts in to out"])
def export_vertical(ctx, inout=None, ame=None):
    return run_export(ctx, "vertical", **_opts(inout, ame))


@command("export_prores",
         rf"{_VERB}{_THIS}(?: (?:as|to|in|a|for))*(?: an?)? (?:(?P<flavor>pro ?res(?: 422)? ?(?:hq|lt)|pro ?res 4444|pro ?res(?: 422)?)|(?:a )?(?:prores )?master)(?: master| file)?{_INOUT}{_AME}",
         examples=["export prores master", "export as prores", "export a master", "render prores 4444", "export this as prores hq in to out"])
def export_prores(ctx, flavor=None, inout=None, ame=None):
    f = re.sub(r"\s+", " ", (flavor or "prores hq").lower().replace("pro res", "prores"))
    if f == "prores":       # "export as prores" means the usual master flavour
        f = "prores hq"
    key = canon_preset(f) or "prores_hq"
    return run_export(ctx, key, **_opts(inout, ame))


@command("export_audio",
         rf"(?:{_VERB}|bounce|save){_THIS}(?: the audio| the sound)?(?: (?:as|to|in|for))*(?: an?)? (?:(?P<fmt>wav|mp3)(?: file)?|audio(?: only| file)?|sound only){_INOUT}{_AME}",
         rf"{_VERB}{_THIS} (?:the )?(?:audio|sound){_INOUT}{_AME}",
         examples=["export audio only", "export as wav", "bounce the audio to wav", "export mp3", "export the audio in to out"])
def export_audio(ctx, fmt=None, inout=None, ame=None):
    return run_export(ctx, (fmt or "wav").lower(), **_opts(inout, ame))


@command("export_frame",
         rf"(?:export|save|grab|capture|take)(?: (?:a|the|this|current|one))?(?: still| frame| thumbnail)(?: frame| image)?(?: (?:as|to|in) (?P<fmt>png|jpe?g))?(?: (?:here|at the playhead|from the playhead))?(?: (?:at|from) (?P<at>{{num}}) (?:s|sec|secs|seconds?))?(?: (?:as|to|in) (?P<fmt2>png|jpe?g))?",
         examples=["grab a frame", "export this frame", "save a still", "export frame as jpg", "grab a still frame at 12 seconds"])
def export_frame(ctx, fmt=None, fmt2=None, at=None):
    return run_frame(ctx, fmt or fmt2 or "png", num(at))


@command("export_queue",
         rf"(?:queue|send|add){_THIS}(?: up)?(?: (?:to|in|into|for))? (?:adobe )?(?:media encoder|ame)",
         examples=["queue this in media encoder", "send it to media encoder", "add the sequence to media encoder"])
def export_queue(ctx):
    return run_export(ctx, "youtube_1080", mode="ame")


@command("export_check",
         r"(?:run )?(?:an? |the )?(?:export|pre-?export|preflight|pre-flight) (?:check|checks|sanity check|preflight|pre-flight)",
         examples=["run the export check", "export preflight", "pre-export check", "run an export sanity check"])
def export_check(ctx):
    return run_check(ctx)


@command("export_status",
         r"(?:export|render) status",
         r"(?:is|did) the (?:export|render)(?: done| finished| finish| complete(?:d)?)?",
         r"how(?:'s| is) the (?:export|render) (?:going|doing)",
         examples=["export status", "is the export done", "how's the export going", "did the render finish"])
def export_status_cmd(ctx):
    return run_status(ctx)


@command("export_presets_list",
         r"(?:list|show|what are)(?: me)?(?: my| the| all)? export (?:presets|options|settings)",
         examples=["list export presets", "show my export presets"])
def export_presets_list(ctx):
    return list_presets(ctx)


@command("export_default", rf"{_VERB}{_THIS}(?: now)?{_INOUT}{_AME}", priority=-5,
         examples=["export", "export this", "render the sequence", "export in to out"])
def export_default(ctx, inout=None, ame=None):
    return run_export(ctx, "youtube_1080", **_opts(inout, ame))


# ================================================================ tools for the AI

_PRESET_HELP = ("youtube_1080 | youtube_4k | vertical (Shorts/Reels/TikTok 1080x1920, another shape is copied and reframed first) | prores_hq | "
                "prores_422 | prores_lt | prores_4444 | wav | mp3 | match_source | the name of any installed preset | path to an .epr")


@tool("export_sequence",
      "Export the active Premiere sequence to a file in Videos/Nimbus/Exports after a pre-export check (offline media, "
      "empty range, gaps, vertical shape, disk space). Direct export waits and shows progress; Media Encoder queues it.",
      {"preset": _PRESET_HELP, "scope": "auto (in to out when marked, else whole) | all | inout",
       "mode": "auto (direct) | direct | ame (Adobe Media Encoder queue, keeps Premiere free)",
       "filename": "optional file name without folder", "folder": "optional output folder",
       "wait": "true to wait for a Media Encoder job to finish (default false)",
       "force": "true to export despite blockers such as offline media"},
      keywords=["render", "deliver", "youtube", "shorts", "reels", "prores", "wav", "media encoder", "master", "h264"])
def export_sequence(ctx, preset="youtube_1080", scope="auto", mode="auto", filename=None, folder=None, wait=False, force=False):
    return run_export(ctx, preset, scope, mode, filename, folder, _truthy(wait), _truthy(force))


@tool("export_check", "Check the sequence is ready to export (offline media, empty range, gaps, disk space) without exporting.",
      {"preset": _PRESET_HELP, "scope": "auto | all | inout"}, keywords=["preflight", "sanity", "ready", "offline media"])
def export_check_tool(ctx, preset="youtube_1080", scope="auto"):
    return run_check(ctx, preset, scope)


@tool("export_frame", "Save a still image (PNG or JPG) of the sequence at the playhead or at a time, into Videos/Nimbus/Frames.",
      {"format": "png | jpg", "seconds": "optional time in the sequence; default the playhead",
       "folder": "optional folder", "filename": "optional name"}, keywords=["still", "thumbnail", "grab", "screenshot"])
def export_frame_tool(ctx, format="png", seconds=None, folder=None, filename=None):
    return run_frame(ctx, format, seconds, folder, filename)


@tool("export_status", "How a Media Encoder or direct export Nimbus started is going (queued, rendering with size, done).",
      {"path": "optional output file path; default the latest export"}, keywords=["progress", "finished", "render queue"])
def export_status_tool(ctx, path=None):
    return run_status(ctx, path)


@tool("export_presets", "List the export presets installed in Premiere and which one each Nimbus export type will use.",
      {"query": "optional text to filter preset names"}, keywords=["epr", "codec", "preset list"])
def export_presets_tool(ctx, query=None):
    return list_presets(ctx, query)


def _truthy(v) -> bool:
    return v is True or str(v).strip().lower() in ("1", "true", "yes", "y", "on")
