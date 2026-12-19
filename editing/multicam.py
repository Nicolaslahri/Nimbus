"""Multicam: cut stacked camera angles to whoever is speaking, the way an editor would.

Setup it understands: one video track per camera (V1, V2, ...) and one microphone track per person (A1, A2, ...),
all in sync. A camera without a mic of its own (V3) is the wide shot.

Design
- Listen: each person's mic is measured with ffmpeg (RMS in dB for every 100 ms of the timeline, one pass per clip,
  in parallel). Nothing leaves the PC.
- Decide (pure Python, unit-tested): who has the floor in each window (per-mic noise floor and speech level, a gate
  with hysteresis, mic bleed handled by comparing each person to their own normal speaking level), then
    * pauses keep the current camera; cuts land on speech onset, a few frames early (lead)
    * a minimum shot length: brief interjections never cause a cut, rapid back-and-forth is calmed
    * a reaction shot (the listener) during long monologues, placed at a natural pause
    * the wide shot: as the opening, over sustained crosstalk, and every so often
- Do: on a DUPLICATE sequence (your original is never touched), one call to nimbusMulticamApply razors the camera
  tracks at the switches and enables only the chosen camera clip in every shot, then reads it back.
- Asking: cutting a copy asks first (it shows the plan); preview just reports the plan and changes nothing.
"""
from __future__ import annotations

import json
import math
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from .core import Context, NeedsApproval, SkillError, command, num, tool
from .core import track as parse_track

# ================================================================ settings

WIN = 0.1                  # seconds per loudness window
RATE = 8000                # analysis sample rate (speech only needs this)
MIN_DB = -100.0
BLEED_DB = 4.0             # how much louder (vs their own normal level) someone must be to win over a bleeding mic
HYST_DB = 3.0              # a speaker stays "active" until this far below the gate
ALWAYS_LOUD_DB = -42.0      # a mic this loud all the time with no quiet gaps belongs to someone talking throughout
MIN_SPREAD_DB = 8.0        # a mic whose loud and quiet parts differ less than this is treated as silent/flat
CACHE_SECONDS = 600


@dataclass
class Settings:
    min_shot: float = 2.0          # no shot shorter than this (except the reaction and wide inserts below)
    lead: float = 0.12             # cut this long before the new speaker's first word
    reaction_after: float = 12.0   # one speaker on camera this long: cut to the listener for a moment (0 = never)
    reaction_len: float = 2.0
    wide_every: float = 45.0       # the wide shot at least this often when there is a wide camera (0 = never)
    wide_len: float = 3.0
    intro_wide: float = 2.5        # open on the wide shot for this long (0 = no)
    overlap_wide: float = 1.5      # crosstalk lasting this long goes to the wide shot (0 = no)
    bleed_db: float = BLEED_DB

    @classmethod
    def from_args(cls, min_shot=None, reaction_after=None, wide_every=None, intro_wide=None, overlap_wide=None) -> "Settings":
        s = cls()
        for field_name, v, lo, hi in (("min_shot", min_shot, 0.4, 30.0), ("reaction_after", reaction_after, 0.0, 600.0),
                                      ("wide_every", wide_every, 0.0, 3600.0), ("intro_wide", intro_wide, 0.0, 60.0),
                                      ("overlap_wide", overlap_wide, 0.0, 60.0)):
            if v in (None, ""):
                continue
            n = num(v)
            if n is None:
                raise SkillError(f"I couldn't read {v!r} as a number of seconds for {field_name.replace('_', ' ')}")
            if not lo <= n <= hi:
                raise SkillError(f"{field_name.replace('_', ' ')} must be between {lo:g} and {hi:g} seconds")
            if field_name == "reaction_after" and 0 < n < 4:
                raise SkillError("reaction_after under 4 seconds would cut away constantly; use 0 for none or 5 or more")
            setattr(s, field_name, n)
        return s


@dataclass
class Seg:
    start: float
    end: float
    cam: str                       # a speaker name, or "wide"
    reason: str = "speaker"        # speaker | reaction | wide-intro | wide-crosstalk | wide-periodic | fallback

    @property
    def length(self) -> float:
        return self.end - self.start


# ================================================================ audio levels (ffmpeg)

