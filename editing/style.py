"""Editing style memory: learn how the user edits, keep it as a profile, and hand other skills the numbers to match it.

What it reads (one read-only bridge call, nimbusStyleScan in host/nimbus/style.jsx; any sequence, no need to open it):
  shot length          the real visual cuts (every track's clip edges merged, graphics and adjustment layers left out)
  transitions          which ones, how long, and how many cuts get one
  zoom                 Scale keyframes (push-ins) and static punch-ins, how big, how often
  captions             native caption tracks, or caption/subtitle graphics laid over the video
  music and voice      levels in dB, ducking depth, fades on the music
  colour               Lumetri on how many clips, and the other effects used most
  silence tolerance    jump cuts (two clips from one source with a pause cut out) and how long the cut pauses were
  intro and outro      first and last shot, title and end card, fade in and out

The profile is a JSON file in the Nimbus config folder (style-profile.json). It stores each analysed sequence's numbers
(so learning the same sequence again replaces it, never double counts) and recomputes the summary from them. The
user can also state a habit ("my shots are about 2 seconds"); stated habits win over measured ones.

Everything measured here is an approximation of taste, and says so: the jump-cut pause is read from the source gap,
music is told from voice by track name or audio-only files, fades are seen only when they are transitions.
Pure functions (analyse_scan, aggregate, build_plan, compare) are unit-tested without Premiere. Nothing here changes
the timeline: the plan only names the skills and arguments to use.
"""
from __future__ import annotations

import bisect
import collections
import json
import os
import re
import statistics
import sys
import threading
import time

from .core import NeedsApproval, SkillError, command, num, tool

# ================================================================ settings

PROFILE_VERSION = 1
MAX_SEQUENCES = 30          # the profile remembers this many analysed sequences (oldest dropped)
MIN_SHOTS = 3               # a sequence with fewer shots teaches nothing
MAX_RAW = 300               # raw numbers kept per sequence for each measure
SCAN_TIMEOUT = 120.0
GRAPHIC_RX = re.compile(r"caption|subtitle|\bsubs?\b|lower.?third|\btitle|graphic|\btext\b|logo|end ?card|end ?screen|mogrt|\bbug\b", re.I)
CAPTION_RX = re.compile(r"caption|subtitle|\bsubs?\b", re.I)
ADJUST_RX = re.compile(r"adjustment", re.I)
MUSIC_RX = re.compile(r"music|song|bgm|score|soundtrack|instrumental|\bbed\b|\bbeat\b", re.I)
SFX_RX = re.compile(r"sfx|sound ?fx|foley|whoosh|riser|impact|ambien", re.I)
AUDIO_EXT = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".aif", ".aiff"}

# Stated habits: key -> (plan section, field). The only keys style_set accepts.
OVERRIDE_KEYS = {
    "shot_seconds": "typical shot length in seconds",
    "min_pause": "shortest pause to cut, seconds",
    "transition": "name of the transition you use, or none",
    "transition_seconds": "transition length in seconds",
    "zoom_percent": "how much you punch in, percent",
    "captions": "true if you always caption, false if never",
    "music_db": "music level under speech, dB",
    "duck_db": "how far music dips under speech, dB",
    "fade_out_seconds": "music fade-out length, seconds",
    "intro_seconds": "length of your first shot, seconds",
    "outro_seconds": "length of your last shot, seconds",
}

_lock = threading.Lock()


# ================================================================ small maths

def r2(x, places: int = 2):
    return None if x is None else round(float(x), places)


def median(xs):
    xs = [x for x in xs if x is not None]
    return statistics.median(xs) if xs else None


