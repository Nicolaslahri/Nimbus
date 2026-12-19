"""broll: put the right B-roll over the right words, on a free upper video track, without covering anything.

How it works
- Index: one bridge call lists every footage item in the project (name, bin, media path, length, notes/description).
- Listen: the dialogue clips are transcribed locally (video.transcribe, cached) and word times are mapped onto the
  timeline (source in-point, clip start and speed taken into account).
- Match: either you (or the AI) give topic -> bin/clip mappings ("serum" -> bin "Products/Serum"), or Nimbus builds
  topics from the footage's own names, bins and notes and finds those words in the speech.
- Plan (plain Python, unit-tested): each mention becomes a window that starts a beat before the word, lasts 1.5-4.5 s,
  stays inside one dialogue clip, keeps a gap to the previous B-roll, never reuses a piece of footage already on the
  timeline, never lands on top of a graphic (a window is trimmed to the gaps, or skipped, when the lowest free track
  has something in the way), and stops at a coverage limit so the speaker is still seen.
- Ask first (NeedsApproval) with the full plan, then place everything in ONE bridge call (nimbusBrollPlace in
  host/nimbus/broll.jsx) and report what Premiere read back. The dialogue audio is never touched; the call checks it.
Round trips: timeline (1) + index (1) + place (1).
"""
from __future__ import annotations

import json
import math
import os
import re
from dataclasses import dataclass, field

from .core import NeedsApproval, SkillError, command, num, tool
from .core import track as parse_track

APPROVAL_OVER = 0            # always show the plan first (0 = even for one clip); set higher to skip asking
MIN_LEN, MAX_LEN = 1.5, 4.5  # seconds a B-roll shot stays up
LEAD = 0.3                   # B-roll starts this long before the word is said
MIN_GAP = 0.6                # dialogue breathing room between two B-roll shots
CLUSTER_GAP = 3.0            # mentions closer than this become one shot
MAX_PLACEMENTS = 60
PACES = {"light": 0.30, "normal": 0.50, "busy": 0.70}     # most of the dialogue B-roll may cover

VIDEO_EXT = {".mp4", ".mov", ".m4v", ".mxf", ".avi", ".mkv", ".webm", ".mts", ".m2ts", ".r3d", ".braw", ".wmv", ".mpg", ".mpeg", ".dng"}
STILL_EXT = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".psd", ".ai", ".bmp", ".gif", ".webp", ".heic", ".svg"}
AUDIO_EXT = {".wav", ".mp3", ".aif", ".aiff", ".m4a", ".aac", ".flac", ".ogg"}

STOP = set("""a an the and or but if then so of to in on at by for with from up down out over under again is are was were be been
being am do does did have has had i you he she it we they me him her us them my your his its our their this that these those
what which who whom when where why how all any both each few more most other some such no nor not only own same than too
very can will just should now about into through during before after above below between here there also really like get got
going gonna want need make made one two three four five six seven eight nine ten thing things way yeah okay ok well right
know think see look say said let's lets don't doesn't didn't it's i'm i've you're we're they're that's
""".split())
GENERIC = set("""broll roll footage clip clips video shot shots final copy new old mov mp4 mxf img dsc dji gopro take scene seq sequence
export render proxy proxies edit raw log lut test temp v1 v2 v3 b a c cam camera media files file project bin folder stock
""".split())


# ================================================================ words and matching (pure)

def stem(w: str) -> str:
    """Lower-case, no punctuation, plural/'s removed: 'Serums' and "serum's" both give 'serum'."""
    w = re.sub(r"[^a-z0-9']", "", str(w).lower())
    w = re.sub(r"'s$", "", w).replace("'", "")
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 4 and re.search(r"(?:ss|x|z|ch|sh)es$", w):
        return w[:-2]
    if len(w) > 3 and w.endswith("s") and not w.endswith(("ss", "us", "is")):
        return w[:-1]
    return w


def tokens(text: str, drop_generic: bool = True) -> list[str]:
    """Meaningful stems of a file name, bin name or note: 'Serum_Pour-03.mov' -> ['serum', 'pour']."""
    t = re.sub(r"([a-z])([A-Z])", r"\1 \2", str(text or ""))
    out, seen = [], set()
    for raw in re.split(r"[^A-Za-z0-9']+", t):
        s = stem(raw)
        if len(s) < 3 or s.isdigit() or re.fullmatch(r"[a-z]?\d+[a-z]?", s) or s in STOP:
            continue
        if drop_generic and s in GENERIC:
            continue
        if s not in seen:
            seen.add(s)
            out.append(s)
    return out


def kind_of(item: dict) -> str:
    ext = os.path.splitext(str(item.get("mediaPath") or item.get("name") or ""))[1].lower()
    if ext in STILL_EXT:
        return "still"
    if ext in AUDIO_EXT:
        return "audio"
    return "video" if ext in VIDEO_EXT or not ext else "other"


def usable(item: dict) -> bool:
    """Footage that can sit on a video track: not offline, has a file, is a video or a still."""
    if item.get("offline") or not item.get("mediaPath"):
        return False
    k = kind_of(item)
    if k == "video":
        return float(item.get("duration") or 0) >= 0.5
    return k == "still"


