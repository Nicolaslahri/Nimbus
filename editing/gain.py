"""Audio level skill: louder/quieter with a headroom check, peak normalize, mute/unmute, solo, fix one-sided audio.

Premiere cannot tell us how loud a clip really is, so the source file's peak is measured with ffmpeg over exactly the
part of the file the clip uses (video.ffmpeg_path). Gain that would push the peak past the ceiling is limited or
refused. Level writes happen in one bridge call (nimbusGainSet in host/nimbus/gain.jsx) and are read back.
"""
from __future__ import annotations

import json
import math
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from .core import NeedsApproval, SkillError, command, num, tool

CEILING_DB = -0.1        # a boost never lets the clip's peak pass this (a little under full scale)
NORMALIZE_DB = -1.0      # "normalize" puts the clip's peak here
MAX_LEVEL_DB = 15.0      # the top of Premiere's Volume > Level control
BULK = 6                 # changing more clips than this at once asks first
MIN_BOOST_DB = 0.5       # a limited boost smaller than this is refused instead (not worth an undo step)
DEAD_DB = -70.0          # a channel quieter than this carries no sound
SIDE_GAP_DB = 30.0       # a channel this much quieter than the other counts as missing
COPY_LEFT = "Fill Right with Left"    # left has the sound, right is empty
COPY_RIGHT = "Fill Left with Right"   # right has the sound, left is empty


# ================================================================ pure logic (no Premiere, no ffmpeg)

def parse_db(v, default: float | None = None) -> float | None:
    """'-6', 'minus 6', 'minus one', '3 db', 'plus 2' -> float."""
    if v is None:
        return default
    s = str(v).strip().lower()
    s = re.sub(r"\s*(?:db|dbfs|decibels?)$", "", s).strip()
    sign = 1.0
    m = re.match(r"^(minus|negative|plus|positive|-|\+)\s*(.*)$", s)
    if m:
        sign = -1.0 if m.group(1) in ("minus", "negative", "-") else 1.0
        s = m.group(2).strip()
    if s in ("zero", "unity"):
        return 0.0
    n = num(s)
    return default if n is None else sign * n


_AMOUNTS = {"a bit": 2.0, "a little": 2.0, "slightly": 2.0, "a touch": 1.5, "a lot": 6.0, "much": 6.0, "way": 9.0}


def amount_db(db=None, amt=None, default: float = 3.0) -> float:
    """The size of a 'louder'/'quieter' request: an explicit 'by 4 db', else 'a bit' / 'a lot', else 3 dB."""
    v = parse_db(db)
    if v is not None:
        return abs(v)
    return _AMOUNTS.get((amt or "").strip().lower(), default)


def _r1(x: float) -> float:
    return round(x + 0.0, 1)


def fmt(db: float) -> str:
    return f"{db:.1f}".replace("-0.0", "0.0")


@dataclass
class Plan:
    status: str                  # ok | limited | refused | nochange | skipped
    target: float | None = None  # the level to write (dB)
    peak_after: float | None = None
    reason: str = ""


def plan_level(peak_db: float | None, current_db: float, want_db: float, *, ceiling: float = CEILING_DB,
               force: bool = False, max_db: float = MAX_LEVEL_DB) -> Plan:
    """Decide the clip level for a wanted level. peak_db is the source peak (dBFS) over the clip's range; the clip's
    peak after the change is peak_db + level. Raising is limited so the peak stays under the ceiling."""
    want = max(-96.0, min(want_db, 99.0))
    capped = want > max_db
    if capped:
        want = max_db
    peak_after = (lambda lvl: None if peak_db is None else peak_db + lvl)
    if abs(want - current_db) < 0.05:
        return Plan("nochange", current_db, peak_after(current_db), "already at that level")
    if want < current_db or force:
        return Plan("limited" if capped else "ok", _r1(want), peak_after(_r1(want)),
                    f"limited to Premiere's +{max_db:g} dB maximum" if capped else "")
    # raising without force: needs a measured peak and headroom
    if peak_db is None:
        return Plan("refused", None, None, "its peak could not be measured")
    room = ceiling - peak_db                     # the highest clip level that keeps the peak under the ceiling
    if want <= room + 1e-6:
        return Plan("limited" if capped else "ok", _r1(want), peak_after(_r1(want)),
                    f"limited to Premiere's +{max_db:g} dB maximum" if capped else "")
    if room <= current_db + MIN_BOOST_DB:
        return Plan("refused", None, peak_db + current_db,
                    f"it already peaks at {fmt(peak_db + current_db)} dBFS, no room to go louder")
    allowed = math.floor(room * 10 + 1e-6) / 10
    return Plan("limited", allowed, peak_db + allowed,
                f"more would push its peak past {fmt(ceiling)} dBFS")


