"""Social zoom and hook: the short-form editor's two favourite moves (plan T20).

  zoom     "zoom in every 4 seconds"       alternating punch-ins on a timer (100 -> 112 -> 100 -> 120 percent by default)
           "punch in on the important words"  a punch-in on words that are loud, come after a long pause, or are in a keyword list
           "zoom on every sentence"        a new framing at every sentence start
           Two styles: "cut" (instant jump: the clip is split at each change and every piece gets a static Scale) and
           "smooth" (an eased ramp of 6..10 frames written as keyframes on the one clip, no splits).
  remove   "remove the zooms"              every piece / keyframe back to the clip's own framing (splits stay: they cannot be re-joined by script)
  hook     "make the hook first"           the strongest 3..8 s line is copied to the front of the sequence (inserted, everything ripples right),
                                           a marker "Hook" is added and the first 3 seconds are checked
           "use the line about pricing as the hook"
  check    "check the first 3 seconds"     speech starts within 0.5 s, no black, not silent

Planning is pure Python on numbers (tested): zoom spans -> pieces -> Scale/Position per piece. The Motion maths (cover scale, position
clamp, key sampling) is editing/zoom.py's, imported. One bridge call applies a plan (nimbusSocialZoomApply in host/nimbus/socialzoom.jsx) and
reads every piece back; the hook is one call too (nimbusSocialHookApply). Each is one ctx.group, no approval (timeline edits never ask).

UNVERIFIED on a real Premiere (each has a live check in tools/smoke_checks/pr_socialzoom.py): Sequence.insertClip with the project item's source
marks set (the hook), writing linear interpolation with the code from the capability table, keyframe time origin (zoom.KEY_ORIGIN),
and that a razor on V1 leaves the linked audio untouched (the audio keeps playing across a cut zoom, which is the point).
"""
from __future__ import annotations

import json
import os
import re
import subprocess

from . import zoom
from .core import SkillError, command, num, tool

# ================================================================ settings

DEFAULT_LEVELS = (1.0, 1.12, 1.0, 1.20)     # 100 -> 112 -> 100 -> 120 percent of the clip's own framing, then again
PUNCH_LEVELS = (1.12, 1.20)                 # what a punch-in on a word alternates between
EVERY = 4.0                                 # seconds between zoom changes
MIN_EVERY = 1.0
MIN_GAP = 1.0                               # shortest stretch at one framing: no two zoom changes closer than this
RAMP_FRAMES = 8                             # smooth zoom ramp, 6..10 frames
RAMP_MIN, RAMP_MAX = 6, 10
MAX_KEYS = 40                               # keyframes per property on one clip (a plan beyond this is cut short, and says so)
LEAD = 0.06                                 # a punch-in starts this long before the word
HOLD = 1.0                                  # a word punch-in lasts at least this long
EMPH_SPACING = 2.0                          # emphasis punch-ins start at least this far apart
PAUSE = 0.6                                 # a pause before a word at least this long makes it emphatic
SENTENCE_GAP = 0.8                          # a gap this long starts a new sentence even without punctuation
LOUD_DELTA = 4.0                            # dB above the clip's median word peak
HOOK_MIN, HOOK_MAX = 3.0, 8.0
SPEECH_BY = 0.5                             # speech must start within this many seconds of the sequence start
SILENT_DB = -45.0
SPEECH_DB = -35.0
CUT_STYLES = {"cut", "hard", "instant", "jump", "snap"}
SMOOTH_STYLES = {"smooth", "smoothly", "eased", "ease", "slow", "gentle"}

STRONG = {"free", "never", "stop", "secret", "now", "new", "best", "only", "biggest", "guarantee", "guaranteed", "warning", "why",
          "money", "sale", "today", "limited", "wow", "amazing", "mistake", "proven", "easy", "instantly", "important", "must",
          "nobody", "everyone", "always", "worst", "truth", "dont", "don't", "sabse", "kabhi", "bilkul", "zaroor", "dhyan"}
_QUESTION_START = {"who", "what", "why", "how", "when", "where", "did", "do", "does", "are", "is", "can", "will", "would", "should",
                   "kya", "kaise", "kyun", "kyu", "kab", "kaun", "kitna", "kitne"}


# ================================================================ pure math: times and pieces

def snap(t: float, fps: float) -> float:
    return round(t * fps) / fps


def parse_levels(levels) -> tuple[float, ...]:
    """None -> the default cycle; '100,112,100,120' / [100, 112] (percent) / [1.0, 1.12] (factors) -> factors."""
    if levels is None or levels == "":
        return DEFAULT_LEVELS
    if isinstance(levels, str):
        levels = [x for x in re.split(r"[\s,>\-]+", levels.strip()) if x]
    out = []
    for v in levels:
        f = num(v)
        if f is None:
            raise SkillError(f"I could not read {v!r} as a zoom level")
        out.append(f / 100.0 if f > 5 else f)
    if not out:
        return DEFAULT_LEVELS
    for f in out:
        zoom.check_factor(f)
    return tuple(out)


def parse_style(word) -> str:
    w = str(word or "cut").strip().lower()
    if w in SMOOTH_STYLES:
        return "smooth"
    if w in CUT_STYLES or not w:
        return "cut"
    raise SkillError(f"zoom style {word!r}: use 'cut' (instant jump) or 'smooth' (eased ramp)")


def tidy(spans, start: float, end: float, fps: float, min_gap: float = MIN_GAP):
    """Spans [(t0, t1, level)] (any order, gaps allowed) -> pieces that tile [start, end] on whole frames: gaps become level 1.0,
    nothing shorter than min_gap survives (it is absorbed by its neighbour), and equal neighbours join."""
    frame = 1.0 / fps
    cuts = {snap(start, fps), snap(end, fps)}
    for t0, t1, _ in spans:
        for t in (t0, t1):
            if start + frame <= t <= end - frame:
                cuts.add(snap(t, fps))
    edges = sorted(cuts)
    pieces = []
    for a, b in zip(edges, edges[1:]):
        if b - a < frame * 0.5:
            continue
        mid = (a + b) / 2
        lv = 1.0
        for t0, t1, level in spans:
            if t0 - 1e-9 <= mid < t1 - 1e-9:
                lv = level
        pieces.append([a, b, lv])
    changed = True
    while changed and len(pieces) > 1:
        changed = False
        for i, (a, b, lv) in enumerate(pieces):
            if b - a < min_gap - 1e-6:
                if i == 0:
                    pieces[1][0] = a
                else:
                    pieces[i - 1][1] = b
                del pieces[i]
                changed = True
                break
        if changed:
            continue
        for i in range(len(pieces) - 1):
            if abs(pieces[i][2] - pieces[i + 1][2]) < 1e-9:
                pieces[i][1] = pieces[i + 1][1]
                del pieces[i + 1]
                changed = True
                break
    return [(a, b, lv) for a, b, lv in pieces]