def item_keywords(item: dict) -> dict[str, float]:
    """token -> weight: the clip's own name and notes count fully, its bin names a bit less (the 'B-roll' bin says
    nothing, 'Serum' says a lot)."""
    kw: dict[str, float] = {}
    base = os.path.splitext(str(item.get("name") or ""))[0]
    for t in tokens(base) + tokens(item.get("meta", "")):
        kw[t] = max(kw.get(t, 0.0), 1.0)
    for seg in str(item.get("bin") or "").split("/"):
        for t in tokens(seg):
            kw[t] = max(kw.get(t, 0.0), 0.6)
    return kw


def bin_matches(item_bin: str, wanted: str) -> bool:
    """'Products/Serum' matches wanted 'serum', 'products/serum', 'Products' (a parent) and sub-bins of those."""
    have = [stem(s) or s.lower() for s in re.split(r"[\\/]+", item_bin or "") if s.strip()]
    want = [stem(s) or s.lower() for s in re.split(r"[\\/>]+", wanted or "") if s.strip()]
    if not want:
        return False
    for i in range(len(have) - len(want) + 1):
        if have[i:i + len(want)] == want:
            return True
    return False


def map_words(words: list[dict], clip: dict) -> list[dict]:
    """Source-time words [{w, s, e}] -> timeline-time words, only those that really play in this clip."""
    lo, hi = float(clip.get("inPoint", 0.0)), float(clip.get("outPoint", 0.0))
    sp = float(clip.get("speed") or 1.0) or 1.0
    start = float(clip["start"])
    out = []
    for x in words:
        s, e = float(x["s"]), float(x["e"])
        if e <= lo or s >= hi:
            continue
        out.append({"w": x["w"], "s": start + (max(s, lo) - lo) / sp, "e": start + (min(e, hi) - lo) / sp})
    return out


def find_mentions(words: list[dict], phrases: list[str]) -> list[dict]:
    """Every place a phrase is spoken: [{start, end, text, phrase}] (stems compared, so plurals match)."""
    stems = [stem(w["w"]) for w in words]
    want = []
    for p in phrases:
        toks = [stem(x) for x in re.split(r"[\s\-_/]+", str(p).strip()) if stem(x)]
        if toks:
            want.append((str(p).strip(), toks))
    want.sort(key=lambda x: -len(x[1]))
    out = []
    for i in range(len(words)):
        for label, toks in want:
            n = len(toks)
            if i + n <= len(words) and stems[i:i + n] == toks:
                out.append({"start": words[i]["s"], "end": words[i + n - 1]["e"], "phrase": label,
                            "text": " ".join(str(w["w"]).strip() for w in words[i:i + n])})
                break
    return out


def cluster_mentions(mentions: list[dict], gap: float = CLUSTER_GAP) -> list[dict]:
    """Mentions of the same thing a few seconds apart share one shot: [{start, end, text}]."""
    out: list[dict] = []
    for m in sorted(mentions, key=lambda m: m["start"]):
        if out and m["start"] - out[-1]["end"] <= gap:
            out[-1]["end"] = max(out[-1]["end"], m["end"])
            out[-1]["count"] += 1
        else:
            out.append({"start": m["start"], "end": m["end"], "text": m.get("text", m.get("phrase", "")), "count": 1})
    return out


# ================================================================ mappings and footage pools (pure)

def normalize_mappings(mappings) -> list[dict]:
    """Accepts [{topic, bin, keywords, items}] (or a dict topic -> bin) and returns clean dicts. Raises on junk."""
    if isinstance(mappings, str):
        try:
            mappings = json.loads(mappings)
        except ValueError:
            raise SkillError("mappings must be a list like [{\"topic\": \"serum\", \"bin\": \"Products/Serum\"}]")
    if isinstance(mappings, dict):
        mappings = [{"topic": k, "bin": v} for k, v in mappings.items()]
    out = []
    for i, m in enumerate(mappings or []):
        if not isinstance(m, dict):
            raise SkillError(f"mapping {i + 1} is not an object with a topic and a bin")
        topic = str(m.get("topic") or "").strip()
        kws = m.get("keywords") or []
        if isinstance(kws, str):
            kws = [k for k in re.split(r"\s*[,;]\s*", kws) if k]
        kws = [str(k).strip() for k in kws if str(k).strip()] or ([topic] if topic else [])
        items = m.get("items") or m.get("clips") or []
        if isinstance(items, str):
            items = [items]
        bin_ = str(m.get("bin") or "").strip()
        if not kws:
            raise SkillError(f"mapping {i + 1} needs a topic (the word to listen for)")
        if not bin_ and not items:
            raise SkillError(f"mapping '{topic or kws[0]}' needs a bin or clip names to take the footage from")
        out.append({"topic": topic or kws[0], "keywords": kws, "bin": bin_, "items": [str(x) for x in items]})
    if not out:
        raise SkillError("no mappings: give at least one {topic, bin}")
    return out