def plan_normalize(peak_db: float | None, current_db: float, target_db: float = NORMALIZE_DB,
                   max_db: float = MAX_LEVEL_DB) -> Plan:
    """Level so the clip's peak lands on target_db. Quiet clips are capped by Premiere's +15 dB maximum."""
    if peak_db is None:
        return Plan("skipped", None, None, "its peak could not be measured")
    if peak_db < -90:
        return Plan("skipped", None, None, "it is silent")
    want = target_db - peak_db
    p = plan_level(peak_db, current_db, want, force=True, max_db=max_db)
    if p.status == "nochange":
        p.reason = f"already peaks at {fmt(target_db)} dBFS"
    elif p.status in ("ok", "limited") and p.peak_after is not None and p.peak_after < target_db - 0.15:
        p.status = "limited"
        p.reason = f"too quiet to reach {fmt(target_db)} dBFS within the +{max_db:g} dB limit"
    return p


def parse_astats(text: str) -> list[dict]:
    """ffmpeg's astats summary -> [{peak, rms}] per channel in dBFS (-inf becomes -120). Falls back to 'Overall'."""
    def val(s):
        s = s.strip().lower()
        if "inf" in s:
            return -120.0
        try:
            return max(-120.0, float(s))
        except ValueError:
            return None
    blocks: list[dict] = []
    cur = None
    overall = None
    for line in text.splitlines():
        line = re.sub(r"^\[[^\]]*\]\s*", "", line.strip())
        m = re.match(r"Channel: (\d+)", line)
        if m:
            cur = {"peak": None, "rms": None}
            blocks.append(cur)
            continue
        if line.startswith("Overall"):
            cur = overall = {"peak": None, "rms": None}
            continue
        if cur is None:
            continue
        m = re.match(r"(Peak level dB|RMS level dB): (.+)$", line)
        if m:
            cur["peak" if m.group(1).startswith("Peak") else "rms"] = val(m.group(2))
    rows = [b for b in blocks if b["peak"] is not None]
    if not rows and overall and overall["peak"] is not None:
        rows = [overall]
    return rows


def peak_of(channels: list[dict]) -> float | None:
    peaks = [c["peak"] for c in channels if c.get("peak") is not None]
    return max(peaks) if peaks else None


def classify_channels(channels: list[dict]) -> str:
    """mono_source | silent | left_only | right_only | balanced, from the first two channels' RMS."""
    if not channels:
        return "silent"
    if len(channels) == 1:
        return "silent" if (channels[0]["rms"] or -120) < DEAD_DB else "mono_source"
    left, right = (channels[0]["rms"] or -120.0), (channels[1]["rms"] or -120.0)
    if left < DEAD_DB and right < DEAD_DB:
        return "silent"
    if right < DEAD_DB or left - right > SIDE_GAP_DB:
        return "left_only"
    if left < DEAD_DB or right - left > SIDE_GAP_DB:
        return "right_only"
    return "balanced"


def mono_effect(kind: str, use: str = "auto") -> str | None:
    """Which Premiere effect copies the good channel over the empty one (None: nothing to fix)."""
    use = (use or "auto").lower()
    if use in ("left", "l"):
        return COPY_LEFT
    if use in ("right", "r"):
        return COPY_RIGHT
    return {"left_only": COPY_LEFT, "right_only": COPY_RIGHT}.get(kind)


# ================================================================ measuring (ffmpeg)

_cache: dict = {}
_cache_lock = threading.Lock()


def measure_audio(path: str, start: float, dur: float, stopped=None) -> list[dict]:
    """Per-channel peak and RMS of path[start : start + dur] in dBFS, read with ffmpeg's astats. Cached."""
    key = (path, round(start, 3), round(dur, 3), os.path.getmtime(path) if os.path.exists(path) else 0)
    with _cache_lock:
        if key in _cache:
            return _cache[key]
    if not os.path.isfile(path):
        raise SkillError(f"the media file is missing: {os.path.basename(path)}")
    import video  # heavy module: only when a measurement is needed
    try:
        r = video._run([video.ffmpeg_path(), "-hide_banner", "-nostdin", "-ss", f"{max(start, 0):.3f}", "-t", f"{max(dur, 0.05):.3f}",
                        "-i", path, "-vn", "-af", "astats=metadata=0:reset=0", "-f", "null", "-"], timeout=900, stopped=stopped)
    except Exception as e:  # noqa: BLE001
        raise SkillError(f"could not measure the audio of {os.path.basename(path)}: {e}") from e
    chans = parse_astats(r.stderr)
    if not chans:
        raise SkillError(f"{os.path.basename(path)} has no audio to measure")
    with _cache_lock:
        if len(_cache) > 64:
            _cache.clear()
        _cache[key] = chans
    return chans


