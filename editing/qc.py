"""QC: a pre-export quality check for the active sequence, an issue list you can walk through, and optional markers.

What it checks (each one can be switched on its own with `checks`):
  offline     clips whose media file is missing or offline
  disabled    clips switched off (they will not be in the export)
  short       single-frame and two-frame clips (flash frames)
  gaps        black holes in the video, a start or end on black, dead air in the audio
  muted       tracks that are muted or switched off but still hold clips
  duplicates  the same footage used twice (including stacked copies of one clip)
  captions    no caption track / empty caption track / captions that stop early
  format      source frame rate or size that does not suit the sequence (judder, upscaling, wrong orientation)
  target      the sequence itself against an export target ("youtube", "tiktok", "4k", "1080x1920 30fps")
  black       black frames INSIDE the footage (ffmpeg blackdetect on exactly the ranges the timeline uses)
  clipping    audio that hits 0 dBFS (ffmpeg astats on the used ranges, 0.1 s windows)
  ending      music that stops dead: loud at the last 0.3 s, no fade-out

Speed: structure checks need two bridge calls (nimbusTimeline + nimbusQcScan) and no media reading. Format checks
read each source file once (parallel). black/clipping/ending run ffmpeg once per used range of each file, in
parallel, with a time budget; "quick" skips those three. Planning and judging are plain Python functions (tested
without Premiere); the only Premiere work is host/nimbus/qc.jsx.

Limits, said honestly: audio is measured on the SOURCE file, before any gain or keyframes you set in Premiere; black
frames are measured per clip, so a clip hidden under another layer is skipped but a semi-transparent overlay is not
understood; the caption check looks at structure, not at whether the words are right.
"""
from __future__ import annotations

import concurrent.futures
import hashlib
import os
import re
import statistics
import time
from dataclasses import dataclass, field

from .core import NeedsApproval, SkillError, command, tool

PREFIX = "QC: "                     # every marker we add starts with this, so we only ever remove our own
SEV = {"error": 2, "warning": 1, "info": 0}
ALL_CHECKS = ["offline", "disabled", "short", "gaps", "muted", "duplicates", "captions", "format", "target",
              "black", "clipping", "ending"]
QUICK_SKIPS = {"black", "clipping", "ending"}          # the ones that read media with ffmpeg
MEDIA_CHECKS = {"black", "clipping", "ending"}
STILL_EXT = (".jpg", ".jpeg", ".png", ".gif", ".tif", ".tiff", ".webp", ".psd", ".ai", ".svg", ".heic", ".bmp", ".exr")
AUDIO_EXT = (".mp3", ".m4a", ".wav", ".aac", ".flac", ".ogg", ".opus", ".wma", ".aif", ".aiff")
LABELS = {"offline": "offline media", "disabled": "disabled clip", "short": "very short clip", "gaps": "gap",
          "muted": "muted track", "duplicates": "duplicate clip", "captions": "captions", "format": "format mismatch",
          "target": "export target", "black": "black frames", "clipping": "clipped audio", "ending": "abrupt ending"}
SEQ_SCOPE = "sequence"
BLACK_MIN = 0.06                 # shortest black stretch ffmpeg reports (about 2 frames)
BLACK_WARN = 0.5                 # black this long is an error
EDGE_FADE = 1.0                  # black this short at a clip edge is probably a fade, so only info
CLIP_PEAK_DB = -0.1
CLIP_MIN_COUNT = 3               # samples at full scale in one window before it counts as clipping
WINDOW = 0.1                     # audio analysis window, seconds
MUSIC_MIN = 8.0                  # clips shorter than this are not judged for abrupt endings
MAX_ISSUES = 300
MARK_ASK = 40                    # marking more issues than this asks first
BUDGET_SECONDS = 300             # time allowed for the ffmpeg checks before the rest is skipped


# ================================================================ small helpers