def pool_for_mapping(mapping: dict, items: list[dict]) -> list[dict]:
    """The usable footage a mapping points at (bin, named clips, or both)."""
    names = [stem(re.sub(r"\.[a-z0-9]{2,4}$", "", n.lower())) or n.lower() for n in mapping["items"]]
    pool = []
    for it in items:
        if not usable(it):
            continue
        base = os.path.splitext(str(it.get("name") or ""))[0].lower()
        by_name = any(n and (n == (stem(base) or base) or n in base) for n in names)
        by_bin = bool(mapping["bin"]) and bin_matches(it.get("bin", ""), mapping["bin"])
        if by_name or by_bin:
            pool.append(it)
    pool.sort(key=lambda i: (str(i.get("bin")), natural(i.get("name"))))
    return pool


def natural(s) -> list:
    return [int(p) if p.isdigit() else p.lower() for p in re.split(r"(\d+)", str(s or ""))]


def similar_bins(bins: dict, wanted: str, limit: int = 4) -> list[str]:
    w = set(tokens(wanted, drop_generic=False))
    scored = sorted(((len(w & set(tokens(b, drop_generic=False))), b) for b in bins), key=lambda x: (-x[0], x[1]))
    return [b for s, b in scored if s > 0][:limit]


def topic_pool(topic_tokens: list[str], items: list[dict]) -> list[dict]:
    """Footage whose name, bin or notes mention the topic words, best match first."""
    scored = []
    for it in items:
        if not usable(it):
            continue
        kw = item_keywords(it)
        s = sum(kw.get(t, 0.0) for t in topic_tokens) / max(1, len(topic_tokens))
        if s > 0:
            scored.append((-s, natural(it.get("name")), it))
    scored.sort(key=lambda x: (x[0], x[1]))
    return [it for _, _, it in scored]


def auto_topics(items: list[dict], words: list[dict]) -> list[dict]:
    """Topics from the footage itself: footage keywords that are actually spoken. [{topic, keywords, pool}]."""
    spoken: dict[str, int] = {}
    for w in words:
        s = stem(w["w"])
        spoken[s] = spoken.get(s, 0) + 1
    total = max(1, len(words))
    index: dict[str, list[tuple[float, dict]]] = {}
    for it in items:
        if not usable(it):
            continue
        for t, wt in item_keywords(it).items():
            if t in spoken and not (spoken[t] > 8 and spoken[t] / total > 0.03):    # skip words said all the time
                index.setdefault(t, []).append((wt, it))
    topics = []
    for t, rows in index.items():
        rows.sort(key=lambda r: (-r[0], natural(r[1].get("name"))))
        topics.append({"topic": t, "keywords": [t], "pool": [r[1] for r in rows]})
    topics.sort(key=lambda x: x["topic"])
    return topics


def media_key(x: dict) -> str:
    return (str(x.get("mediaPath") or x.get("nodeId") or x.get("name") or "")).replace("\\", "/").lower()


class Allocator:
    """Hands out unused pieces of footage so the same shot never appears twice. used: media key -> [(a, b)] source seconds."""

    def __init__(self, used: dict[str, list[tuple[float, float]]] | None = None, min_len: float = MIN_LEN):
        self.used = {k: list(v) for k, v in (used or {}).items()}
        self.min_len = min_len

    def gap(self, item: dict) -> tuple[float, float] | None:
        """The first unused stretch of this footage at least min_len long: (in, available seconds). Stills: once."""
        key = media_key(item)
        spans = sorted(self.used.get(key, []))
        if kind_of(item) == "still":
            return None if spans else (0.0, 1e9)
        end = float(item.get("duration") or 0)
        cur = 0.0
        for a, b in spans:
            if a - cur >= self.min_len:
                return cur, a - cur
            cur = max(cur, b)
        return (cur, end - cur) if end - cur >= self.min_len - 1e-6 else None

    def take(self, pool: list[dict], want: float) -> tuple[dict, float, float] | None:
        """(item, in_seconds, seconds): fresh footage first (in pool order), then the biggest unused stretch."""
        fresh, partial = [], []
        for it in pool:
            g = self.gap(it)
            if not g:
                continue
            (fresh if not self.used.get(media_key(it)) else partial).append((it, g))
        partial.sort(key=lambda x: -x[1][1])
        for it, (a, avail) in fresh + partial:
            dur = min(want, avail)
            self.used.setdefault(media_key(it), []).append((a, a + dur + 0.25))     # a small pad: no near-identical frames
            return it, a, dur
        return None


# ================================================================ timing and tracks (pure)

def snap_down(t: float, fps: float) -> float:
    return math.floor(t * fps + 1e-6) / fps


def snap_near(t: float, fps: float) -> float:
    return math.floor(t * fps + 0.5 + 1e-6) / fps          # halves round up, never to the even frame


def overlaps(spans: list[tuple[float, float]], a: float, b: float) -> bool:
    return any(s < b - 1e-3 and e > a + 1e-3 for s, e in spans)


def best_gap(spans: list[tuple[float, float]], a: float, b: float, min_len: float, near: float) -> tuple[float, float] | None:
    """The stretch of [a, b] not covered by spans that is at least min_len long, preferring the one closest to `near`."""
    gaps, cur = [], a
    for s, e in sorted(spans):
        if e <= a or s >= b:
            continue
        if s - cur >= min_len - 1e-6:
            gaps.append((cur, s))
        cur = max(cur, e)
    if b - cur >= min_len - 1e-6:
        gaps.append((cur, b))
    if not gaps:
        return None
    return min(gaps, key=lambda g: 0 if g[0] <= near <= g[1] else min(abs(g[0] - near), abs(g[1] - near)))