def _measure_clip(clip: dict, stopped=None) -> list[dict]:
    path = clip.get("mediaPath") or ""
    if not path:
        raise SkillError(f"{clip.get('name', 'the clip')} has no media file to measure (nested sequence or generated clip)")
    start = float(clip.get("inPoint") or 0)
    return measure_audio(path, start, float(clip.get("outPoint") or 0) - start, stopped)


def measure_many(clips: list[dict], stopped=None) -> list:
    """Measure several clips in parallel; each entry is a channel list or the SkillError that stopped it."""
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

def _audio_tracks(ctx) -> list[dict]:
    return ctx.timeline()["tracks"]["audio"]


def track_index(ctx, v) -> int:
    """'a2', 'audio 2', 'track 2', 2 -> zero-based audio track index, checked against the sequence."""
    m = re.search(r"(\d+)", str(v))
    if not m:
        raise SkillError(f"I could not tell which audio track you mean by {v!r}")
    idx = int(m.group(1)) - 1
    n = len(_audio_tracks(ctx))
    if idx < 0 or idx >= n:
        raise SkillError(f"there is no audio track A{idx + 1} (this sequence has {n})")
    return idx


def audio_targets(ctx, track=None) -> tuple[list[dict], list[str]]:
    """The audio clips 'this' means: a whole track, else selected audio, else the audio linked to selected video,
    else the audio under the playhead. Locked tracks are left out (noted). Returns (clips, notes)."""
    tl = ctx.timeline()
    tracks = tl["tracks"]["audio"]
    notes: list[str] = []
    if track is not None:
        idx = track_index(ctx, track)
        clips = [dict(c, track=idx, trackType="audio") for c in tracks[idx]["clips"]]
        if not clips:
            raise SkillError(f"A{idx + 1} has no clips")
    else:
        clips = ctx.selected("audio")
        if not clips:
            tol = 1.5 / ctx.fps
            for v in ctx.selected("video"):    # linked audio of a selected video clip
                for t in tracks:
                    for a in t["clips"]:
                        if a["name"] == v["name"] and abs(a["start"] - v["start"]) <= tol and abs(a["end"] - v["end"]) <= tol:
                            clips.append(dict(a, track=t["index"], trackType="audio"))
        if not clips:
            c = ctx.clip_at(float(tl.get("playhead") or 0), "audio")
            if not c:
                raise SkillError("select an audio clip or put the playhead over one")
            clips = [c]
    open_clips = []
    for c in clips:
        if tracks[c["track"]].get("locked"):
            notes.append(f"A{c['track'] + 1} is locked, so {c['name']} was left alone")
        else:
            open_clips.append(c)
    if not open_clips:
        raise SkillError("; ".join(notes) or "no audio clips to work on")
    return open_clips, notes


def _ref(c: dict) -> dict:
    return {"t": c["track"], "c": c["index"], "name": c["name"], "start": c["start"]}


def _names(clips: list[dict], limit: int = 3) -> str:
    n = [c["name"] for c in clips]
    return ", ".join(n[:limit]) + (f" and {len(n) - limit} more" if len(n) > limit else "")


def _need_approval(ctx, what: str, clips: list[dict]) -> None:
    if len(clips) > BULK and not ctx.approved:
        raise NeedsApproval(f"{what} on {len(clips)} clips?", [c["name"] for c in clips[:12]])


# ================================================================ level changes

def _read_levels(ctx, targets: list[dict]) -> list[dict]:
    r = ctx.pp("nimbusGainRead", {"clipsJson": json.dumps([_ref(c) for c in targets])})
    return r.get("results", [])


