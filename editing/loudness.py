"""Loudness skill: measure dialogue in LUFS, match it to a target, balance microphones, find clipping, estimate the mix.

Premiere cannot report how loud a clip really is, so the source file is measured with ffmpeg (ebur128 for integrated
loudness and true peak, astats for where the peaks fall) over exactly the part of the file each clip uses. The clip's
flat Volume level is then set so the dialogue lands on the target (-16 LUFS for podcasts and general web, -14 for
YouTube and music platforms, -23 for EBU R128 broadcast). Level writes are one bridge call (nimbusLoudnessSet in
host/nimbus/loudness.jsx) and are read back. Clips with volume keyframes are never touched.

Measuring happens on the source at 0 dB clip level; the clip's current level is added afterwards, so the same file
used twice at different levels is handled right. Track effects and the master bus are not counted (stated in replies).
"""
from __future__ import annotations

import json
import math
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor

from .core import NeedsApproval, SkillError, command, tool

TARGET_LUFS = -16.0        # default dialogue target
TRUE_PEAK_CEILING = -1.0   # dBTP: above this a clip can distort after lossy encoding
DIGITAL_CLIP_DB = -0.1     # a sample this close to full scale is treated as hard-clipped
TOLERANCE_DB = 0.2         # a clip already within this of its goal is left alone (inaudible)
MIN_LEVEL_DB = -96.0       # Premiere's Volume > Level range
MAX_LEVEL_DB = 15.0
BULK = 8                   # changing more clips than this asks first
MIN_MEASURABLE_S = 0.4     # BS.1770 needs at least one 400 ms block
ABS_GATE = -70.0           # BS.1770 absolute gate
WINDOW_S = 0.1             # peak scan resolution
NON_DIALOGUE = re.compile(r"\b(music|sfx|fx|effects?|ambien\w*|atmos\w*|foley|score|sound ?design|bgm|stinger|room ?tone)s?\b", re.I)

PRESETS = {"youtube": -14.0, "spotify": -14.0, "streaming": -14.0, "web": -14.0, "social": -14.0, "tiktok": -14.0,
           "instagram": -14.0, "podcast": -16.0, "apple": -16.0, "dialogue": -16.0, "broadcast": -23.0, "tv": -23.0,
           "television": -23.0, "ebu": -23.0, "r128": -23.0, "atsc": -24.0, "us tv": -24.0}
_WORD_NUMS = {"fourteen": 14, "sixteen": 16, "eighteen": 18, "twenty": 20, "twenty three": 23, "twenty four": 24}
# what a spoken LUFS number can look like (digits or the usual spoken targets), with an optional minus
LUFS_NUM = r"(?:minus |negative |-)?(?:\d+(?:\.\d+)?|fourteen|sixteen|eighteen|twenty three|twenty four|twenty)"


# ================================================================ pure logic (no Premiere, no ffmpeg)

def parse_lufs(v, default: float | None = None) -> float | None:
    """'-16', 'minus 14', 'sixteen', 'youtube', 'podcast', '-14 lufs' -> a negative LUFS number."""
    if v is None or v == "":
        return default
    s = re.sub(r"\s*(?:lufs?|lkfs|db)$", "", str(v).strip().lower()).strip()
    if s in PRESETS:
        return PRESETS[s]
    sign = -1.0
    m = re.match(r"^(minus|negative|-)\s*(.*)$", s)
    if m:
        s = m.group(2).strip()
    elif s.startswith("+"):
        return default
    if s in _WORD_NUMS:
        return sign * _WORD_NUMS[s]
    try:
        n = float(s)
    except ValueError:
        return default
    return -abs(n)          # loudness targets are always negative: "16 lufs" means -16


def fmt(x: float) -> str:
    return f"{x:.1f}".replace("-0.0", "0.0")


def signed(x: float) -> str:
    return ("+" if x > 0.05 else "") + fmt(x)


def tc(seconds: float) -> str:
    m, s = divmod(max(seconds, 0.0), 60)
    return f"{int(m)}:{s:04.1f}"