def base_floor(tracks: list[dict], dialogue: list[dict]) -> int:
    """The highest video track holding dialogue: B-roll must sit above it."""
    return max([c.get("track", 0) for c in dialogue] or [0])


def choose_track(tracks: list[dict], floor: int, a: float, b: float, min_len: float,
                 planned: dict[int, list[tuple[float, float]]], near: float) -> tuple[int | None, tuple[float, float] | None, str]:
    """(track index, window, why-not). Walk up from just above the dialogue; the first track with room wins, but a
    track with a clip in the way (a graphic) is never skipped over, because B-roll above it would hide it:
    the window is trimmed to the gaps on that track or the shot is dropped."""
    for idx in range(floor + 1, len(tracks)):
        t = tracks[idx]
        spans = [(c["start"], c["end"]) for c in t.get("clips", []) if c.get("enabled", True)] + planned.get(idx, [])
        label = t.get("name") or f"V{idx + 1}"
        if overlaps(spans, a, b):
            if t.get("locked"):
                return None, None, f"{label} is locked and has a clip there"
            w = best_gap(spans, a, b, min_len, near)
            if w:
                return idx, w, ""
            return None, None, f"{label} has a graphic or clip there"
        if t.get("locked"):
            continue
        return idx, (a, b), ""
    idx = max(len(tracks), floor + 1)
    return idx, (a, b), ""


@dataclass
class Placement:
    topic: str
    start: float
    duration: float
    track: int
    item: dict
    in_seconds: float
    said_at: float
    text: str = ""

    @property
    def end(self) -> float:
        return self.start + self.duration


@dataclass
class Plan:
    placements: list[Placement] = field(default_factory=list)
    skipped: list[tuple[str, float, str]] = field(default_factory=list)     # (topic, time, why)
    covered: int = 0                                                       # mentions already under another shot


def plan_broll(clusters: list[dict], pools: dict[str, list[dict]], dialogue: list[dict], tracks: list[dict],
               fps: float, used: dict | None = None, pace: str = "normal", min_len: float = MIN_LEN,
               max_len: float = MAX_LEN, per_topic: int = 8, track_floor: int | None = None) -> Plan:
    """Turn mentions into non-overlapping, frame-snapped placements. clusters: [{topic, start, end, text}] and
    pools[topic] = footage to draw from. dialogue: the clips B-roll goes over (timeline seconds, with 'track')."""
    plan = Plan()
    alloc = Allocator(used, min_len)
    floor = base_floor(tracks, dialogue) if track_floor is None else track_floor
    spans = sorted((c["start"], c["end"]) for c in dialogue)
    cover_cap = PACES.get(pace, PACES["normal"]) * sum(e - s for s, e in spans)
    covered_total = 0.0
    planned_tracks: dict[int, list[tuple[float, float]]] = {}
    counts: dict[str, int] = {}
    last_end = -1e9
    for cl in sorted(clusters, key=lambda c: c["start"]):
        topic, said = cl["topic"], cl["start"]

        def skip(why: str):
            plan.skipped.append((topic, said, why))

        if len(plan.placements) >= MAX_PLACEMENTS:
            skip("too many shots for one pass")
            continue
        if said < last_end - 1e-6:
            plan.covered += 1                       # said while an earlier B-roll is already up
            continue
        dc = next((c for c in dialogue if c["start"] - 1e-6 <= said < c["end"] - 1e-6), None)
        if not dc:
            skip("nobody is talking on the timeline there")
            continue
        if counts.get(topic, 0) >= per_topic:
            skip(f"already {per_topic} shots of {topic}")
            continue
        want = min(max_len, max(min_len, (cl["end"] - said) + 1.2))
        a = max(dc["start"], said - LEAD, last_end + MIN_GAP if last_end > -1e8 else 0.0)
        if a > cl["end"] + 1e-6:
            skip("too close to the previous B-roll")
            continue
        a = snap_near(a, fps)
        b = min(a + want, dc["end"])
        if b - a < min_len - 1e-6:
            skip("too close to the end of the clip")
            continue
        idx, win, why = choose_track(tracks, floor, a, b, min_len, planned_tracks, said)
        if idx is None:
            skip(why)
            continue
        a, b = snap_near(win[0], fps), win[1]
        frames = int((b - a) * fps + 1e-6)
        if frames / fps < min_len - 1e-6:
            skip("no room between the clips there")
            continue
        got = alloc.take(pools.get(topic, []), frames / fps)
        if not got:
            skip(f"no unused footage left for {topic}")
            continue
        item, src_in, dur = got
        frames = int(dur * fps + 1e-6)
        dur = frames / fps
        if covered_total + dur > cover_cap + 1e-6:
            alloc.used[media_key(item)].pop()
            skip(f"enough B-roll already ({pace} pace)")
            continue
        covered_total += dur
        counts[topic] = counts.get(topic, 0) + 1
        last_end = a + dur
        planned_tracks.setdefault(idx, []).append((a, a + dur))
        plan.placements.append(Placement(topic, a, dur, idx, item, src_in, said, cl.get("text", "")))
    plan.placements.sort(key=lambda p: p.start)
    return plan


# ================================================================ reading the timeline and project