def percentile(xs, p: float):
    """p in 0..100, linear between the nearest values. None for an empty list."""
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    if len(xs) == 1:
        return float(xs[0])
    k = (len(xs) - 1) * p / 100.0
    lo = int(k)
    hi = min(lo + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def clamp(x, lo, hi):
    return max(lo, min(hi, x))


def sample(xs, n: int = MAX_RAW):
    """At most n values spread evenly through xs (keeps the shape of a long list)."""
    xs = list(xs)
    if len(xs) <= n:
        return xs
    return [xs[int(i * len(xs) / n)] for i in range(n)]


def mmss(seconds: float) -> str:
    s = int(round(seconds))
    return f"{s // 60}:{s % 60:02d}"


def pacing_label(med: float | None) -> str:
    if med is None:
        return "unknown"
    if med <= 1.5:
        return "very fast"
    if med <= 3:
        return "fast"
    if med <= 6:
        return "medium"
    if med <= 12:
        return "slow"
    return "long takes"


def transition_rate(transitions: int, edits: int) -> float:
    """Share of edits that carry a transition. A transition sits on a cut, so the cut is already in edits."""
    return clamp(transitions / max(edits, transitions), 0.0, 1.0) if (edits or transitions) else 0.0


def seq_key(m: dict) -> str:
    """What makes two analysed sequences the same one: the Premiere id, else the lower-case name."""
    return (m.get("id") or "").strip() or ("name:" + (m.get("name") or "").strip().lower())


def transition_label(rate: float) -> str:
    if rate < 0.05:
        return "hard cuts"
    if rate < 0.3:
        return "occasional transitions"
    return "frequent transitions"


# ================================================================ reading one sequence scan (pure)

def _clips(track: dict) -> list[dict]:
    return [c for c in track.get("clips", []) if not c.get("off") and c.get("e", 0) > c.get("s", 0)]


def classify_audio(track: dict, clip: dict) -> str:
    """'music', 'sfx' or 'voice' for one audio clip: by track name, then audio-only file type and length."""
    tname = track.get("name", "") or ""
    if SFX_RX.search(tname):
        return "sfx"
    if MUSIC_RX.search(tname):
        return "music"
    base = os.path.basename(clip.get("m", "") or clip.get("n", "") or "")
    ext = os.path.splitext(base)[1].lower()
    if ext in AUDIO_EXT:
        return "sfx" if clip["e"] - clip["s"] < 6 else "music"
    if MUSIC_RX.search(clip.get("n", "") or "") and not ext:
        return "music"
    return "voice"


def visual_shots(intervals: list[tuple[float, float]], fps: float) -> tuple[list[tuple[int, int]], int]:
    """Shots as (start_frame, end_frame) from every video clip's edges merged: a b-roll laid over an interview makes
    three shots, not one. Uncovered stretches are not shots. Returns (shots, edits) where edits counts the places
    two shots touch (a real cut that a transition could sit on)."""
    if not intervals:
        return [], 0
    ivs = sorted((round(s * fps), round(e * fps)) for s, e in intervals)
    starts = [s for s, _ in ivs]
    max_end, m = [], -1
    for _, e in ivs:
        m = max(m, e)
        max_end.append(m)
    pts = sorted({p for iv in ivs for p in iv})
    shots = []
    for a, b in zip(pts, pts[1:]):
        if b - a < 2:
            continue
        mid = (a + b) / 2.0
        i = bisect.bisect_right(starts, mid) - 1
        if i >= 0 and max_end[i] > mid:
            shots.append((a, b))
    edits = sum(1 for x, y in zip(shots, shots[1:]) if x[1] == y[0])
    return shots, edits


def _main_track(tracks: list[dict], is_shot) -> dict | None:
    """The video track that carries most of the picture."""
    best, best_len = None, 0.0
    for t in tracks:
        total = sum(c["e"] - c["s"] for c in _clips(t) if is_shot(c))
        if total > best_len:
            best, best_len = t, total
    return best


def jump_cuts(track: dict | None, fps: float) -> dict:
    """Pairs of neighbouring clips on one track that are the same source with a stretch skipped between them."""
    out = {"pairs": 0, "jumps": 0, "pauses": []}
    if not track:
        return out
    cl = sorted(_clips(track), key=lambda c: c["s"])
    tol = 2.0 / fps
    for a, b in zip(cl, cl[1:]):
        if b["s"] - a["e"] > tol:
            continue                                  # a gap, not a cut
        out["pairs"] += 1
        if not a.get("m") or a.get("m") != b.get("m") or abs(a.get("sp", 1) - 1) > 0.01 or abs(b.get("sp", 1) - 1) > 0.01:
            continue
        skip = b.get("i", 0) - a.get("o", 0)
        if 0.12 <= skip <= 8.0:
            out["jumps"] += 1
            out["pauses"].append(round(skip, 2))
    return out


def _gaps(track: dict | None, fps: float) -> list[float]:
    if not track:
        return []
    cl = sorted(_clips(track), key=lambda c: c["s"])
    return [round(b["s"] - a["e"], 2) for a, b in zip(cl, cl[1:]) if b["s"] - a["e"] > 2.0 / fps]


def analyse_scan(seq: dict) -> dict:
    """One scanned sequence -> flat metrics (numbers only). Shape is documented by the keys below."""
    fps = float(seq.get("fps") or 30)
    vtracks = [t for t in seq.get("tracks", {}).get("video", []) if not t.get("muted")]
    atracks = [t for t in seq.get("tracks", {}).get("audio", []) if not t.get("muted")]
    all_v = [c for t in vtracks for c in _clips(t)]
    graphics = [c for c in all_v if GRAPHIC_RX.search(c.get("n", "") or "")]
    adjust = [c for c in all_v if ADJUST_RX.search(c.get("n", "") or "") and c not in graphics]
    gid = {id(c) for c in graphics} | {id(c) for c in adjust}
    footage = [c for c in all_v if id(c) not in gid]
    is_shot = lambda c: id(c) not in gid                                    # noqa: E731
    shots, edits = visual_shots([(c["s"], c["e"]) for c in footage], fps)
    lengths = [(b - a) / fps for a, b in shots]
    covered = sum(lengths)
    duration = max([c["e"] for c in all_v + [c for t in atracks for c in _clips(t)]] or [0.0])
    main = _main_track(vtracks, is_shot)

    m: dict = {"name": seq.get("name", ""), "id": seq.get("id", ""), "fps": fps, "seconds": r2(duration),
               "covered": r2(covered), "shots": len(shots), "edits": edits, "analysed": int(time.time()),
               "truncated": bool(seq.get("truncated"))}
    m["shot_lengths"] = [round(x, 2) for x in sample(lengths)]

    # ---- transitions
    vtr = [(tr, x) for tr in vtracks for x in tr.get("tr", [])]
    vnames = [(x.get("n") or "Unknown transition") for _, x in vtr]
    m["v_transitions"] = len(vtr)
    m["v_transition_names"] = dict(collections.Counter(vnames))
    m["v_transition_seconds"] = [round(x["e"] - x["s"], 2) for _, x in vtr if x["e"] > x["s"]][:MAX_RAW]
    m["a_transitions"] = sum(len(t.get("tr", [])) for t in atracks)

    # ---- silence tolerance
    jc = jump_cuts(main, fps)
    gaps = _gaps(main, fps)
    m.update(main_pairs=jc["pairs"], jump_cuts=jc["jumps"], jump_pauses=jc["pauses"][:MAX_RAW], main_gaps=len(gaps),
             main_gap_seconds=gaps[:MAX_RAW])

    # ---- zoom
    animated, punches, amounts, directions, pos_anim = 0, 0, [], collections.Counter(), 0
    static_amounts = []
    for c in footage:
        if c.get("sk", 0) >= 2:
            animated += 1
            sv = c.get("sv")
            if sv and sv[0]:
                amounts.append(round(abs(sv[1] / sv[0] - 1) * 100, 1))
                directions["in" if sv[1] >= sv[0] else "out"] += 1
        elif c.get("scale") is not None and 104 <= c["scale"] <= 250:
            punches += 1
            static_amounts.append(round(c["scale"] - 100, 1))
        if c.get("pk", 0) >= 2:
            pos_anim += 1
    m.update(footage_clips=len(footage), zoom_animated=animated, zoom_static=punches, zoom_amounts=amounts[:MAX_RAW],
             zoom_static_amounts=static_amounts[:MAX_RAW], zoom_in=directions["in"], zoom_out=directions["out"],
             position_animated=pos_anim)

    # ---- colour and effects
    fx = collections.Counter()
    for c in footage + adjust:
        for name in c.get("fx", []):
            fx[name] += 1
    m["lumetri_clips"] = sum(1 for c in footage if c.get("lum"))
    m["lumetri_adjustment"] = sum(1 for c in adjust if c.get("lum"))
    m["adjustment_layers"] = len(adjust)
    m["effects"] = dict(fx.most_common(12))

    # ---- captions
    cap = seq.get("captions") or {}
    overlay = [c for c in graphics if CAPTION_RX.search(c.get("n", "") or "")]
    m.update(caption_tracks=int(cap.get("tracks", 0) or 0), caption_native_clips=int(cap.get("clips", 0) or 0),
             caption_known=bool(cap.get("known")), caption_overlay=len(overlay),
             caption_overlay_seconds=r2(sum(c["e"] - c["s"] for c in overlay)),
             graphics=len(graphics))

    # ---- audio
    music, voice, sfx = [], [], []
    for t in atracks:
        for c in _clips(t):
            {"music": music, "voice": voice, "sfx": sfx}[classify_audio(t, c)].append((t, c))
    m["music_clips"] = len(music)
    m["sfx_clips"] = len(sfx)
    m["music_seconds"] = r2(sum(c["e"] - c["s"] for _, c in music))
    m["music_db"] = [c["db"] for _, c in music if c.get("db") is not None and c.get("keys", 0) < 4][:MAX_RAW]
    m["voice_db"] = [c["db"] for _, c in voice if c.get("db") is not None and c.get("keys", 0) < 4][:MAX_RAW]
    ducked = [c for _, c in music if c.get("keys", 0) >= 4 and c.get("kmax") is not None and c["kmax"] - c["kmin"] >= 3]
    m["music_ducked"] = len(ducked)
    m["duck_depths"] = [round(c["kmax"] - c["kmin"], 1) for c in ducked][:MAX_RAW]
    m["music_level_when_up"] = [c["kmax"] for c in ducked][:MAX_RAW]
    # music fades: audio transitions on the music tracks that touch the start or the end of the music
    fade_in = fade_out = None
    if music:
        mstart = min(c["s"] for _, c in music)
        mend = max(c["e"] for _, c in music)
        names = {id(t) for t, _ in music}
        for t in atracks:
            if id(t) not in names:
                continue
            for x in t.get("tr", []):
                if x["s"] <= mstart + 0.35 and x["e"] > x["s"]:
                    fade_in = round(x["e"] - x["s"], 2)
                if x["e"] >= mend - 0.35 and x["e"] > x["s"]:
                    fade_out = round(x["e"] - x["s"], 2)
        m["music_start"] = r2(mstart)
        m["music_end_gap"] = r2(duration - mend)
    m["music_fade_in"], m["music_fade_out"] = fade_in, fade_out

    # ---- intro and outro
    first = lengths[0] if lengths else None
    last = lengths[-1] if lengths else None
    m["first_shot"], m["last_shot"] = r2(first), r2(last)
    titles = sorted((c for c in graphics if not CAPTION_RX.search(c.get("n", "") or "")), key=lambda c: c["s"])
    m["intro_title"] = bool(titles and titles[0]["s"] <= 10)
    m["outro_card"] = bool(titles and titles[-1]["s"] >= duration - 15 and titles[-1]["s"] > 10 and duration > 25)
    m["fade_in"] = any(x["s"] <= 0.35 for _, x in vtr)
    m["fade_out"] = any(x["e"] >= duration - 0.35 for _, x in vtr)
    if duration >= 45 and covered > 0 and shots:
        early = sum(1 for a, _ in shots if a / fps < 15)
        m["front_load"] = r2((early / 15.0) / (len(shots) / covered), 2)     # >1: faster cutting in the first 15 s
    return m


# ================================================================ combining sequences into a profile (pure)

def aggregate(per_seq: list[dict]) -> dict:
    """The profile's summary traits from the stored per-sequence metrics (pooled raw numbers, summed counts)."""
    ms = [m for m in per_seq if m.get("shots", 0) >= MIN_SHOTS]
    if not ms:
        return {}
    S = lambda k: sum(m.get(k, 0) or 0 for m in ms)                          # noqa: E731
    pool = lambda k: [x for m in ms for x in (m.get(k) or [])]               # noqa: E731
    lengths = pool("shot_lengths")
    covered, shots = S("covered"), S("shots")
    minutes = covered / 60.0 or 1e-9
    t: dict = {"sequences": len(ms), "shots": shots, "minutes": r2(sum(m.get("seconds", 0) for m in ms) / 60.0)}

    med = median(lengths)
    t["pacing"] = {"median": r2(med), "mean": r2(statistics.fmean(lengths)), "p25": r2(percentile(lengths, 25)),
                   "p75": r2(percentile(lengths, 75)), "p90": r2(percentile(lengths, 90)),
                   "shortest": r2(min(lengths)), "longest": r2(max(lengths)),
                   "cuts_per_minute": r2(shots / minutes, 1), "label": pacing_label(med),
                   "front_load": r2(median([m.get("front_load") for m in ms if m.get("front_load") is not None]))}

    names: collections.Counter = collections.Counter()
    for m in ms:
        names.update(m.get("v_transition_names") or {})
    vt, edits = S("v_transitions"), S("edits")
    rate = transition_rate(vt, edits)
    secs = pool("v_transition_seconds")
    t["transitions"] = {"rate": r2(rate, 3), "count": vt, "per_minute": r2(vt / minutes, 1),
                        "top": names.most_common(4), "seconds": r2(median(secs)), "label": transition_label(rate),
                        "audio_count": S("a_transitions")}

    pairs, jumps = S("main_pairs"), S("jump_cuts")
    pauses = pool("jump_pauses")
    gaps = pool("main_gap_seconds")
    t["silence"] = {"jump_cut_pct": r2(jumps / pairs, 3) if pairs else 0.0, "jump_cuts": jumps,
                    "pause_median": r2(median(pauses)), "pause_p10": r2(percentile(pauses, 10)),
                    "pause_p90": r2(percentile(pauses, 90)), "gaps": S("main_gaps"), "gap_median": r2(median(gaps))}

    clips = S("footage_clips") or 1
    amounts, statics = pool("zoom_amounts"), pool("zoom_static_amounts")
    zin, zout = S("zoom_in"), S("zoom_out")
    animated, static = S("zoom_animated"), S("zoom_static")
    t["zoom"] = {"animated_pct": r2(animated / clips, 3), "static_pct": r2(static / clips, 3),
                 "amount_median": r2(median(amounts), 1), "static_median": r2(median(statics), 1),
                 "direction": "in" if zin >= zout else "out", "per_minute": r2((animated + static) / minutes, 1),
                 "every_seconds": r2(covered / (animated + static), 1) if animated + static else None,
                 "position_animated_pct": r2(S("position_animated") / clips, 3)}

    overlay, native = S("caption_overlay"), S("caption_native_clips")
    ntracks = S("caption_tracks")
    present = native > 0 or ntracks > 0 or overlay >= 3
    seqs_with = sum(1 for m in ms if m.get("caption_native_clips", 0) > 0 or m.get("caption_tracks", 0) > 0 or m.get("caption_overlay", 0) >= 3)
    kind = "none"
    if present:
        kind = "both" if (native or ntracks) and overlay >= 3 else ("native" if (native or ntracks) else "overlay")
    t["captions"] = {"present": present, "kind": kind, "sequences_with": seqs_with, "share": r2(seqs_with / len(ms), 2),
                     "known": any(m.get("caption_known") for m in ms)}

    music_db, voice_db = pool("music_db"), pool("voice_db")
    up = pool("music_level_when_up")
    mdb = median(music_db) if music_db else median(up)
    depth = pool("duck_depths")
    fades_out = [m["music_fade_out"] for m in ms if m.get("music_fade_out")]
    fades_in = [m["music_fade_in"] for m in ms if m.get("music_fade_in")]
    with_music = sum(1 for m in ms if m.get("music_clips"))
    t["audio"] = {"music_share": r2(with_music / len(ms), 2), "music_db": r2(mdb, 1), "voice_db": r2(median(voice_db), 1),
                  "music_under_voice_db": r2(mdb - median(voice_db), 1) if mdb is not None and voice_db else None,
                  "ducks": S("music_ducked") > 0, "duck_depth": r2(median(depth), 1),
                  "fade_out": r2(median(fades_out)), "fade_in": r2(median(fades_in)),
                  "sfx_clips": S("sfx_clips")}

    fx: collections.Counter = collections.Counter()
    for m in ms:
        fx.update(m.get("effects") or {})
    lum = S("lumetri_clips")
    t["colour"] = {"lumetri_pct": r2(lum / clips, 3), "adjustment_layers": S("adjustment_layers"),
                   "lumetri_on_adjustment": S("lumetri_adjustment") > 0}
    t["effects"] = fx.most_common(8)

    n = len(ms)
    t["structure"] = {"intro_seconds": r2(median([m.get("first_shot") for m in ms])),
                      "outro_seconds": r2(median([m.get("last_shot") for m in ms])),
                      "intro_title": sum(1 for m in ms if m.get("intro_title")) * 2 >= n,
                      "outro_card": sum(1 for m in ms if m.get("outro_card")) * 2 >= n,
                      "fade_in": sum(1 for m in ms if m.get("fade_in")) * 2 >= n,
                      "fade_out": sum(1 for m in ms if m.get("fade_out")) * 2 >= n,
                      "length_median": r2(median([m.get("seconds") for m in ms]))}
    return t


def merge_sequences(stored: list[dict], new: list[dict]) -> list[dict]:
    """Add analysed sequences; one with the same id (else the same name) replaces its old numbers."""
    by = collections.OrderedDict((seq_key(m), m) for m in stored)
    for m in new:
        by.pop(seq_key(m), None)
        by[seq_key(m)] = m
    out = list(by.values())
    return out[-MAX_SEQUENCES:]


# ================================================================ the profile file

def profile_path() -> str:
    env = os.environ.get("NIMBUS_STYLE_PROFILE")
    if env:
        return env
    if sys.platform.startswith("win"):
        base = os.path.join(os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Roaming"), "nimbus")
    else:
        base = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(os.path.expanduser("~"), ".config")), "nimbus")
    return os.path.join(base, "style-profile.json")