def _db_val(s: str) -> float | None:
    s = s.strip().lower()
    if s in ("-inf", "inf", "nan"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def parse_ebur128(text: str) -> dict:
    """ffmpeg's ebur128 summary -> {lufs, lra, true_peak}. lufs is None when the audio is silent or too short."""
    def grab(rx):
        m = re.search(rx, text)
        return _db_val(m.group(1)) if m else None
    lufs = grab(r"Integrated loudness:\s*\n\s*I:\s*(-?[\d.]+|-?inf)\s*LUFS")
    if lufs is not None and lufs <= ABS_GATE + 0.05:
        lufs = None
    return {"lufs": lufs, "lra": grab(r"LRA:\s*(-?[\d.]+|-?inf)\s*LU"), "true_peak": grab(r"True peak:\s*\n\s*Peak:\s*(-?[\d.]+|-?inf)\s*dBFS")}


def parse_windows(text: str) -> list[tuple[float, float]]:
    """ametadata print lines -> [(time in the measured range, sample peak dBFS)] one per scan window."""
    out, t = [], None
    for line in text.splitlines():
        m = re.search(r"pts_time:([\d.]+)", line)
        if m:
            t = float(m.group(1))
            continue
        m = re.search(r"Overall\.Peak_level=(\S+)", line)
        if m and t is not None:
            v = _db_val(m.group(1))
            out.append((t, -120.0 if v is None else v))
            t = None
    return out


def clip_regions(windows: list[tuple[float, float]], limit: float, win: float = WINDOW_S, merge: float = 0.3) -> list[dict]:
    """Windows whose peak is over limit, merged when closer than `merge` seconds: [{start, end, peak}] (peak in dB)."""
    regions: list[dict] = []
    for t, pk in windows:
        if pk <= limit:
            continue
        if regions and t - regions[-1]["end"] <= merge:
            regions[-1]["end"] = t + win
            regions[-1]["peak"] = max(regions[-1]["peak"], pk)
        else:
            regions.append({"start": t, "end": t + win, "peak": pk})
    return regions


def energy_mean(pairs: list[tuple[float, float]]) -> float | None:
    """[(duration, level dB)] -> duration-weighted power average in dB (how loud the whole thing is)."""
    tot = sum(d for d, _ in pairs)
    if tot <= 0:
        return None
    return 10 * math.log10(sum(d * 10 ** (lv / 10) for d, lv in pairs) / tot)


def _floor1(x: float) -> float:
    return math.floor(x * 10 + 1e-6) / 10


def plan_gains(items: list[dict], target: float | None, mode: str = "clip", ceiling: float = TRUE_PEAK_CEILING,
               limit_peaks: bool = False) -> tuple[list[dict], float | None]:
    """Decide each clip's new level. items: {name, track, dur, lufs (source, at 0 dB), tp (source true peak),
    level (current clip dB), keyframes, error}. mode 'clip': every clip lands on the target. mode 'track': each track
    moves as a whole (its average hits the target), so a mic keeps its natural ups and downs. target None (track mode)
    means the average of the tracks. Returns (plans, target used). Each plan: status ok|limited|nochange|skipped,
    level, delta, reason, lufs_after, tp_after, over."""
    plans: list[dict] = [{"status": "skipped", "level": it.get("level", 0.0), "delta": 0.0, "reason": "", "lufs_after": None,
                          "tp_after": None, "over": False} for it in items]
    usable = []
    for it, p in zip(items, plans):
        if it.get("error"):
            p["reason"] = it["error"]
        elif it.get("keyframes"):
            p["reason"] = "it has volume keyframes"
        elif it.get("lufs") is None:
            p["reason"] = ("it is under 0.4 s long, too short to measure" if it.get("dur", 1) < MIN_MEASURABLE_S
                           else "it is silent or too quiet to measure")
        else:
            usable.append((it, p))
    # the loudness each track currently has (with clip levels), used by track mode and the default target
    by_track: dict = {}
    for it, _ in usable:
        by_track.setdefault(it["track"], []).append((max(it["dur"], 0.01), it["lufs"] + it["level"]))
    track_ref = {k: energy_mean(v) for k, v in by_track.items()}
    if target is None:
        refs = [(sum(d for d, _ in by_track[k]), v) for k, v in track_ref.items() if v is not None]
        mean = energy_mean(refs) if refs else None
        target = round(mean, 1) if mean is not None else TARGET_LUFS
    for it, p in usable:
        eff = it["lufs"] + it["level"]
        delta = target - (eff if mode == "clip" else track_ref[it["track"]])
        new = it["level"] + delta
        status, why = "ok", ""
        if new > MAX_LEVEL_DB:
            new, status, why = MAX_LEVEL_DB, "limited", f"Premiere's volume tops out at +{MAX_LEVEL_DB:g} dB"
        elif new < MIN_LEVEL_DB:
            new, status, why = MIN_LEVEL_DB, "limited", "it would need to be quieter than Premiere allows"
        new = round(new, 1)
        tp = it.get("tp")
        if limit_peaks and tp is not None and tp + new > ceiling + 1e-6:
            new = max(MIN_LEVEL_DB, _floor1(ceiling - tp))
            status, why = "limited", f"more would push its peak past {fmt(ceiling)} dBTP"
        if abs(new - it["level"]) < TOLERANCE_DB:      # close enough: leave the clip alone
            status, new = "nochange", it["level"]
        p.update(status=status, level=new, delta=round(new - it["level"], 2), reason=why,
                 lufs_after=it["lufs"] + new, tp_after=None if tp is None else tp + new)
        p["over"] = p["tp_after"] is not None and p["tp_after"] > ceiling + 1e-6
    return plans, target


def estimate_sequence(items: list[tuple[float, float, float, float | None]]) -> dict:
    """items: (start, end, loudness dB with clip level, true peak dB with clip level or None). Mixes the clips that
    overlap in time, applies the BS.1770 absolute (-70) and relative (-10 LU) gates over the result, and returns
    {lufs, segments, peak_clip, peak_worst}: peak_clip is the loudest single clip peak, peak_worst the sum if every
    overlapping peak lined up (an upper bound)."""
    cuts = sorted({round(x, 4) for s, e, *_ in items for x in (s, e)})
    segs: list[tuple[float, float, float]] = []      # (duration, power, worst peak amplitude)
    for a, b in zip(cuts, cuts[1:]):
        act = [(lv, tp) for s, e, lv, tp in items if s <= a + 1e-6 and e >= b - 1e-6]
        if not act:
            continue
        power = sum(10 ** (lv / 10) for lv, _ in act)
        amp = sum(10 ** (tp / 20) for _, tp in act if tp is not None)
        segs.append((b - a, power, amp))
    gated = [(d, p) for d, p, _ in segs if p > 0 and 10 * math.log10(p) > ABS_GATE]
    lufs = None
    if gated:
        tot = sum(d for d, _ in gated)
        first = 10 * math.log10(sum(d * p for d, p in gated) / tot)
        keep = [(d, p) for d, p in gated if 10 * math.log10(p) > first - 10] or gated
        lufs = 10 * math.log10(sum(d * p for d, p in keep) / sum(d for d, _ in keep))
    peaks = [tp for *_, tp in items if tp is not None]
    worst = max((a for _, _, a in segs if a > 0), default=0)
    return {"lufs": lufs, "segments": len(segs), "peak_clip": max(peaks) if peaks else None,
            "peak_worst": 20 * math.log10(worst) if worst > 0 else None}


# ================================================================ measuring (ffmpeg)

_cache: dict = {}
_cache_lock = threading.Lock()

# ebur128 gives integrated loudness, LRA and true peak; astats prints the sample peak of every 0.1 s window
_FILTER = ("asetnsamples=n=4800:p=0,astats=metadata=1:reset=1:measure_perchannel=none:measure_overall=Peak_level,"
           "ametadata=mode=print:key=lavfi.astats.Overall.Peak_level,ebur128=peak=true:framelog=quiet")


def measure_media(path: str, start: float, dur: float, stopped=None) -> dict:
    """Loudness of path[start : start + dur]: {lufs, lra, true_peak, windows, dur}. Cached by file, range and mtime."""
    key = (path, round(start, 3), round(dur, 3), os.path.getmtime(path) if os.path.exists(path) else 0)
    with _cache_lock:
        if key in _cache:
            return _cache[key]
    if not os.path.isfile(path):
        raise SkillError(f"the media file is missing: {os.path.basename(path)}")
    import video  # heavy module: only when a measurement is needed
    try:
        r = video._run([video.ffmpeg_path(), "-hide_banner", "-nostdin", "-ss", f"{max(start, 0):.3f}", "-t", f"{max(dur, 0.05):.3f}",
                        "-i", path, "-vn", "-af", _FILTER, "-f", "null", "-"], timeout=1800, stopped=stopped)
    except Exception as e:  # noqa: BLE001
        raise SkillError(f"could not measure the audio of {os.path.basename(path)}: {e}") from e
    res = parse_ebur128(r.stderr)
    if res["true_peak"] is None and "Summary" not in r.stderr:
        raise SkillError(f"{os.path.basename(path)} has no audio to measure")
    res["windows"] = parse_windows(r.stderr)
    res["dur"] = dur
    with _cache_lock:
        if len(_cache) > 128:
            _cache.clear()
        _cache[key] = res
    return res


def _measure_clip(clip: dict, stopped=None) -> dict:
    path = clip.get("mediaPath") or ""
    if not path:
        raise SkillError(f"{clip.get('name', 'the clip')} has no media file to measure (nested sequence or generated clip)")
    start = float(clip.get("inPoint") or 0)
    return measure_media(path, start, float(clip.get("outPoint") or 0) - start, stopped)


def measure_many(clips: list[dict], stopped=None) -> list:
    """Measure clips in parallel; each entry is the measurement or the SkillError that stopped it."""
    def one(c):
        try:
            return _measure_clip(c, stopped)
        except SkillError as e:
            return e
    if len(clips) <= 1:
        return [one(c) for c in clips]
    with ThreadPoolExecutor(max_workers=min(4, len(clips))) as pool:
        return list(pool.map(one, clips))


# ================================================================ targets

def track_number(ctx, v) -> int:
    m = re.search(r"(\d+)", str(v))
    if not m:
        raise SkillError(f"I could not tell which audio track you mean by {v!r}")
    idx = int(m.group(1)) - 1
    n = len(ctx.timeline()["tracks"]["audio"])
    if idx < 0 or idx >= n:
        raise SkillError(f"there is no audio track A{idx + 1} (this sequence has {n})")
    return idx


def audio_clips(ctx, track=None, dialogue_only: bool = True, selected_ok: bool = True) -> tuple[list[dict], list[str]]:
    """The audio clips a request means: the selected clips (linked audio of selected video counts), else one named
    track, else every enabled clip on unlocked, unmuted tracks (music/sfx tracks left out when dialogue_only).
    Returns (clips, notes)."""
    tl = ctx.timeline()
    tracks = tl["tracks"]["audio"]
    notes: list[str] = []
    clips: list[dict] = []
    if track is not None:
        idx = track_number(ctx, track)
        clips = [dict(c, track=idx, trackType="audio") for c in tracks[idx]["clips"]]
        if not clips:
            raise SkillError(f"A{idx + 1} has no clips")
    elif selected_ok and (ctx.selected("audio") or ctx.selected("video")):
        clips = ctx.selected("audio")
        if not clips:
            tol = 1.5 / ctx.fps
            for v in ctx.selected("video"):
                for t in tracks:
                    for a in t["clips"]:
                        if a["name"] == v["name"] and abs(a["start"] - v["start"]) <= tol and abs(a["end"] - v["end"]) <= tol:
                            clips.append(dict(a, track=t["index"], trackType="audio"))
    if not clips and track is None:
        used, skipped = [], []
        for t in tracks:
            if not t["clips"]:
                continue
            if t.get("muted"):
                skipped.append(f"{t['name']} (muted)")
            elif dialogue_only and NON_DIALOGUE.search(str(t.get("name", ""))):
                skipped.append(f"{t['name']} (not dialogue)")
            else:
                used.append(t["name"])
                clips += [dict(c, track=t["index"], trackType="audio") for c in t["clips"]]
        if used and dialogue_only:
            notes.append("Used " + ", ".join(used))
        if skipped:
            notes.append("Left out " + ", ".join(skipped))
    out = []
    for c in clips:
        t = tracks[c["track"]]
        if t.get("locked"):
            notes.append(f"{t['name']} is locked, so {c['name']} was left alone")
        elif not c.get("enabled", True):
            continue
        else:
            out.append(c)
    if not out:
        raise SkillError("; ".join(notes) or "there are no audio clips to work on: select some or name a track")
    return out, notes


def _ref(c: dict) -> dict:
    return {"t": c["track"], "c": c["index"], "name": c["name"], "start": c["start"]}


def _names(clips: list[dict], limit: int = 3) -> str:
    n = [c["name"] for c in clips]
    return ", ".join(n[:limit]) + (f" and {len(n) - limit} more" if len(n) > limit else "")


def _read_levels(ctx, clips: list[dict]) -> list[dict]:
    r = ctx.pp("nimbusLoudnessRead", {"clipsJson": json.dumps([_ref(c) for c in clips])})
    return r.get("results", [])


def _gather(ctx, clips: list[dict]) -> list[dict]:
    """One record per clip: the clip, its flat level, keyframes and measurement (or the reason it has none)."""
    ctx.progress(f"Measuring {len(clips)} clip{'s' if len(clips) != 1 else ''}")
    reads = _read_levels(ctx, clips)
    meas = measure_many(clips, ctx.stopped)
    rows = []
    for c, r, m in zip(clips, reads, meas):
        row = {"clip": c, "name": c["name"], "track": c["track"], "dur": max(float(c["outPoint"]) - float(c["inPoint"]), 0.0),
               "level": 0.0, "keyframes": 0, "lufs": None, "tp": None, "windows": [], "error": None}
        if not r.get("ok"):
            row["error"] = r.get("error", "its volume could not be read")
        else:
            row["level"], row["keyframes"] = float(r.get("levelDb") or 0.0), int(r.get("keyframes") or 0)
        if isinstance(m, SkillError):
            row["error"] = row["error"] or str(m)
        else:
            row.update(lufs=m["lufs"], tp=m["true_peak"], windows=m["windows"])
        rows.append(row)
    return rows


# ================================================================ match / balance

def match_loudness(ctx, target=None, mode: str = "clip", track=None, limit_peaks: bool = False, include_music: bool = False) -> str:
    """Set clip volume so dialogue lands on target LUFS. mode 'clip' = every clip; 'track' = each track as a whole."""
    tgt = None if target is None else parse_lufs(target)
    if target is not None and tgt is None:
        raise SkillError(f"I could not read {target!r} as a loudness target; try -16 or -14 LUFS")
    if tgt is not None and not (-40 <= tgt <= -5):
        raise SkillError(f"{fmt(tgt)} LUFS is outside the usual range of -40 to -5 LUFS")
    if tgt is None and mode == "clip":
        tgt = TARGET_LUFS
    clips, notes = audio_clips(ctx, track, dialogue_only=not include_music)
    rows = _gather(ctx, clips)
    plans, tgt = plan_gains([dict(r, tp=r["tp"]) for r in rows], tgt, mode, limit_peaks=limit_peaks)
    changes = [(r, p) for r, p in zip(rows, plans) if p["status"] in ("ok", "limited")]
    problems = list(notes)
    for r, p in zip(rows, plans):
        if p["status"] == "skipped":
            problems.append(f"{r['name']} not changed: {p['reason']}")
    same = [r for r, p in zip(rows, plans) if p["status"] == "nochange"]
    if not changes:
        if same and len(same) == sum(1 for p in plans if p["status"] != "skipped"):
            return (f"Dialogue is already within {TOLERANCE_DB:g} dB of {fmt(tgt)} LUFS ({_names([r['clip'] for r in same])}). Nothing to change."
                    + "".join(" " + x + "." for x in problems))
        raise SkillError("; ".join(problems) or "nothing to change")
    if len(changes) > BULK and not ctx.approved:
        raise NeedsApproval(f"Set the volume of {len(changes)} clips to {fmt(tgt)} LUFS ({'each track as a whole' if mode == 'track' else 'clip by clip'})?",
                            [f"{r['name']}: {signed(p['delta'])} dB" for r, p in changes[:12]])
    label = f"Matched dialogue to {fmt(tgt)} LUFS"
    ops = [dict(_ref(r["clip"]), levelDb=p["level"]) for r, p in changes]
    with ctx.group(label):
        res = ctx.change("nimbusLoudnessSet", {"opsJson": json.dumps(ops)}, undo_steps=len(ops))["results"]
    done = []
    for (r, p), row in zip(changes, res):
        if not row.get("ok"):
            problems.append(f"{r['name']} failed: {row.get('error')}")
        elif not row.get("verified"):
            problems.append(f"{r['name']}: Premiere reports {fmt(row['levelDb'])} dB, not the {fmt(p['level'])} dB I set")
        else:
            done.append((r, p, row))
    if not done:
        raise SkillError("; ".join(problems))
    out = []
    if len(done) == 1:
        r, p, row = done[0]
        out.append(f"{r['name']} was {fmt(r['lufs'] + r['level'])} LUFS, now {fmt(p['lufs_after'])} LUFS "
                   f"(volume {fmt(r['level'])} to {fmt(row['levelDb'])} dB, {signed(row['levelDb'] - r['level'])} dB)")
    else:
        per_track: dict = {}
        for r, p, row in done:
            per_track.setdefault(r["track"], []).append(row["levelDb"] - r["level"])
        spread = ", ".join(f"A{k + 1} {signed(sum(v) / len(v))} dB" for k, v in sorted(per_track.items()))
        out.append(f"{'Balanced' if mode == 'track' else 'Matched'} {len(done)} clips to {fmt(tgt)} LUFS ({spread} on average), all confirmed in Premiere")
    for r, p, row in done:
        if p["status"] == "limited":
            out.append(f"{r['name']} limited: {p['reason']}, so it ends at {fmt(p['lufs_after'])} LUFS")
    hot = [(r, p) for r, p, _ in done if p["over"]]
    if hot:
        worst = max(p["tp_after"] for _, p in hot)
        out.append(f"{len(hot)} clip{'s' if len(hot) != 1 else ''} ({_names([r['clip'] for r, _ in hot], 2)}) now peak above {fmt(TRUE_PEAK_CEILING)} dBTP "
                   f"(up to {fmt(worst)}); add a limiter or re-run with peak limiting")
    out += problems
    return ". ".join(out) + "."


# ================================================================ measure / clipping / sequence

def measure_report(ctx, track=None) -> str:
    clips, notes = audio_clips(ctx, track)
    rows = _gather(ctx, clips)
    out = []
    for r in rows[:8]:
        if r["error"] or r["lufs"] is None:
            out.append(f"{r['name']}: {r['error'] or 'silent or too short to measure'}")
            continue
        eff = r["lufs"] + r["level"]
        tp = None if r["tp"] is None else r["tp"] + r["level"]
        out.append(f"{r['name']}: {fmt(eff)} LUFS" + (f", true peak {fmt(tp)} dBTP{' (over)' if tp > TRUE_PEAK_CEILING else ''}" if tp is not None else "")
                   + (f", volume {signed(r['level'])} dB" if abs(r["level"]) >= 0.05 else ""))
    if len(rows) > 8:
        out.append(f"{len(rows) - 8} more clips not listed")
    ok = [(max(r["dur"], 0.01), r["lufs"] + r["level"]) for r in rows if r["lufs"] is not None]
    avg = energy_mean(ok)
    head = [f"Dialogue averages about {fmt(avg)} LUFS over {len(ok)} clip{'s' if len(ok) != 1 else ''}"] if avg is not None and len(ok) > 1 else []
    return ". ".join(head + out + notes) + "."


def find_clipping(ctx, ceiling=None, track=None, mark: bool = False) -> str:
    """Where audio (with current clip levels) peaks over `ceiling` dB: windows from the sample peaks, plus clips whose
    true peak (between samples) goes over. Optionally drops sequence markers on each spot."""
    lim = TRUE_PEAK_CEILING if ceiling is None else float(parse_lufs(ceiling, TRUE_PEAK_CEILING))
    clips, notes = audio_clips(ctx, track, dialogue_only=False)
    rows = _gather(ctx, clips)
    spots: list[dict] = []
    soft: list[str] = []
    for r in rows:
        if r["error"] or r["tp"] is None:
            continue
        c = r["clip"]
        speed = max(float(c.get("speed") or 1.0), 0.01)
        regs = clip_regions([(t, pk + r["level"]) for t, pk in r["windows"]], lim)
        for g in regs:
            at = c["start"] + g["start"] / speed
            spots.append({"name": r["name"], "track": r["track"], "at": min(at, c["end"]), "peak": g["peak"],
                          "hard": g["peak"] >= DIGITAL_CLIP_DB})
        if not regs and r["tp"] + r["level"] > lim:
            soft.append(f"{r['name']} ({fmt(r['tp'] + r['level'])} dBTP)")
    spots.sort(key=lambda s: s["at"])
    unmeasured = [r["name"] for r in rows if r["error"]]
    if not spots and not soft:
        msg = f"No clipping: nothing peaks above {fmt(lim)} dB across {len(rows) - len(unmeasured)} audio clips."
        return msg + (f" Could not measure {_names([{'name': n} for n in unmeasured])}." if unmeasured else "")
    parts = []
    if spots:
        hard = sum(1 for s in spots if s["hard"])
        lead = "; ".join(f"{s['name']} at {tc(s['at'])} ({fmt(s['peak'])} dB)" for s in spots[:6])
        parts.append(f"Found {len(spots)} spot{'s' if len(spots) != 1 else ''} over {fmt(lim)} dB"
                     + (f", {hard} hard-clipped" if hard else "") + f": {lead}" + (f" and {len(spots) - 6} more" if len(spots) > 6 else ""))
    if soft:
        parts.append("Between samples (true peak) over the limit: " + ", ".join(soft[:5]) + (f" and {len(soft) - 5} more" if len(soft) > 5 else ""))
    if mark and spots:
        marks = [{"time": s["at"], "name": "Clipping", "comment": f"{s['name']} peaks at {fmt(s['peak'])} dB", "color": 3} for s in spots[:40]]
        with ctx.group("Mark clipping"):
            r = ctx.change("nimbusLoudnessMarkers", {"marksJson": json.dumps(marks)}, undo_steps=len(marks))
        parts.append(f"Added {r['made']} marker{'s' if r['made'] != 1 else ''}" + ("" if r.get("verified") else f" (only {r['made']} of {len(marks)} confirmed)")
                     + (f"; showing the first 40 of {len(spots)}" if len(spots) > 40 else ""))
    if unmeasured:
        parts.append(f"Could not measure {_names([{'name': n} for n in unmeasured])}")
    return ". ".join(parts + notes) + "."


def sequence_loudness(ctx, target=None) -> str:
    clips, notes = audio_clips(ctx, None, dialogue_only=False, selected_ok=False)
    rows = _gather(ctx, clips)
    items, skipped = [], 0
    for r in rows:
        if r["lufs"] is None or r["error"]:
            skipped += 1
            continue
        c = r["clip"]
        items.append((float(c["start"]), float(c["end"]), r["lufs"] + r["level"], None if r["tp"] is None else r["tp"] + r["level"]))
    if not items:
        raise SkillError("none of the audio could be measured, so there is no loudness to estimate")
    est = estimate_sequence(items)
    tgt = parse_lufs(target)
    out = [f"The mix is about {fmt(est['lufs'])} LUFS (estimated from {len(items)} clips)"]
    if est["peak_clip"] is not None:
        out.append(f"loudest clip peak {fmt(est['peak_clip'])} dBTP" + (f", up to {fmt(est['peak_worst'])} if overlapping peaks line up" if est["peak_worst"] is not None and est["peak_worst"] > est["peak_clip"] + 0.5 else ""))
    if tgt is not None:
        d = tgt - est["lufs"]
        out.append(f"{fmt(abs(d))} dB {'quieter' if d < 0 else 'louder'} would reach {fmt(tgt)} LUFS" if abs(d) >= 0.5 else f"already at {fmt(tgt)} LUFS")
    if skipped:
        out.append(f"{skipped} clip{'s' if skipped != 1 else ''} could not be measured")
    kf = sum(1 for r in rows if r["keyframes"])
    if kf:
        out.append(f"{kf} clip{'s' if kf != 1 else ''} with volume keyframes counted at their flat level")
    out.append("clip levels only: track effects and the master are not counted")
    return ". ".join(out + notes) + "."


# ================================================================ instant commands

_TARGET = rf"(?:(?: to)? (?:(?P<lufs>{LUFS_NUM}) ?(?:lufs|lkfs|db)|(?P<name>youtube|podcast|broadcast|streaming|spotify|tv|social|web|tiktok|instagram|apple)))"
_DIALOGUE = r"(?:the |all |my )?(?:dialogue|dialog|voices?|speech|talking|vocals?|interviews?)(?: clips?| tracks?)?"


@command("loudness_match",
         rf"(?:match|set|normali[sz]e|level|adjust|even out|bring)(?: up)? {_DIALOGUE}(?: loudness)?{_TARGET}",
         rf"(?:match|set|normali[sz]e|level) (?:the )?loudness(?: of {_DIALOGUE})?{_TARGET}",
         r"(?:match|level|even out|normali[sz]e|fix) (?:the )?(?:dialogue|dialog|voices?|speech)(?: loudness| levels?)?",
         examples=["match the dialogue to -16 lufs", "normalize dialogue to -14 lufs", "set dialogue loudness to youtube",
                   "level the dialogue", "match the dialogue to minus 16 lufs"])
def loudness_match_cmd(ctx, lufs=None, name=None):
    return match_loudness(ctx, parse_lufs(lufs if lufs else name, TARGET_LUFS), "clip")


@command("loudness_balance",
         r"(?:balance|match|even out|level)(?: up)? (?:the |all |my )?(?:mics?|microphones?|dialogue tracks|speakers|voices)(?: loudness| levels?)?",
         r"make (?:the |all )?(?:mics?|microphones?|speakers|voices) (?:match|the same(?: volume)?|even|equal)",
         r"balance (?:the )?(?:dialogue|audio) tracks",
         examples=["balance the mics", "even out the microphones", "match the speakers", "make the mics match", "balance the dialogue tracks"])
def loudness_balance_cmd(ctx):
    return match_loudness(ctx, None, "track")


@command("loudness_check_clipping",
         r"(?:check|scan|look|find|search)(?: for| the audio for| my audio for)? (?:audio )?(?:clipping|distortion|peaks|clipped audio|overs)(?: in the audio)?",
         r"is (?:there )?(?:any )?(?:audio )?clipping(?: anywhere)?",
         r"where (?:does|is) (?:the )?audio (?:clip|clipping|peaking|distort\w*)",
         examples=["check for clipping", "find clipping", "is there any clipping", "scan the audio for clipping", "where does the audio clip"])
def loudness_check_clipping_cmd(ctx):
    return find_clipping(ctx)


@command("loudness_mark_clipping",
         r"(?:mark|flag|marker)(?: all| the)? (?:audio )?(?:clipping|clips|peaks|overs)(?: with markers)?",
         r"(?:add )?markers? (?:on|at|for) (?:the )?(?:audio )?(?:clipping|peaks|overs)",
         examples=["mark the clipping", "flag the clipping", "mark audio peaks", "add markers on the clipping"])
def loudness_mark_clipping_cmd(ctx):
    return find_clipping(ctx, mark=True)


@command("loudness_report",
         r"how loud (?:is|are) (?:the |this |my |these )?(?:dialogue|dialog|voices?|clips?|speech|selected clips?|audio clips?)",
         r"(?:measure|check|read|get)(?: me)?(?: the)? (?:dialogue |dialog |clip )?(?:loudness|lufs)",
         r"what(?:'s| is) the (?:dialogue |dialog |clip )?(?:loudness|lufs)",
         examples=["how loud is the dialogue", "measure the loudness", "check the dialogue loudness", "how loud are the clips",
                   "what is the dialogue lufs"])
def loudness_report_cmd(ctx):
    return measure_report(ctx)


@command("loudness_sequence",
         r"how loud is (?:the |this |my )?(?:whole |entire |full )?(?:sequence|mix|timeline|video|project|edit|programme|program)",
         r"(?:measure|check|estimate)(?: the)? (?:overall |total |whole |sequence |mix )+(?:loudness|lufs)",
         r"what(?:'s| is) the (?:overall |total |whole |sequence |mix )+(?:loudness|lufs)",
         examples=["how loud is the whole sequence", "how loud is the mix", "estimate the overall loudness",
                   "what is the sequence loudness", "check the mix loudness"])
def loudness_sequence_cmd(ctx):
    return sequence_loudness(ctx)


# ================================================================ AI tools

def _flag(v, default: bool) -> bool:
    return default if v is None else (v if isinstance(v, bool) else str(v).strip().lower() in ("1", "true", "yes", "on"))


@tool("loudness_match",
      "Set dialogue to a target loudness in LUFS by measuring each clip's source audio (ffmpeg ebur128, integrated loudness) "
      "and writing the clip volume level. Targets selected clips, else a named audio track, else every dialogue track "
      "(music/sfx tracks skipped). Skips clips with volume keyframes. Warns when the result peaks above -1 dBTP.",
      {"target_lufs": "number or preset: -16 (default, podcast/web), -14 (YouTube/Spotify), -23 (EBU broadcast), or youtube|podcast|broadcast",
       "mode": "clip (default: every clip lands on the target) | track (each track moves as a whole so a mic keeps its natural dynamics)",
       "track": "optional audio track number (2 = A2): every clip on it", "limit_peaks": "true to cap gain so true peak stays under -1 dBTP (default false: warn only)",
       "include_music": "true to include music/sfx tracks (default false)"},
      keywords=["loudness", "lufs", "normalize", "dialogue", "volume", "level", "match", "youtube", "podcast", "broadcast", "ebu", "r128", "consistent"])
def loudness_match_tool(ctx, target_lufs=None, mode="clip", track=None, limit_peaks=None, include_music=None):
    m = "track" if str(mode or "clip").strip().lower().startswith("track") else "clip"
    return match_loudness(ctx, target_lufs if target_lufs is not None else (TARGET_LUFS if m == "clip" else None), m, track,
                          _flag(limit_peaks, False), _flag(include_music, False))


@tool("loudness_balance",
      "Balance different microphones: measure each audio track's loudness and move each track as a whole so they all match "
      "(to target_lufs, or to the average of the tracks when none is given). Keeps each mic's natural ups and downs.",
      {"target_lufs": "optional number or preset (-16, -14, youtube, podcast); default: the average of the dialogue tracks",
       "limit_peaks": "true to keep true peak under -1 dBTP (default false: warn only)"},
      keywords=["balance", "mics", "microphones", "speakers", "tracks", "match", "even out", "loudness", "interview", "podcast"])
def loudness_balance_tool(ctx, target_lufs=None, limit_peaks=None):
    return match_loudness(ctx, target_lufs, "track", None, _flag(limit_peaks, False))


@tool("loudness_measure",
      "Read-only: each target clip's loudness in LUFS (with its current volume level), true peak, and the dialogue average.",
      {"track": "optional audio track number: every clip on it (default: selected clips, else all dialogue tracks)"},
      keywords=["loudness", "lufs", "measure", "how loud", "true peak", "dialogue", "check"])
def loudness_measure_tool(ctx, track=None):
    return measure_report(ctx, track)


@tool("loudness_find_clipping",
      "Find where audio clips or peaks over a limit (default -1 dBTP) with the current clip levels, and report clip names and "
      "timecodes. Can add sequence markers at each spot.",
      {"ceiling_db": "optional peak limit in dB (default -1)", "track": "optional audio track number: every clip on it (default: all unmuted tracks)",
       "mark": "true to add a marker at each spot (max 40; default false)"},
      keywords=["clipping", "clip", "distortion", "peak", "true peak", "overs", "markers", "audio", "too loud", "hot"])
def loudness_find_clipping_tool(ctx, ceiling_db=None, track=None, mark=None):
    return find_clipping(ctx, ceiling_db, track, _flag(mark, False))


@tool("loudness_sequence",
      "Estimate the whole sequence's integrated loudness (LUFS) and peak by mixing every audio clip's measured loudness over time "
      "with BS.1770 gating. An estimate: clip levels only, track effects and the master bus are not counted.",
      {"target_lufs": "optional: also say how many dB away that target is (-14, -16, -23, youtube, podcast, broadcast)"},
      keywords=["loudness", "sequence", "mix", "overall", "lufs", "master", "programme", "whole", "estimate", "youtube", "broadcast"])
def loudness_sequence_tool(ctx, target_lufs=None):
    return sequence_loudness(ctx, target_lufs)