def change_levels(ctx, mode: str, value: float | None = None, track=None, force: bool = False) -> str:
    """mode: 'by' (add value dB), 'set' (clip level = value dB), 'normalize' (peak to value dBFS)."""
    targets, notes = audio_targets(ctx, track)
    reads = _read_levels(ctx, targets)
    items: list[dict] = []          # {clip, level, plan}
    problems: list[str] = list(notes)
    work = []
    for c, r in zip(targets, reads):
        if not r.get("ok"):
            problems.append(f"{c['name']}: {r.get('error', 'unreadable')}")
        elif r.get("keyframes"):
            problems.append(f"{c['name']} has volume keyframes, so its level was left alone")
        else:
            work.append((c, float(r["levelDb"])))

    def wants_peak(level):
        return mode == "normalize" or (mode == "by" and value > 0) or (mode == "set" and value > level + 0.05)
    need = [i for i, (c, lvl) in enumerate(work) if wants_peak(lvl)]
    peaks: dict[int, float | None] = {}
    why: dict[int, str] = {}
    for i, res in zip(need, measure_many([work[i][0] for i in need], ctx.stopped)):
        if isinstance(res, SkillError):
            peaks[i], why[i] = None, str(res)
        else:
            peaks[i] = peak_of(res)
    for i, (c, lvl) in enumerate(work):
        pk = peaks.get(i)
        if mode == "by":
            plan = plan_level(pk, lvl, lvl + value, force=force)
        elif mode == "set":
            plan = plan_level(pk, lvl, value, force=force)
        else:
            plan = plan_normalize(pk, lvl, value)
        if plan.status in ("refused", "skipped") and i in why:
            plan.reason = why[i]
        items.append({"clip": c, "level": lvl, "plan": plan, "peak": pk})

    changes = [it for it in items if it["plan"].status in ("ok", "limited")]
    for it in items:
        if it["plan"].status in ("refused", "skipped"):
            problems.append(f"{it['clip']['name']} not changed: {it['plan'].reason}")
    if not changes:
        same = [it for it in items if it["plan"].status == "nochange"]
        if same and not problems:
            return f"{_names([i['clip'] for i in same])} {'is' if len(same) == 1 else 'are'} {same[0]['plan'].reason}. Nothing to change."
        raise SkillError("; ".join(problems) or "nothing to change")
    _need_approval(ctx, {"by": "Change the volume", "set": "Set the volume", "normalize": "Normalize"}[mode],
                   [it["clip"] for it in changes])

    verb = {"by": "Raised" if (value or 0) > 0 else "Lowered", "set": "Set", "normalize": "Normalized"}[mode]
    ops = [dict(_ref(it["clip"]), levelDb=it["plan"].target) for it in changes]
    with ctx.group(f"{verb} audio level"):
        res = ctx.change("nimbusGainSet", {"opsJson": json.dumps(ops)}, undo_steps=len(ops))["results"]
    lines, done = [], []
    for it, row in zip(changes, res):
        c, plan = it["clip"], it["plan"]
        if not row.get("ok"):
            problems.append(f"{c['name']} failed: {row.get('error')}")
        elif not row.get("verified"):
            problems.append(f"{c['name']}: Premiere reports {fmt(row['levelDb'])} dB, not the {fmt(plan.target)} dB I set")
        else:
            peak_now = None if it["peak"] is None else it["peak"] + row["levelDb"]
            done.append((it, row, peak_now))
    if not done:
        raise SkillError("; ".join(problems))
    if len(done) == 1:
        it, row, peak_now = done[0]
        d = row["levelDb"] - it["level"]
        what = {"by": f"{verb} {it['clip']['name']} by {fmt(abs(d))} dB",
                "set": f"Set {it['clip']['name']} to {fmt(row['levelDb'])} dB",
                "normalize": f"Normalized {it['clip']['name']} ({fmt(d)} dB)"}[mode]
        lines.append(f"{what}: level {fmt(it['level'])} to {fmt(row['levelDb'])} dB"
                     + (f", peak now {fmt(peak_now)} dBFS" if peak_now is not None else "") + ".")
        if it["plan"].status == "limited":
            lines.append(f"Limited: {it['plan'].reason}.")
    else:
        tail = {"by": f" by {fmt(abs(value))} dB", "set": f" to {fmt(value)} dB", "normalize": f" to peak {fmt(value)} dBFS"}[mode]
        lines.append(f"{verb} {len(done)} clips ({_names([d[0]['clip'] for d in done])}){tail}, all confirmed in Premiere.")
        for it, row, peak_now in done:
            if it["plan"].status == "limited":
                lines.append(f"{it['clip']['name']} limited to {fmt(row['levelDb'])} dB: {it['plan'].reason}.")
    lines += [p + "." for p in problems]
    return " ".join(lines)