def tc(seconds: float) -> str:
    """12.4 -> '0:12.4', 3725 -> '1:02:05'."""
    seconds = max(0.0, float(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{int(h)}:{int(m):02d}:{int(s):02d}"
    return f"{int(m)}:{s:04.1f}"


def plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def label(kind: str, index: int) -> str:
    return ("V" if kind == "video" else "A") + str(index + 1)


def is_still(path: str) -> bool:
    return str(path).lower().endswith(STILL_EXT)


def is_audio_file(path: str) -> bool:
    return str(path).lower().endswith(AUDIO_EXT)


def length_text(seconds: float, fps: float) -> str:
    frames = int(round(seconds * fps))
    if seconds < 1:
        return plural(frames, "frame")
    return f"{seconds:.1f} s"


@dataclass
class Issue:
    kind: str
    severity: str
    start: float
    end: float
    message: str
    track: str = ""
    clip: str = ""
    fix: str = ""
    extra: dict = field(default_factory=dict)

    def as_dict(self, fps: float = 30.0) -> dict:
        return {"id": f"{self.kind}:{self.track or '-'}:{int(round(self.start * fps))}", "kind": self.kind,
                "severity": self.severity, "start": round(self.start, 3), "end": round(self.end, 3),
                "time": tc(self.start), "track": self.track, "clip": self.clip, "message": self.message,
                "fix": self.fix, **({"detail": self.extra} if self.extra else {})}


def flatten(tl: dict, scan: dict | None = None) -> list[dict]:
    """Every clip as one flat dict: timeline facts + scan facts (offline, fade keys) + a label like V1."""
    facts = {}
    for row in (scan or {}).get("clips", []):
        facts[(row.get("kind"), row.get("t"), row.get("i"))] = row
    out = []
    for kind in ("video", "audio"):
        for t in tl.get("tracks", {}).get(kind, []):
            for pos, c in enumerate(t.get("clips", [])):
                i = c.get("index", pos)
                f = facts.get((kind, t["index"], i), {})
                path = c.get("mediaPath") or f.get("path") or ""
                out.append({"kind": kind, "t": t["index"], "i": i, "track": label(kind, t["index"]),
                            "name": c.get("name", ""), "start": float(c["start"]), "end": float(c["end"]),
                            "in": float(c.get("inPoint", 0) or 0), "out": float(c.get("outPoint", 0) or 0),
                            "speed": abs(float(c.get("speed", 1) or 1)) or 1.0, "enabled": c.get("enabled", True) is not False,
                            "path": path, "offline": bool(f.get("offline")), "nested": bool(f.get("nested")),
                            "nomedia": bool(f.get("noMedia")), "interp": f.get("interpFps"), "fade": f.get("fade"),
                            "muted": bool(t.get("muted")), "locked": bool(t.get("locked"))})
    return out


def source_range(c: dict) -> tuple[float, float]:
    """The part of the source file this clip plays: (in, out) in source seconds."""
    a, b = c["in"], c["out"]
    if b <= a:
        b = a + (c["end"] - c["start"]) * c["speed"]
    return a, b


def to_timeline(c: dict, a: float, b: float) -> tuple[float, float] | None:
    """A source-time stretch -> sequence time, clipped to what the clip shows. None when it is outside."""
    ia, ib = source_range(c)
    a, b = max(a, ia), min(b, ib)
    if b <= a:
        return None
    return c["start"] + (a - ia) / c["speed"], min(c["end"], c["start"] + (b - ia) / c["speed"])


def merge_ranges(ranges: list[tuple[float, float]]) -> list[tuple[float, float]]:
    out: list[list[float]] = []
    for a, b in sorted(ranges):
        if out and a <= out[-1][1] + 1e-6:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(a, b) for a, b in out]


def union(intervals: list[tuple[int, int]]) -> list[tuple[int, int]]:
    return [(int(a), int(b)) for a, b in merge_ranges([(a, b) for a, b in intervals])]


# ================================================================ structure checks (no media reading)

def check_offline(clips: list[dict]) -> list[Issue]:
    out = []
    for c in clips:
        if c["offline"] and not c["nested"]:
            out.append(Issue("offline", "error", c["start"], c["end"],
                             f"Offline media: '{c['name']}' on {c['track']} (file missing or not linked)",
                             c["track"], c["name"], "Right-click the clip in the Project panel, Link Media, then run QC again.",
                             {"path": c["path"]}))
    return out


def check_disabled(clips: list[dict]) -> list[Issue]:
    return [Issue("disabled", "warning", c["start"], c["end"],
                  f"Disabled clip '{c['name']}' on {c['track']}: it will not be in the export",
                  c["track"], c["name"], "Enable it (Shift+E) or delete it.") for c in clips if not c["enabled"]]


def check_short(clips: list[dict], fps: float) -> list[Issue]:
    out = []
    for c in clips:
        frames = int(round((c["end"] - c["start"]) * fps))
        if frames > 2:
            continue
        sev = "warning" if (frames == 2 or c["kind"] == "audio") else "error"
        word = "Single-frame clip" if frames <= 1 else "Two-frame clip"
        out.append(Issue("short", sev, c["start"], max(c["end"], c["start"] + 1 / fps),
                         f"{word}: '{c['name']}' on {c['track']} (a flash frame)", c["track"], c["name"],
                         "Delete it and close the gap, or trim it properly."))
    return out


def check_gaps(clips: list[dict], fps: float, audio_gap: float = 0.5) -> list[Issue]:
    """Video holes are black in the export. Audio holes under picture are dead air (only when at least `audio_gap` s)."""
    out: list[Issue] = []
    vid = [c for c in clips if c["kind"] == "video"]
    aud = [c for c in clips if c["kind"] == "audio"]
    f = lambda s: int(round(s * fps))  # noqa: E731
    if vid:
        live = union([(f(c["start"]), f(c["end"])) for c in vid if c["enabled"] and not c["muted"]])
        total = max(f(c["end"]) for c in clips)
        disabled = [c for c in vid if not c["enabled"]]
        holes, reach = [], 0
        for a, b in live:
            if a > reach:
                holes.append((reach, a))
            reach = max(reach, b)
        if reach < total:
            holes.append((reach, total))
        if not live:
            holes = [(0, total)]
        for a, b in holes:
            if b <= a:
                continue
            under = [c["name"] for c in disabled if f(c["start"]) < b and f(c["end"]) > a]
            note = f" (disabled clip '{under[0]}' is here)" if under else ""
            if a == 0 and live:
                out.append(Issue("gaps", "warning", 0, b / fps, f"The video starts on {length_text((b - a) / fps, fps)} of black{note}",
                                 "V", "", "Trim the start or add a clip."))
            elif b == total and a > 0 and live and b / fps - a / fps > 0:
                out.append(Issue("gaps", "warning", a / fps, b / fps,
                                 f"The video ends {length_text((b - a) / fps, fps)} before the audio ({tc(a / fps)}): the export ends on black{note}",
                                 "V", "", "Extend or add video, or trim the audio."))
            else:
                out.append(Issue("gaps", "error", a / fps, b / fps,
                                 f"Black gap of {length_text((b - a) / fps, fps)} on all video tracks{note}",
                                 "V", "", "Close the gap (ripple delete) or fill it with a clip."))
    live_a = [c for c in aud if c["enabled"] and not c["muted"]]
    if live_a and vid:
        cover = union([(f(c["start"]), f(c["end"])) for c in live_a])
        video_live = union([(f(c["start"]), f(c["end"])) for c in vid if c["enabled"] and not c["muted"]])
        reach = cover[0][1]
        holes = []
        for a, b in cover[1:]:
            if a > reach:
                holes.append((reach, a))
            reach = max(reach, b)
        for a, b in holes:
            if (b - a) / fps >= audio_gap and any(va < b and vb > a for va, vb in video_live):
                out.append(Issue("gaps", "warning", a / fps, b / fps,
                                 f"Dead air: no audio on any track for {length_text((b - a) / fps, fps)}", "A", "",
                                 "Add room tone or music, or close the gap."))
    return out


def check_muted(clips: list[dict]) -> list[Issue]:
    seen: dict[str, list[dict]] = {}
    for c in clips:
        if c["muted"]:
            seen.setdefault(c["track"], []).append(c)
    out = []
    for tr, cs in seen.items():
        what = "muted" if tr.startswith("A") else "switched off"
        out.append(Issue("muted", "warning", min(c["start"] for c in cs), max(c["end"] for c in cs),
                         f"{tr} is {what} but holds {plural(len(cs), 'clip')}: {'silent' if what == 'muted' else 'invisible'} in the export",
                         tr, cs[0]["name"], f"Turn {tr} back on, or delete its clips."))
    return out


def check_duplicates(clips: list[dict]) -> list[Issue]:
    """The same footage twice. Linked picture and sound are different kinds, so they never count against each other."""
    groups: dict[tuple, list[dict]] = {}
    for c in clips:
        if not c["path"] or c["nested"] or not c["enabled"] or is_still(c["path"]):
            continue
        if c["kind"] == "audio" and not is_audio_file(c["path"]):
            continue          # sound of a video file: the picture check covers it
        groups.setdefault((c["kind"], c["path"]), []).append(c)
    out = []
    for (kind, _path), cs in groups.items():
        cs.sort(key=lambda c: (c["start"], c["t"]))
        for j, b in enumerate(cs):
            for a in cs[:j]:
                (a0, a1), (b0, b1) = source_range(a), source_range(b)
                overlap = min(a1, b1) - max(a0, b0)
                shorter = min(a1 - a0, b1 - b0)
                if overlap < max(0.5, 0.6 * shorter):
                    continue
                stacked = abs(a["start"] - b["start"]) < 0.04 and abs(a["end"] - b["end"]) < 0.04 and a["t"] != b["t"]
                how = "stacked on top of the same clip" if stacked else f"already used at {tc(a['start'])} on {a['track']}"
                out.append(Issue("duplicates", "warning", b["start"], b["end"],
                                 f"Duplicate: '{b['name']}' on {b['track']} is {how}", b["track"], b["name"],
                                 "Remove the extra copy or use a different shot." if not stacked else "Delete the stacked copy.",
                                 {"first_use": a["start"]}))
                break      # one report per later clip
    return out


def check_captions(tl: dict, scan: dict | None, expect: bool | None, end: float) -> tuple[list[Issue], str]:
    """Returns (issues, note). expect: True = captions are wanted, None = only complain about a track that exists."""
    cap = (scan or {}).get("captions") or {}
    if not cap.get("supported"):
        return [], "captions not checked (this Premiere does not expose caption tracks)"
    tracks = cap.get("tracks", [])
    total = sum(t.get("count", 0) for t in tracks)
    out = []
    if not tracks:
        if expect:
            out.append(Issue("captions", "error", 0, end, "No caption track in this sequence, but captions are expected",
                             SEQ_SCOPE, "", "Create captions (Nimbus can transcribe and add them), then run QC again."))
        return out, ""
    if total == 0:
        out.append(Issue("captions", "error" if expect is not False else "warning", 0, end,
                         "The caption track is empty", SEQ_SCOPE, "", "Fill it with captions or delete the empty track."))
        return out, ""
    for t in tracks:
        if t.get("emptyText"):
            out.append(Issue("captions", "warning", max(0, t["firstStart"]), max(0, t["firstStart"]),
                             f"{plural(t['emptyText'], 'caption')} on caption track {t['index'] + 1} {'has' if t['emptyText'] == 1 else 'have'} no text",
                             f"C{t['index'] + 1}", "", "Delete the empty captions."))
    last = max(t.get("lastEnd", 0) for t in tracks)
    if end - last > 8:
        out.append(Issue("captions", "warning", last, end, f"Captions stop at {tc(last)} but the sequence runs to {tc(end)}",
                         SEQ_SCOPE, "", "Caption the rest, or ignore this if the end has no speech."))
    return out, ""


# ================================================================ export targets and formats

def parse_target(text: str | None) -> dict | None:
    """'youtube', 'tiktok', '4k', '1080p 30fps', '1920x1080', '4:5' -> {label, w, h, fps:[...] or None}. None for empty."""
    if not text or not str(text).strip():
        return None
    t = str(text).lower().strip()
    fps = None
    m = re.search(r"(\d+(?:\.\d+)?)\s*fps", t)
    if m:
        fps = [float(m.group(1))]
        t = t.replace(m.group(0), " ")
    w = h = 0
    name = t.strip()
    m = re.search(r"(\d{3,4})\s*[x×]\s*(\d{3,4})", t)
    if m:
        w, h = int(m.group(1)), int(m.group(2))
    elif re.search(r"tiktok|reels?|shorts|stories|story|vertical|9:16|9 by 16", t):
        w, h = 1080, 1920
    elif re.search(r"4k|uhd|2160", t):
        w, h = 3840, 2160
    elif re.search(r"square|instagram feed|1:1", t):
        w, h = 1080, 1080
    elif re.search(r"portrait|4:5", t):
        w, h = 1080, 1350
    elif re.search(r"broadcast|pal|ntsc", t):
        w, h = 1920, 1080
        fps = fps or ([25.0] if "pal" in t else [29.97] if "ntsc" in t else [25.0, 29.97])
    elif re.search(r"1440", t):
        w, h = 2560, 1440
    elif re.search(r"720", t):
        w, h = 1280, 720
    elif re.search(r"1080|full ?hd|youtube|vimeo|facebook|linkedin|twitter|web|hd", t):
        w, h = 1920, 1080
    elif re.search(r"cinema|dci|film", t):
        w, h = 2048, 1080
        fps = fps or [24.0]
    if not w:
        raise SkillError(f"I do not know the export target {text!r}; try youtube, tiktok, reels, 4k, 1080p, 720p, square, "
                         "broadcast, or a size like 1920x1080")
    return {"label": name or f"{w}x{h}", "w": w, "h": h, "fps": fps}


def fps_equal(a: float, b: float) -> bool:
    return abs(a - b) <= 0.002 * max(a, b)           # 23.976 vs 24, 29.97 vs 30 are the same grid for our purposes


def fps_ok(src: float, seq: float) -> bool:
    """Same rate, or the source is a whole multiple (60 into 30 just drops frames evenly)."""
    if fps_equal(src, seq):
        return True
    r = src / seq
    return r > 1.5 and abs(r - round(r)) < 0.02


def check_target(tl: dict, target: dict | None, end: float) -> list[Issue]:
    if not target:
        return []
    w, h, fps = int(tl.get("width") or 0), int(tl.get("height") or 0), float(tl.get("fps") or 0)
    out = []
    tname = target["label"]
    if w and h:
        if abs(w / h - target["w"] / target["h"]) > 0.02:
            out.append(Issue("target", "error", 0, end,
                             f"The sequence is {w}x{h} but {tname} needs {target['w']}x{target['h']} (different shape)",
                             SEQ_SCOPE, "", "Make a new sequence at the target size (Auto Reframe), or change the sequence settings."))
        elif h < target["h"] * 0.95:
            out.append(Issue("target", "warning", 0, end,
                             f"The sequence is {w}x{h}, smaller than {tname} ({target['w']}x{target['h']}): the export would be upscaled and soft",
                             SEQ_SCOPE, "", "Raise the sequence size, or export at the sequence size."))
        elif h > target["h"] * 1.05:
            out.append(Issue("target", "info", 0, end, f"The sequence is {w}x{h}: it will be scaled down to {target['w']}x{target['h']} for {tname}",
                             SEQ_SCOPE, "", "Set the export size to match."))
    if target.get("fps") and fps and not any(fps_equal(fps, f) for f in target["fps"]):
        want = " or ".join(f"{f:g}" for f in target["fps"])
        out.append(Issue("target", "warning", 0, end, f"The sequence runs at {fps:g} fps but {tname} wants {want} fps",
                         SEQ_SCOPE, "", "Change the sequence frame rate or the export frame rate."))
    return out


def check_formats(tl: dict, clips: list[dict], probes: dict, target: dict | None) -> list[Issue]:
    """Source frame rate and size against the sequence (and the export target when given). One issue per file."""
    seq_fps = float(tl.get("fps") or 0)
    sw, sh = int(tl.get("width") or 0), int(tl.get("height") or 0)
    rw, rh = (target["w"], target["h"]) if target else (sw, sh)
    by_path: dict[str, list[dict]] = {}
    for c in clips:
        if c["kind"] == "video" and c["path"] and c["enabled"] and not c["offline"] and not c["nested"] and not is_still(c["path"]):
            by_path.setdefault(c["path"], []).append(c)
    out = []
    for path, cs in by_path.items():
        info = probes.get(path)
        if not info or not info.get("has_video"):
            continue
        first = min(cs, key=lambda c: c["start"])
        where = f" (used {len(cs)} times)" if len(cs) > 1 else ""
        sfps = float(first["interp"] or info.get("fps") or 0)
        if seq_fps and sfps and not fps_ok(sfps, seq_fps):
            judder = "will judder (frames repeat or drop unevenly)" if sfps < seq_fps else "needs frame blending or drops frames unevenly"
            out.append(Issue("format", "warning", first["start"], first["end"],
                             f"'{first['name']}' is {sfps:g} fps in a {seq_fps:g} fps sequence: it {judder}{where}",
                             first["track"], first["name"], "Use matching footage, or conform the sequence frame rate."))
        w, h = int(info.get("width") or 0), int(info.get("height") or 0)
        if w and h and sw and sh:
            if (w >= h) != (sw >= sh) and abs(w / h - 1) > 0.05 and abs(sw / sh - 1) > 0.05:
                out.append(Issue("format", "info", first["start"], first["end"],
                                 f"'{first['name']}' is {w}x{h} ({'vertical' if h > w else 'horizontal'}) in a {sw}x{sh} sequence: it will have bars unless it is reframed{where}",
                                 first["track"], first["name"], "Scale or reframe it (Auto Reframe)."))
            elif rh and h < rh * 0.75:
                out.append(Issue("format", "warning", first["start"], first["end"],
                                 f"'{first['name']}' is only {w}x{h} in a {rw}x{rh} {'export' if target else 'sequence'}: it will be upscaled and look soft{where}",
                                 first["track"], first["name"], "Use higher-resolution footage, or keep it small on screen."))
    return out


# ================================================================ media checks: pure parsing and judging

def parse_blackdetect(stderr: str, base: float = 0.0) -> list[tuple[float, float]]:
    """ffmpeg blackdetect lines -> [(start, end)] in source seconds (base = where the analysed range started)."""
    out = []
    for m in re.finditer(r"black_start:([\d.]+)\s+black_end:([\d.]+)", stderr or ""):
        out.append((base + float(m.group(1)), base + float(m.group(2))))
    return out


def parse_audio_windows(stdout: str, base: float = 0.0) -> list[dict]:
    """ametadata print output -> [{t, peak, rms, count}] (t in source seconds). Silence reads as -inf."""
    rows, cur = [], None
    for line in (stdout or "").splitlines():
        m = re.match(r"frame:\d+\s+pts:\S+\s+pts_time:([\d.]+)", line)
        if m:
            cur = {"t": base + float(m.group(1)), "peak": None, "rms": None, "count": None}
            rows.append(cur)
            continue
        if cur is None or "=" not in line:
            continue
        key, _, val = line.strip().partition("=")
        try:
            v = float(val)
        except ValueError:
            continue
        if key.endswith("Overall.Peak_level"):
            cur["peak"] = v
        elif key.endswith("Overall.RMS_level"):
            cur["rms"] = v
        elif key.endswith("Overall.Peak_count"):
            cur["count"] = v
    return [r for r in rows if r["peak"] is not None]


def judge_black(c: dict, intervals: list[tuple[float, float]], fps: float, covered=lambda ts, te, c: False) -> list[Issue]:
    """Black stretches (source seconds) inside one clip -> issues. `covered` says a higher layer hides the stretch."""
    shown = []
    for a, b in intervals:
        r = to_timeline(c, a, b)
        if r and r[1] - r[0] >= BLACK_MIN and not covered(r[0], r[1], c):
            shown.append(r)
    out = []
    dur = c["end"] - c["start"]
    for ts, te in merge_ranges(shown):
        length = te - ts
        whole = length >= 0.9 * dur
        edge = (ts - c["start"] <= 0.1 or c["end"] - te <= 0.1) and length <= EDGE_FADE
        if whole:
            sev, msg = "error", f"'{c['name']}' on {c['track']} is black for its whole length ({length_text(length, fps)})"
        elif edge:
            sev, msg = "info", f"Black for {length_text(length, fps)} at the {'start' if ts - c['start'] <= 0.1 else 'end'} of '{c['name']}' on {c['track']} (a fade, or a bad cut?)"
        else:
            sev = "error" if length >= BLACK_WARN else "warning"
            msg = f"Black frames for {length_text(length, fps)} inside '{c['name']}' on {c['track']}"
        out.append(Issue("black", sev, ts, te, msg, c["track"], c["name"],
                         "Trim it out, or cut to other footage." if not whole else "Replace the clip or check the source file."))
    return out


def judge_audio(c: dict, windows: list[dict], fps: float, music: bool, next_adjacent: bool) -> list[Issue]:
    """Clipping and abrupt endings for one audio clip from its 0.1 s windows (source time)."""
    ia, ib = source_range(c)
    ws = [w for w in windows if ia - 1e-6 <= w["t"] < ib]
    out = []
    flagged = [w for w in ws if w["peak"] >= CLIP_PEAK_DB and (w["count"] is None or w["count"] >= CLIP_MIN_COUNT)]
    if flagged:
        spans, cur = [], [flagged[0]["t"], flagged[0]["t"] + WINDOW]
        for w in flagged[1:]:
            if w["t"] - cur[1] <= WINDOW + 1e-6:
                cur[1] = w["t"] + WINDOW
            else:
                spans.append(tuple(cur))
                cur = [w["t"], w["t"] + WINDOW]
        spans.append(tuple(cur))
        placed = [r for r in (to_timeline(c, a, b) for a, b in spans) if r]
        if placed:
            secs = sum(b - a for a, b in placed)
            sev = "error" if secs >= 0.5 or len(placed) >= 5 else "warning"
            peak = max(w["peak"] for w in flagged)
            out.append(Issue("clipping", sev, placed[0][0], placed[-1][1],
                             f"Clipped audio in '{c['name']}' on {c['track']}: hits 0 dB {plural(len(placed), 'time')} ({secs:.1f} s in all, peak {peak:.1f} dB, measured on the source file)",
                             c["track"], c["name"], "Lower the clip gain, or use a cleaner take.",
                             {"spans": [(round(a, 2), round(b, 2)) for a, b in placed[:20]]}))
    length = c["end"] - c["start"]
    if music and length >= MUSIC_MIN and not next_adjacent and len(ws) >= 6:
        fade = c.get("fade")
        faded = bool(fade and fade.get("max", 0) > 0 and fade.get("last", 1) <= 0.3 * fade["max"])
        levels = [w["rms"] for w in ws if w["rms"] is not None and w["rms"] > -90]
        tail = [w["rms"] for w in ws[-3:] if w["rms"] is not None]
        if levels and len(tail) == 3 and not faded:
            tail_db = statistics.mean(max(v, -90) for v in tail)
            body_db = statistics.median(levels)
            if tail_db > -28 and tail_db >= body_db - 6:
                out.append(Issue("ending", "warning", max(c["start"], c["end"] - 0.3), c["end"],
                                 f"'{c['name']}' on {c['track']} ends abruptly at {tc(c['end'])}: still at {tail_db:.0f} dB with no fade-out",
                                 c["track"], c["name"], "Add a fade-out (Constant Power) or end it on a musical stop."))
    return out


# ================================================================ running ffmpeg (replaceable in tests)

def run_blackdetect(path: str, a: float, b: float, stopped=None) -> list[tuple[float, float]]:
    import video
    r = video._run([video.ffmpeg_path(), "-hide_banner", "-nostdin", "-ss", f"{a:.3f}", "-t", f"{b - a:.3f}", "-i", path, "-an",
                    "-vf", f"scale=160:-2,blackdetect=d={BLACK_MIN}:pix_th=0.10:pic_th=0.98", "-f", "null", "-"],
                   timeout=1800, stopped=stopped)
    if r.returncode != 0 and "black_start" not in r.stderr:
        raise video.VideoError(f"could not read {os.path.basename(path)}")
    return parse_blackdetect(r.stderr, a)


def run_audio_windows(path: str, a: float, b: float, stopped=None) -> list[dict]:
    import video
    n = int(44100 * WINDOW)
    af = (f"aresample=44100,asetnsamples=n={n}:p=0,astats=metadata=1:reset=1:measure_perchannel=none:"
          "measure_overall=Peak_level+RMS_level+Peak_count,ametadata=mode=print:file=-")
    r = video._run([video.ffmpeg_path(), "-hide_banner", "-nostdin", "-ss", f"{a:.3f}", "-t", f"{b - a:.3f}", "-i", path, "-vn",
                    "-af", af, "-f", "null", "-"], timeout=1800, stopped=stopped)
    rows = parse_audio_windows(r.stdout if isinstance(r.stdout, str) else "", a)
    if not rows and r.returncode != 0:
        raise video.VideoError(f"could not read {os.path.basename(path)}")
    return rows


def probe_media(path: str, stopped=None) -> dict:
    import video
    return video.probe(path, stopped=stopped)


def _pool(jobs: list, fn, ctx, what: str, deadline: float) -> tuple[dict, list]:
    """Run fn(job) for every job in parallel until the deadline. Returns ({job: result}, [(job, why not)])."""
    results, failed = {}, []
    if not jobs:
        return results, failed
    workers = max(1, min(4, os.cpu_count() or 2, len(jobs)))
    done = 0
    ex = concurrent.futures.ThreadPoolExecutor(max_workers=workers)
    futs = {ex.submit(fn, j): j for j in jobs}
    try:
        for f in concurrent.futures.as_completed(futs, timeout=max(1.0, deadline - time.time())):
            j = futs[f]
            try:
                results[j] = f.result()
            except Exception as e:  # noqa: BLE001 - one unreadable file must not sink the whole check
                failed.append((j, str(e) or type(e).__name__))
            done += 1
            ctx.progress(f"{what} {done} of {len(jobs)}")
            if ctx.stopped():
                raise SkillError("stopped")
    except concurrent.futures.TimeoutError:
        for f, j in futs.items():
            if not f.done():
                failed.append((j, "ran out of time"))
    finally:
        ex.shutdown(wait=False, cancel_futures=True)      # never wait on a slow file past the deadline
    return results, failed


# ================================================================ the scan

def timeline_signature(tl: dict) -> str:
    """Same sequence, same clips in the same places (playhead and selection do not count)."""
    h = hashlib.sha1()
    h.update(f"{tl.get('id')}|{tl.get('name')}|{tl.get('fps')}|{tl.get('width')}x{tl.get('height')}".encode())
    for kind in ("video", "audio"):
        for t in tl.get("tracks", {}).get(kind, []):
            h.update(f"|{kind}{t['index']}:{int(bool(t.get('muted')))}".encode())
            for c in t.get("clips", []):
                h.update(f"|{c.get('name')},{c['start']:.3f},{c['end']:.3f},{c.get('inPoint', 0):.3f},{int(c.get('enabled', True) is not False)}".encode())
    return h.hexdigest()


def parse_checks(v) -> list[str]:
    """None/'all' -> everything; 'black, audio' -> ['black', 'clipping', 'ending']. Raises on unknown names."""
    if v in (None, "", "all", []):
        return list(ALL_CHECKS)
    items = [x for x in re.split(r"[,\s]+", v.lower()) if x] if isinstance(v, str) else [str(x).lower() for x in v]
    alias = {"audio": ["clipping", "ending"], "sound": ["clipping", "ending"], "music": ["ending"], "clipped": ["clipping"],
             "gap": ["gaps"], "caption": ["captions"], "subtitles": ["captions"], "media": ["offline"], "missing": ["offline"],
             "formats": ["format"], "resolution": ["format"], "framerate": ["format"], "fps": ["format"], "flash": ["short"],
             "duplicate": ["duplicates"], "dupes": ["duplicates"], "blackframes": ["black"], "export": ["target"]}
    out = []
    for x in items:
        for y in alias.get(x, [x]):
            if y not in ALL_CHECKS:
                raise SkillError(f"unknown check {x!r}; choose from {', '.join(ALL_CHECKS)}")
            if y not in out:
                out.append(y)
    return out


def plan_media_jobs(clips: list[dict], kind: str, music_only: bool = False) -> list[tuple[str, float, float]]:
    """(path, start, end) per file: the merged source ranges the timeline really uses."""
    per: dict[str, list[tuple[float, float]]] = {}
    for c in clips:
        if c["kind"] != kind or not c["path"] or c["offline"] or c["nested"] or not c["enabled"] or c["muted"]:
            continue
        if kind == "video" and is_still(c["path"]):
            continue
        if c["end"] - c["start"] < 0.1:
            continue
        per.setdefault(c["path"], []).append(source_range(c))
    return [(p, a, b) for p, rs in per.items() for a, b in merge_ranges(rs)]


def covered_above(clips: list[dict]):
    """A function(ts, te, clip): True when an enabled clip on a higher video track fully hides that stretch."""
    vids = [c for c in clips if c["kind"] == "video" and c["enabled"] and not c["muted"]]

    def covered(ts, te, c):
        return any(o["t"] > c["t"] and o["start"] <= ts + 1e-6 and o["end"] >= te - 1e-6 for o in vids)
    return covered


def analyze(ctx, clips: list[dict], fps: float, want: set, budget: float = BUDGET_SECONDS) -> tuple[list[Issue], list[str], list[str]]:
    """The ffmpeg checks. Returns (issues, checked names, notes about what could not be read)."""
    issues: list[Issue] = []
    notes: list[str] = []
    checked: list[str] = []
    deadline = time.time() + budget
    if "black" in want:
        jobs = plan_media_jobs(clips, "video")
        res, failed = _pool(jobs, lambda j: run_blackdetect(j[0], j[1], j[2], ctx.stopped), ctx, "Checking footage for black frames", deadline)
        covered = covered_above(clips)
        for c in clips:
            if c["kind"] != "video" or not c["path"]:
                continue
            ia, ib = source_range(c)
            ivs = [(a, b) for (p, s, e), found in res.items() if p == c["path"] and s - 1e-6 <= ia and e + 1e-6 >= ib for a, b in found]
            issues += judge_black(c, ivs, fps, covered)
        checked.append("black frames")
        if failed:
            notes.append(f"black frames: could not check {plural(len(failed), 'range')} ({failed[0][1]})")
    if want & {"clipping", "ending"}:
        jobs = plan_media_jobs(clips, "audio")
        res, failed = _pool(jobs, lambda j: run_audio_windows(j[0], j[1], j[2], ctx.stopped), ctx, "Listening to audio", deadline)
        video_paths = {c["path"] for c in clips if c["kind"] == "video" and c["path"]}
        for c in clips:
            if c["kind"] != "audio" or not c["path"]:
                continue
            ia, ib = source_range(c)
            ws = [w for (p, s, e), rows in res.items() if p == c["path"] and s - 1e-6 <= ia and e + 1e-6 >= ib for w in rows]
            if not ws:
                continue
            music = is_audio_file(c["path"]) or c["path"] not in video_paths
            nxt = any(o["kind"] == "audio" and o["t"] == c["t"] and 0 <= o["start"] - c["end"] < 0.1 for o in clips)
            for iss in judge_audio(c, ws, fps, music, nxt):
                if iss.kind in want:
                    issues.append(iss)
        checked += [n for n, k in (("clipped audio", "clipping"), ("abrupt endings", "ending")) if k in want]
        if failed:
            notes.append(f"audio: could not check {plural(len(failed), 'range')} ({failed[0][1]})")
    return issues, checked, notes


def merge_linked(issues: list[Issue], fps: float) -> list[Issue]:
    """Picture and sound of one linked clip give one issue: 'V1+A1'."""
    out: list[Issue] = []
    seen: dict[tuple, Issue] = {}
    for i in issues:
        if i.kind in ("short", "disabled"):
            key = (i.kind, i.clip, int(round(i.start * fps)), int(round(i.end * fps)))
            if key in seen:
                first = seen[key]
                first.track += "+" + i.track
                first.message = re.sub(r" on (\S+)", lambda m: f" on {first.track}", first.message, count=1)
                if SEV[i.severity] > SEV[first.severity]:
                    first.severity = i.severity
                continue
            seen[key] = i
        out.append(i)
    return out


def scan(ctx, checks=None, target=None, expect_captions=None, quick=False) -> dict:
    """Run QC. Returns the report: {issues (sorted), checked, notes, counts, signature, fps, sequence}."""
    want = parse_checks(checks)
    if quick:
        want = [c for c in want if c not in QUICK_SKIPS]
    tspec = parse_target(target) if isinstance(target, str) or target is None else target
    tl = ctx.timeline()
    fps = float(tl.get("fps") or 30)
    r = ctx.pp("nimbusQcScan", {"minAudioSeconds": MUSIC_MIN}, timeout=60)
    clips = flatten(tl, r)
    if not clips:
        raise SkillError("the sequence is empty: nothing to check")
    end = max(c["end"] for c in clips)
    issues: list[Issue] = []
    checked: list[str] = []
    notes: list[str] = []
    if "offline" in want:
        issues += check_offline(clips); checked.append("offline media")
    if "disabled" in want:
        issues += check_disabled(clips); checked.append("disabled clips")
    if "short" in want:
        issues += check_short(clips, fps); checked.append("flash frames")
    if "gaps" in want:
        issues += check_gaps(clips, fps); checked.append("gaps")
    if "muted" in want:
        issues += check_muted(clips); checked.append("muted tracks")
    if "duplicates" in want:
        issues += check_duplicates(clips); checked.append("duplicates")
    if "captions" in want:
        iss, note = check_captions(tl, r, expect_captions, end)
        issues += iss
        notes += [note] if note else []
        if not note:
            checked.append("captions")
    if "target" in want and tspec:
        issues += check_target(tl, tspec, end); checked.append(f"export target ({tspec['label']})")
    if "format" in want:
        paths = sorted({c["path"] for c in clips if c["kind"] == "video" and c["path"] and not c["offline"] and not c["nested"] and not is_still(c["path"])})
        probes, failed = _pool(paths, lambda p: probe_media(p, ctx.stopped), ctx, "Reading source files", time.time() + 120)
        issues += check_formats(tl, clips, probes, tspec)
        checked.append("frame rates and sizes")
        if failed:
            notes.append(f"formats: could not read {plural(len(failed), 'file')}")
    media = set(want) & MEDIA_CHECKS
    if media:
        iss, done, more = analyze(ctx, clips, fps, media)
        issues += iss
        checked += done
        notes += more
    issues = merge_linked(issues, fps)
    issues.sort(key=lambda i: (i.start, -SEV[i.severity], i.kind))
    rows = [i.as_dict(fps) for i in issues]
    counts = {s: sum(1 for i in issues if i.severity == s) for s in SEV}
    report = {"sequence": tl.get("name", ""), "signature": timeline_signature(tl), "fps": fps, "issues": rows,
              "counts": counts, "checked": checked, "notes": notes, "quick": bool(quick), "when": time.time(),
              "target": tspec["label"] if tspec else ""}
    _REPORTS[str(tl.get("id") or tl.get("name"))] = report
    return report


_REPORTS: dict[str, dict] = {}       # the last report per sequence, for "next issue", "list the issues" and markers


def last_report(ctx, rescan: bool = True) -> tuple[dict, bool]:
    """(report, fresh): the stored report when the timeline still matches it, else a quick re-scan."""
    tl = ctx.timeline()
    rep = _REPORTS.get(str(tl.get("id") or tl.get("name")))
    if rep and rep["signature"] == timeline_signature(tl):
        return rep, False
    if not rescan:
        raise SkillError("the timeline changed since the last QC: run QC again")
    return scan(ctx, quick=True), True


# ================================================================ reporting

def verdict(counts: dict) -> str:
    e, w = counts["error"], counts["warning"]
    if not e and not w:
        return "clean"
    return " and ".join(x for x in (plural(e, "error") if e else "", plural(w, "warning") if w else "") if x)


def summarize(rep: dict, limit: int = 6, min_severity: str = "warning") -> str:
    counts = rep["counts"]
    shown = [i for i in rep["issues"] if SEV[i["severity"]] >= SEV[min_severity]]
    kind = "Quick QC" if rep.get("quick") else "QC"
    head = f"{kind}: {verdict(counts)}"
    if counts["info"]:
        head += f" (+{counts['info']} for your information)"
    head += f". Checked {', '.join(rep['checked'])}." if rep["checked"] else "."
    if not shown:
        extra = (" Not checked: " + "; ".join(rep["notes"]) + ".") if rep["notes"] else ""
        return head.replace("QC: clean", "QC: no problems found") + extra + (" Run the full check for black frames and audio." if rep.get("quick") else "")
    worst = sorted(shown, key=lambda i: (-SEV[i["severity"]], i["start"]))[:limit]
    lines = [f"{n}. {i['time']} {i['severity']}: {i['message']}" for n, i in enumerate(worst, 1)]
    more = len(shown) - len(worst)
    tail = (f" +{more} more." if more > 0 else "") + " Say 'next issue' to step through them or 'mark the issues' to drop markers."
    extra = (" Not checked: " + "; ".join(rep["notes"]) + ".") if rep["notes"] else ""
    return head + " " + " ".join(lines) + tail + extra


def tool_result(rep: dict, limit: int = 60) -> dict:
    keep = ("id", "kind", "severity", "time", "start", "end", "track", "clip", "message", "fix")
    rows = [{k: i[k] for k in keep} for i in rep["issues"][:limit]]
    return {"summary": summarize(rep), "counts": rep["counts"], "checked": rep["checked"], "notes": rep["notes"],
            "issues": rows, "truncated": max(0, len(rep["issues"]) - limit),
            "limits": "audio is measured on the source file, before gain set in Premiere"}


# ================================================================ run, list, goto, mark

def run_qc(ctx, checks=None, target=None, expect_captions=None, quick=False, mark=False) -> dict:
    rep = scan(ctx, checks, target, expect_captions, quick)
    out = tool_result(rep)
    if mark:
        out["markers"] = mark_issues(ctx, rep)
    return out


def _issue_text(i: dict, n: int, total: int) -> str:
    return f"Issue {n} of {total} at {i['time']}: {i['severity']}, {i['message']}"


def go_to_issue(ctx, direction: str = "next", min_severity: str = "warning") -> str:
    rep, fresh = last_report(ctx)
    fps = rep["fps"]
    pool = [i for i in rep["issues"] if SEV[i["severity"]] >= SEV.get(min_severity, 1)]
    if not pool:
        return "No issues to go to: " + summarize(rep)
    ph = float(ctx.timeline().get("playhead", 0))
    half = 0.5 / fps
    d = str(direction).lower()
    if d in ("first", "start"):
        hit, pos = pool[0], 0
    elif d in ("last", "end"):
        hit, pos = pool[-1], len(pool) - 1
    elif d.startswith("prev") or d in ("back", "earlier"):
        before = [k for k, i in enumerate(pool) if i["start"] < ph - half]
        if not before:
            return f"No issue before here ({plural(len(pool), 'issue')} in all; the first is at {pool[0]['time']})."
        pos = before[-1]
        hit = pool[pos]
    else:
        after = [k for k, i in enumerate(pool) if i["start"] > ph + half]
        if not after:
            return f"No issue after here: that was the last of {plural(len(pool), 'issue')} (the first is at {pool[0]['time']})."
        pos = after[0]
        hit = pool[pos]
    secs = round(hit["start"] * fps) / fps
    r = ctx.pp("setPlayheadPosition", {"seconds": secs})
    got = float(r.get("seconds", secs)) if isinstance(r, dict) else secs
    if abs(got - secs) > 1.5 / fps:
        raise SkillError("Premiere did not move the playhead to the issue")
    ctx.timeline()["playhead"] = got
    note = " (re-checked the structure first: the timeline had changed)" if fresh else ""
    return _issue_text(hit, pos + 1, len(pool)) + (f". Fix: {hit['fix']}" if hit.get("fix") else "") + note


def list_issues(ctx, severity: str = "warning", kind: str | None = None, limit: int = 12) -> dict:
    rep, fresh = last_report(ctx)
    pool = [i for i in rep["issues"] if SEV[i["severity"]] >= SEV.get(str(severity).lower(), 1) and (not kind or i["kind"] == kind)]
    keep = ("id", "kind", "severity", "time", "track", "clip", "message", "fix")
    return {"count": len(pool), "counts": rep["counts"], "rechecked": fresh,
            "issues": [{k: i[k] for k in keep} for i in pool[:limit]],
            "summary": summarize(rep, limit=limit)}


def mark_issues(ctx, rep: dict | None = None, min_severity: str = "warning") -> str:
    """Put a marker on every issue (red errors, orange warnings), replacing our own earlier QC markers."""
    rep = rep or last_report(ctx)[0]
    fps = rep["fps"]
    pool = [i for i in rep["issues"] if SEV[i["severity"]] >= SEV.get(min_severity, 1)]
    if not pool:
        return clear_markers(ctx, quiet=True) or "No issues to mark."
    if len(pool) > MARK_ASK and not ctx.approved:
        raise NeedsApproval(f"Add {len(pool)} QC markers to the timeline (replacing earlier QC markers)?",
                            [f"{plural(sum(1 for i in pool if i['severity'] == 'error'), 'error')} in red, the rest in orange"])
    items = []
    for i in pool:
        dur = i["end"] - i["start"]
        items.append({"time": round(i["start"] * fps) / fps, "name": f"{PREFIX}{LABELS.get(i['kind'], i['kind'])}",
                      "comment": i["message"], "color": 1 if i["severity"] == "error" else 3,
                      "duration": dur if 1 / fps < dur <= 600 else 0})
    with ctx.group("QC markers"):
        r = ctx.change("nimbusQcMark", {"prefix": PREFIX, "replace": True, "markers": items},
                       undo_steps=len(items) + 1, timeout=60)
    if not r.get("verified"):
        raise SkillError(f"Only {r.get('added', 0)} of {len(items)} QC markers were placed correctly; check the markers panel")
    replaced = f", replacing {r['removed']} old QC markers" if r.get("removed") else ""
    return f"Marked {plural(len(items), 'issue')} ({plural(sum(1 for i in pool if i['severity'] == 'error'), 'error')} red, " \
           f"the rest orange){replaced}."


def clear_markers(ctx, quiet: bool = False) -> str:
    with ctx.group("Clear QC markers"):
        r = ctx.change("nimbusQcMark", {"prefix": PREFIX, "replace": True, "markers": []}, undo_steps=1)
    if not r.get("verified"):
        raise SkillError("Premiere did not remove all the QC markers")
    if quiet and not r.get("removed"):
        return ""
    return f"Removed {plural(r.get('removed', 0), 'QC marker')}." if r.get("removed") else "There were no QC markers."


# ================================================================ commands (instant, no AI)

_TARGET_RX = (r"youtube|vimeo|tiktok|reels|instagram reels|instagram feed|shorts|youtube shorts|stories|4k|uhd|1080p|720p|"
              r"full hd|square|vertical|portrait|broadcast|cinema|web|facebook|linkedin|twitter")
_QC_WORD = r"(?:qc|q c|quality control|quality check|preflight|pre-flight)"


@command("qc_run",
         rf"(?:run |do |start )?(?:a |an )?(?:full )?{_QC_WORD}(?: on| of)?(?: the| this| my)?(?: timeline| sequence| edit)?",
         r"(?:check|scan|inspect) (?:the |this |my )?(?:timeline|sequence|edit) for (?:any )?(?:problems|issues|errors|mistakes)",
         r"(?:check|scan) (?:the |this |my )?(?:timeline|sequence|edit) before (?:i )?(?:export|exporting|render|rendering)",
         r"is (?:the |this |my )?(?:timeline|sequence|edit) ready (?:to|for) (?:export|exporting|render|delivery)",
         r"(?:is there |are there |anything )(?:anything )?wrong with (?:the |this |my )?(?:timeline|sequence|edit)",
         r"(?:find|show me) (?:any )?(?:problems|issues|mistakes) (?:in|with) (?:the |this |my )?(?:timeline|sequence|edit)",
         examples=["run qc", "qc the timeline", "check the timeline for problems", "check the timeline before export",
                   "is the timeline ready to export", "run a quality check"])
def qc_run(ctx):
    return summarize(scan(ctx, expect_captions=None))


@command("qc_quick",
         rf"(?:run )?(?:a )?quick {_QC_WORD}(?: on| of)?(?: the| this| my)?(?: timeline| sequence| edit)?",
         r"(?:run )?(?:a )?quick (?:check|scan)(?: of| on)?(?: the| this| my)?(?: timeline| sequence| edit)?(?: for problems)?",
         examples=["quick qc", "run a quick qc", "quick check of the timeline"])
def qc_quick(ctx):
    return summarize(scan(ctx, quick=True))


@command("qc_target",
         rf"(?:run )?{_QC_WORD} for (?:an? )?(?P<target>{_TARGET_RX})(?: export| upload)?",
         rf"check (?:the |this |my )?(?:timeline|sequence|edit) for (?:an? )?(?P<target>{_TARGET_RX})(?: export| upload)?",
         rf"is (?:the |this |my )?(?:timeline|sequence|edit) ready for (?P<target>{_TARGET_RX})",
         examples=["qc for youtube", "run qc for tiktok", "check the timeline for 4k", "is the timeline ready for instagram reels"])
def qc_target(ctx, target):
    return summarize(scan(ctx, target=target))


@command("qc_captions",
         r"(?:check|verify|qc) (?:the |my )?captions(?: before export)?",
         r"(?:are|is) (?:the |my )?captions? (?:missing|empty|done|there)",
         r"do (?:i|we) have (?:any )?captions",
         examples=["check the captions", "are the captions missing", "do i have captions"])
def qc_captions(ctx):
    return summarize(scan(ctx, checks="captions", expect_captions=True))


@command("qc_list",
         r"(?:list|show|read)(?: me)? (?:the |all the |all )?(?:qc )?(?:issues|problems|errors|warnings)",
         r"what (?:issues|problems|errors) (?:did|does) (?:qc|the check) (?:find|show)",
         r"how many (?:issues|problems|errors) (?:are there|did you find|were found)",
         examples=["list the issues", "show the problems", "what issues did qc find", "how many problems are there"])
def qc_list(ctx):
    return list_issues(ctx)["summary"]


@command("qc_next",
         r"(?:go to |jump to |skip to |find )?(?:the )?next (?:qc )?(?:issue|problem|error|warning)",
         examples=["go to the next issue", "next problem", "jump to the next error"])
def qc_next(ctx):
    return go_to_issue(ctx, "next")


@command("qc_previous",
         r"(?:go to |jump to |skip to |find )?(?:the )?(?:previous|last|prior) (?:qc )?(?:issue|problem|error|warning)",
         examples=["go to the previous issue", "previous problem", "jump to the last error"])
def qc_previous(ctx):
    return go_to_issue(ctx, "previous")


@command("qc_first",
         r"(?:go to |jump to |skip to )?(?:the )?first (?:qc )?(?:issue|problem|error)",
         examples=["go to the first issue", "first problem"])
def qc_first(ctx):
    return go_to_issue(ctx, "first")


@command("qc_mark",
         r"(?:mark|flag|tag) (?:all |the |all the )?(?:qc )?(?:issues|problems|errors)(?: with markers| on the timeline)?",
         r"(?:put|add|drop) (?:qc )?markers on (?:all |the |all the )?(?:issues|problems|errors)",
         r"(?:add|drop|put) qc markers",
         examples=["mark the issues", "flag all the problems", "put markers on the problems", "add qc markers"],
         priority=1)
def qc_mark(ctx):
    return mark_issues(ctx)


@command("qc_clear_markers",
         r"(?:clear|remove|delete|get rid of) (?:all |the |all the )?qc markers",
         examples=["clear the qc markers", "remove qc markers", "delete all the qc markers"])
def qc_clear_markers(ctx):
    return clear_markers(ctx)


# ================================================================ tools (for the AI)

def _bool(v, default=None):
    if v in (None, ""):
        return default
    return str(v).lower() in ("true", "1", "yes", "y")


@tool("qc_run", "Quality-check the active sequence before export. Finds offline media, disabled clips, flash frames, black gaps "
      "and dead air, muted tracks, duplicate footage, missing/empty captions, source frame-rate or size mismatches, an "
      "export target mismatch, black frames inside footage, clipped audio and abruptly ending music. Returns an issue list "
      "(time, severity, message, fix). Does not change the timeline unless mark=true.",
      {"checks": "optional comma list: offline, disabled, short, gaps, muted, duplicates, captions, format, target, black, clipping, ending (or audio); default all",
       "target": "optional export target: youtube, tiktok, reels, 4k, 1080p, square, broadcast, or 1920x1080, with optional '30fps'",
       "captions": "expected | auto | off: expected = no captions is an error (default auto: only an empty track is reported)",
       "quick": "true: skip the slow ffmpeg checks (black frames, clipping, endings)",
       "mark": "true: also drop markers on the issues (red errors, orange warnings)"},
      keywords=["qc", "quality control", "preflight", "check before export", "problems", "issues", "black frames", "clipping",
                "offline media", "validate timeline", "ready to export"])
def qc_run_tool(ctx, checks=None, target=None, captions="auto", quick=False, mark=False):
    cap = str(captions or "auto").lower()
    expect = True if cap in ("expected", "true", "yes", "on") else False if cap in ("off", "false", "no") else None
    return run_qc(ctx, checks=checks, target=target or None, expect_captions=expect, quick=bool(_bool(quick, False)),
                  mark=bool(_bool(mark, False)))


@tool("qc_issues", "List the issues from the last QC run (re-checks the structure quickly if the timeline changed since).",
      {"severity": "error | warning | info: lowest severity to list (default warning)", "kind": "optional: only one check, like black or gaps",
       "limit": "optional number of issues (default 12)"},
      keywords=["qc", "issues", "problems", "list issues", "what did qc find"])
def qc_issues_tool(ctx, severity="warning", kind=None, limit=12):
    return list_issues(ctx, severity=severity or "warning", kind=kind or None, limit=int(limit or 12))


@tool("qc_goto", "Move the playhead to an issue from the last QC run.",
      {"direction": "next | previous | first | last", "severity": "error | warning | info: lowest severity to stop at (default warning)"},
      keywords=["qc", "next issue", "previous issue", "go to problem", "jump to error"])
def qc_goto_tool(ctx, direction="next", severity="warning"):
    return go_to_issue(ctx, direction or "next", severity or "warning")


@tool("qc_markers", "Add markers for the last QC run's issues (red errors, orange warnings; replaces earlier QC markers) or clear them.",
      {"action": "add | clear", "severity": "error | warning | info: lowest severity to mark (default warning)"},
      keywords=["qc", "markers", "mark issues", "flag problems", "clear qc markers"])
def qc_markers_tool(ctx, action="add", severity="warning"):
    if str(action).lower().startswith("clear") or str(action).lower() == "remove":
        return clear_markers(ctx)
    return mark_issues(ctx, min_severity=severity or "warning")