def clock(t: float) -> str:
    m, s = divmod(max(0.0, t), 60)
    return f"{int(m)}:{s:04.1f}"


def used_from_timeline(tl: dict, dialogue_tracks: set[int]) -> dict[str, list[tuple[float, float]]]:
    """Footage already on the timeline above the dialogue: source ranges that must not be used again."""
    used: dict[str, list[tuple[float, float]]] = {}
    for t in tl["tracks"]["video"]:
        if t["index"] in dialogue_tracks:
            continue
        for c in t["clips"]:
            if c.get("mediaPath"):
                used.setdefault(media_key(c), []).append((float(c.get("inPoint", 0)), float(c.get("outPoint", 0)) + 0.25))
    return used


def pick_dialogue(ctx, track_arg=None) -> tuple[list[dict], list[str]]:
    """The clips B-roll goes over: selected clips, else every clip on the dialogue track (V1 unless told)."""
    tl = ctx.timeline()
    vt = tl["tracks"]["video"]
    notes: list[str] = []
    want = None
    if track_arg not in (None, ""):
        p = parse_track(str(track_arg)) if not str(track_arg).isdigit() else ("video", int(track_arg) - 1)
        if not p or p[0] != "video" or not (0 <= p[1] < len(vt)):
            raise SkillError(f"I can't find video track {track_arg!r} for the dialogue")
        want = p[1]
    sel = [c for c in ctx.selected("video") if want is None or c["track"] == want]
    if sel:
        clips = sel
    else:
        if want is None:
            filled = [t["index"] for t in vt if t["clips"]]
            if not filled:
                raise SkillError("the timeline has no video clips to put B-roll over")
            want = filled[0]
        clips = [dict(c, track=want, trackType="video") for c in vt[want]["clips"]]
    clips = [c for c in clips if c.get("enabled", True)]
    ok = []
    for c in clips:
        if not c.get("mediaPath"):
            notes.append(f"{c.get('name') or 'a clip'} has no media file I can listen to")
        else:
            ok.append(c)
    if not ok:
        raise SkillError("none of the dialogue clips has a media file I can listen to (nested sequences?)")
    return ok, notes


def transcribe_source(path: str, progress=None, stopped=None) -> list[dict]:
    """Word-level transcript of one file (local Whisper, cached). Separate so tests can replace it."""
    import video
    try:
        return video.transcribe(path, progress=progress, stopped=stopped)
    except video.VideoError as e:
        raise SkillError(str(e)) from e


def timeline_words(ctx, dialogue: list[dict]) -> list[dict]:
    cache: dict[str, list[dict]] = {}
    out: list[dict] = []
    for i, c in enumerate(dialogue):
        p = c["mediaPath"]
        if p not in cache:
            ctx.progress(f"Listening to {os.path.basename(p)} ({i + 1}/{len(dialogue)})")
            cache[p] = transcribe_source(p, progress=ctx.progress, stopped=ctx.stopped)
        out.extend(map_words(cache[p], c))
    out.sort(key=lambda w: w["s"])
    return out


def load_footage(ctx, meta: bool, exclude_paths: set[str]) -> tuple[list[dict], dict]:
    r = ctx.pp("nimbusBrollIndex", {"optionsJson": json.dumps({"meta": meta})}, timeout=60)
    items = [i for i in r.get("items", []) if media_key(i) not in exclude_paths]
    return items, r.get("bins", {})


# ================================================================ describing and applying a plan

def describe(plan: Plan) -> list[str]:
    rows = []
    for p in plan.placements:
        name = os.path.splitext(str(p.item.get("name") or ""))[0]
        rows.append(f"{clock(p.start)}  '{p.text or p.topic}' -> {name} ({p.duration:.1f} s) on V{p.track + 1}")
    return rows


def skipped_summary(plan: Plan, limit: int = 3) -> str:
    if not plan.skipped:
        return ""
    why: dict[str, int] = {}
    for _, _, w in plan.skipped:
        why[w] = why.get(w, 0) + 1
    bits = [f"{w} ({n})" if n > 1 else w for w, n in list(why.items())[:limit]]
    return "; skipped " + str(len(plan.skipped)) + ": " + ", ".join(bits)


def spec_for(plan: Plan, fps: float) -> dict:
    return {"tolerance": round(max(0.1, 1.5 / fps), 3),
            "items": [{"nodeId": p.item.get("nodeId", ""), "mediaPath": p.item.get("mediaPath", ""),
                       "name": p.item.get("name", ""), "track": p.track, "start": round(p.start, 4),
                       "duration": round(p.duration, 4), "inSeconds": round(p.in_seconds, 4),
                       "sourceSeconds": 0 if kind_of(p.item) == "still" else float(p.item.get("duration") or 0)}
                      for p in plan.placements]}