def _by(ctx, direction: int, db=None, amt=None, track=None, force=False) -> str:
    size = amount_db(db, amt)
    if size <= 0:
        raise SkillError("the change has to be more than 0 dB")
    return change_levels(ctx, "by", direction * size, track, force)


# ================================================================ measuring command

def measure_report(ctx, track=None) -> str:
    targets, notes = audio_targets(ctx, track)
    reads = _read_levels(ctx, targets)
    meas = measure_many(targets, ctx.stopped)
    out = []
    for c, r, m in zip(targets, reads, meas):
        if isinstance(m, SkillError):
            out.append(f"{c['name']}: {m}")
            continue
        pk = peak_of(m)
        lvl = float(r["levelDb"]) if r.get("ok") else 0.0
        rms = max((x["rms"] for x in m if x.get("rms") is not None), default=None)
        head = CEILING_DB - (pk + lvl)
        out.append(f"{c['name']}: source peak {fmt(pk)} dBFS, clip level {fmt(lvl)} dB, so it peaks at {fmt(pk + lvl)} dBFS"
                   + (f", average {fmt(rms + lvl)} dB" if rms is not None else "")
                   + (f"; {fmt(head)} dB of headroom" if head > 0.05 else "; no headroom left") + ".")
    return " ".join((out[:6]) + ([f"({len(out) - 6} more clips)"] if len(out) > 6 else []) + [n + "." for n in notes])


# ================================================================ mute clips / tracks, solo

def mute_clips(ctx, muted: bool = True, track=None) -> str:
    targets, notes = audio_targets(ctx, track)
    todo = [c for c in targets if c.get("enabled", True) == muted]       # enabled clips to mute (or disabled to unmute)
    word = "Muted" if muted else "Unmuted"
    if not todo:
        return f"{_names(targets)} {'is' if len(targets) == 1 else 'are'} already {'muted' if muted else 'unmuted'}."
    _need_approval(ctx, "Mute" if muted else "Unmute", todo)
    with ctx.group(f"{word} audio clips"):
        res = ctx.change("nimbusGainClipEnabled", {"opsJson": json.dumps([dict(_ref(c), enabled=not muted) for c in todo])},
                         undo_steps=len(todo))["results"]
    ok = [c for c, r in zip(todo, res) if r.get("ok") and r.get("verified")]
    bad = [f"{c['name']}: {r.get('error') or 'Premiere did not keep the change'}" for c, r in zip(todo, res)
           if not (r.get("ok") and r.get("verified"))]
    if not ok:
        raise SkillError("; ".join(bad))
    return " ".join([f"{word} {_names(ok)}" + (f" ({len(ok)} clips)" if len(ok) > 1 else "") + ", confirmed in Premiere."] + [b + "." for b in bad + notes])


def mute_track(ctx, trk, muted: bool = True) -> str:
    idx = track_index(ctx, trk)
    label = f"A{idx + 1}"
    if bool(_audio_tracks(ctx)[idx].get("muted")) == muted:
        return f"{label} is already {'muted' if muted else 'unmuted'}."
    with ctx.group(f"{'Mute' if muted else 'Unmute'} {label}"):
        row = ctx.change("nimbusGainTrackMute", {"tracksJson": json.dumps([idx]), "muted": muted})["results"][0]
    if not row.get("ok"):
        raise SkillError(row.get("error", "Premiere would not change the track"))
    if not row.get("verified"):
        raise SkillError(f"Premiere still shows {label} as {'muted' if row['muted'] else 'unmuted'}")
    return f"{'Muted' if muted else 'Unmuted'} {label}, confirmed in Premiere."


def solo_tracks(ctx, trk=None, solo: bool = True, exclusive: bool = True) -> str:
    """Solo a track (others unsoloed when exclusive) or unsolo one / all (trk None)."""
    n = len(_audio_tracks(ctx))
    if trk is None:
        if solo:
            raise SkillError("which audio track should I solo, for example A2?")
        ops = [{"index": i, "solo": False} for i in range(n)]
        label = "every audio track"
    else:
        idx = track_index(ctx, trk)
        label = f"A{idx + 1}"
        ops = [{"index": i, "solo": (i == idx) if solo else False} for i in range(n) if (solo and exclusive) or i == idx]
    rows = ctx.change("nimbusGainSolo", {"opsJson": json.dumps(ops)}, undo_steps=0)["results"]
    bad = [r for r in rows if not r.get("ok")]
    if bad:
        raise SkillError(bad[0].get("error", "Premiere would not solo the track"))
    if all(r.get("verified") for r in rows):
        return (f"Soloed {label}" + (" and unsoloed the others" if exclusive and len(ops) > 1 else "") if solo
                else f"Unsoloed {label}") + ", confirmed in Premiere."
    if any(r.get("readable") for r in rows):
        raise SkillError(f"Premiere did not keep the solo state of {label}")
    return f"{'Soloed' if solo else 'Unsoloed'} {label}. Premiere does not report solo state, so I could not confirm it."