def window_db(pcm: bytes, rate: int = RATE, win: float = WIN) -> list[float]:
    """RMS level in dB (0 dB = full scale) of every whole window in 16-bit mono PCM."""
    n = max(1, int(rate * win))
    try:
        import numpy as np
    except ImportError:
        np = None
    if np is not None:
        a = np.frombuffer(pcm[:len(pcm) // 2 * 2], dtype="<i2")
        m = len(a) // n
        if m == 0:
            return []
        x = a[:m * n].astype(np.float32) / 32768.0
        rms = np.sqrt((x * x).reshape(m, n).mean(axis=1))
        return np.maximum(20.0 * np.log10(np.maximum(rms, 1e-9)), MIN_DB).tolist()
    import array
    a = array.array("h")
    a.frombytes(pcm[:len(pcm) // 2 * 2])
    out = []
    for i in range(len(a) // n):
        chunk = a[i * n:(i + 1) * n]
        rms = math.sqrt(sum(v * v for v in chunk) / n) / 32768.0
        out.append(max(20.0 * math.log10(max(rms, 1e-9)), MIN_DB))
    return out


def read_pcm(path: str, start: float, dur: float, stopped=None) -> bytes:
    """Mono 8 kHz 16-bit audio of path[start : start+dur] through ffmpeg."""
    import video
    cmd = [video.ffmpeg_path(), "-hide_banner", "-loglevel", "error", "-ss", f"{max(0.0, start):.3f}", "-t", f"{dur:.3f}",
           "-i", path, "-vn", "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-"]
    with video._child(cmd, stopped, binary=True) as (p, err):
        data = p.stdout.read()
        p.wait()
        if stopped and stopped():
            raise SkillError("stopped")
        if p.returncode:
            err.seek(0)
            raise SkillError(f"ffmpeg could not read the audio of {path.rsplit('/', 1)[-1]}: {err.read().strip()[-160:]}")
    return data


def clip_levels(path: str, src_in: float, src_dur: float, stopped=None) -> list[float]:
    """dB per WIN window of a stretch of one source file (a seam for tests to replace)."""
    return window_db(read_pcm(path, src_in, src_dur, stopped))


def mic_levels(clips: list[dict], t0: float, t1: float, stopped=None, reader=None) -> list[float]:
    """One microphone track on the timeline grid: a level for every WIN window from t0 to t1 (MIN_DB where there
    is no audio). Clip speed is honoured; every clip is read once, in parallel."""
    reader = reader or clip_levels
    n = int(math.ceil((t1 - t0) / WIN - 1e-9))
    out = [MIN_DB] * n
    jobs = []
    for c in clips:
        a, b = max(t0, c["start"]), min(t1, c["end"])
        if b - a < WIN or not c.get("mediaPath") or c.get("enabled") is False:
            continue
        speed = abs(float(c.get("speed") or 1.0)) or 1.0
        jobs.append((c, a, b, speed, c["inPoint"] + (a - c["start"]) * speed, (b - a) * speed))
    if not jobs:
        return out
    with ThreadPoolExecutor(max_workers=min(4, len(jobs))) as ex:
        results = list(ex.map(lambda j: reader(j[0]["mediaPath"], j[4], j[5], stopped), jobs))
    for (c, a, b, speed, _, _), lv in zip(jobs, results):
        i0 = int(round((a - t0) / WIN))
        for j in range(int(round((b - a) / WIN))):
            k = min(int(j * speed), len(lv) - 1)
            if 0 <= i0 + j < n and k >= 0:
                out[i0 + j] = lv[k]
    return out


# ================================================================ deciding who is on camera (pure)

def pct(values: list[float], p: float) -> float:
    s = sorted(values)
    if not s:
        return MIN_DB
    k = (len(s) - 1) * p / 100.0
    lo, hi = int(math.floor(k)), int(math.ceil(k))
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def classify(levels: dict[str, list[float]], bleed_db: float = BLEED_DB, hyst_db: float = HYST_DB):
    """Per window: who is talking. Returns (labels, overlap, info).
    labels[i]: a name, or None (nobody, or both at once: hold the current camera). overlap[i]: two people at once.
    Each mic is judged against its own noise floor and its own speech level, so a quiet person and a loud one are
    treated alike, and a loud neighbour bleeding into a mic does not steal the shot."""
    names = list(levels)
    n = len(levels[names[0]])
    info = {}
    for nm in names:
        floor, ref = pct(levels[nm], 10), pct(levels[nm], 98)      # 98: someone who speaks only now and then still counts
        info[nm] = {"floor": floor, "ref": ref, "usable": (ref - floor) >= MIN_SPREAD_DB}
    loudest = max(d["ref"] for d in info.values())
    for nm, d in info.items():
        if not d["usable"] and d["ref"] > ALWAYS_LOUD_DB and d["ref"] >= loudest - 12.0:
            d["floor"], d["usable"] = d["ref"] - 30.0, True          # talks the whole time: no quiet part to measure
        d["gate"] = d["floor"] + max(6.0, 0.4 * (d["ref"] - d["floor"]))
    labels: list[str | None] = [None] * n
    overlap = [False] * n
    active = {nm: False for nm in names}
    for i in range(n):
        scores = []
        for nm in names:
            d = info[nm]
            if not d["usable"]:
                continue
            level = levels[nm][i]
            active[nm] = level >= d["gate"] or (active[nm] and level >= d["gate"] - hyst_db)
            if active[nm]:
                scores.append((level - d["ref"], nm))
        if not scores:
            continue
        scores.sort(reverse=True)
        if len(scores) == 1 or scores[0][0] - scores[1][0] >= bleed_db:
            labels[i] = scores[0][1]
        else:
            overlap[i] = True
    return labels, overlap, info


def hold_fill(labels: list) -> list:
    """Silence and crosstalk keep the camera that was already on; the very start takes the first speaker."""
    out, cur = list(labels), None
    for i, v in enumerate(out):
        if v is None:
            out[i] = cur
        else:
            cur = v
    first = next((v for v in out if v is not None), None)
    return [first if v is None else v for v in out]


def to_runs(labels: list) -> list[list]:
    """[[label, first_window, end_window], ...] with equal neighbours merged."""
    runs: list[list] = []
    for i, v in enumerate(labels):
        if runs and runs[-1][0] == v:
            runs[-1][2] = i + 1
        else:
            runs.append([v, i, i + 1])
    return runs


def absorb_short(runs: list[list], min_w: int) -> list[list]:
    """Swallow runs shorter than min_w windows, shortest first. A short run between two stretches of the same
    person disappears into them (an interjection never cuts away); between two different people it goes to the
    longer neighbour. This is what stops rapid back-and-forth switching."""
    runs = [list(r) for r in runs]
    while len(runs) > 1:
        short = [k for k, r in enumerate(runs) if r[2] - r[1] < min_w]
        if not short:
            break
        i = min(short, key=lambda k: (runs[k][2] - runs[k][1], k))
        prev = runs[i - 1] if i > 0 else None
        nxt = runs[i + 1] if i + 1 < len(runs) else None
        if prev and nxt and prev[0] == nxt[0]:
            prev[2] = nxt[2]
            del runs[i:i + 2]
        elif prev and (not nxt or prev[2] - prev[1] >= nxt[2] - nxt[1]):
            prev[2] = runs[i][2]
            del runs[i]
        else:
            nxt[1] = runs[i][1]
            del runs[i]
    return runs


def runs_to_segs(runs: list[list], t0: float, win: float, st: Settings) -> list[Seg]:
    """Seconds, with each cut moved a little before the new speaker starts (never making the shot before it
    shorter than min_shot)."""
    segs: list[Seg] = []
    for i, (label, a, b) in enumerate(runs):
        start = t0 + a * win
        if i > 0:
            start = min(start, max(start - st.lead, segs[-1].start + st.min_shot))
            segs[-1].end = start
        segs.append(Seg(start, t0 + b * win, label))
    return segs


def overlap_spans(overlap: list[bool], t0: float, win: float, min_len: float, gap: float = 0.3) -> list[tuple[float, float]]:
    """Stretches of sustained crosstalk (short gaps inside are bridged)."""
    spans, start, last = [], None, None
    for i, v in enumerate(overlap):
        if not v:
            continue
        if start is not None and (i - last) * win <= gap + win:
            last = i
            continue
        if start is not None and (last + 1 - start) * win >= min_len:
            spans.append((t0 + start * win, t0 + (last + 1) * win))
        start = last = i
    if start is not None and (last + 1 - start) * win >= min_len:
        spans.append((t0 + start * win, t0 + (last + 1) * win))
    return spans


def overlay(segs: list[Seg], a: float, b: float, cam: str, reason: str, min_shot: float) -> list[Seg]:
    """Put `cam` over [a, b]. The pieces it leaves before or after are never shorter than min_shot: a sliver is
    swallowed by the overlay instead."""
    for s in segs:
        if s.start - 1e-9 <= a < s.end and a - s.start < min_shot:
            a = s.start
        if s.start < b <= s.end + 1e-9 and s.end - b < min_shot:
            b = s.end
    out: list[Seg] = []
    placed = False
    for s in segs:
        if s.end <= a + 1e-9 or s.start >= b - 1e-9:
            if s.start >= b - 1e-9 and not placed:
                out.append(Seg(a, b, cam, reason))
                placed = True
            out.append(s)
            continue
        if s.start < a - 1e-9:
            out.append(Seg(s.start, a, s.cam, s.reason))
        if not placed:
            out.append(Seg(a, b, cam, reason))
            placed = True
        if s.end > b + 1e-9:
            out.append(Seg(b, s.end, s.cam, s.reason))
    if not placed:
        out.append(Seg(a, b, cam, reason))
    return merge_same(out)


def merge_same(segs: list[Seg]) -> list[Seg]:
    out: list[Seg] = []
    for s in segs:
        if out and out[-1].cam == s.cam and abs(out[-1].end - s.start) < 1e-6 and out[-1].reason == s.reason:
            out[-1].end = s.end
        else:
            out.append(Seg(s.start, s.end, s.cam, s.reason))
    return out


def quietest(level: list[float], t0: float, win: float, lo: float, hi: float, length: float) -> float | None:
    """Start time in [lo, hi] of the `length`-long stretch where `level` is lowest (a pause or a breath), so a
    cut-away lands where the speaker is not mid-word. Ties go to the one nearest the middle."""
    L = max(1, int(round(length / win)))
    s_lo = max(0, int(math.ceil((lo - t0) / win - 1e-9)))
    s_hi = min(len(level) - L, int(math.floor((hi - t0) / win + 1e-9)))
    if s_hi < s_lo:
        return None
    pre = [0.0]
    for v in level:
        pre.append(pre[-1] + max(v, MIN_DB))
    mid = (s_lo + s_hi) / 2
    best = min(range(s_lo, s_hi + 1), key=lambda s: (round((pre[s + L] - pre[s]) / L, 1), abs(s - mid)))
    return t0 + best * win


def add_reaction_shots(segs: list[Seg], levels: dict, t0: float, win: float, st: Settings, speakers: list[str]) -> list[Seg]:
    """Cut to the listener now and then while one person talks for a long time."""
    if st.reaction_after <= 0 or len(speakers) < 2:
        return segs
    out = list(segs)
    i = 0
    while i < len(out):
        s = out[i]
        if s.cam not in speakers or s.reason != "speaker":
            i += 1
            continue
        prev_other = next((x.cam for x in reversed(out[:i]) if x.cam in speakers and x.cam != s.cam), None)
        next_other = next((x.cam for x in out[i + 1:] if x.cam in speakers and x.cam != s.cam), None)
        listener = prev_other or next_other or next(x for x in speakers if x != s.cam)
        target = s.start + st.reaction_after
        hi = s.end - st.min_shot - st.reaction_len
        lo = max(s.start + st.min_shot, target - 0.25 * st.reaction_after)
        hi = min(hi, target + 0.25 * st.reaction_after)
        pos = quietest(levels[s.cam], t0, win, lo, hi, st.reaction_len) if hi >= lo else None
        if pos is None:
            i += 1
            continue
        pos = round((pos - t0) / win) * win + t0
        before = Seg(s.start, pos, s.cam, "speaker")
        react = Seg(pos, pos + st.reaction_len, listener, "reaction")
        after = Seg(pos + st.reaction_len, s.end, s.cam, "speaker")
        out[i:i + 1] = [before, react, after]
        i += 2          # carry on with the rest of this person's stretch
    return out


def add_wide_shots(segs: list[Seg], levels: dict, overlap: list[bool], t0: float, win: float, st: Settings,
                   speakers: list[str]) -> list[Seg]:
    """Opening wide, wide over crosstalk, and a wide every so often."""
    segs = merge_same(segs)
    if st.intro_wide > 0 and segs and segs[0].length >= st.intro_wide + st.min_shot:
        segs = overlay(segs, segs[0].start, segs[0].start + st.intro_wide, "wide", "wide-intro", st.min_shot)
    if st.overlap_wide > 0:
        for a, b in overlap_spans(overlap, t0, win, st.overlap_wide):
            segs = overlay(segs, a, max(b, a + st.min_shot), "wide", "wide-crosstalk", st.min_shot)
    if st.wide_every > 0:
        since = segs[0].start if segs else t0
        out: list[Seg] = []
        for s in segs:
            if s.cam == "wide":
                since = s.end
                out.append(s)
                continue
            cur = s
            while True:
                lo = max(cur.start + st.min_shot, since + st.wide_every)
                hi = cur.end - st.min_shot - st.wide_len
                pos = quietest(levels[cur.cam], t0, win, lo, hi, st.wide_len) if (hi >= lo and cur.cam in levels) else None
                if pos is None:
                    break
                pos = round((pos - t0) / win) * win + t0
                out.append(Seg(cur.start, pos, cur.cam, cur.reason))
                out.append(Seg(pos, pos + st.wide_len, "wide", "wide-periodic"))
                since = pos + st.wide_len
                cur = Seg(since, cur.end, cur.cam, cur.reason)
            out.append(cur)
        segs = out
    return merge_same(segs)


def merge_intervals(iv: list[tuple[float, float]], tol: float = 0.02) -> list[tuple[float, float]]:
    out: list[list[float]] = []
    for a, b in sorted(iv):
        if out and a <= out[-1][1] + tol:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(a, b) for a, b in out]


def covered_pieces(a: float, b: float, cover: list[tuple[float, float]]) -> list[tuple[float, float, bool]]:
    """Split [a, b] into (start, end, is_covered) by a camera's footage."""
    pieces, cur = [], a
    for ca, cb in cover:
        if cb <= cur or ca >= b:
            continue
        if ca > cur + 1e-6:
            pieces.append((cur, ca, False))
        pieces.append((max(ca, cur), min(cb, b), True))
        cur = min(cb, b)
    if cur < b - 1e-6:
        pieces.append((cur, b, False))
    return pieces


def fully_covered(a: float, b: float, cover: list[tuple[float, float]]) -> bool:
    p = covered_pieces(a, b, cover)
    return len(p) == 1 and p[0][2]


def apply_coverage(segs: list[Seg], coverage: dict[str, list[tuple[float, float]]], fallback: list[str]):
    """A camera with no footage at a moment cannot be shown: use another camera that has footage there (the wide
    first), else leave that stretch alone. Returns (segments, number replaced, stretches nobody covers)."""
    out: list[Seg] = []
    replaced, dropped = 0, []
    for s in segs:
        for a, b, ok in covered_pieces(s.start, s.end, coverage.get(s.cam, [])):
            if ok:
                out.append(Seg(a, b, s.cam, s.reason))
                continue
            for alt in fallback:
                if alt != s.cam and fully_covered(a, b, coverage.get(alt, [])):
                    out.append(Seg(a, b, alt, "fallback"))
                    replaced += 1
                    break
            else:
                dropped.append((a, b))
    return merge_same(out), replaced, dropped


def snap_segs(segs: list[Seg], fps: float) -> list[Seg]:
    """Whole frames; a shot that rounds to nothing disappears."""
    def fr(t):
        return int(round(t * fps))
    out: list[Seg] = []
    for s in segs:
        a, b = fr(s.start), fr(s.end)
        if b <= a:
            continue
        if out and out[-1].cam == s.cam and abs(fr(out[-1].end) - a) == 0 and out[-1].reason == s.reason:
            out[-1].end = b / fps
        else:
            out.append(Seg(a / fps, b / fps, s.cam, s.reason))
    # neighbours that meet must meet exactly after rounding
    for i in range(1, len(out)):
        if abs(out[i].start - out[i - 1].end) < 1.5 / fps:
            out[i - 1].end = out[i].start
    return out


def plan_switches(levels: dict[str, list[float]], t0: float, st: Settings, wide: bool = False, win: float = WIN) -> dict:
    """The whole decision: levels (name -> dB per window from t0) to shots. Returns
    {segments, info, windows, warnings}."""
    names = list(levels)
    if len(names) < 2:
        raise SkillError("multicam needs at least two people with their own microphone track")
    n = len(levels[names[0]])
    if n < 20:
        raise SkillError("that range is too short to cut by speaker")
    labels, overlap, info = classify(levels, st.bleed_db)
    warnings = [f"{nm}'s mic looks silent or flat, so {nm} never gets the shot" for nm in names if not info[nm]["usable"]]
    if all(v is None for v in labels):
        raise SkillError("I couldn't hear anyone speak on those microphone tracks")
    filled = hold_fill(labels)
    min_w = max(1, int(round(st.min_shot / win)))
    runs = absorb_short(to_runs(filled), min_w)
    segs = runs_to_segs(runs, t0, win, st)
    t_end = t0 + n * win
    segs[-1].end = t_end
    segs = add_reaction_shots(segs, levels, t0, win, st, names)
    if wide:
        segs = add_wide_shots(segs, levels, overlap, t0, win, st, names)
    return {"segments": merge_same(segs), "info": info, "windows": n, "warnings": warnings}


# ================================================================ reading the timeline

def fmt_time(t: float) -> str:
    t = max(0.0, t)
    m, sec = divmod(t, 60)
    if m >= 60:
        h, m = divmod(m, 60)
        return f"{int(h)}:{int(m):02d}:{int(sec):02d}"
    return f"{int(m)}:{sec:04.1f}"


def _index(v, kind: str) -> int:
    """1-based number, 'v2' / 'a1' / 'video 2' -> zero-based track index."""
    if isinstance(v, (int, float)) or (isinstance(v, str) and v.strip().isdigit()):
        n = int(v)
        if n < 1:
            raise SkillError(f"track numbers start at 1, not {v}")
        return n - 1
    t = parse_track(str(v))
    if not t:
        raise SkillError(f"I couldn't read {v!r} as a {kind} track")
    return t[1]


def parse_speakers(speakers) -> list[dict]:
    """[{'video': 1, 'audio': 1, 'name': 'Ann'}] or 'v1:a1, v2:a2' or ['v1:a1', ...] -> [{name, video, audio}] zero-based."""
    if not speakers:
        return []
    if isinstance(speakers, str):
        speakers = [x for x in re.split(r"[;,]|\band\b", speakers) if x.strip()]
    out = []
    for item in speakers:
        if isinstance(item, str):
            m = re.fullmatch(r"\s*([va]?\s*\d+)\s*[:=/ ]\s*([va]?\s*\d+)\s*", item, re.I)
            if not m:
                raise SkillError(f"I couldn't read {item!r}: write it like v1:a1")
            item = {"video": m.group(1).replace(" ", ""), "audio": m.group(2).replace(" ", "")}
        if not isinstance(item, dict) or "video" not in item or "audio" not in item:
            raise SkillError("each speaker needs a video track and an audio (microphone) track, like v1:a1")
        v, a = _index(item["video"], "video"), _index(item["audio"], "audio")
        out.append({"video": v, "audio": a, "name": str(item.get("name") or f"V{v + 1}")})
    if len({s["video"] for s in out}) != len(out) or len({s["audio"] for s in out}) != len(out):
        raise SkillError("each person needs their own video track and their own microphone track")
    return out


def resolve_setup(tl: dict, speakers=None, wide=None) -> dict:
    """Who is on which camera and mic. Automatic when you do not say: the audio tracks that have clips are the
    mics, matched in order to the video tracks that have clips; a video track left over is the wide shot."""
    vt = [t for t in tl["tracks"]["video"] if t["clips"]]
    at = [t for t in tl["tracks"]["audio"] if t["clips"] and not t.get("muted")]
    sp = parse_speakers(speakers)
    wide_idx = _index(wide, "video") if wide not in (None, "", False) else None
    how = "as you said"
    if not sp:
        if len(vt) < 2:
            raise SkillError("multicam needs the camera angles on separate video tracks (V1, V2, ...): I found "
                             f"{len(vt)} video track{'s' if len(vt) != 1 else ''} with clips")
        if len(at) < 2:
            raise SkillError("I need one microphone track per person (A1, A2, ...) to tell who is speaking: I found "
                             f"{len(at)} audio track{'s' if len(at) != 1 else ''} with clips. "
                             "Say it yourself, for example: speakers v1:a1, v2:a2")
        pool = [t["index"] for t in vt if t["index"] != wide_idx]
        mics = [t["index"] for t in at]
        k = min(len(pool), len(mics))
        if wide_idx is None and len(pool) > len(mics):
            wide_idx = pool[len(mics)]          # one camera left without a mic: the wide
        sp = [{"video": pool[i], "audio": mics[i], "name": f"V{pool[i] + 1}"} for i in range(k)]
        how = "paired automatically"
    nv, na = len(tl["tracks"]["video"]), len(tl["tracks"]["audio"])
    for s in sp:
        if s["video"] >= nv:
            raise SkillError(f"there is no video track V{s['video'] + 1}")
        if s["audio"] >= na:
            raise SkillError(f"there is no audio track A{s['audio'] + 1}")
    if wide_idx is not None:
        if wide_idx >= nv:
            raise SkillError(f"there is no video track V{wide_idx + 1} for the wide shot")
        if any(s["video"] == wide_idx for s in sp):
            raise SkillError(f"V{wide_idx + 1} cannot be both a person's camera and the wide shot")
    if len(sp) < 2:
        raise SkillError("multicam needs at least two people")
    for s in sp:
        if not tl["tracks"]["video"][s["video"]]["clips"]:
            raise SkillError(f"V{s['video'] + 1} has no clips")
        if not tl["tracks"]["audio"][s["audio"]]["clips"]:
            raise SkillError(f"A{s['audio'] + 1} has no clips")
    return {"speakers": sp, "wide": wide_idx, "how": how}


def track_extent(tl: dict, kind: str, index: int) -> tuple[float, float] | None:
    clips = tl["tracks"][kind][index]["clips"]
    return (min(c["start"] for c in clips), max(c["end"] for c in clips)) if clips else None


def pick_range(tl: dict, setup: dict, start=None, end=None) -> tuple[float, float, str]:
    """The span to cut: given start/end, else the marked in/out when they are set, else all the camera footage."""
    vids = [s["video"] for s in setup["speakers"]] + ([setup["wide"]] if setup["wide"] is not None else [])
    ext = [track_extent(tl, "video", v) for v in vids]
    lo, hi = min(e[0] for e in ext if e), max(e[1] for e in ext if e)
    a, b = num(start), num(end)
    if (start not in (None, "")) != (end not in (None, "")):
        raise SkillError("give both a start and an end, or neither")
    if a is not None and b is not None:
        if b <= a:
            raise SkillError("the end must be after the start")
        return max(a, lo), min(b, hi), "the range you gave"
    i, o = float(tl.get("inPoint") or 0), float(tl.get("outPoint") or 0)
    seq_end = float(tl.get("seconds") or 0)
    if o > i + 1.0 and (i > 0.05 or o < seq_end - 0.05):
        return max(i, lo), min(o, hi), "the marked in/out range"
    return lo, hi, "the whole timeline"


def coverage_of(tl: dict, setup: dict) -> dict[str, list[tuple[float, float]]]:
    cov = {}
    for s in setup["speakers"]:
        cov[s["name"]] = merge_intervals([(c["start"], c["end"]) for c in tl["tracks"]["video"][s["video"]]["clips"]])
    if setup["wide"] is not None:
        cov["wide"] = merge_intervals([(c["start"], c["end"]) for c in tl["tracks"]["video"][setup["wide"]]["clips"]])
    return cov


# ================================================================ planning on a real timeline

_CACHE: dict = {}


def _signature(tl: dict, setup: dict, t0: float, t1: float, st: Settings) -> str:
    rows = []
    for s in setup["speakers"]:
        rows.append([[c["mediaPath"], round(c["start"], 3), round(c["end"], 3), round(c["inPoint"], 3), c.get("speed")]
                     for c in tl["tracks"]["audio"][s["audio"]]["clips"]])
        rows.append([[round(c["start"], 3), round(c["end"], 3)] for c in tl["tracks"]["video"][s["video"]]["clips"]])
    if setup["wide"] is not None:
        rows.append([[round(c["start"], 3), round(c["end"], 3)] for c in tl["tracks"]["video"][setup["wide"]]["clips"]])
    return json.dumps([tl.get("id"), tl.get("name"), tl.get("fps"), rows, round(t0, 3), round(t1, 3), st.__dict__], sort_keys=True)


def build_plan(ctx: Context, speakers=None, wide=None, start=None, end=None, **opts) -> dict:
    """Listen to the mics and decide the shots. Cached for a few minutes so asking, then approving, listens once."""
    tl = ctx.timeline()
    st = Settings.from_args(**{k: opts.get(k) for k in ("min_shot", "reaction_after", "wide_every", "intro_wide", "overlap_wide")})
    setup = resolve_setup(tl, speakers, wide)
    t0, t1, span = pick_range(tl, setup, start, end)
    if t1 - t0 < 4.0:
        raise SkillError("there is less than 4 seconds of camera footage to cut")
    key = _signature(tl, setup, t0, t1, st)
    hit = _CACHE.get(key)
    if hit and time.time() - hit["at"] < CACHE_SECONDS:
        return hit["plan"]
    began = time.time()
    ctx.progress(f"Listening to {len(setup['speakers'])} microphones")
    levels = {}
    for s in setup["speakers"]:
        levels[s["name"]] = mic_levels(tl["tracks"]["audio"][s["audio"]]["clips"], t0, t1, ctx.stopped)
        if ctx.stopped():
            raise SkillError("stopped")
    ctx.progress("Planning the camera switches")
    core = plan_switches(levels, t0, st, wide=setup["wide"] is not None)
    cov = coverage_of(tl, setup)
    names = [s["name"] for s in setup["speakers"]]
    segs, replaced, dropped = apply_coverage(core["segments"], cov, (["wide"] if setup["wide"] is not None else []) + names)
    segs = snap_segs(segs, ctx.fps)
    warnings = list(core["warnings"])
    if replaced:
        warnings.append(f"{replaced} shot{'s' if replaced != 1 else ''} used another camera because the chosen one had no footage there")
    if dropped:
        warnings.append(f"no camera has footage for {len(dropped)} stretch{'es' if len(dropped) != 1 else ''}, left as they are")
    track_of = {s["name"]: s["video"] for s in setup["speakers"]}
    if setup["wide"] is not None:
        track_of["wide"] = setup["wide"]
    plan = {"segments": segs, "setup": setup, "range": (t0, t1), "span": span, "settings": st, "warnings": warnings,
            "track_of": track_of, "analysed_in": time.time() - began, "sequence": tl.get("name")}
    _CACHE[key] = {"at": time.time(), "plan": plan}
    if len(_CACHE) > 8:
        _CACHE.pop(next(iter(_CACHE)))
    return plan


def plan_stats(plan: dict) -> dict:
    segs = plan["segments"]
    per: dict[str, float] = {}
    for s in segs:
        per[s.cam] = per.get(s.cam, 0.0) + s.length
    return {"shots": len(segs), "switches": sum(1 for a, b in zip(segs, segs[1:]) if a.cam != b.cam),
            "reactions": sum(1 for s in segs if s.reason == "reaction"),
            "wides": sum(1 for s in segs if s.cam == "wide"), "per": per,
            "total": sum(s.length for s in segs)}


def _cam_label(plan: dict, cam: str) -> str:
    return "the wide shot (V%d)" % (plan["track_of"][cam] + 1) if cam == "wide" else "V%d" % (plan["track_of"][cam] + 1)


def describe(plan: dict, limit: int = 14) -> list[str]:
    rows = [f"{fmt_time(s.start)}-{fmt_time(s.end)}  {_cam_label(plan, s.cam)}" + (f" ({s.reason})" if s.reason != "speaker" else "")
            for s in plan["segments"][:limit]]
    if len(plan["segments"]) > limit:
        rows.append(f"... and {len(plan['segments']) - limit} more shots")
    return rows


def summary_line(plan: dict) -> str:
    st = plan_stats(plan)
    t0, t1 = plan["range"]
    setup = plan["setup"]
    cams = f"{len(setup['speakers'])} cameras" + (" and a wide shot" if setup["wide"] is not None else "")
    extra = []
    if st["reactions"]:
        extra.append(f"{st['reactions']} reaction shot{'s' if st['reactions'] != 1 else ''}")
    if setup["wide"] is not None:
        extra.append(f"{st['wides']} wide shot{'s' if st['wides'] != 1 else ''}")
    tail = f" (with {', '.join(extra)})" if extra else ""
    return (f"{st['switches']} camera switch{'es' if st['switches'] != 1 else ''} across {cams} over "
            f"{fmt_time(t1 - t0)} ({plan['span']}){tail}")


def pairing_line(plan: dict) -> str:
    sp = plan["setup"]["speakers"]
    s = ", ".join(f"V{x['video'] + 1} with mic A{x['audio'] + 1}" for x in sp)
    if plan["setup"]["wide"] is not None:
        s += f", V{plan['setup']['wide'] + 1} wide"
    return f"{s} ({plan['setup']['how']})"


# ================================================================ operations

def op_plan(ctx: Context, **kw) -> str:
    plan = build_plan(ctx, **kw)
    st = plan_stats(plan)
    share = ", ".join(f"{_cam_label(plan, c)} {100 * v / st['total']:.0f}%" for c, v in sorted(st["per"].items()))
    lines = [f"Plan: {summary_line(plan)}. Cameras: {pairing_line(plan)}. Screen time: {share}."]
    lines += describe(plan, 12)
    lines += [f"Note: {w}" for w in plan["warnings"]]
    lines.append("Nothing was changed. Say \"multicam cut\" to build it on a copy of the sequence.")
    return "\n".join(lines)


def unique_name(base: str, taken: list[str]) -> str:
    if base not in taken:
        return base
    n = 2
    while f"{base} {n}" in taken:
        n += 1
    return f"{base} {n}"


def op_cut(ctx: Context, copy=True, name=None, **kw) -> str:
    plan = build_plan(ctx, **kw)
    in_place = str(copy).lower() in ("false", "0", "no")
    st = plan_stats(plan)
    segs = plan["segments"]
    if not segs or st["switches"] == 0:
        raise SkillError("the plan has no camera switches: " + ("; ".join(plan["warnings"]) or "only one person was heard"))
    if not ctx.approved:       # always show the plan first; the copy itself is safe, an in-place cut is not
        where = "directly on this sequence (no copy)" if in_place else "on a copy of this sequence; the original stays untouched"
        raise NeedsApproval(f"Cut the multicam {where}: {summary_line(plan)}.",
                            [f"Cameras: {pairing_line(plan)}"] + describe(plan, 10) + plan["warnings"])
    tl = ctx.timeline()
    spec = {"cams": sorted(set(plan["track_of"].values())),
            "segments": [{"start": round(s.start, 4), "end": round(s.end, 4), "cam": plan["track_of"][s.cam]} for s in segs]}
    original = {"id": tl.get("id"), "name": tl.get("name")}
    with ctx.group("Multicam cut"):
        target = original["name"]
        if not in_place:
            try:
                names = [x["name"] for x in (ctx.pp("nimbusSequencesList", {}).get("sequences") or [])]
            except SkillError:
                names = []
            new_name = unique_name((name or "").strip() or f"{original['name']} multicam", names)
            dup = ctx.change("nimbusSequencesDuplicate", {"sequenceID": original["id"], "newName": new_name, "activate": True})
            if not dup.get("verified"):
                raise SkillError("a copy was made but Premiere could not open or name it (" +
                                 "; ".join(dup.get("problems") or ["unknown"]) + "); your original was not touched")
            now = ctx.timeline(fresh=True)
            if now.get("name") != dup.get("name"):
                raise SkillError(f"a copy named {dup.get('name')} was made but is not the open sequence, so I did not cut anything; "
                                 "your original was not touched")
            target = dup["name"]
        r = ctx.pp("nimbusMulticamApply", {"planJson": json.dumps(spec)}, timeout=600)
        ctx.steps += int(r.get("undoSteps") or 0)
        ctx.stale()
    if not r.get("verified"):
        problems = r.get("problems") or []
        if r.get("uncovered"):
            problems = problems + [f"{len(r['uncovered'])} shot(s) have no clip on their camera"]
        if not in_place:
            try:
                ctx.pp("nimbusSequencesOpen", {"sequenceID": original["id"]})
            except SkillError:
                pass
        raise SkillError(f"The multicam cut on {target} did not verify: " + "; ".join(problems[:4]) +
                         (". Your original sequence is untouched." if not in_place else ". Undo everything you just did to roll it back."))
    where = f"on a copy named {target} (the original is untouched)" if not in_place else f"on {target}"
    return (f"Multicam cut built {where}: {summary_line(plan)}. {r.get('razors', 0)} cuts made, "
            f"{r.get('enabled', 0)} clips switched on and {r.get('disabled', 0)} off, all read back."
            + ("" if not plan["warnings"] else " Note: " + "; ".join(plan["warnings"]) + "."))


# ================================================================ commands and tools

@command("multicam_cut",
         r"(?:multicam|multi-cam|multi cam)[ -](?:cut|edit|switch)(?: (?:this|the) (?:podcast|interview|conversation|timeline|sequence|episode|footage))?"
         r"(?: (?:with|using) (?:a )?min(?:imum)? shot (?:of )?(?P<min_shot>{num}) seconds?)?",
         r"(?:cut|edit|switch) (?:the )?(?:cameras?|angles?) (?:to|by|on|for) (?:the )?(?:who(?:'s| is) (?:speaking|talking)|whoever is (?:speaking|talking)|(?:active )?speakers?)",
         r"auto(?:matically)? (?:switch|cut) (?:the )?(?:cameras?|angles?)(?: by (?:the )?speaker)?",
         r"(?:cut|switch|edit) (?:the )?(?:podcast|interview|conversation) (?:to|by) (?:the )?speakers?",
         examples=["multicam cut this podcast", "cut the cameras to who's speaking", "auto switch the cameras",
                   "switch the cameras by speaker", "multicam cut with a min shot of 3 seconds"])
def multicam_cut_cmd(ctx, min_shot=None):
    return op_cut(ctx, min_shot=min_shot)


@command("multicam_preview",
         r"(?:preview|plan|check) (?:the )?(?:multicam|multi-cam)(?: cut| edit| switches| plan)?",
         r"(?:preview|plan|show me) (?:the )?camera (?:switches|switching|cuts|plan)",
         r"who(?:'s| is) (?:speaking|talking) when",
         examples=["preview the multicam cut", "plan the camera switches", "show me the camera cuts", "who is speaking when"])
def multicam_preview_cmd(ctx):
    return op_plan(ctx)


_PARAMS = {"speakers": "optional, which camera goes with which mic: 'v1:a1, v2:a2' or [{video:1, audio:1, name:'Ann'}]. Empty = pair the audio tracks that have clips with the video tracks in order",
           "wide": "optional video track of the wide shot (V3 = 3). Empty = a camera left over with no mic",
           "start": "seconds, optional (give start and end, or neither: marked in/out, else everything)", "end": "seconds, optional",
           "min_shot": "shortest shot in seconds (default 2)", "reaction_after": "cut to the listener after one person has talked this long, seconds (default 12, 0 = never)",
           "wide_every": "show the wide at least this often, seconds (default 45, 0 = never)", "intro_wide": "open on the wide for this many seconds (default 2.5, 0 = no)",
           "overlap_wide": "crosstalk longer than this many seconds goes to the wide (default 1.5, 0 = no)"}


@tool("multicam_plan",
      "Listen to each person's microphone and plan which camera to show when (speaker switching, reaction shots, wide shots). Changes NOTHING: use it to preview or tune before multicam_cut.",
      dict(_PARAMS), keywords=["multicam", "podcast", "interview", "who is speaking", "camera switch", "angles", "speaker", "two camera"])
def multicam_plan_tool(ctx, speakers=None, wide=None, start=None, end=None, min_shot=None, reaction_after=None,
                       wide_every=None, intro_wide=None, overlap_wide=None):
    return op_plan(ctx, speakers=speakers, wide=wide, start=start, end=end, min_shot=min_shot, reaction_after=reaction_after,
                   wide_every=wide_every, intro_wide=intro_wide, overlap_wide=overlap_wide)


@tool("multicam_cut",
      "Multicam edit: cut stacked camera tracks to whoever is speaking (from one mic track per person) with minimum shot length, reaction shots and wide shots. Builds on a duplicate sequence by default and asks first.",
      dict(_PARAMS, copy="true (default) = work on a duplicate sequence; false = cut this sequence", name="optional name of the copy"),
      keywords=["multicam", "podcast", "interview", "camera switch", "angles", "speaker", "switch cameras", "two camera", "talking"])
def multicam_cut_tool(ctx, speakers=None, wide=None, start=None, end=None, min_shot=None, reaction_after=None,
                      wide_every=None, intro_wide=None, overlap_wide=None, copy=True, name=None):
    return op_cut(ctx, copy=copy, name=name, speakers=speakers, wide=wide, start=start, end=end, min_shot=min_shot,
                  reaction_after=reaction_after, wide_every=wide_every, intro_wide=intro_wide, overlap_wide=overlap_wide)