def apply_plan(ctx, plan: Plan, label: str) -> str:
    """Place everything in one call, then say only what Premiere confirmed."""
    tl = ctx.timeline()
    with ctx.group(label):
        r = ctx.change("nimbusBrollPlace", {"specJson": json.dumps(spec_for(plan, ctx.fps))}, undo_steps=0, timeout=180)
        ctx.steps += int(r.get("undoSteps", 0))
    rows = r.get("results", [])
    good = [(p, row) for p, row in zip(plan.placements, rows) if row.get("ok") and row.get("verified")]
    odd = [(p, row) for p, row in zip(plan.placements, rows) if row.get("ok") and not row.get("verified")]
    bad = [(p, row) for p, row in zip(plan.placements, rows) if not row.get("ok")]
    if not good and not odd:
        why = bad[0][1].get("error") if bad else "Premiere did not answer"
        raise SkillError(f"nothing was placed: {why}")
    tracks = sorted({p.track + 1 for p, _ in good + odd})
    msg = f"Placed {len(good) + len(odd)} B-roll clip{'s' if len(good) + len(odd) != 1 else ''} on " + \
          ", ".join(f"V{t}" for t in tracks)
    topics: dict[str, int] = {}
    for p, _ in good + odd:
        topics[p.topic] = topics.get(p.topic, 0) + 1
    msg += " (" + ", ".join(f"{t} x{n}" if n > 1 else t for t, n in topics.items()) + ")"
    if odd:
        msg += f"; {len(odd)} did not land exactly as planned (" + odd[0][1].get("note", "check the timeline") + ")"
    if bad:
        msg += f"; {len(bad)} failed (" + bad[0][1].get("error", "unknown") + ")"
    if r.get("audioUntouched") is False:
        msg += ". Warning: the audio tracks changed, check the dialogue"
    if any(row.get("marksRestored") is False for _, row in good + odd):
        msg += ". Note: I could not restore the source marks on some footage"
    return msg + skipped_summary(plan)


def ask_first(ctx, plan: Plan, what: str) -> None:
    if ctx.approved or len(plan.placements) <= APPROVAL_OVER:
        return
    details = describe(plan)
    if plan.skipped:
        details += [f"skipped: '{t}' at {clock(s)}: {w}" for t, s, w in plan.skipped[:6]]
    raise NeedsApproval(f"{what}: {len(plan.placements)} B-roll clip{'s' if len(plan.placements) != 1 else ''} "
                        f"over the dialogue, on a track above it (nothing existing is moved or covered)", details)


def empty_explain(plan: Plan, topics: list[str]) -> str:
    if plan.skipped:
        t, s, w = plan.skipped[0]
        return f"found {len(plan.skipped)} place{'s' if len(plan.skipped) != 1 else ''} to cut away but none worked; first: '{t}' at {clock(s)}: {w}"
    return "I did not hear any of " + (", ".join(f"'{t}'" for t in topics[:6]) or "those topics") + " in the dialogue"


# ================================================================ the main flows

def run_broll(ctx, mappings=None, topic_text: str = "", pace: str = "normal", min_seconds=None, max_seconds=None,
              dialogue_track=None, dry_run: bool = False, per_topic: int = 8) -> str:
    pace = str(pace or "normal").lower()
    if pace not in PACES:
        raise SkillError(f"pace must be light, normal or busy (not {pace!r})")
    lo = float(num(min_seconds, MIN_LEN) or MIN_LEN)
    hi = float(num(max_seconds, MAX_LEN) or MAX_LEN)
    if lo <= 0 or hi < lo:
        raise SkillError("the shortest B-roll length must be above 0 and not above the longest")
    tl = ctx.timeline()
    dialogue, notes = pick_dialogue(ctx, dialogue_track)
    floor = max(c["track"] for c in dialogue)
    words = timeline_words(ctx, dialogue)
    if not words:
        raise SkillError("I could not hear any speech in the dialogue clips")
    dialogue_media = {media_key(c) for c in dialogue}
    explicit = bool(mappings)
    items, bins = load_footage(ctx, meta=not explicit, exclude_paths=dialogue_media)
    if not [i for i in items if usable(i)]:
        raise SkillError("there is no footage in the project to use as B-roll (import some first)")

    topics: list[dict] = []
    if explicit:
        for m in normalize_mappings(mappings):
            pool = pool_for_mapping(m, items)
            if not pool:
                near = similar_bins(bins, m["bin"] or m["topic"])
                raise SkillError(f"no usable footage for '{m['topic']}'"
                                 + (f" in bin '{m['bin']}'" if m["bin"] else "")
                                 + (f"; did you mean {', '.join(repr(n) for n in near)}?" if near else ""))
            topics.append({"topic": m["topic"], "keywords": m["keywords"], "pool": pool})
    elif topic_text:
        tt = tokens(topic_text, drop_generic=False)
        pool = topic_pool(tt, items)
        if not pool:
            raise SkillError(f"nothing in the project looks like '{topic_text}' (I checked clip names, bins and notes)")
        topics.append({"topic": topic_text, "keywords": [topic_text] + tt, "pool": pool})
    else:
        topics = auto_topics(items, words)
        if not topics:
            raise SkillError("none of the words in your footage's names, bins or notes are spoken in the dialogue; "
                             "tell me which topic goes with which bin")

    clusters: list[dict] = []
    pools: dict[str, list[dict]] = {}
    for t in topics:
        pools[t["topic"]] = t["pool"]
        for c in cluster_mentions(find_mentions(words, t["keywords"])):
            clusters.append(dict(c, topic=t["topic"]))
    plan = plan_broll(clusters, pools, dialogue, tl["tracks"]["video"], ctx.fps,
                      used=used_from_timeline(tl, {c["track"] for c in dialogue}), pace=pace,
                      min_len=lo, max_len=hi, per_topic=per_topic, track_floor=floor)
    if not plan.placements:
        raise SkillError(empty_explain(plan, [t["topic"] for t in topics]))
    head = f"B-roll plan: {len(plan.placements)} shot{'s' if len(plan.placements) != 1 else ''}"
    if dry_run:
        return "\n".join([head + skipped_summary(plan)] + describe(plan) + notes)
    ask_first(ctx, plan, "Add B-roll")
    return apply_plan(ctx, plan, "Add B-roll") + (". " + "; ".join(notes) if notes else "")