def interval_pieces(start: float, end: float, every: float = EVERY, levels=DEFAULT_LEVELS, fps: float = 30.0, min_gap: float = MIN_GAP):
    """A new framing every `every` seconds, cycling through levels; the last stretch is never shorter than min_gap."""
    if every < MIN_EVERY:
        raise SkillError(f"zooms closer than {MIN_EVERY:g} second apart would be a strobe; give me {MIN_EVERY:g} second or more")
    spans, i, t = [], 0, start
    while end - t > 1e-6:
        nxt = t + every
        if end - nxt < min_gap:
            nxt = end
        spans.append((t, min(nxt, end), levels[i % len(levels)]))
        i += 1
        t = nxt
    return tidy(spans, start, end, fps, min_gap)


def punch_pieces(start: float, end: float, events, levels=PUNCH_LEVELS, fps: float = 30.0, min_gap: float = MIN_GAP, hold: float = HOLD):
    """Punch-ins at events [{t0, t1}] (timeline seconds), alternating levels; everything else stays at 1.0."""
    spans, last_end = [], start
    for i, ev in enumerate(sorted(events, key=lambda e: e["t0"])):
        t0 = max(start, ev["t0"] - LEAD, last_end)
        t1 = min(end, max(ev["t1"] + 0.25, t0 + hold))
        if t1 - t0 < min_gap - 1e-6:
            continue
        spans.append((t0, t1, levels[i % len(levels)]))
        last_end = t1
    return tidy(spans, start, end, fps, min_gap)


def sentence_pieces(start: float, end: float, starts, levels=DEFAULT_LEVELS, fps: float = 30.0, min_gap: float = MIN_GAP):
    """A new framing at every sentence start (timeline seconds), cycling through levels; before the first sentence stays 1.0."""
    pts = sorted({t for t in starts if start <= t < end})
    spans = [(t, pts[i + 1] if i + 1 < len(pts) else end, levels[i % len(levels)]) for i, t in enumerate(pts)]
    return tidy(spans, start, end, fps, min_gap)


# ================================================================ pure math: words, loudness, sentences

def norm_word(w: str) -> str:
    return re.sub(r"[^a-z0-9']", "", str(w or "").lower().replace("’", "'"))


def split_sentences(words, gap: float = SENTENCE_GAP):
    """words [{w, s, e}] -> [{t0, t1, text, words:[...]}]: a sentence ends at . ? ! or a gap of `gap` seconds."""
    out, cur = [], []
    for i, w in enumerate(words):
        cur.append(w)
        nxt = words[i + 1] if i + 1 < len(words) else None
        end_punct = bool(re.search(r"[.?!…।]['\")\]]*$", str(w["w"]).strip()))
        if nxt is None or end_punct or float(nxt["s"]) - float(w["e"]) >= gap:
            out.append({"t0": float(cur[0]["s"]), "t1": float(cur[-1]["e"]), "words": cur,
                        "text": " ".join(str(x["w"]).strip() for x in cur).strip()})
            cur = []
    return out


def word_peaks(words, levels: dict | None):
    """dB peak of each word from the 50 ms loudness envelope {step, db}; None where there is no envelope."""
    if not levels or not levels.get("db"):
        return [None] * len(words)
    step, db = float(levels.get("step") or 0.05), levels["db"]
    out = []
    for w in words:
        a, b = int(float(w["s"]) / step), int(float(w["e"]) / step) + 1
        seg = db[max(0, a):min(len(db), max(a + 1, b))]
        out.append(max(seg) if seg else None)
    return out