def empty_profile() -> dict:
    return {"version": PROFILE_VERSION, "updated": None, "sequences": [], "traits": {}, "overrides": {}}


def load_profile() -> dict:
    path = profile_path()
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        if not isinstance(d, dict):
            raise ValueError("not an object")
    except FileNotFoundError:
        return empty_profile()
    except (OSError, ValueError):
        try:                                    # unreadable: keep it aside instead of silently overwriting it
            os.replace(path, path + ".bad")
        except OSError:
            pass
        return empty_profile()
    for k, v in empty_profile().items():
        d.setdefault(k, v)
    return d


def save_profile(p: dict) -> None:
    path = profile_path()
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    p["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(p, f, indent=1, ensure_ascii=False)
    os.replace(tmp, path)


def learn_into(profile: dict, metrics: list[dict]) -> dict:
    profile["sequences"] = merge_sequences(profile.get("sequences", []), metrics)
    profile["traits"] = aggregate(profile["sequences"])
    profile["version"] = PROFILE_VERSION
    return profile


# ================================================================ describing a profile (pure)

def headline(t: dict) -> str:
    """One short sentence: how this editor cuts."""
    if not t:
        return "no style learned yet"
    p, tr = t["pacing"], t["transitions"]
    bits = [f"{p['label']} cuts, median shot {p['median']} s", tr["label"]]
    if t["captions"]["present"]:
        bits.append("captions")
    if t["zoom"]["animated_pct"] + t["zoom"]["static_pct"] >= 0.1:
        bits.append("punch-ins and zooms")
    if t["silence"]["jump_cut_pct"] >= 0.25:
        bits.append("jump cuts")
    return ", ".join(bits)


def describe(profile: dict) -> str:
    t = profile.get("traits") or {}
    ov = profile.get("overrides") or {}
    if not t and not ov:
        return "I have not learned your style yet. Open a finished sequence and say: learn my style."
    lines = []
    if t:
        p, tr, si, z, c, a, co, st = (t[k] for k in ("pacing", "transitions", "silence", "zoom", "captions", "audio", "colour", "structure"))
        lines.append(f"Your style, from {t['sequences']} sequence{'s' if t['sequences'] != 1 else ''} "
                     f"({t['shots']} shots, {t['minutes']} min): {headline(t)}.")
        lines.append(f"Pacing: median shot {p['median']} s (typical {p['p25']} to {p['p75']} s, longest usual {p['p90']} s), "
                     f"{p['cuts_per_minute']} cuts a minute.")
        if tr["count"]:
            top = ", ".join(f"{n} x{k}" for n, k in tr["top"][:3])
            lines.append(f"Transitions: {int(round(tr['rate'] * 100))}% of edits have one ({top}), usually {tr['seconds']} s.")
        else:
            lines.append("Transitions: none, you cut hard.")
        if z["animated_pct"] + z["static_pct"] > 0:
            parts = []
            if z["amount_median"]:
                parts.append(f"slow {z['direction']}s of {z['amount_median']}%")
            if z["static_median"]:
                parts.append(f"fixed punch-ins of {z['static_median']}%")
            lines.append(f"Zoom: {int(round((z['animated_pct'] + z['static_pct']) * 100))}% of clips, about every "
                         f"{z['every_seconds']} s: " + (" and ".join(parts) or "mixed moves") + ".")
        else:
            lines.append("Zoom: you rarely add zooms.")
        lines.append("Captions: " + (f"yes ({c['kind']})" if c["present"] else
                                     ("no" if c["known"] else "none found (native caption tracks could not be read in this Premiere)")) + ".")
        if a["music_share"]:
            aud = f"Music in {int(round(a['music_share'] * 100))}% of edits"
            if a["music_under_voice_db"] is not None:
                aud += f", about {abs(a['music_under_voice_db'])} dB {'below' if a['music_under_voice_db'] <= 0 else 'above'} the voice"
            elif a["music_db"] is not None:
                aud += f" at {a['music_db']} dB"
            if a["ducks"]:
                aud += f", ducked {a['duck_depth']} dB under speech"
            if a["fade_out"]:
                aud += f", fades out over {a['fade_out']} s"
            lines.append(aud + ".")
        else:
            lines.append("Music: none found.")
        lines.append(f"Colour: Lumetri on {int(round(co['lumetri_pct'] * 100))}% of clips"
                     + (", plus an adjustment layer" if co["lumetri_on_adjustment"] else "") + ".")
        if si["jump_cuts"]:
            lines.append(f"Silence: {int(round(si['jump_cut_pct'] * 100))}% of cuts are jump cuts, pauses removed are usually "
                         f"{si['pause_p10']} to {si['pause_p90']} s.")
        else:
            lines.append("Silence: you do not jump-cut pauses, natural gaps stay.")
        lines.append(f"Structure: opens on a {st['intro_seconds']} s shot" + (" with a title" if st["intro_title"] else "")
                     + (", fades in" if st["fade_in"] else "") + f"; ends on a {st['outro_seconds']} s shot"
                     + (" with an end card" if st["outro_card"] else "") + (", fades out" if st["fade_out"] else "") + ".")
        if t["effects"]:
            lines.append("Effects you reach for: " + ", ".join(f"{n} x{k}" for n, k in t["effects"][:5]) + ".")
    if ov:
        lines.append("Stated by you: " + ", ".join(f"{k} = {v}" for k, v in ov.items()) + ".")
    return "\n".join(lines)


# ================================================================ the plan: parameters other skills should use (pure)

def _confidence(t: dict) -> str:
    n, s = t.get("sequences", 0), t.get("shots", 0)
    if n >= 3 and s >= 60:
        return "high"
    if n >= 2 or s >= 40:
        return "medium"
    return "low"


def build_params(t: dict, overrides: dict | None = None) -> dict:
    """Numbers per area. Measured traits first, neutral defaults where nothing was measured, stated habits last."""
    ov = overrides or {}
    p = (t or {}).get("pacing") or {}
    tr = (t or {}).get("transitions") or {}
    si = (t or {}).get("silence") or {}
    z = (t or {}).get("zoom") or {}
    c = (t or {}).get("captions") or {}
    a = (t or {}).get("audio") or {}
    co = (t or {}).get("colour") or {}
    st = (t or {}).get("structure") or {}

    shot = p.get("median") or 3.0
    pacing = {"target_shot_seconds": shot, "usual_range": [p.get("p25") or round(shot * 0.6, 2), p.get("p75") or round(shot * 1.6, 2)],
              "longest_usual": p.get("p90") or round(shot * 3, 2), "cuts_per_minute": p.get("cuts_per_minute"), "label": p.get("label")}

    jp = si.get("pause_p10")
    if si.get("jump_cuts", 0) >= 3 and jp is not None:
        min_pause = round(clamp(jp + 0.2, 0.25, 1.2), 2)
    else:
        min_pause = None
    sens = "gentle" if min_pause is None else ("tight" if min_pause < 0.4 else "normal")
    silence = {"remove_pauses": min_pause is not None, "min_pause": min_pause or 0.8, "pad": 0.1, "sensitivity": sens,
               "jump_cut_pct": si.get("jump_cut_pct", 0.0)}

    top = tr.get("top") or []
    trans_use = (tr.get("rate") or 0) >= 0.15
    transitions = {"use": trans_use, "name": (top[0][0] if top else "Cross Dissolve"),
                   "seconds": clamp(tr.get("seconds") or 0.5, 0.1, 2.0), "rate": tr.get("rate", 0.0), "label": tr.get("label", "hard cuts")}

    if (z.get("animated_pct") or 0) >= 0.15:
        zoom = {"mode": "motion", "percent": z.get("amount_median") or 12.0, "direction": z.get("direction", "in"),
                "every_seconds": z.get("every_seconds")}
    elif (z.get("static_pct") or 0) >= 0.1:
        zoom = {"mode": "punch", "percent": z.get("static_median") or 15.0, "direction": "in", "every_seconds": z.get("every_seconds")}
    else:
        zoom = {"mode": "none", "percent": None, "direction": None, "every_seconds": None}

    cap_kind = {"native": "track", "overlay": "styled", "both": "styled"}.get(c.get("kind"), "track")
    captions = {"use": bool(c.get("present")), "kind": cap_kind}

    audio = {"music": (a.get("music_share") or 0) >= 0.5, "music_db": a.get("music_db"), "voice_db": a.get("voice_db"),
             "music_under_voice_db": a.get("music_under_voice_db"),
             "duck_db": a.get("duck_depth") if a.get("ducks") else None, "fade_out_seconds": a.get("fade_out"),
             "fade_in_seconds": a.get("fade_in")}
    colour = {"lumetri": (co.get("lumetri_pct") or 0) >= 0.3 or bool(co.get("lumetri_on_adjustment")),
              "adjustment_layer": bool(co.get("lumetri_on_adjustment"))}
    structure = {"intro_seconds": st.get("intro_seconds"), "intro_title": bool(st.get("intro_title")), "fade_in": bool(st.get("fade_in")),
                 "outro_seconds": st.get("outro_seconds"), "outro_card": bool(st.get("outro_card")), "fade_out": bool(st.get("fade_out")),
                 "front_load": p.get("front_load")}
    params = {"pacing": pacing, "silence": silence, "transitions": transitions, "zoom": zoom, "captions": captions,
              "audio": audio, "colour": colour, "structure": structure}
    return apply_overrides(params, ov)


def apply_overrides(params: dict, ov: dict) -> dict:
    """Stated habits replace measured numbers."""
    if "shot_seconds" in ov:
        s = float(ov["shot_seconds"])
        params["pacing"].update(target_shot_seconds=s, usual_range=[round(s * 0.6, 2), round(s * 1.6, 2)], longest_usual=round(s * 3, 2),
                                cuts_per_minute=round(60 / s, 1), label=pacing_label(s))
    if "min_pause" in ov:
        mp = float(ov["min_pause"])
        params["silence"].update(remove_pauses=True, min_pause=mp, sensitivity="tight" if mp < 0.4 else "normal")
    if "transition" in ov:
        name = str(ov["transition"])
        if name.lower() in ("none", "no", "false", "hard cuts", "cut", "cuts"):
            params["transitions"].update(use=False, label="hard cuts")
        else:
            params["transitions"].update(use=True, name=name)
    if "transition_seconds" in ov:
        params["transitions"]["seconds"] = float(ov["transition_seconds"])
    if "zoom_percent" in ov:
        pc = float(ov["zoom_percent"])
        z = params["zoom"]
        z.update(percent=pc, mode=z["mode"] if z["mode"] != "none" else "punch", direction=z["direction"] or "in")
    if "captions" in ov:
        params["captions"]["use"] = bool(ov["captions"])
    if "music_db" in ov:
        params["audio"].update(music=True, music_db=float(ov["music_db"]))
    if "duck_db" in ov:
        params["audio"].update(music=True, duck_db=float(ov["duck_db"]))
    if "fade_out_seconds" in ov:
        params["audio"].update(music=True, fade_out_seconds=float(ov["fade_out_seconds"]))
    if "intro_seconds" in ov:
        params["structure"]["intro_seconds"] = float(ov["intro_seconds"])
    if "outro_seconds" in ov:
        params["structure"]["outro_seconds"] = float(ov["outro_seconds"])
    return params


def build_steps(params: dict, available=lambda name: True, seconds: float | None = None) -> list[dict]:
    """The ordered recipe: which skill to call with which arguments, and why. tool None = advice, no skill for it."""
    steps: list[dict] = []

    def add(area, tool_name, args, why):
        steps.append({"order": len(steps) + 1, "area": area, "tool": tool_name, "args": args, "why": why,
                      "available": bool(tool_name) and available(tool_name)})

    s, pc = params["silence"], params["pacing"]
    if s["remove_pauses"]:
        add("silence", "silence_remove", {"sensitivity": s["sensitivity"], "min_pause": s["min_pause"], "pad": s["pad"]},
            f"you jump-cut pauses of {s['min_pause']} s and longer")
    else:
        add("silence", None, {}, "you leave natural pauses in, so do not remove silence")
    why = f"you cut about every {pc['target_shot_seconds']} s (usually {pc['usual_range'][0]} to {pc['usual_range'][1]} s)"
    if seconds:
        why += f"; this sequence would carry about {int(round(seconds / pc['target_shot_seconds']))} shots"
    add("pacing", None, {"target_shot_seconds": pc["target_shot_seconds"], "split_longer_than": pc["longest_usual"]},
        why + f"; give shots over {pc['longest_usual']} s a cutaway or a punch-in")
    z = params["zoom"]
    if z["mode"] == "motion":
        add("zoom", "zoom_motion", {"direction": z["direction"], "percent": z["percent"]},
            f"you add slow {z['direction']} moves of about {z['percent']}%" + (f", roughly every {z['every_seconds']} s" if z["every_seconds"] else ""))
    elif z["mode"] == "punch":
        add("zoom", "zoom_alternate", {"percent": z["percent"]}, f"you punch in about {z['percent']}% to vary the framing")
    t = params["transitions"]
    if t["use"]:
        add("transitions", "transitions_apply", {"name": t["name"], "seconds": t["seconds"]},
            f"{int(round((t['rate'] or 0) * 100))}% of your edits carry a {t['name']}" if t["rate"] else f"you use {t['name']}")
    else:
        add("transitions", None, {}, "you cut hard: no transitions")
    if params["captions"]["use"]:
        add("captions", "captions_add", {"kind": params["captions"]["kind"]}, "you caption your videos")
    a = params["audio"]
    if a["music"] and a["duck_db"]:
        add("audio", "ducking_apply", {"depth_db": a["duck_db"]}, f"you duck music {a['duck_db']} dB under speech")
    if a["music"] and a["fade_out_seconds"]:
        add("audio", "fades_music_out", {"seconds": a["fade_out_seconds"]}, f"you fade the music out over {a['fade_out_seconds']} s")
    if a["music"] and a["music_under_voice_db"] is not None:
        add("audio", None, {"music_under_voice_db": a["music_under_voice_db"]}, f"keep music about {abs(a['music_under_voice_db'])} dB below the voice")
    if params["colour"]["lumetri"]:
        add("colour", None, {"lumetri": True, "adjustment_layer": params["colour"]["adjustment_layer"]},
            "you grade with Lumetri" + (" on an adjustment layer" if params["colour"]["adjustment_layer"] else ""))
    st = params["structure"]
    bits = []
    if st["intro_seconds"]:
        bits.append(f"open on a {st['intro_seconds']} s shot")
    if st["intro_title"]:
        bits.append("with a title in the first seconds")
    if st["fade_in"]:
        bits.append("fade in from black")
    if st["outro_seconds"]:
        bits.append(f"end on a {st['outro_seconds']} s shot")
    if st["outro_card"]:
        bits.append("with an end card")
    if st["fade_out"]:
        bits.append("fade out to black")
    if bits:
        add("structure", None, {k: st[k] for k in ("intro_seconds", "outro_seconds", "intro_title", "outro_card", "fade_in", "fade_out")},
            ", ".join(bits))
    return steps


def build_plan(profile: dict, available=lambda name: True, seconds: float | None = None) -> dict:
    traits, ov = profile.get("traits") or {}, profile.get("overrides") or {}
    if not traits and not ov:
        raise SkillError("I do not know your style yet: open a finished sequence and say 'learn my style' first")
    params = build_params(traits, ov)
    steps = build_steps(params, available, seconds)
    conf = _confidence(traits) if traits else "low"
    return {"style": headline(traits) if traits else "stated habits only", "confidence": conf, "from_sequences": traits.get("sequences", 0),
            "params": params, "steps": steps, "changes_nothing": True}


def plan_text(plan: dict) -> str:
    lines = [f"Your usual style ({plan['confidence']} confidence, {plan['from_sequences']} sequences): {plan['style']}."]
    for s in plan["steps"]:
        do = f"{s['tool']} {json.dumps(s['args'])}" if s["tool"] else "by hand"
        lines.append(f"{s['order']}. {s['area']}: {s['why']} ({do}{'' if s['available'] or not s['tool'] else ', not installed'})")
    lines.append("This is a plan only, nothing was changed.")
    return "\n".join(lines)


# ================================================================ comparing one edit with the profile (pure)

def compare(m: dict, t: dict) -> list[dict]:
    """How an analysed sequence differs from the learned traits: [{area, yours, this, ok, advice}]."""
    rows = []

    def row(area, yours, this, ok, advice=""):
        rows.append({"area": area, "yours": yours, "this": this, "ok": bool(ok), "advice": "" if ok else advice})

    lengths = m.get("shot_lengths") or []
    mine = median(lengths)
    usual = t["pacing"]["median"]
    if mine and usual:
        ratio = mine / usual
        row("pacing", f"{usual} s", f"{r2(mine)} s", 0.7 <= ratio <= 1.4,
            "cuts are slower than you usually do: tighten the longer shots" if ratio > 1.4 else "cuts are faster than you usually do")
    edits, vt = m.get("edits", 0), m.get("v_transitions", 0)
    rate = transition_rate(vt, edits)
    row("transitions", f"{int(round(t['transitions']['rate'] * 100))}%", f"{int(round(rate * 100))}%",
        abs(rate - t["transitions"]["rate"]) <= 0.2,
        "more transitions than you normally use" if rate > t["transitions"]["rate"] else "fewer transitions than you normally use")
    clips = m.get("footage_clips") or 1
    zoom_now = (m.get("zoom_animated", 0) + m.get("zoom_static", 0)) / clips
    zoom_usual = t["zoom"]["animated_pct"] + t["zoom"]["static_pct"]
    row("zoom", f"{int(round(zoom_usual * 100))}% of clips", f"{int(round(zoom_now * 100))}%", abs(zoom_now - zoom_usual) <= 0.2,
        "add punch-ins or push-ins, you usually have more" if zoom_now < zoom_usual else "fewer zooms would match your style")
    cap_now = m.get("caption_tracks", 0) > 0 or m.get("caption_native_clips", 0) > 0 or m.get("caption_overlay", 0) >= 3
    cap_usual = bool(t["captions"]["present"]) and t["captions"]["share"] >= 0.5
    row("captions", "yes" if cap_usual else "no", "yes" if cap_now else "no", cap_now == cap_usual,
        "you usually caption" if cap_usual else "you usually do not caption")
    mdb = median(m.get("music_db") or m.get("music_level_when_up") or [])
    if mdb is not None and t["audio"]["music_db"] is not None:
        row("music level", f"{t['audio']['music_db']} dB", f"{r2(mdb, 1)} dB", abs(mdb - t["audio"]["music_db"]) <= 4,
            "music is louder than you normally keep it" if mdb > t["audio"]["music_db"] else "music is quieter than you normally keep it")
    lum_now = (m.get("lumetri_clips", 0) / clips) if m.get("footage_clips") else 0.0
    lum_usual = t["colour"]["lumetri_pct"]
    row("colour", f"Lumetri on {int(round(lum_usual * 100))}%", f"{int(round(lum_now * 100))}%",
        abs(lum_now - lum_usual) <= 0.4 or (m.get("lumetri_adjustment", 0) > 0 and t["colour"]["lumetri_on_adjustment"]),
        "no grade here, you usually grade" if lum_now < lum_usual else "graded more than you usually do")
    pairs = m.get("main_pairs", 0)
    jc_now = m.get("jump_cuts", 0) / pairs if pairs else 0.0
    row("jump cuts", f"{int(round(t['silence']['jump_cut_pct'] * 100))}%", f"{int(round(jc_now * 100))}%",
        abs(jc_now - t["silence"]["jump_cut_pct"]) <= 0.3,
        "pauses are not tightened like you usually do" if jc_now < t["silence"]["jump_cut_pct"] else "tighter than you usually cut pauses")
    row("intro title", "yes" if t["structure"]["intro_title"] else "no", "yes" if m.get("intro_title") else "no",
        bool(m.get("intro_title")) == bool(t["structure"]["intro_title"]),
        "you usually open with a title" if t["structure"]["intro_title"] else "you usually open without a title")
    return rows


def compare_text(name: str, rows: list[dict]) -> str:
    ok = [r for r in rows if r["ok"]]
    bad = [r for r in rows if not r["ok"]]
    lines = [f"'{name}' matches your style in {len(ok)} of {len(rows)} areas."]
    for r in bad:
        lines.append(f"- {r['area']}: yours {r['yours']}, here {r['this']}. {r['advice']}.")
    return "\n".join(lines)


# ================================================================ reading sequences from Premiere

def _scan(ctx, spec: dict) -> dict:
    scan = ctx.pp("nimbusStyleScan", {"specJson": json.dumps(spec)}, timeout=SCAN_TIMEOUT)
    if not scan.get("sequences"):
        raise SkillError("; ".join(scan.get("skipped") or []) or "no sequence to read")
    return scan


def op_learn(ctx, mode: str = "active", names: list[str] | None = None, last: int | None = None) -> dict:
    spec = {"mode": mode}
    if names:
        spec["names"] = names
    if last:
        spec["last"] = int(last)
    ctx.progress("Reading how you edit...")
    scan = _scan(ctx, spec)
    metrics = [analyse_scan(s) for s in scan["sequences"]]
    usable = [m for m in metrics if m["shots"] >= MIN_SHOTS]
    notes = list(scan.get("skipped") or [])
    for m in metrics:
        if m["shots"] < MIN_SHOTS:
            notes.append(f"'{m['name']}' has only {m['shots']} shot{'s' if m['shots'] != 1 else ''}: too little to learn from")
        elif m.get("truncated"):
            notes.append(f"'{m['name']}' is large: effects, zooms and levels were read for its first clips only")
    if not usable:
        raise SkillError("; ".join(notes) or "nothing to learn from")
    with _lock:
        profile = load_profile()
        learn_into(profile, usable)
        save_profile(profile)
        check = load_profile()                                         # read back: only say saved if it is
    ids = {seq_key(m) for m in usable}
    stored = {seq_key(m) for m in check.get("sequences", [])}
    if not ids <= stored or not check.get("traits"):
        raise SkillError(f"I could not save your style profile to {profile_path()}")
    t = check["traits"]
    names_txt = ", ".join(f"'{m['name']}'" for m in usable)
    total = sum(m["shots"] for m in usable)
    text = (f"Learned from {names_txt} ({total} shots, {mmss(sum(m['seconds'] for m in usable))}): {headline(t)}. "
            f"Your profile now covers {t['sequences']} sequence{'s' if t['sequences'] != 1 else ''}.")
    if notes:
        text += " Note: " + "; ".join(notes) + "."
    return {"text": text, "traits": t, "path": profile_path(), "sequences": [m["name"] for m in usable], "notes": notes}


def op_plan(ctx) -> dict:
    profile = load_profile()
    seconds = None
    try:                                                              # the open sequence's length makes the shot count concrete
        seconds = float(ctx.timeline().get("seconds") or 0) or None
    except SkillError:
        pass
    from . import core
    plan = build_plan(profile, available=lambda n: n in core.TOOLS, seconds=seconds)
    return {"summary": plan_text(plan), "plan": plan}


def op_compare(ctx) -> dict:
    profile = load_profile()
    t = profile.get("traits") or {}
    if not t:
        raise SkillError("I do not know your style yet: say 'learn my style' on a finished sequence first")
    scan = _scan(ctx, {"mode": "active"})
    m = analyse_scan(scan["sequences"][0])
    if m["shots"] < MIN_SHOTS:
        raise SkillError(f"'{m['name']}' has only {m['shots']} shots: too little to compare")
    rows = compare(m, t)
    return {"summary": compare_text(m["name"], rows), "areas": rows}


def parse_override(key: str, value) -> object:
    """A stated habit, validated: numbers in range, booleans from words, a transition name or none."""
    key = str(key).strip().lower().replace(" ", "_")
    if key not in OVERRIDE_KEYS:
        raise SkillError(f"I do not know a style setting {key!r}; the ones I keep: " + ", ".join(OVERRIDE_KEYS))
    if key == "transition":
        v = str(value).strip()
        if not v:
            raise SkillError("which transition? say a name like Cross Dissolve, or none")
        return "none" if v.lower() in ("none", "no", "false", "hard cuts") else v
    if key == "captions":
        v = str(value).strip().lower()
        if v in ("true", "yes", "always", "on", "1"):
            return True
        if v in ("false", "no", "never", "off", "0"):
            return False
        raise SkillError("captions: say yes or no")
    n = num(value)
    if n is None:
        raise SkillError(f"{key}: {value!r} is not a number")
    ranges = {"shot_seconds": (0.2, 60), "min_pause": (0.1, 5), "transition_seconds": (0.05, 5), "zoom_percent": (1, 200),
              "music_db": (-60, 0), "duck_db": (1, 40), "fade_out_seconds": (0.2, 30), "intro_seconds": (0.2, 60), "outro_seconds": (0.2, 60)}
    lo, hi = ranges[key]
    if key in ("music_db",) and n > 0:
        n = -n                                   # "music at 18 dB" means 18 below
    if not (lo <= n <= hi):
        raise SkillError(f"{key} must be between {lo} and {hi}")
    return round(n, 2)


def op_set(key: str, value) -> str:
    v = parse_override(key, value)
    key = str(key).strip().lower().replace(" ", "_")
    with _lock:
        profile = load_profile()
        profile["overrides"][key] = v
        save_profile(profile)
        check = load_profile()
    if check["overrides"].get(key) != v:
        raise SkillError(f"I could not save that to {profile_path()}")
    return f"Noted: {OVERRIDE_KEYS[key]} = {v}. It will win over what I measured."


def op_forget(ctx, what: str = "all") -> str:
    profile = load_profile()
    if not profile.get("sequences") and not profile.get("overrides"):
        return "There is no style profile to forget."
    if not ctx.approved:
        raise NeedsApproval("Forget your learned editing style?",
                            [f"{len(profile.get('sequences', []))} analysed sequences and {len(profile.get('overrides', {}))} stated habits "
                             f"will be deleted from {profile_path()}. This cannot be undone."])
    with _lock:
        try:
            os.remove(profile_path())
        except FileNotFoundError:
            pass
    if os.path.exists(profile_path()):
        raise SkillError(f"I could not delete {profile_path()}")
    return "Forgot your editing style."


# ================================================================ commands (instant, no AI)

@command("style_learn",
         r"(?:learn|study|analy[sz]e|remember) my (?:editing )?style(?: from (?:this|the open|the current) (?:sequence|edit|timeline|video))?",
         r"(?:analy[sz]e|study) this (?:sequence|edit|timeline) for my (?:editing )?style",
         r"learn (?:how|the way) i edit(?: from this (?:sequence|edit|timeline))?",
         r"learn my (?:editing )?style from (?:the )?last (?P<last>{num}) (?:sequences|edits|timelines)",
         r"learn my (?:editing )?style from (?:the )?(?:sequence|edit|timeline) (?:called |named )?(?P<name>.+)",
         examples=["learn my style", "learn my editing style from this sequence", "learn my style from the last 3 sequences",
                   "learn my style from the sequence called weekly vlog"])
def style_learn_cmd(ctx, last=None, name=None):
    if last is not None:
        n = num(last)
        if not n or n < 1 or n > 12:
            raise SkillError("pick between 1 and 12 sequences")
        return op_learn(ctx, "last", last=int(n))["text"]
    if name:
        return op_learn(ctx, "names", names=[name.strip()])["text"]
    return op_learn(ctx, "active")["text"]


@command("style_show",
         r"(?:show|tell me|what(?:'s| is)|describe) my (?:editing )?style(?: profile)?",
         r"how do i (?:usually )?edit",
         examples=["show my style", "what's my editing style", "describe my editing style"])
def style_show_cmd(ctx):
    return describe(load_profile())


@command("style_plan",
         r"edit (?:this|it|the video|the sequence|the timeline) (?:in|using|with) my (?:usual |normal |own |editing )?style",
         r"edit (?:this|it) (?:like|the way) i (?:usually )?(?:do|edit)",
         r"(?:apply|use) my (?:usual |editing )?style(?: to this)?",
         r"how would i (?:usually )?edit this",
         examples=["edit this in my usual style", "edit this in my style", "how would i edit this", "edit this like i usually do"])
def style_plan_cmd(ctx):
    return op_plan(ctx)["summary"]


@command("style_compare",
         r"(?:does|will) this (?:match|fit) my (?:usual |editing )?style",
         r"compare this (?:edit |sequence |timeline )?(?:to|with) my (?:usual |editing )?style",
         r"is this (?:in|like) my (?:usual |editing )?style",
         examples=["does this match my style", "compare this to my style", "is this in my usual style"])
def style_compare_cmd(ctx):
    return op_compare(ctx)["summary"]


@command("style_forget",
         r"(?:forget|reset|delete|clear) my (?:learned |editing )?style(?: profile)?",
         examples=["forget my editing style", "reset my style"])
def style_forget_cmd(ctx):
    return op_forget(ctx)


@command("style_set_shots", r"my shots (?:are|run) (?:about|around|roughly) (?P<secs>{num}) seconds?(?: long)?",
         r"i (?:usually )?cut (?:about )?every (?P<secs>{num}) seconds?",
         examples=["my shots are about 2 seconds", "i usually cut every 3 seconds"])
def style_set_shots_cmd(ctx, secs):
    return op_set("shot_seconds", secs)


@command("style_set_transitions", r"i (?:never|don't|do not) (?:use|add) transitions", r"no transitions in my style",
         examples=["i never use transitions", "i don't use transitions"])
def style_set_transitions_cmd(ctx):
    return op_set("transition", "none")


@command("style_set_captions", r"i (?P<w>always|never) (?:use|add) captions", r"i (?P<w2>don't|do not) (?:use|add) captions",
         examples=["i always use captions", "i never add captions"])
def style_set_captions_cmd(ctx, w=None, w2=None):
    return op_set("captions", "true" if w == "always" else "false")


# ================================================================ tools (the AI calls these)

@tool("style_learn", "Read how the user edits (shot length, transitions, zooms, captions, music levels, colour, pause tolerance, "
      "intro and outro) from the open sequence, a named one, or the last few in the project, and save it as their style profile. "
      "Read-only on the project; learning the same sequence again updates it.",
      {"scope": "active (default) | last | name", "last": "number of newest sequences when scope is last (default 3)",
       "name": "sequence name (or part of it) when scope is name"},
      keywords=["style", "learn", "habits", "profile", "analyse", "how i edit", "usual", "taste", "pacing"])
def style_learn_tool(ctx, scope="active", last=3, name=None):
    scope = str(scope or "active").lower()
    if scope == "last":
        n = num(last, 3)
        if not n or n < 1 or n > 12:
            raise SkillError("pick between 1 and 12 sequences")
        return op_learn(ctx, "last", last=int(n))
    if scope == "name" or name:
        if not name:
            raise SkillError("which sequence?")
        return op_learn(ctx, "names", names=[str(name).strip()])
    return op_learn(ctx, "active")


@tool("style_show", "Show the user's saved editing style profile: the measured traits and any habits they stated.", {},
      keywords=["style", "profile", "show", "habits", "usual", "how i edit"])
def style_show_tool(ctx):
    p = load_profile()
    return {"summary": describe(p), "traits": p.get("traits") or {}, "overrides": p.get("overrides") or {},
            "sequences": [m.get("name") for m in p.get("sequences", [])], "path": profile_path()}


@tool("style_plan", "Return the parameters and an ordered recipe for editing in the user's usual style ('edit this in my style'): "
      "silence tolerance, shot length, transition name and length, zoom, captions, music level and ducking, fades, colour, intro/outro. "
      "Changes nothing: call the listed skills with the listed args to carry it out.", {},
      keywords=["style", "usual", "my style", "plan", "edit like me", "parameters", "recipe", "preset"])
def style_plan_tool(ctx):
    return op_plan(ctx)


@tool("style_params", "Just the numbers other skills should use to match the user's style, for one area.",
      {"area": "pacing | silence | transitions | zoom | captions | audio | colour | structure (default: all)"},
      keywords=["style", "parameters", "settings", "usual", "defaults", "preferences"])
def style_params_tool(ctx, area=None):
    profile = load_profile()
    if not profile.get("traits") and not profile.get("overrides"):
        raise SkillError("I do not know your style yet: say 'learn my style' on a finished sequence first")
    params = build_params(profile.get("traits") or {}, profile.get("overrides") or {})
    if area:
        a = str(area).strip().lower()
        if a not in params:
            raise SkillError(f"no style area {area!r}; choose from " + ", ".join(params))
        return {a: params[a]}
    return params


@tool("style_compare", "Compare the open sequence with the user's learned style and say where it differs (pace, transitions, zooms, "
      "captions, music level, colour, jump cuts, intro). Read-only.", {},
      keywords=["style", "compare", "match", "consistent", "differs", "check", "review"])
def style_compare_tool(ctx):
    return op_compare(ctx)


@tool("style_set", "Record a habit the user states, which then wins over what was measured. "
      "Keys: " + "; ".join(f"{k} ({v})" for k, v in OVERRIDE_KEYS.items()) + ".",
      {"key": "one of " + ", ".join(OVERRIDE_KEYS), "value": "number, true/false, or a transition name"},
      keywords=["style", "prefer", "habit", "always", "never", "remember", "my shots"])
def style_set_tool(ctx, key, value):
    return op_set(key, value)


@tool("style_forget", "Delete the saved editing style profile (asks first).", {}, keywords=["style", "forget", "reset", "delete", "profile"])
def style_forget_tool(ctx):
    return op_forget(ctx)