def run_here(ctx, seconds=None, bin_name: str = "", item_name: str = "", at=None, track=None) -> str:
    """One B-roll clip at the playhead (or a given time), taken from a bin/clip or the unused footage."""
    tl = ctx.timeline()
    t0 = ctx.snap(float(num(at)) if at not in (None, "") and num(at) is not None else ctx.playhead())
    secs = float(num(seconds, 3.0) or 3.0)
    if not 0.3 <= secs <= 60:
        raise SkillError("B-roll length must be between 0.3 and 60 seconds")
    vt = tl["tracks"]["video"]
    under = ctx.clip_at(t0, "video")
    floor = under["track"] if under else 0
    items, bins = load_footage(ctx, meta=False, exclude_paths=set())
    items = [i for i in items if usable(i)]
    if not items:
        raise SkillError("there is no footage in the project to use as B-roll")
    if item_name or bin_name:
        pool = pool_for_mapping({"bin": bin_name, "items": [item_name] if item_name else []}, items)
        if not pool:
            near = similar_bins(bins, bin_name or item_name)
            raise SkillError(f"no footage matches '{bin_name or item_name}'" +
                             (f"; did you mean {', '.join(repr(n) for n in near)}?" if near else ""))
    else:
        broll = [i for i in items if re.search(r"b[\s_-]?roll", str(i.get("bin")), re.I)]
        pool = broll or items
    used = used_from_timeline(tl, set())
    alloc = Allocator(used, min(MIN_LEN, secs))
    got = alloc.take(pool, secs)
    if not got:
        raise SkillError("all of that footage is already on the timeline")
    item, src_in, dur = got
    a = t0
    b = a + int(dur * ctx.fps + 1e-6) / ctx.fps
    if track not in (None, ""):
        p = parse_track(str(track)) if not str(track).isdigit() else ("video", int(track) - 1)
        if not p or p[0] != "video" or p[1] < 0:
            raise SkillError(f"I can't read {track!r} as a video track")
        idx = p[1]
        spans = [(c["start"], c["end"]) for c in (vt[idx]["clips"] if idx < len(vt) else [])]
        if overlaps(spans, a, b):
            raise SkillError(f"V{idx + 1} already has a clip there")
    else:
        idx, win, why = choose_track(vt, floor, a, b, min(MIN_LEN, secs), {}, a)
        if idx is None:
            raise SkillError(why)
        a, b = snap_near(win[0], ctx.fps), win[1]
        if b - a < 0.3:
            raise SkillError("no room above the clips there")
    frames = int((b - a) * ctx.fps + 1e-6)
    plan = Plan([Placement("here", a, frames / ctx.fps, idx, item, src_in, a, "")])
    return apply_plan(ctx, plan, "Add B-roll here")


def index_summary(ctx, bin_name: str = "") -> str:
    items, bins = load_footage(ctx, meta=False, exclude_paths=set())
    ok = [i for i in items if usable(i)]
    if bin_name:
        ok = [i for i in ok if bin_matches(i.get("bin", ""), bin_name)]
        if not ok:
            near = similar_bins(bins, bin_name)
            raise SkillError(f"no footage in a bin called '{bin_name}'" + (f"; did you mean {', '.join(repr(n) for n in near)}?" if near else ""))
    if not ok:
        return "The project has no footage I can use as B-roll."
    per: dict[str, list[dict]] = {}
    for i in ok:
        per.setdefault(i.get("bin") or "(project root)", []).append(i)
    total = sum(float(i.get("duration") or 0) for i in ok)
    rows = [f"{b}: {len(v)} clip{'s' if len(v) != 1 else ''}" for b, v in sorted(per.items())]
    shown = "; ".join(rows[:8]) + (f"; and {len(rows) - 8} more bins" if len(rows) > 8 else "")
    return f"{len(ok)} usable clip{'s' if len(ok) != 1 else ''} ({total / 60:.1f} min) in {len(per)} bin{'s' if len(per) != 1 else ''}: {shown}"


# ================================================================ commands and tools

_BR = r"b[\s-]?roll"


@command("broll_cmd_auto",
         rf"(?:add|put|drop|place|insert|lay|cover (?:it|this|my \w+) (?:with|in)) (?:some |the |my )?{_BR}(?: (?:over|on|across|to) (?:this|it|the (?:talking|interview|dialogue|video|sequence|timeline)|my (?:talking|interview|dialogue|video)))?",
         rf"(?:auto|automatic|smart) {_BR}",
         rf"cover (?:the |my )?(?:talking|interview|dialogue) with {_BR}",
         examples=["add b-roll", "put b-roll over the interview", "cover my dialogue with b roll", "auto b-roll"],
         priority=1)