# ================================================================ fix one-sided audio

def fix_mono(ctx, use: str = "auto") -> str:
    targets, notes = audio_targets(ctx)
    meas = measure_many(targets, ctx.stopped)
    todo, lines = [], []
    for c, m in zip(targets, meas):
        if isinstance(m, SkillError):
            lines.append(f"{c['name']}: {m}")
            continue
        kind = classify_channels(m)
        eff = mono_effect(kind, use)
        if eff:
            todo.append((c, kind, eff))
        elif kind == "silent":
            lines.append(f"{c['name']} is silent, nothing to fix")
        elif kind == "mono_source":
            lines.append(f"{c['name']} is a single-channel file, which Premiere already plays in both ears")
        else:
            lines.append(f"{c['name']} already has sound on both channels")
    if not todo:
        raise SkillError("; ".join(lines + notes) or "nothing to fix")
    _need_approval(ctx, "Fix one-sided audio", [t[0] for t in todo])
    steps = [("nimbusGainFixMono", {"t": c["track"], "c": c["index"], "name": c["name"], "start": c["start"], "effectName": eff})
             for c, _, eff in todo]
    with ctx.group("Fix one-sided audio"):
        out = ctx.batch(steps, stop_on_error=False)
        ctx.steps += len(steps)
        ctx.stale()
    fixed = []
    for (c, kind, eff), r in zip(todo, out):
        if isinstance(r, dict) and r.get("ok") is False:
            lines.append(f"{c['name']} failed: {r.get('error')}")
        elif r.get("already"):
            lines.append(f"{c['name']} already has {eff}")
        elif r.get("verified"):
            fixed.append((c, kind, eff))
        else:
            lines.append(f"{c['name']}: could not confirm the effect")
    if not fixed:
        raise SkillError("; ".join(lines))
    side = {"left_only": "only the left channel", "right_only": "only the right channel"}
    msg = ", ".join(f"{c['name']} had sound on {side.get(k, 'one side')}; added {e}" for c, k, e in fixed)
    return " ".join([msg + ", confirmed in Premiere."] + [x + "." for x in lines + notes])


# ================================================================ instant commands

_CLIP = r"(?:this|it|that|the clip|this clip|that clip|the audio|this audio)"
_AMT = r"(?:a bit|a little|slightly|a touch|a lot|much|way)"
_BY = r"(?: by (?P<db>{num}) ?(?:db|decibels?))?"
_SDB = r"(?P<db>(?:minus |negative |plus |-)?(?:{num}|zero))"
_TRK = r"(?:a ?\d+|audio (?:track )?\d+|(?:audio )?track \d+)"


@command("gain_louder",
         rf"(?:make|turn|get|bring) {_CLIP}(?: up| louder)(?: (?P<amt>{_AMT}))?{_BY}",
         rf"(?:raise|boost|increase|bump)(?: up)? (?:the )?(?:volume|gain|level|audio)(?: of {_CLIP})?(?: (?P<amt>{_AMT}))?{_BY}",
         rf"louder(?: (?P<amt>{_AMT}))?{_BY}",
         r"(?P<db>{num}) ?(?:db|decibels?) (?:louder|up|more)",
         examples=["make this louder", "make it louder by 4 db", "turn this up a bit", "boost the volume by 6 db", "3 db louder"])
def gain_louder(ctx, db=None, amt=None):
    return _by(ctx, +1, db, amt)