def _median(xs):
    xs = sorted(xs)
    return xs[len(xs) // 2] if xs else 0.0


def pick_emphasis(words, levels: dict | None, keywords=None, modes=("loud", "pause", "keyword"), spacing: float = EMPH_SPACING,
                  loud_delta: float = LOUD_DELTA, pause: float = PAUSE):
    """The words worth a punch-in: [{i, t0, t1, word, score, why}] (source seconds), at least `spacing` apart, best first on ties.
    loud: word peak is loud_delta dB over the median word peak and in the top fifth; pause: a pause of `pause` s before it;
    keyword: it is in `keywords` (or the built-in strong words and numbers when keywords is None)."""
    peaks = word_peaks(words, levels)
    known = [p for p in peaks if p is not None]
    med = _median(known)
    top = sorted(known)[int(len(known) * 0.8)] if known else 0.0
    kw = None if keywords is None else {norm_word(k) for k in keywords if norm_word(k)}
    found = []
    for i, w in enumerate(words):
        nw = norm_word(w["w"])
        if len(nw) < 2:
            continue
        score, why = 0.0, []
        if "loud" in modes and peaks[i] is not None and peaks[i] >= med + loud_delta and peaks[i] >= top:
            score += 1.0 + min(1.0, (peaks[i] - med) / 10.0)
            why.append("loud")
        gap = float(w["s"]) - float(words[i - 1]["e"]) if i else 0.0
        if "pause" in modes and i and gap >= pause and len(nw) >= 3:
            score += 0.8 + min(gap, 2.0) / 4.0
            why.append("after a pause")
        if "keyword" in modes:
            hit = (nw in kw) if kw is not None else (nw in STRONG or bool(re.search(r"\d", nw)))
            if hit:
                score += 2.0
                why.append("keyword")
        if score > 0:
            found.append({"i": i, "t0": float(w["s"]), "t1": float(w["e"]), "word": str(w["w"]).strip(), "score": round(score, 3), "why": why})
    picked = []
    for ev in sorted(found, key=lambda e: (-e["score"], e["t0"])):
        if all(abs(ev["t0"] - p["t0"]) >= spacing for p in picked):
            picked.append(ev)
    return sorted(picked, key=lambda e: e["t0"])


# ================================================================ pure math: zoom values and keyframes

def piece_scale(base: float, level: float, floor: float | None) -> float:
    """Scale (percent) for a level; a punch-in (level > 1) never drops below the scale that covers the frame."""
    s = base * level
    if floor and level > 1.0 + 1e-9:
        s = max(s, floor)
    return round(s, 4)


def cover_floor(src, seq):
    """Scale (percent) at which the source covers the frame, or None when the source size is unknown."""
    return zoom.fill_scale(src, seq) if src and seq and src[0] and src[1] and seq[0] and seq[1] else None


def pose(base_s: float, base_p, anchor, cov0, scale: float, focus, drift: float):
    """Position that goes with `scale` (zoom.zoom_pose: the subject drifts toward the centre, the clip still covers the frame)."""
    k = scale / base_s if base_s else 1.0
    pos, _ = zoom.zoom_pose(base_p, anchor, cov0, k, focus, drift, 1.0)
    return [round(pos[0], 6), round(pos[1], 6)]


def ramp_keys(pieces, fps: float, ramp_frames: int = RAMP_FRAMES, max_keys: int = MAX_KEYS):
    """Pieces -> keyframes [(t seconds, level)] for a smooth zoom: hold each level, ramp over `ramp_frames` frames from each boundary
    (the ramp starts ON the boundary, so the move lands with the word). Eased by sampling (up to 4 keys a ramp, fewer when the
    clip has many changes). -> (keys, pieces_kept): a plan beyond max_keys is cut short and the pieces kept say how far it got."""
    ramp_frames = max(RAMP_MIN, min(RAMP_MAX, int(ramp_frames)))
    pieces = [list(p) for p in pieces]
    changes = [i for i in range(1, len(pieces)) if abs(pieces[i][2] - pieces[i - 1][2]) > 1e-9]
    while changes and 1 + 2 * len(changes) > max_keys:
        changes.pop()
    kept = pieces
    if changes:
        last = changes[-1]
        kept = pieces[:last + 1]
        # anything after the last kept change keeps its level but no more changes: extend the last piece to the end of the plan
        kept[-1][1] = pieces[-1][1]
    else:
        kept = [[pieces[0][0], pieces[-1][1], pieces[0][2]]]
    per = max(2, min(4, (max_keys - 1) // max(1, len(changes)))) if changes else 2
    keys = [(kept[0][0], kept[0][2])]
    for i in changes:
        b, prev, new = pieces[i][0], pieces[i - 1][2], pieces[i][2]
        room = min(ramp_frames, int((pieces[i][1] - b) * fps) - 1)
        room = max(1, room)
        frames = sorted({round(room * j / (per - 1)) for j in range(per)})
        for f in frames:
            e = zoom.ease(f / room, "ease")
            keys.append((snap(b + f / fps, fps), round(prev + (new - prev) * e, 5)))
    # drop duplicate times (keep the later value) so Premiere never gets two keys at one time
    out = {}
    for t, v in keys:
        out[round(t, 6)] = v
    return sorted(out.items()), [tuple(p) for p in kept]


# ================================================================ pure math: hook

def question_like(text: str) -> bool:
    t = str(text or "").strip().lower()
    first = norm_word(t.split()[0]) if t.split() else ""
    return t.endswith("?") or first in _QUESTION_START


def hook_candidates(sentences, lo: float = HOOK_MIN, hi: float = HOOK_MAX):
    """Windows of 1..3 consecutive sentences that last lo..hi seconds (a long sentence is trimmed at a word end to hi)."""
    out = []
    for i in range(len(sentences)):
        words = []
        for j in range(i, min(len(sentences), i + 3)):
            words += sentences[j]["words"]
            t0, t1 = float(words[0]["s"]), float(words[-1]["e"])
            if t1 - t0 > hi:
                keep = [w for w in words if float(w["e"]) - t0 <= hi]
                if keep and float(keep[-1]["e"]) - t0 >= lo:
                    out.append(keep)
                break
            if t1 - t0 >= lo:
                out.append(list(words))
    if not out:                             # nothing lasts 3 s: the longest single sentence will do
        best = max(sentences, key=lambda s: s["t1"] - s["t0"], default=None)
        if best and best["t1"] - best["t0"] >= 1.5:
            out.append(list(best["words"]))
    return out


def score_hook(words, levels: dict | None, median_db: float, topic: str | None = None):
    """-> (score, reasons) of a candidate line: question, number, strong word, loudness, a length near 5 s, and the asked-for topic."""
    text = " ".join(str(w["w"]) for w in words)
    toks = [norm_word(w["w"]) for w in words]
    t0, t1 = float(words[0]["s"]), float(words[-1]["e"])
    score, why = 0.0, []
    if question_like(text):
        score += 2.0
        why.append("a question")
    if any(re.search(r"\d", t) for t in toks):
        score += 1.5
        why.append("has a number")
    strong = sum(1 for t in toks if t in STRONG)
    if strong:
        score += min(2, strong)
        why.append("strong word")
    pk = [p for p in word_peaks(words, levels) if p is not None]
    if pk:
        z = max(-1.0, min(2.0, (sum(pk) / len(pk) - median_db) / 6.0))
        score += z
        if z > 0.3:
            why.append("loud")
    score += 0.5 * (1 - min(1.0, abs((t1 - t0) - 5.0) / 5.0))
    if topic:
        want = [t for t in (norm_word(x) for x in re.split(r"\W+", topic)) if len(t) >= 3]
        if want:
            frac = sum(1 for t in want if t in toks) / len(want)
            if frac <= 0:
                return -1.0, ["not about " + topic]
            score += 5.0 * frac
            why.append("about " + topic)
    return round(score, 3), why


def pick_hook(sentences, levels: dict | None = None, topic: str | None = None, lo: float = HOOK_MIN, hi: float = HOOK_MAX):
    """The strongest 3..8 s line -> {t0, t1, text, score, why} (source seconds), or None when nothing qualifies."""
    allp = [p for p in word_peaks([w for s in sentences for w in s["words"]], levels) if p is not None]
    med = _median(allp)
    best = None
    for cand in hook_candidates(sentences, lo, hi):
        score, why = score_hook(cand, levels, med, topic)
        if topic and score < 0:
            continue
        if best is None or score > best["score"]:
            best = {"t0": float(cand[0]["s"]), "t1": float(cand[-1]["e"]), "score": score, "why": why,
                    "text": " ".join(str(w["w"]).strip() for w in cand)}
    return best


# ================================================================ reading Premiere, footage, faces

def _name(c: dict) -> str:
    return zoom._name(c)


def _targets(ctx, scope: str | None = None) -> list[dict]:
    """The video clips 'this' means: selected clips, else the clip under the playhead. scope 'all': every video clip of the lowest track
    that has clips (the remove command). Never asks (timeline edits are not extreme)."""
    tl = ctx.timeline()
    vids = tl["tracks"]["video"]
    out: list[dict] = []
    if scope == "all":
        out = [dict(c, track=t["index"]) for t in vids for c in t["clips"] if c.get("selected")]
        if not out:
            first = next((t for t in vids if t["clips"]), None)
            out = [dict(c, track=first["index"]) for c in first["clips"]] if first else []
    else:
        out = [dict(c, track=t["index"]) for t in vids for c in t["clips"] if c.get("selected")]
        if not out:
            ph = float(tl.get("playhead") or 0.0)
            for t in reversed(vids):
                hit = next((c for c in t["clips"] if c["start"] - 1e-6 <= ph < c["end"] - 1e-6 and c.get("enabled", True)), None)
                if hit:
                    out = [dict(hit, track=t["index"])]
                    break
    if not out:
        raise SkillError("select the clip(s) or put the playhead over one")
    out = [c for c in out if c.get("enabled", True)]
    if not out:
        raise SkillError("those clips are disabled")
    locked = [c for c in out if vids[c["track"]].get("locked")]
    if locked:
        raise SkillError(f"{_name(locked[0])} is on a locked track (V{locked[0]['track'] + 1}); unlock it first")
    return sorted(out, key=lambda c: (c["start"], c["track"]))


def _analysis():
    from . import analysis
    return analysis


def _words(ctx, clip: dict, compute: bool = True):
    """Whisper words of a clip's source, in source seconds: [{w, s, e}], or None."""
    path = str(clip.get("mediaPath") or "")
    if not path:
        return None
    try:
        return _analysis().get(path, "transcript", compute=compute, progress=getattr(ctx, "progress", None), stopped=getattr(ctx, "stopped", None))
    except SkillError:
        raise
    except Exception:  # noqa: BLE001
        return None


def _levels(clip: dict, compute: bool = True):
    path = str(clip.get("mediaPath") or "")
    if not path:
        return None
    try:
        return _analysis().get(path, "levels", compute=compute)
    except Exception:  # noqa: BLE001
        return None


def _to_timeline(clip: dict, a: float, b: float):
    r = _analysis().map_to_timeline(clip, [(a, b)])
    return r[0] if r else None


def face_anchor(st) -> tuple[float, float] | None:
    """Where the subject's face is in the frame (0..1), from reframe's cached face detection when it already looked at this clip; else None
    (the zoom is centred). No detection is started here: speed first."""
    try:
        from . import reframe
        cache = dict(getattr(reframe, "_CACHE", {}))
    except Exception:  # noqa: BLE001
        return None
    path = str(st.clip.get("mediaPath") or "")
    lo, hi = float(st.clip.get("inPoint", 0)), float(st.clip.get("outPoint", 0))
    pts = []
    for key, an in cache.items():
        try:
            kpath, kstart, klen = key[0], float(key[1]), float(key[2])
        except Exception:  # noqa: BLE001
            continue
        if kpath != path or kstart > hi or kstart + klen < lo:
            continue
        for faces in getattr(an, "faces", []):
            if faces:
                f = max(faces, key=lambda b: b[2] * b[3])
                pts.append((float(f[0]), float(f[1])))
    if len(pts) < 2:
        return None
    u, v = _median([p[0] for p in pts]), _median([p[1] for p in pts])
    bs, bp = st.base()
    cov = st.cover(bs)
    x = bp[0] + (u - st.anchor[0]) * cov[0]
    y = bp[1] + (v - st.anchor[1]) * cov[1]
    return (zoom.clamp(x, 0.15, 0.85), zoom.clamp(y, 0.15, 0.85))


# ================================================================ planning one clip

def clip_values(st, pieces, focus, drift: float = 0.5):
    """[(t0, t1, level, scale, position)] for each piece of one clip."""
    base_s, base_p = st.base()
    floor = cover_floor(st.src(), st.seq)
    cov0 = st.cover(base_s)
    rows = []
    for t0, t1, lv in pieces:
        s = piece_scale(base_s, lv, floor)
        rows.append((t0, t1, lv, s, pose(base_s, base_p, st.anchor, cov0, s, focus if s > base_s + 1e-9 else None, drift)))
    return rows


def plan_clip(st, pieces, style: str, focus=None, drift: float = 0.5, ramp_frames: int = RAMP_FRAMES) -> dict:
    """The host plan item for one clip. Smooth: keys on the clip; cut: pieces with a static Scale/Position."""
    base_s, base_p = st.base()
    clip = st.clip
    item = {"track": clip["track"], "clip": clip["index"], "name": clip.get("name"), "start": float(clip["start"]), "end": float(clip["end"]),
            "speed": abs(float(clip.get("speed") or 1.0)), "origin": zoom.KEY_ORIGIN, "base": {"scale": round(base_s, 4), "position": [round(base_p[0], 6), round(base_p[1], 6)]}}
    notes = []
    if style == "cut":
        rows = clip_values(st, pieces, focus, drift)
        item["pieces"] = [{"t0": r[0], "t1": r[1], "level": r[2], "scale": r[3], "position": r[4]} for r in rows]
    else:
        keys, kept = ramp_keys(pieces, st.fps, ramp_frames)
        if kept[-1][1] < pieces[-1][1] - 1e-6 or len(kept) < len(pieces):
            notes.append(f"{_name(clip)}: only the first {len(kept)} stretches fit the {MAX_KEYS}-keyframe limit; run it again on the rest")
        floor = cover_floor(st.src(), st.seq)
        cov0 = st.cover(base_s)
        sk, pk = [], []
        for t, lv in keys:
            s = piece_scale(base_s, lv, floor)
            rel = round(t - float(clip["start"]), 6)
            sk.append({"t": rel, "v": s})
            if focus:
                pk.append({"t": rel, "v": pose(base_s, base_p, st.anchor, cov0, s, focus if s > base_s + 1e-9 else None, drift)})
        item["scaleKeys"] = sk
        if pk:
            item["positionKeys"] = pk
        item["pieces"] = [{"t0": a, "t1": b, "level": lv, "scale": piece_scale(base_s, lv, floor)} for a, b, lv in kept]
    if notes:
        item["notes"] = notes
    return item


def estimate_undo(items: list[dict], style: str) -> int:
    n = 0
    for it in items:
        if style == "cut":
            pcs = it.get("pieces") or []
            n += max(0, len(pcs) - 1) + 2 * len(pcs)
        elif style == "remove":
            n += 4
        else:
            n += 2 + 2 * (len(it.get("scaleKeys") or []) + len(it.get("positionKeys") or []))
    return max(1, n)


# ================================================================ applying

def _apply(ctx, label: str, style: str, items: list[dict]):
    plan = {"style": style, "clips": sorted(items, key=lambda i: -i["start"])}
    with ctx.group(label):
        data = ctx.change("nimbusSocialZoomApply", {"planJson": json.dumps(plan)}, undo_steps=estimate_undo(items, style),
                          timeout=60 + 4 * sum(len(i.get("pieces") or i.get("scaleKeys") or []) for i in items))
    return data


def _check_rows(style: str, items: list[dict], data: dict):
    """-> (done [(item, row)], failed [(item, why)]): our own check of what Premiere reports back, on top of the host's."""
    rows = {(r.get("track"), round(float(r.get("start", -1)), 2)): r for r in data.get("clips", [])}
    done, failed = [], []
    for it in items:
        row = rows.get((it["track"], round(it["start"], 2)))
        if not row or not row.get("ok"):
            failed.append((it, (row or {}).get("reason") or "no answer from Premiere"))
            continue
        why = None
        if style == "cut":
            got = row.get("pieces") or []
            want = it.get("pieces") or []
            if len(got) != len(want):
                why = f"Premiere has {len(got)} piece(s) where I planned {len(want)}"
            else:
                for w, g in zip(want, got):
                    if g.get("scale") is None or abs(float(g["scale"]) - w["scale"]) > max(0.05, w["scale"] * 0.002):
                        why = f"piece at {w['t0']:.2f} s has Scale {g.get('scale')}, not {w['scale']}"
                        break
        elif style == "smooth":
            if int(row.get("scaleKeys") or 0) != len(it.get("scaleKeys") or []):
                why = f"Premiere kept {row.get('scaleKeys')} of {len(it.get('scaleKeys') or [])} keyframes"
        if not why and not row.get("verified"):
            why = "; ".join(row.get("notes") or []) or row.get("reason") or "Premiere read back different values"
        (failed if why else done).append((it, why) if why else (it, row))
    return done, failed


def _tail(failed) -> str:
    return "" if not failed else f" Could not confirm {len(failed)} clip(s): " + "; ".join(f"{_name(i)}: {w}" for i, w in failed[:3]) + "."


def _levels_text(pieces) -> str:
    return "/".join(f"{round(lv * 100)}" for _, _, lv in pieces[:8]) + ("..." if len(pieces) > 8 else "")


def op_zoom(ctx, how: str = "interval", style="cut", every=None, levels=None, keywords=None, drift: float = 0.5, ramp_frames: int = RAMP_FRAMES,
            min_gap: float = MIN_GAP) -> str:
    """Plan and apply social zooms on the target clips. how: interval | words | sentences."""
    style = parse_style(style)
    how = {"interval": "interval", "words": "words", "word": "words", "emphasis": "words", "sentences": "sentences", "sentence": "sentences"}.get(str(how).lower())
    if not how:
        raise SkillError("zoom how: interval (every N seconds), words (emphasised words) or sentences")
    lv = parse_levels(levels)
    every = float(num(every, EVERY))
    states = zoom._read(ctx, _targets(ctx))
    plans, notes, total = [], [], 0
    for st in states:
        if st.animated and st.key not in zoom._BASE:
            raise SkillError(f"{st.name} already has zoom keyframes that are not mine; say 'remove the zooms' first")
        start, end = float(st.clip["start"]), float(st.clip["end"])
        fps = st.fps
        if end - start < min_gap * 2:
            raise SkillError(f"{st.name} is only {end - start:.1f} s long: too short for zooms")
        if how == "interval":
            pieces = interval_pieces(start, end, every, lv, fps, min_gap)
        else:
            words = _words(ctx, st.clip)
            if not words:
                raise SkillError(f"I have no transcript for {st.name} (no speech found)")
            if how == "words":
                kws = [k.strip() for k in re.split(r"[,&]| and ", keywords)] if isinstance(keywords, str) else keywords
                modes = ("keyword",) if kws else ("loud", "pause", "keyword")
                evs = pick_emphasis(words, _levels(st.clip), kws or None, modes)
                tl_evs = []
                for e in evs:
                    r = _to_timeline(st.clip, e["t0"], e["t1"])
                    if r:
                        tl_evs.append({"t0": r[0], "t1": r[1], "word": e["word"]})
                if not tl_evs:
                    raise SkillError(f"no emphasised words found in {st.name}" + (f" for {', '.join(kws)}" if kws else ""))
                pieces = punch_pieces(start, end, tl_evs, tuple(x for x in lv if x > 1.0) or PUNCH_LEVELS, fps, min_gap)
            else:
                starts = []
                for s in split_sentences(words):
                    r = _to_timeline(st.clip, s["t0"], s["t1"])
                    if r:
                        starts.append(r[0])
                if not starts:
                    raise SkillError(f"no sentences found in {st.name}")
                pieces = sentence_pieces(start, end, starts, lv, fps, min_gap)
        if len(pieces) < 2:
            raise SkillError(f"nothing to zoom in {st.name}: it came out as one stretch")
        zoomed = [p for p in pieces if p[2] > 1.0 + 1e-9]
        if not zoomed:
            raise SkillError(f"all the zoom levels for {st.name} are 100%")
        focus = face_anchor(st)
        st.remember()
        item = plan_clip(st, pieces, style, focus, drift, ramp_frames)
        item["clear"] = True
        plans.append((st, item, pieces, focus))
        notes += item.get("notes", [])
        total += len(pieces)
    items = [it for _, it, _, _ in plans]
    label = {"interval": f"Social zoom every {every:g} s", "words": "Social zoom on words", "sentences": "Social zoom on sentences"}[how]
    data = _apply(ctx, label, style, items)
    done, failed = _check_rows(style, items, data)
    if not done:
        raise SkillError(f"{failed[0][0].get('name')}: {failed[0][1]}")
    if style == "cut":
        for st, it, pieces, _ in plans:      # remember each piece's own base, so reset and a second run start from the real framing
            for p in it["pieces"]:
                zoom._BASE[(str(st.clip.get("mediaPath") or st.clip.get("name")), round(p["t0"], 2), st.clip.get("track"))] = (it["base"]["scale"], list(it["base"]["position"]))
    st0, it0, pieces0, focus0 = next((p for p in plans if p[1] is done[0][0]), plans[0])
    kind = "cut zoom" if style == "cut" else "smooth zoom"
    what = {"interval": f"every {every:g} s", "words": "on emphasised words", "sentences": "on every sentence"}[how]
    side = " Face kept in frame." if focus0 else ""
    undo = data.get("undoSteps")
    msg = (f"Added {kind} {what} on {len(done)} clip(s): {total} stretches ({_levels_text(pieces0)} %)"
           + (f", {data.get('splits', 0)} cut(s)" if style == "cut" else f", {len(it0.get('scaleKeys') or [])} keyframes a clip")
           + f"; read back {'and verified' if not failed else 'but not all verified'}." + side + _tail(failed))
    if notes:
        msg += " " + "; ".join(notes) + "."
    if undo is None:
        msg += " Undo count unverified."
    return msg


def op_remove(ctx) -> str:
    """Put every target clip back to its own framing: keyframes removed, pieces reset. Splits made by cut zooms stay."""
    targets = _targets(ctx, "all")
    states = zoom._read(ctx, targets)
    # the base of a clip: remembered, else its least-zoomed key, else (cut-zoom pieces from an earlier session) the smallest scale among
    # the touching clips of the same media on its track
    groups, prev = [], None
    for st in states:
        key = (st.clip["track"], str(st.clip.get("mediaPath") or ""))
        if prev and prev[0] == key and abs(float(st.clip["start"]) - prev[1]) < 0.02:
            groups[-1].append(st)
        else:
            groups.append([st])
        prev = (key, float(st.clip["end"]))
    items, changed = [], 0
    for g in groups:
        scales = {round(s.scale, 3) for s in g}
        for st in g:
            known = st.key in zoom._BASE or bool(st.scale_keys)
            if known:
                bs, bp = st.base()
            elif len(scales) > 1:
                low = min(g, key=lambda s: s.scale)
                bs, bp = low.scale, list(low.position)
            else:
                continue
            if not st.animated and abs(st.scale - bs) < 0.01 and max(abs(st.position[0] - bp[0]), abs(st.position[1] - bp[1])) < 1e-4:
                continue
            items.append({"track": st.clip["track"], "clip": st.clip["index"], "name": st.clip.get("name"), "start": float(st.clip["start"]),
                          "speed": abs(float(st.clip.get("speed") or 1.0)), "origin": zoom.KEY_ORIGIN, "clear": True,
                          "scale": round(bs, 4), "position": [round(bp[0], 6), round(bp[1], 6)]})
            changed += 1
    if not items:
        raise SkillError("there are no zooms to remove on those clips")
    data = _apply(ctx, "Remove social zooms", "remove", items)
    rows = {(r.get("track"), round(float(r.get("start", -1)), 2)): r for r in data.get("clips", [])}
    bad = [i for i in items if not (rows.get((i["track"], round(i["start"], 2))) or {}).get("verified")]
    for st in states:
        zoom._BASE.pop(st.key, None)
    msg = f"Removed the zooms on {len(items) - len(bad)} clip(s); framing back to the original."
    if bad:
        msg += f" Could not confirm {len(bad)} clip(s): " + ", ".join(str(i.get("name")) for i in bad[:3]) + "."
    return msg + " The cuts the zooms made stay (script cannot join clips)."


# ================================================================ the hook

def _src_time(clip: dict, t: float) -> float:
    return float(clip["inPoint"]) + (t - float(clip["start"])) * abs(float(clip.get("speed") or 1.0))


def _black_ranges(path: str, start: float, seconds: float):
    """[(a, b)] seconds into the stretch where the picture is black (ffmpeg blackdetect), or None when it could not be checked."""
    try:
        import video
        if not path or not os.path.isfile(path):
            return None
        r = subprocess.run([video.ffmpeg_path(), "-hide_banner", "-nostdin", "-ss", f"{max(0.0, start):.3f}", "-t", f"{seconds:.3f}", "-i", path, "-an",
                            "-vf", "blackdetect=d=0.1:pic_th=0.96", "-f", "null", "-"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
        return [(float(a), float(b)) for a, b in re.findall(r"black_start:([\d.]+) black_end:([\d.]+)", r.stderr or "")]
    except Exception:  # noqa: BLE001
        return None


def _video_gaps(tl: dict, seconds: float, fps: float):
    """Stretches of [0, seconds] with no enabled video clip on any track."""
    spans = sorted((float(c["start"]), float(c["end"])) for t in tl["tracks"]["video"] for c in t["clips"] if c.get("enabled", True))
    gaps, t = [], 0.0
    for a, b in spans:
        if a > t + 0.5 / fps:
            gaps.append((t, min(a, seconds)))
        t = max(t, b)
        if t >= seconds:
            break
    if t < seconds - 0.5 / fps:
        gaps.append((t, seconds))
    return [(a, b) for a, b in gaps if a < seconds and b - a > 0.5 / fps]


def check_first(ctx, seconds: float = 3.0, fresh: bool = False):
    """-> (ok, problems, facts): speech starts within SPEECH_BY s, no black, not silent, in the first `seconds` of the sequence."""
    tl = ctx.timeline(fresh=fresh)
    fps = float(tl.get("fps") or 30)
    problems, facts = [], []
    vids = [dict(c, track=t["index"]) for t in tl["tracks"]["video"] for c in t["clips"] if c.get("enabled", True) and c["start"] < seconds and c["end"] > 0]
    gaps = _video_gaps(tl, seconds, fps)
    if gaps:
        problems.append("black: no video at " + ", ".join(f"{a:.1f}-{b:.1f} s" for a, b in gaps[:3]))
    first = min((c for c in vids if c["start"] <= 0.5 / fps), key=lambda c: c["track"], default=None)
    black = None
    if first and first.get("mediaPath"):
        black = _black_ranges(str(first["mediaPath"]), _src_time(first, 0.0), seconds)
        if black:
            problems.append("black picture at " + ", ".join(f"{a:.1f}-{b:.1f} s" for a, b in black[:3]))
        elif black is None:
            facts.append("black picture unchecked (no ffmpeg or file)")
    # sound: the audio clips (or the video clip's own sound) that play in the first seconds
    aud = [dict(c, track=t["index"]) for t in tl["tracks"]["audio"] if not t.get("muted") for c in t["clips"] if c.get("enabled", True) and c["start"] < seconds and c["end"] > 0]
    src = min(aud, key=lambda c: c["start"], default=None) or first
    if not aud:
        problems.append("silent: no audio clip in the first seconds")
    speech_at = None
    if src and src.get("mediaPath"):
        words = _words(ctx, src, compute=False)
        if words:
            for w in words:
                r = _to_timeline(src, float(w["s"]), float(w["e"]))
                if r:
                    speech_at = r[0]
                    break
        lv = _levels(src, compute=False)
        if lv and lv.get("db"):
            step = float(lv.get("step") or 0.05)
            a = int(_src_time(src, max(0.0, float(src["start"]))) / step + 1e-6)
            b = a + int(seconds / step)
            seg = lv["db"][a:b]
            if seg:
                loud = sum(1 for x in seg if x > SILENT_DB) / len(seg)
                if loud < 0.4:
                    problems.append("silent: the first seconds are almost all below " + f"{SILENT_DB:g} dB")
                if speech_at is None:
                    for i, x in enumerate(seg):
                        if x > SPEECH_DB:
                            speech_at = float(src["start"]) + i * step
                            break
        if speech_at is None:
            facts.append("speech start unverified (no transcript or levels cached; run prepare this timeline)")
        elif speech_at > SPEECH_BY + 0.5 / fps:
            problems.append(f"speech starts at {speech_at:.1f} s, not within {SPEECH_BY:g} s")
        else:
            facts.append(f"speech starts at {speech_at:.1f} s")
    return not problems, problems, facts


def op_first_seconds(ctx, seconds=3.0) -> str:
    secs = float(num(seconds, 3.0))
    ok, problems, facts = check_first(ctx, secs)
    if ok:
        return f"The first {secs:g} seconds are fine: " + "; ".join(facts or ["no black, not silent"]) + "."
    return f"The first {secs:g} seconds have problems: " + "; ".join(problems) + ("." if not facts else ". " + "; ".join(facts) + ".")


def _hook_pool(ctx, tl: dict) -> list[dict]:
    """Video clips the hook may come from: selected ones, else every enabled normal-speed clip on the lowest track with clips."""
    vids = tl["tracks"]["video"]
    sel = [dict(c, track=t["index"]) for t in vids for c in t["clips"] if c.get("selected")]
    if sel:
        pool = sel
    else:
        first = next((t for t in vids if t["clips"]), None)
        pool = [dict(c, track=first["index"]) for c in first["clips"]] if first else []
    pool = [c for c in pool if c.get("enabled", True) and c.get("mediaPath") and abs(float(c.get("speed") or 1.0) - 1.0) < 1e-6]
    if not pool:
        raise SkillError("I need a video clip at normal speed to take the hook from")
    return pool


def op_hook(ctx, topic: str | None = None) -> str:
    """Copy the strongest 3..8 s line to the front of the sequence, mark it 'Hook', and check the first 3 seconds."""
    tl = ctx.timeline()
    pool = _hook_pool(ctx, tl)
    best = None
    ordered = sorted(pool, key=lambda c: -(float(c["end"]) - float(c["start"])))
    cache = {}
    for c in ordered:
        path = str(c["mediaPath"])
        if path not in cache:
            cache[path] = _words(ctx, c, compute=False)
    if not any(cache.values()):         # nothing cached: transcribe the longest source once (slow, so only one)
        ctx.progress("Listening for the best line (transcribing)...")
        c = ordered[0]
        cache[str(c["mediaPath"])] = _words(ctx, c, compute=True)
    for c in ordered:
        words = cache.get(str(c["mediaPath"]))
        if not words:
            continue
        lv = _levels(c, compute=False)
        used = [w for w in words if float(w["s"]) >= float(c["inPoint"]) - 1e-6 and float(w["e"]) <= float(c["outPoint"]) + 1e-6]
        sents = split_sentences(used)
        hit = pick_hook(sents, lv, topic) if sents else None
        if hit and (best is None or hit["score"] > best[0]["score"]):
            best = (hit, c)
    if not best:
        raise SkillError(f"I found no line about {topic} to use as the hook" if topic else "I found no speech to build a hook from (no transcript)")
    hit, clip = best
    a, b = hit["t0"], hit["t1"]
    seconds = round(b - a, 3)
    v_idx = int(clip["track"])
    a_idx = None
    for t in tl["tracks"]["audio"]:
        if any(str(x.get("mediaPath") or "") == str(clip["mediaPath"]) and abs(float(x["start"]) - float(clip["start"])) < 0.05 for x in t["clips"]):
            a_idx = t["index"]
            break
    plan = {"track": v_idx, "audioTrack": a_idx, "clipStart": float(clip["start"]), "name": clip.get("name"), "srcIn": a, "srcOut": b,
            "seconds": seconds, "at": 0.0, "marker": "Hook", "text": hit["text"][:120]}
    with ctx.group("Make the hook first"):
        data = ctx.change("nimbusSocialHookApply", {"planJson": json.dumps(plan)}, undo_steps=3, timeout=90)
    problems = list(data.get("problems") or [])
    if not data.get("ok"):
        raise SkillError(data.get("reason") or "Premiere did not insert the hook")
    ok, issues, facts = check_first(ctx, 3.0, fresh=True)
    verified = bool(data.get("verified")) and not problems
    msg = (f"Hook first: \"{hit['text'][:70]}\" ({seconds:g} s, {', '.join(hit['why']) or 'best line'}) copied to the start, everything moved right "
           f"{'and verified' if verified else 'but unverified: ' + '; '.join(problems or ['Premiere read back different values'])}; marker 'Hook' "
           f"{'added' if data.get('marker') else 'not added'}.")
    if ok:
        msg += " First 3 s check: fine" + (f" ({'; '.join(facts)})" if facts else "") + "."
    else:
        msg += " First 3 s check: " + "; ".join(issues) + "."
    return msg


# ================================================================ commands
# Names start with "zoom_" on purpose: this module's name ends in "zoom", and tests/test_editing_zoom.py holds every such module to that prefix.

_STYLE = r"(?P<style>smooth(?:ly)?|cut|hard|instant|eased)"


@command("zoom_social_every",
         r"(?:" + _STYLE + r" )?(?:zoom in|zooms?|punch in|punch ins?|add zooms?) every (?P<n>{num}) (?:seconds?|secs?|s)(?: " + _STYLE.replace("style", "style2") + r")?",
         r"" + _STYLE + r" (?:zoom in|zooms?|punch in)(?: on (?:it|this|the clip))? every (?P<n>{num}) (?:seconds?|secs?|s)",
         r"har (?P<n>{num}) (?:second|seconds|sec|secs)(?: (?:pe|par|mein|me))? zoom(?: in)? (?:karo|kar do|kardo|lagao|laga do)",
         examples=["zoom in every 4 seconds", "smooth zooms every 5 seconds", "har 4 second pe zoom karo", "punch in every 3 seconds"])
def social_zoom_every_cmd(ctx, n=None, style=None, style2=None):
    return op_zoom(ctx, "interval", style or style2 or "cut", every=n)


@command("zoom_social_words",
         r"(?:" + _STYLE + r" )?(?:punch in|zoom in|zoom) on (?:the )?(?:important|emphasi[sz]ed|key|stressed|loud|big) words",
         r"(?:" + _STYLE + r" )?(?:punch in|zoom in|zoom) on (?:the )?words? (?P<kw>[a-z0-9' ,&]+)",
         examples=["punch in on the important words", "smooth zoom on the key words", "punch in on the words free, sale and now"])
def social_zoom_words_cmd(ctx, style=None, kw=None):
    return op_zoom(ctx, "words", style or "cut", keywords=kw)


@command("zoom_social_sentences",
         r"(?:" + _STYLE + r" )?(?:punch in|zoom in|zoom)(?: on)? (?:every|each) (?:new )?sentence",
         examples=["zoom on every sentence", "smooth zoom on each sentence"])
def social_zoom_sentences_cmd(ctx, style=None):
    return op_zoom(ctx, "sentences", style or "cut")


@command("zoom_social_remove",
         r"(?:remove|clear|reset|get rid of|undo|delete) (?:all )?(?:of )?(?:the |these |those )?(?:social )?(?:punch ?ins|zooms)(?: (?:from|on) (?:everything|the (?:selected clips|timeline|sequence)|this clip))?",
         examples=["remove the zooms", "clear all the zooms", "get rid of the punch ins"])
def social_zoom_remove_cmd(ctx):
    return op_remove(ctx)


@command("zoom_hook",
         r"(?:make|put|move|build|create|add) (?:a |the )?hook(?: first| up front| at the (?:start|front|beginning)| to the (?:start|front))?",
         r"start (?:the video |it )?with (?:a |the )hook",
         r"use (?:the )?(?:line|sentence|part|bit) (?:about|on|where i (?:say|talk about)) (?P<topic>.+?) as (?:the )?hook",
         examples=["make the hook first", "use the line about pricing as the hook", "start the video with a hook"])
def social_hook_cmd(ctx, topic=None):
    return op_hook(ctx, topic)


@command("zoom_first_seconds",
         r"(?:check|verify|test|audit) (?:the )?first (?P<n>{num}) seconds?(?: of (?:the )?(?:video|sequence|timeline))?",
         examples=["check the first 3 seconds", "verify the first 5 seconds of the video"])
def social_first_seconds_cmd(ctx, n=None):
    return op_first_seconds(ctx, n)


# ================================================================ tools

@tool("zoom_social", "Short-form punch-in zooms on the selected clip(s) (or the clip under the playhead): alternating levels every N seconds, on emphasised "
      "words (loud, after a pause, or your keywords), or at every sentence. style cut = instant jump (splits the clip); smooth = eased 6..10 frame ramp "
      "(keyframes, no splits). Keeps a detected face in frame; never scales below cover.",
      {"how": "interval|words|sentences", "style": "cut|smooth", "every": "seconds between changes (interval)", "levels": "percent list like 100,112,100,120",
       "keywords": "words to punch in on (words)", "ramp_frames": "6..10 (smooth)"},
      keywords=["zoom", "punch in", "social", "shorts", "reels", "tiktok", "emphasis", "keyword", "sentence"])
def social_zoom_tool(ctx, how="interval", style="cut", every=None, levels=None, keywords=None, ramp_frames=RAMP_FRAMES):
    return op_zoom(ctx, how, style, every=every, levels=levels, keywords=keywords, ramp_frames=int(num(ramp_frames, RAMP_FRAMES)))


@tool("zoom_social_remove", "Remove the social zooms from the selected clips (or the lowest video track): keyframes removed, pieces back to the clip's own framing. "
      "Cuts made by cut zooms stay.", {}, keywords=["remove zooms", "undo zoom", "punch in"])
def social_zoom_remove_tool(ctx):
    return op_remove(ctx)


@tool("zoom_hook", "Make the hook first: pick the strongest 3-8 s line (question, number, strong word, loudness; or the line about `topic`), copy it to the "
      "start of the sequence (everything ripples right), add a marker 'Hook', and check the first 3 seconds.",
      {"topic": "optional: use the line about this as the hook"}, keywords=["hook", "intro", "cold open", "first seconds", "shorts", "teaser"])
def social_hook_tool(ctx, topic=None):
    return op_hook(ctx, topic)


@tool("zoom_first_seconds", "Check the first N seconds of the sequence (default 3): speech starts within 0.5 s, no black frames or gaps, not silent.",
      {"seconds": "number, default 3"}, keywords=["first 3 seconds", "hook check", "black", "silent", "retention"])
def social_first_seconds_tool(ctx, seconds=3.0):
    return op_first_seconds(ctx, seconds)