def broll_auto_cmd(ctx):
    return run_broll(ctx)


@command("broll_cmd_plan",
         rf"(?:plan|preview|show me|where (?:would|could|should) (?:you |we )?(?:put|add|place)) (?:the |some |any )?{_BR}(?: (?:go|placements?|plan))?",
         rf"what would you (?:add|put) for {_BR}",
         examples=["plan b-roll", "preview b-roll", "where would you put b-roll"])
def broll_plan_cmd(ctx):
    return run_broll(ctx, dry_run=True)


@command("broll_cmd_topic",
         rf"(?:add|put|drop|insert) {_BR} (?:of|for|about|showing|on) (?P<topic>[a-z0-9' -]{{2,60}})",
         rf"(?:add|put|drop|insert) (?P<topic>[a-z0-9' -]{{2,60}}) {_BR}",
         examples=["add b-roll of the serum", "put b-roll for coffee beans", "add drone b-roll"])
def broll_topic_cmd(ctx, topic):
    topic = re.sub(r"^(?:the|my|some|any)\s+", "", topic.strip())
    return run_broll(ctx, topic_text=topic)


@command("broll_cmd_here",
         rf"(?:add|put|drop|place|insert) (?:a |some |the )?{_BR}(?: clip)? (?:here|at the playhead|at playhead|under the playhead|on the playhead)(?: for (?P<secs>{{num}}) seconds?)?",
         rf"(?:add|put|drop|place|insert) (?:a |some |the )?{_BR}(?: clip)? for (?P<secs2>{{num}}) seconds? (?:here|at the playhead)",
         examples=["put b-roll here", "add b-roll at the playhead for 3 seconds", "drop a b-roll clip here"],
         priority=2)
def broll_here_cmd(ctx, secs=None, secs2=None):
    return run_here(ctx, seconds=secs or secs2)


@command("broll_cmd_list",
         rf"(?:what|which) {_BR}(?: footage| clips)? (?:do i|have i|is there|did i)(?: have| got)?(?: in (?:the |my )?project)?",
         rf"(?:list|show|count|scan|index) (?:my |the |all )?{_BR}(?: footage| clips| bin)?",
         examples=["what b-roll do i have", "list my b-roll", "scan b-roll footage"])
def broll_list_cmd(ctx):
    return index_summary(ctx)


@tool("broll_place",
      "Put B-roll over the dialogue where a topic is spoken. Listens to the dialogue (local Whisper), finds the topic "
      "words, and places footage from the mapped bin/clips on the first free video track above the dialogue: shots start "
      "just before the word, last 1.5-4.5 s, never repeat footage, never cover graphics or move anything. Asks the user "
      "to approve the plan first. With no mappings it builds topics from the footage's own names, bins and notes. "
      "dry_run=true only shows the plan.",
      {"mappings": "optional list of {topic: word spoken, bin: 'Products/Serum' (bin path or name), keywords: [extra words "
                   "or phrases], items: [clip names]}; at least bin or items per mapping",
       "topic": "optional single topic to find matching footage for by name/bin/notes (e.g. 'coffee')",
       "pace": "light|normal|busy: how much of the dialogue may be covered (30%/50%/70%)",
       "min_seconds": "number, shortest shot (default 1.5)", "max_seconds": "number, longest shot (default 4.5)",
       "dialogue_track": "video track holding the dialogue, e.g. 'v1' (default: lowest track with clips; selected clips win)",
       "dry_run": "true to preview without changing the timeline", "per_topic": "most shots per topic (default 8)"},
      keywords=["b-roll", "broll", "cutaway", "cover", "footage", "overlay", "products", "mention", "topic"])
def broll_place_tool(ctx, mappings=None, topic="", pace="normal", min_seconds=None, max_seconds=None,
                     dialogue_track=None, dry_run=False, per_topic=8):
    return run_broll(ctx, mappings=mappings, topic_text=str(topic or ""), pace=pace, min_seconds=min_seconds,
                     max_seconds=max_seconds, dialogue_track=dialogue_track,
                     dry_run=str(dry_run).lower() in ("true", "1", "yes"), per_topic=int(num(per_topic, 8) or 8))


@tool("broll_here",
      "Put one B-roll clip at the playhead (or a time) on a free video track above what is there, for N seconds. "
      "Picks unused footage from the named bin/clip, else the B-roll bin, else any unused footage.",
      {"seconds": "number, length (default 3)", "bin": "bin path or name to draw from", "item": "clip name to use",
       "at": "seconds on the timeline (default: playhead)", "track": "optional video track like 'v3'"},
      keywords=["b-roll", "cutaway", "playhead", "drop", "insert", "footage"])
def broll_here_tool(ctx, seconds=3.0, bin="", item="", at=None, track=None):
    return run_here(ctx, seconds=seconds, bin_name=str(bin or ""), item_name=str(item or ""), at=at, track=track)


@tool("broll_index",
      "List the footage in the project that could serve as B-roll: clips per bin, total length. Optional bin filter.",
      {"bin": "optional bin path or name"}, keywords=["b-roll", "footage", "bins", "project", "media", "list"])
def broll_index_tool(ctx, bin=""):
    return index_summary(ctx, str(bin or ""))