@command("gain_quieter",
         rf"(?:make|turn|get|bring) {_CLIP}(?: down| quieter| softer| lower)(?: (?P<amt>{_AMT}))?{_BY}",
         rf"(?:lower|reduce|drop|decrease|cut|bring down)(?: down)? (?:the )?(?:volume|gain|level|audio)(?: of {_CLIP})?(?: (?P<amt>{_AMT}))?{_BY}",
         rf"(?:quieter|softer)(?: (?P<amt>{_AMT}))?{_BY}",
         r"(?P<db>{num}) ?(?:db|decibels?) (?:quieter|softer|down|less)",
         examples=["make this quieter", "make it quieter by 6 db", "turn this down a bit", "lower the volume by 3 db", "6 db quieter"])
def gain_quieter(ctx, db=None, amt=None):
    return _by(ctx, -1, db, amt)


@command("gain_set_level",
         rf"(?:set|change)(?: the)? (?:volume|level|gain)(?: of {_CLIP})? to {_SDB} ?(?:db|decibels?)?",
         rf"(?:volume|level|gain) (?:to|at) {_SDB} ?(?:db|decibels?)",
         examples=["set the volume to minus 6 db", "set the level to -3 db", "volume at 0 db"])
def gain_set_level(ctx, db):
    v = parse_db(db)
    if v is None:
        raise SkillError(f"I did not understand the level {db!r}")
    return change_levels(ctx, "set", v)


@command("gain_reset_level", rf"reset (?:the )?(?:volume|level|gain)(?: of {_CLIP})?",
         examples=["reset the volume", "reset the level of this clip"])
def gain_reset_level(ctx):
    return change_levels(ctx, "set", 0.0)


@command("gain_normalize",
         rf"normali[sz]e(?: {_CLIP}| the (?:volume|peaks?|levels?|audio))?(?: (?:to|at) (?:a )?(?:peak of )?{_SDB} ?(?:db|dbfs)?)?",
         examples=["normalize this", "normalize the audio", "normalize to -3 db", "normalise it to minus one db"])
def gain_normalize(ctx, db=None):
    v = parse_db(db, NORMALIZE_DB)
    if v > 0:
        v = -abs(v)
    return change_levels(ctx, "normalize", v)


@command("gain_mute_clip", rf"mute(?: {_CLIP})?", examples=["mute this", "mute the clip", "mute it"])
def gain_mute_clip(ctx):
    return mute_clips(ctx, True)


@command("gain_unmute_clip", rf"unmute(?: {_CLIP})?", examples=["unmute this", "unmute the clip"])
def gain_unmute_clip(ctx):
    return mute_clips(ctx, False)


@command("gain_mute_track", rf"mute (?:the )?(?P<trk>{_TRK})", examples=["mute a2", "mute audio track 3", "mute the audio 1"])
def gain_mute_track(ctx, trk):
    return mute_track(ctx, trk, True)


@command("gain_unmute_track", rf"unmute (?:the )?(?P<trk>{_TRK})", examples=["unmute a2", "unmute audio 1"])
def gain_unmute_track(ctx, trk):
    return mute_track(ctx, trk, False)


@command("gain_solo", rf"solo (?:the )?(?P<trk>{_TRK})", examples=["solo a1", "solo audio track 2", "solo the track 3"])
def gain_solo(ctx, trk):
    return solo_tracks(ctx, trk, True)


@command("gain_unsolo", rf"(?:unsolo|un-solo|turn off solo on) (?:the )?(?P<trk>{_TRK})",
         r"(?:unsolo|un-solo|clear solo|turn off solo|solo off)(?: all| everything)?(?: tracks)?",
         examples=["unsolo a1", "clear solo", "unsolo everything"])
def gain_unsolo(ctx, trk=None):
    return solo_tracks(ctx, trk, False)


@command("gain_fix_mono",
         r"fix (?:the |this |my )?(?:mono|one[- ]sided|one[- ]channel|left[- ]only|right[- ]only) (?:audio|sound)(?: (?:on|in) (?:this|it|the clip))?",
         r"(?:fix|repair) (?:the |this )?(?:audio|sound) (?:that(?:'s| is) )?only (?:in|on|from|coming from) (?:one|the left|the right|my left|my right) (?:side|ear|channel|speaker)",
         r"(?:the |this )?(?:audio|sound) is only (?:in|on|coming from) (?:the |my )?(?:left|right|one) (?:side|ear|channel|speaker)",
         r"make (?:this|it|the audio|the sound) (?:play |come out |work )?(?:in|on|through) both (?:ears|sides|channels|speakers)",
         examples=["fix the mono audio", "fix the audio only in one ear", "the audio is only in the left ear", "make this play in both ears"])
def gain_fix_mono(ctx):
    return fix_mono(ctx)


@command("gain_peak", rf"how loud is {_CLIP}", rf"(?:check|what(?:'s| is)) (?:the )?(?:peak|peaks|headroom)(?: level)?(?: of {_CLIP})?",
         examples=["how loud is this", "what is the peak level", "check the headroom"])
def gain_peak(ctx):
    return measure_report(ctx)


# ================================================================ AI tools

def _flag(v, default: bool) -> bool:
    return default if v is None else (v if isinstance(v, bool) else str(v).strip().lower() in ("1", "true", "yes", "on"))


@tool("gain_adjust",
      "Make audio clips louder or quieter by N dB, or set an exact clip level. Measures the source peak first and limits "
      "or refuses a boost that would clip. Targets the selected clips, else the clip under the playhead, or a whole audio track.",
      {"by_db": "number, positive = louder, negative = quieter (default 3 louder when nothing given)",
       "set_db": "number, optional: set the clip level to this exact dB (0 = original) instead of by_db",
       "track": "optional audio track number (2 = A2): every clip on it",
       "allow_clipping": "true to skip the headroom check (default false)"},
      keywords=["volume", "louder", "quieter", "gain", "level", "boost", "lower", "decibel", "clip", "headroom"])
def gain_adjust_tool(ctx, by_db=None, set_db=None, track=None, allow_clipping=None):
    force = _flag(allow_clipping, False)
    if set_db is not None:
        v = parse_db(set_db)
        if v is None:
            raise SkillError(f"set_db must be a number of dB, got {set_db!r}")
        return change_levels(ctx, "set", v, track, force)
    v = parse_db(by_db, 3.0)
    if v == 0:
        raise SkillError("by_db is 0, so nothing would change")
    return change_levels(ctx, "by", v, track, force)


@tool("gain_peak_normalize",
      "Peak-normalize audio clips so their loudest sample sits at a target (default -1 dBFS) by setting each clip's level. "
      "Not loudness matching: use it to get clips to a consistent peak. Quiet clips are capped at Premiere's +15 dB.",
      {"target_db": "number, peak target in dBFS (default -1)", "track": "optional audio track number: every clip on it"},
      keywords=["normalize", "normalise", "peak", "level", "even out"])
def gain_normalize_tool(ctx, target_db=None, track=None):
    v = parse_db(target_db, NORMALIZE_DB)
    return change_levels(ctx, "normalize", -abs(v) if v > 0 else v, track)


@tool("gain_mute",
      "Mute or unmute audio: selected/playhead clips (disables them), or one whole audio track.",
      {"muted": "true to mute, false to unmute (default true)", "track": "optional audio track number (2 = A2)",
       "whole_track": "true to mute the whole track `track` instead of its clips (default false)"},
      keywords=["mute", "unmute", "silence", "disable audio", "track", "clip"])
def gain_mute_tool(ctx, muted=None, track=None, whole_track=None):
    m = _flag(muted, True)
    if track is not None and _flag(whole_track, False):
        return mute_track(ctx, track, m)
    return mute_clips(ctx, m, track)


@tool("gain_solo_track",
      "Solo an audio track so only it is heard (other tracks are unsoloed), or clear solo.",
      {"track": "audio track number (2 = A2); omit with solo=false to clear every track", "solo": "true to solo, false to unsolo (default true)",
       "exclusive": "true (default) unsolos the other tracks"},
      keywords=["solo", "isolate", "listen", "track", "unsolo"])
def gain_solo_tool(ctx, track=None, solo=None, exclusive=None):
    return solo_tracks(ctx, track, _flag(solo, True), _flag(exclusive, True))


@tool("gain_fix_one_sided",
      "Fix audio that plays in only one ear or channel: measures both channels and copies the good one over the empty one "
      "(Fill Left with Right / Fill Right with Left). Reports and changes nothing when both sides already have sound.",
      {"use": "auto (default, picks the side that has sound) | left | right (force which side to copy)"},
      keywords=["mono", "one ear", "left", "right", "channel", "stereo", "one-sided", "dual mono"])
def gain_fix_mono_tool(ctx, use="auto"):
    return fix_mono(ctx, use or "auto")


@tool("gain_measure",
      "Read-only: report each target clip's source peak (dBFS), clip level, resulting peak, and headroom.",
      {"track": "optional audio track number: every clip on it"},
      keywords=["peak", "loudness", "headroom", "measure", "how loud", "clipping", "level"])
def gain_measure_tool(ctx, track=None):
    return measure_report(ctx, track)
