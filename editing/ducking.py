"""Music ducking: lower the music under speech with volume keyframes (attack and release ramps, depth in dB).

How it works
1. Roles: the music clips (named track, selected audio clips, or tracks/clips named music) and the dialogue tracks
   (named, else tracks named voice/dialogue/..., else every other audio track that has clips).
2. Speech: for each dialogue clip the SOURCE file is analysed (ffmpeg silence detection, or the local whisper
   transcript with method="words"); speech is the inverse of silence over the part of the file the clip uses, then
   mapped onto the timeline (trim and speed). Results are cached per file.
3. Plan (pure maths, tested without Premiere): drop tiny blips, merge speech sections that are close together so the
   music does not pump on every pause, and build keys: lead-in ramp (attack) that reaches the ducked level as the
   speech starts, hold, release ramp back to normal. Keys are cut to each music clip and snapped to frames.
4. Apply: ONE bridge call (nimbusDuckingApply in host/nimbus/ducking.jsx) writes the keyframes on each music clip
   and reads them back. The whole thing is one undo group. Clips that already have volume keyframes are only
   rewritten after a yes (NeedsApproval); their highest keyframe is taken as the normal level, so ducking twice
   gives the same result as once.
"""
from __future__ import annotations

import json
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor

from .core import NeedsApproval, SkillError, command, num, tool

DEPTH_DB = 12.0          # how far the music drops under speech
ATTACK = 0.3             # seconds: the ramp down finishes as the speech starts
RELEASE = 0.6            # seconds: the ramp back up after the speech
HOLD = 0.25              # seconds the music stays down after the last word
MERGE_GAP = 1.2          # pauses shorter than this keep the music down (never shorter than attack + hold + release)
MIN_SPEECH = 0.2         # speech blips shorter than this (clicks, breaths) are ignored
MIN_RAMP_FRAMES = 2      # a ramp is never shorter than this many frames
BULK = 6                 # more music clips than this at once asks first
MAX_DEPTH_DB = 60.0
PRESETS = {"subtle": 6.0, "light": 6.0, "gentle": 6.0, "normal": 12.0, "medium": 12.0, "standard": 12.0,
           "heavy": 18.0, "deep": 18.0, "strong": 18.0, "hard": 18.0}
# (noise floor dB, shortest pause in seconds) for ffmpeg's silence detector
SENSITIVITY = {"normal": (-35.0, 0.4), "sensitive": (-42.0, 0.4), "relaxed": (-30.0, 0.5)}

_MUSIC_RX = re.compile(r"\b(?:music|song|songs|score|bgm|soundtrack|instrumental|underscore|bed)\b", re.I)
_VOICE_RX = re.compile(r"\b(?:dialog|dialogue|voice|voiceover|vo|interview|narration|narrator|speech|speaker|host|"
                       r"podcast|commentary|lav|lavalier|mic|boom)\b", re.I)


# ================================================================ pure logic (no Premiere, no ffmpeg)

def parse_depth(v, default: float = DEPTH_DB) -> float:
    """'12', '12 db', 'minus 9', 'heavy' -> how many dB the music drops (always positive)."""
    if v is None or v == "":
        return default
    s = str(v).strip().lower()
    if s in PRESETS:
        return PRESETS[s]
    s = re.sub(r"\s*(?:db|dbfs|decibels?)$", "", s).strip()
    s = re.sub(r"^(?:minus|negative|-|\+|plus)\s*", "", s)
    n = num(s)
    if n is None:
        raise SkillError(f"I could not read {v!r} as a number of dB")
    if n <= 0:
        raise SkillError("the duck depth must be more than 0 dB")
    return min(float(n), MAX_DEPTH_DB)


def _words_of(text: str) -> str:
    return re.sub(r"[_\-.]+", " ", str(text or ""))


def is_music_name(text: str) -> bool:
    return bool(_MUSIC_RX.search(_words_of(text)))


def is_voice_name(text: str) -> bool:
    return bool(_VOICE_RX.search(_words_of(text)))


def parse_tracks(v, count: int) -> list[int]:
    """'a2', 'a1, a3', 'audio 2', 'track 2', 2, [1, 2] -> zero-based audio track indexes, checked against count."""
    if v is None or v == "" or v == []:
        return []
    items = v if isinstance(v, (list, tuple)) else re.split(r"\s*(?:,|&|\band\b|\+)\s*", str(v).strip().lower())
    out: list[int] = []
    for it in items:
        s = str(it).strip().lower()
        if not s:
            continue
        if re.match(r"^v(?:ideo)?\s*(?:track )?\d", s):
            raise SkillError("ducking works on audio tracks: say A1, A2, ...")
        m = re.search(r"(\d+)", s)
        if not m:
            raise SkillError(f"I could not tell which audio track you mean by {it!r}")
        i = int(m.group(1)) - 1
        if i < 0 or i >= count:
            raise SkillError(f"there is no audio track A{i + 1} (this sequence has {count})")
        if i not in out:
            out.append(i)
    return out


def speech_from_silences(silences, lo: float, hi: float) -> list[tuple[float, float]]:
    """The parts of [lo, hi] (source seconds) that are not silence."""
    out, cur = [], lo
    for s, e in sorted((float(a), float(b)) for a, b in silences):
        s, e = max(s, lo), min(e, hi)
        if e <= s:
            continue
        if s > cur:
            out.append((cur, s))
        cur = max(cur, e)
    if cur < hi - 1e-6:
        out.append((cur, hi))
    return out


def speech_from_words(words, lo: float, hi: float, pad: float = 0.06, gap: float = 0.35) -> list[tuple[float, float]]:
    """Word timestamps [{w, s, e}] -> speech sections in [lo, hi]; words closer than gap join into one section."""
    spans = []
    for w in sorted(words or [], key=lambda x: float(x.get("s", 0))):
        s, e = float(w.get("s", 0)) - pad, float(w.get("e", 0)) + pad
        s, e = max(s, lo), min(e, hi)
        if e <= s:
            continue
        if spans and s - spans[-1][1] < gap:
            spans[-1] = (spans[-1][0], max(spans[-1][1], e))
        else:
            spans.append((s, e))
    return spans


def map_to_timeline(spans, clip: dict) -> list[tuple[float, float]]:
    """Source-time spans -> timeline seconds for one clip (trim and speed accounted for), cut to the clip."""
    in_, out = float(clip.get("inPoint") or 0), float(clip.get("outPoint") or 0)
    start, end = float(clip["start"]), float(clip["end"])
    ratio = (end - start) / (out - in_) if out - in_ > 1e-6 else 1.0
    res = []
    for s, e in spans:
        a = max(start, start + (max(s, in_) - in_) * ratio)
        b = min(end, start + (min(e, out) - in_) * ratio)
        if b - a > 1e-3:
            res.append((a, b))
    return res


def merge_regions(regions, gap: float) -> list[tuple[float, float]]:
    """Join sections whose pause between them is shorter than gap."""
    out: list[tuple[float, float]] = []
    for a, b in sorted((float(x), float(y)) for x, y in regions):
        if out and a - out[-1][1] < gap:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def drop_short(regions, min_len: float) -> list[tuple[float, float]]:
    return [(a, b) for a, b in regions if b - a >= min_len]


def effective_gap(merge_gap: float, attack: float, hold: float, release: float) -> float:
    """Sections closer than attack + hold + release cannot fully recover between them, so they always join."""
    return max(float(merge_gap), attack + hold + release)


def build_keys(regions, depth_db: float, attack: float, hold: float, release: float) -> list[tuple[float, float]]:
    """Merged speech sections -> [(timeline seconds, dB relative to normal)]: 0 dB, ramp down to -depth as the speech
    starts, stay down through the speech and hold, ramp back up. Regions must already be merged with effective_gap."""
    keys: list[tuple[float, float]] = []
    for a, b in regions:
        keys += [(a - attack, 0.0), (a, -depth_db), (b + hold, -depth_db), (b + hold + release, 0.0)]
    out: list[tuple[float, float]] = []
    for t, v in keys:       # equal times (release meets the next attack): keep one key
        if out and abs(out[-1][0] - t) < 1e-9:
            if abs(v) > abs(out[-1][1]):
                out[-1] = (t, v)
            continue
        out.append((t, v))
    return out


def snap_keys(keys, fps: float) -> list[tuple[float, float]]:
    """Put every key on the frame grid; two keys landing on one frame keep the deeper one."""
    byf: dict[int, float] = {}
    for t, v in keys:
        f = int(round(t * fps))
        if f not in byf or abs(v) > abs(byf[f]):
            byf[f] = v
    return [(f / fps, byf[f]) for f in sorted(byf)]


def level_at(keys, t: float) -> float:
    """The ducking level (dB relative) at a time: straight lines between keys, flat before the first and after the last."""
    if not keys:
        return 0.0
    if t <= keys[0][0]:
        return keys[0][1]
    if t >= keys[-1][0]:
        return keys[-1][1]
    for (t0, v0), (t1, v1) in zip(keys, keys[1:]):
        if t0 <= t <= t1:
            return v0 if t1 - t0 < 1e-9 else v0 + (v1 - v0) * (t - t0) / (t1 - t0)
    return 0.0


def clip_keys(keys, cs: float, ce: float, fps: float) -> list[tuple[float, float]]:
    """Keys for one music clip spanning [cs, ce]: the part of the plan inside it, plus an edge key where a ramp or a
    duck crosses the clip's start or end. Empty when the clip never ducks."""
    eps = 0.5 / fps
    if not keys:
        return []
    out = [(cs, level_at(keys, cs))]
    out += [(t, v) for t, v in keys if cs + eps < t < ce - eps]
    end_t = ce - 1.0 / fps
    v_end = level_at(keys, end_t)
    if abs(v_end) > 1e-6 and end_t - out[-1][0] > eps:
        out.append((end_t, v_end))
    if all(abs(v) < 1e-6 for _, v in out):
        return []
    return out


def plan_ducking(music_clips: list[dict], regions, fps: float, depth_db: float = DEPTH_DB, attack: float = ATTACK,
                 hold: float = HOLD, release: float = RELEASE, merge_gap: float = MERGE_GAP,
                 min_speech: float = MIN_SPEECH) -> dict:
    """Everything decided before touching Premiere. Returns {sections, keys, items, skipped, ducked_seconds}.
    items: [{t, c, name, start, end, keys: [{t, db}], sections}] one per music clip that really ducks."""
    ramp_min = MIN_RAMP_FRAMES / fps
    attack, release, hold = max(attack, ramp_min), max(release, ramp_min), max(hold, 0.0)
    sections = merge_regions(drop_short(merge_regions(regions, 0.0), min_speech), effective_gap(merge_gap, attack, hold, release))
    keys = snap_keys(build_keys(sections, depth_db, attack, hold, release), fps)
    items, skipped = [], []
    for c in music_clips:
        cs, ce = float(c["start"]), float(c["end"])
        if abs(float(c.get("speed") or 1.0) - 1.0) > 1e-6:
            skipped.append((c["name"], "it is sped up or slowed, so its keyframe times cannot be checked"))
            continue
        ck = clip_keys(keys, cs, ce, fps)
        if not ck:
            skipped.append((c["name"], "no speech overlaps it"))
            continue
        n_sections = sum(1 for a, b in sections if b > cs and a < ce)
        items.append({"t": c["track"], "c": c["index"], "name": c["name"], "start": cs, "end": ce,
                      "keys": [{"t": round(t, 6), "db": round(v, 3)} for t, v in ck], "sections": n_sections})
    ducked = 0.0
    for it in items:      # seconds spent fully ducked inside the music clips
        ducked += sum(max(0.0, min(b + hold, it["end"]) - max(a, it["start"])) for a, b in sections)
    return {"sections": sections, "keys": keys, "items": items, "skipped": skipped, "ducked_seconds": round(ducked, 2)}


def clock(seconds: float) -> str:
    s = max(0.0, float(seconds))
    m, r = divmod(s, 60)
    return f"{int(m)}:{r:04.1f}" if r % 1 else f"{int(m)}:{int(r):02d}"


# ================================================================ roles: which clips are music, which tracks are speech

def _audio(tl: dict) -> list[dict]:
    return tl["tracks"]["audio"]


def _clips(track: dict) -> list[dict]:
    return [dict(c, track=track["index"], trackType="audio") for c in track["clips"] if c.get("enabled", True)]


def _track_is_music(track: dict) -> bool:
    if is_music_name(track.get("name", "")):
        return True
    names = [c.get("name", "") for c in track["clips"]]
    return bool(names) and sum(1 for n in names if is_music_name(n)) * 2 > len(names)


def _track_is_voice(track: dict) -> bool:
    if is_voice_name(track.get("name", "")):
        return True
    names = [c.get("name", "") for c in track["clips"]]
    return bool(names) and sum(1 for n in names if is_voice_name(n)) * 2 > len(names)


def resolve_music(tl: dict, music=None, dialogue=None) -> tuple[list[dict], list[str]]:
    """The music clips to duck. Order: named track(s), else selected audio clips, else tracks named music."""
    tracks = _audio(tl)
    notes: list[str] = []
    named = parse_tracks(music, len(tracks))
    dnamed = set(parse_tracks(dialogue, len(tracks)))
    if named:
        clips = [c for i in named for c in _clips(tracks[i])]
        if not clips:
            raise SkillError("A" + str(named[0] + 1) + " has no clips to duck")
    else:
        clips = [c for t in tracks if t["index"] not in dnamed for c in _clips(t) if c.get("selected")]
        if not clips:
            clips = [c for t in tracks if t["index"] not in dnamed and _track_is_music(t) for c in _clips(t)]
        if not clips:
            clips = [c for t in tracks if t["index"] not in dnamed for c in _clips(t) if is_music_name(c.get("name", ""))]
        if not clips:
            raise SkillError("I could not tell which audio is the music: select the music clip, or say "
                             "'duck the music on A2 under A1'")
    open_clips = []
    for c in clips:
        if tracks[c["track"]].get("locked"):
            n = f"A{c['track'] + 1} is locked, so {c['name']} was left alone"
            if n not in notes:
                notes.append(n)
        else:
            open_clips.append(c)
    if not open_clips:
        raise SkillError("; ".join(notes) or "no music clips to duck")
    return open_clips, notes


def resolve_dialogue(tl: dict, music_clips: list[dict], dialogue=None) -> tuple[list[dict], list[int], list[str]]:
    """The speech clips: named tracks, else tracks named voice/dialogue, else every other audio track with clips."""
    tracks = _audio(tl)
    notes: list[str] = []
    music_tracks = {c["track"] for c in music_clips}
    music_ids = {(c["track"], c["index"]) for c in music_clips}
    named = parse_tracks(dialogue, len(tracks))
    if named:
        chosen = named
    else:
        voiced = [t["index"] for t in tracks if t["index"] not in music_tracks and t["clips"] and _track_is_voice(t)]
        chosen = voiced or [t["index"] for t in tracks if t["index"] not in music_tracks and t["clips"]
                            and not _track_is_music(t)]
    out: list[dict] = []
    used: list[int] = []
    for i in chosen:
        t = tracks[i]
        if t.get("muted"):
            notes.append(f"A{i + 1} is muted, so it was not used for speech")
            continue
        cl = [c for c in _clips(t) if (c["track"], c["index"]) not in music_ids]
        if cl:
            out.extend(cl)
            used.append(i)
    if not out:
        raise SkillError("I found no dialogue to duck under: say which track holds the voice, e.g. 'duck the music under A1'")
    return out, used, notes


# ================================================================ speech detection (ffmpeg / whisper)

_cache: dict = {}
_cache_lock = threading.Lock()


def _stamp(path: str):
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0


def source_silences(path: str, noise_db: float, min_pause: float, stopped=None) -> list[tuple[float, float]]:
    """Silences of a whole media file (source seconds), cached."""
    if not os.path.isfile(path):
        raise SkillError(f"the media file is missing: {os.path.basename(path)}")
    key = ("sil", path, _stamp(path), noise_db, min_pause)
    with _cache_lock:
        if key in _cache:
            return _cache[key]
    import video  # heavy module: only when audio is analysed
    try:
        r = video.silences(path, noise_db, min_pause, stopped=stopped)
    except Exception as e:  # noqa: BLE001
        raise SkillError(f"could not listen to {os.path.basename(path)}: {e}") from e
    with _cache_lock:
        if len(_cache) > 64:
            _cache.clear()
        _cache[key] = r
    return r


def source_words(path: str, progress=None, stopped=None) -> list[dict]:
    """Word timestamps of a whole media file (video.transcribe caches them on disk)."""
    if not os.path.isfile(path):
        raise SkillError(f"the media file is missing: {os.path.basename(path)}")
    import video
    try:
        return video.transcribe(path, progress=progress, stopped=stopped)
    except Exception as e:  # noqa: BLE001
        raise SkillError(f"could not transcribe {os.path.basename(path)}: {e}") from e


def find_speech(ctx, clips: list[dict], method: str = "silence", sensitivity: str = "normal") -> tuple[list, list[str]]:
    """Speech sections on the timeline for these dialogue clips: [(start, end)] and notes about clips that were skipped."""
    method = (method or "silence").strip().lower()
    if method not in ("silence", "words"):
        raise SkillError("method must be silence or words")
    noise_db, min_pause = SENSITIVITY.get((sensitivity or "normal").strip().lower(), SENSITIVITY["normal"])
    notes: list[str] = []
    paths = sorted({c.get("mediaPath") for c in clips if c.get("mediaPath")})

    def analyse(p):
        try:
            if method == "words":
                return p, source_words(p, progress=ctx.progress, stopped=ctx.stopped), None
            return p, source_silences(p, noise_db, min_pause, stopped=ctx.stopped), None
        except SkillError as e:
            return p, None, e

    results: dict = {}
    if len(paths) <= 1:
        rows = [analyse(p) for p in paths]
    else:
        with ThreadPoolExecutor(max_workers=min(4, len(paths))) as pool:
            rows = list(pool.map(analyse, paths))
    for p, data, err in rows:
        if err is not None and method == "words":     # no transcriber: fall back to the silence detector
            try:
                data, err = source_silences(p, noise_db, min_pause, stopped=ctx.stopped), None
                results[p] = ("silence", data)
                notes.append(f"{os.path.basename(p)}: no transcript, used silence detection instead")
                continue
            except SkillError as e2:
                err = e2
        if err is not None:
            notes.append(str(err))
            continue
        results[p] = (method, data)
    regions: list[tuple[float, float]] = []
    for c in clips:
        path = c.get("mediaPath")
        if not path:
            notes.append(f"{c['name']} has no media file to listen to (nested sequence or generated clip)")
            continue
        if path not in results:
            continue
        kind, data = results[path]
        lo, hi = float(c.get("inPoint") or 0), float(c.get("outPoint") or 0)
        if hi <= lo:
            continue
        spans = speech_from_silences(data, lo, hi) if kind == "silence" else speech_from_words(data, lo, hi)
        regions += map_to_timeline(spans, c)
    return regions, notes


# ================================================================ doing it

def _tracks_text(idx: list[int]) -> str:
    return ", ".join(f"A{i + 1}" for i in idx)


def _num(v, default, lo=0.0, hi=60.0, what="value"):
    if v is None or v == "":
        return default
    n = num(v)
    if n is None:
        raise SkillError(f"I could not read {what} {v!r} as a number")
    return min(max(float(n), lo), hi)


def duck(ctx, music=None, dialogue=None, depth=None, attack=None, release=None, hold=None, merge_gap=None,
         method="silence", sensitivity="normal", dry_run=False) -> dict:
    """Lower the music under speech. Returns {"say": text, ...}; changes nothing when dry_run."""
    tl = ctx.timeline()
    fps = float(tl.get("fps") or 30)
    depth_db = parse_depth(depth)
    atk = _num(attack, ATTACK, 0.0, 5.0, "attack")
    rel = _num(release, RELEASE, 0.0, 10.0, "release")
    hld = _num(hold, HOLD, 0.0, 5.0, "hold")
    gap = _num(merge_gap, MERGE_GAP, 0.0, 30.0, "merge gap")
    music_clips, notes = resolve_music(tl, music, dialogue)
    dialogue_clips, used, dnotes = resolve_dialogue(tl, music_clips, dialogue)
    notes += dnotes
    if len(music_clips) > BULK and not ctx.approved and not dry_run:
        raise NeedsApproval(f"Duck {len(music_clips)} music clips? Any volume keyframes already on them will be replaced.",
                            [c["name"] for c in music_clips[:12]])
    ctx.progress("Listening for speech...")
    regions, fnotes = find_speech(ctx, dialogue_clips, method, sensitivity)
    notes += fnotes
    if not regions:
        raise SkillError("I found no speech on " + _tracks_text(used) + (": " + notes[0] if notes else "")
                         + ", so there is nothing to duck under")
    plan = plan_ducking(music_clips, regions, fps, depth_db, atk, hld, rel, gap)
    if not plan["items"]:
        why = "; ".join(f"{n}: {w}" for n, w in plan["skipped"][:2])
        raise SkillError("nothing to duck" + (f" ({why})" if why else ""))
    where = f"under speech on {_tracks_text(used)}"
    n_sec = len(plan["sections"])
    keys_total = sum(len(i["keys"]) for i in plan["items"])
    skipped = [f"{n}: {w}" for n, w in plan["skipped"]]
    data = {"sections": [(round(a, 2), round(b, 2)) for a, b in plan["sections"]], "keys": keys_total,
            "music": [i["name"] for i in plan["items"]], "notes": (notes + skipped)[:5]}
    if dry_run:
        first = ", ".join(f"{clock(a)} to {clock(b)}" for a, b in plan["sections"][:4])
        say = (f"Would duck {len(plan['items'])} music clip{'s' if len(plan['items']) != 1 else ''} {depth_db:g} dB {where}: "
               f"{n_sec} speech section{'s' if n_sec != 1 else ''}, {keys_total} keyframes"
               f" ({first}{', ...' if n_sec > 4 else ''}). Nothing changed.")
        return dict(data, say=say, changed=0)
    spec = {"timeBase": "source", "tol": round(0.51 / fps, 6), "replace": "replace" if ctx.approved else "refuse",
            "items": [{k: v for k, v in i.items() if k != "sections"} for i in plan["items"]]}
    with ctx.group("Duck music"):
        res = ctx.change("nimbusDuckingApply", {"specJson": json.dumps(spec)}, undo_steps=0, timeout=60 + 2 * len(plan["items"]))
        need = res.get("needsReplace")
        if need:
            raise NeedsApproval(f"{len(need)} music clip{'s' if len(need) != 1 else ''} already "
                                f"{'have' if len(need) != 1 else 'has'} volume keyframes. Replace them with ducking?",
                                [f"{n['name']} ({n['keys']} keyframes)" for n in need[:8]])
        rows = res.get("results", [])
        ctx.steps += sum(1 for r in rows if r.get("changed"))       # one undo entry per clip actually rewritten
    return _report(plan, rows, depth_db, where, data, notes)


def _report(plan: dict, rows: list[dict], depth_db: float, where: str, data: dict, notes: list[str]) -> dict:
    """Say what was verified and say plainly what was not."""
    done, odd, bad = [], [], []
    for it, r in zip(plan["items"], rows):
        if r.get("ok") and r.get("verified"):
            done.append((it, r))
        elif r.get("ok"):
            odd.append(f"{it['name']}: {r.get('error') or 'could not read it back'}")
        else:
            bad.append(f"{it['name']}: {r.get('error') or 'failed'}")
    if not done and not odd:
        raise SkillError("couldn't duck the music: " + ("; ".join(bad[:2]) or "no clip could be changed"))
    n_clips = len(done)
    keys = sum(r.get("keys", 0) for _, r in done)
    secs = len([1 for a, b in plan["sections"] if any(b > it["start"] and a < it["end"] for it, _ in done)])
    say = (f"Ducked {n_clips} music clip{'s' if n_clips != 1 else ''} {depth_db:g} dB {where} "
           f"({secs} speech section{'s' if secs != 1 else ''}, {keys} keyframes, verified).") if done else \
          f"Wrote the ducking keyframes {where} but could not confirm them."
    extra = []
    if odd:
        extra.append(f"{len(odd)} written but not confirmed ({odd[0]})")
    if bad:
        extra.append(f"{len(bad)} failed ({bad[0]})")
    if plan["skipped"]:
        extra.append(f"skipped {len(plan['skipped'])} ({plan['skipped'][0][0]}: {plan['skipped'][0][1]})")
    if extra:
        say += " " + "; ".join(extra).capitalize() + "."
    return dict(data, say=say, changed=len(done) + len(odd), verified=not odd and not bad, notes=notes[:4])


def clear(ctx, music=None, dialogue=None) -> dict:
    """Remove the volume keyframes from the music clips (back to a flat level at their normal volume)."""
    tl = ctx.timeline()
    fps = float(tl.get("fps") or 30)
    music_clips, notes = resolve_music(tl, music, dialogue)
    if not ctx.approved:
        raise NeedsApproval(f"Remove all volume keyframes from {len(music_clips)} music clip"
                            f"{'s' if len(music_clips) != 1 else ''}?", [c["name"] for c in music_clips[:12]])
    spec = {"tol": round(0.51 / fps, 6), "items": [{"t": c["track"], "c": c["index"], "name": c["name"],
                                                    "start": c["start"], "end": c["end"]} for c in music_clips]}
    with ctx.group("Remove ducking"):
        res = ctx.change("nimbusDuckingClear", {"specJson": json.dumps(spec)}, undo_steps=0, timeout=60)
        rows = res.get("results", [])
        ctx.steps += sum(1 for r in rows if r.get("changed"))
    removed = [r for r in rows if r.get("ok") and r.get("verified") and not r.get("skipped")]
    already = [r for r in rows if r.get("skipped")]
    bad = [f"{r.get('name', 'clip')}: {r.get('error') or 'failed'}" for r in rows if not r.get("ok") or not r.get("verified")]
    if not removed:
        if already and not bad:
            return {"say": "The music has no volume keyframes, so there was no ducking to remove.", "changed": 0}
        raise SkillError("couldn't remove the ducking: " + ("; ".join(bad[:2]) or "no clip could be changed"))
    say = f"Removed the ducking from {len(removed)} music clip{'s' if len(removed) != 1 else ''} (levels back to flat, verified)."
    if bad:
        say += f" {len(bad)} failed ({bad[0]})."
    return {"say": say, "changed": len(removed), "notes": notes[:4]}


# ================================================================ commands and tools

_DEPTH = r"(?: by (?P<depth>{num}) ?(?:db|decibels?))?"
_WHO = r"(?:dialogue|dialog|voice ?over|voice|vo|speech|talking|narration|interview|speaker|host)"


@command("ducking_apply",
         r"(?:auto[ -]?)?duck (?:the |my )?(?:background )?music(?: (?:under|beneath|below|for|during|around|when|while|behind) "
         r"(?:the |my )?" + _WHO + r")?" + _DEPTH,
         r"(?:auto[ -]?)?duck (?:the |my )?music (?:on |in )?(?P<music>{track})"
         r"(?: (?:under|beneath|for|behind) (?:the )?(?:dialogue |voice )?(?:on |in )?(?P<dialogue>{track}))?" + _DEPTH,
         r"duck (?P<music>{track}) (?:under|beneath|for|behind) (?P<dialogue>{track})" + _DEPTH,
         r"(?:lower|turn down|bring down|dip|drop|reduce|pull down) (?:the |my )?(?:background )?music "
         r"(?:under|beneath|during|when|while|whenever) (?:the |my |someone |somebody |someone is |somebody is )?"
         r"(?:dialogue|dialog|voice ?over|voice|speech|narration|talking|speaking|"
         r"(?:i|he|she|they)(?: am| is| are|'m)? (?:talking|speaking))",
         r"auto[ -]?duck(?:ing)?",
         examples=["duck the music", "duck the music under the dialogue", "duck the music by 9 db",
                   "duck music on a2 under a1", "lower the music while someone is talking", "auto duck"])
def ducking_apply_cmd(ctx, depth=None, music=None, dialogue=None):
    return duck(ctx, music=music, dialogue=dialogue, depth=depth)["say"]


@command("ducking_preview",
         r"(?:preview|dry run|test) (?:the )?(?:music )?ducking",
         r"where would (?:the )?music (?:duck|dip|go down)",
         r"show me where (?:the )?music (?:would )?(?:duck|dip)s?",
         examples=["preview the ducking", "where would the music duck", "dry run music ducking"])
def ducking_preview_cmd(ctx):
    return duck(ctx, dry_run=True)["say"]


@command("ducking_clear",
         r"(?:remove|clear|take off|get rid of|reset) (?:the |all )?(?:music )?ducking(?: (?:on|from) (?:the )?music)?"
         r"(?: (?:on|from) (?P<music>{track}))?",
         r"un[- ]?duck (?:the )?music(?: (?:on|from) (?P<music2>{track}))?",
         r"stop ducking (?:the )?music",
         examples=["remove the ducking", "clear music ducking", "unduck the music", "remove the ducking from a2"])
def ducking_clear_cmd(ctx, music=None, music2=None):
    return clear(ctx, music=music or music2)["say"]


@tool("ducking_apply",
      "Duck the music under speech: finds where people talk on the dialogue tracks (ffmpeg silence detection or the "
      "transcript), then writes volume keyframes on the music clips that dip it by depth_db with a smooth lead-in "
      "(attack) and release, merging close sentences so the music does not pump. One undo group, keyframes verified. "
      "Music is the named track, else the selected audio clips, else tracks named music; dialogue is the named track(s), "
      "else tracks named voice/dialogue, else every other audio track. dry_run only reports the plan.",
      {"music": "audio track of the music, e.g. A2 (default: selected audio clips, else tracks named music)",
       "dialogue": "audio track(s) with speech, e.g. A1 or 'A1,A3' (default: auto)",
       "depth_db": "how far the music drops, in dB: number, or subtle (6) | normal (12) | heavy (18); default 12",
       "attack": "seconds the music takes to dip, finishing as speech starts (default 0.3)",
       "release": "seconds to come back up after speech (default 0.6)",
       "hold": "seconds the music stays down after the last word (default 0.25)",
       "merge_gap": "pauses shorter than this keep the music down (default 1.2 s)",
       "method": "silence (fast, default) | words (uses the local transcript, ignores non-speech noise)",
       "sensitivity": "normal | sensitive (quiet speech counts) | relaxed (only clear speech)",
       "dry_run": "true to preview without changing anything"},
      keywords=["duck", "ducking", "music", "dialogue", "voiceover", "voice over", "narration", "background music",
                "lower music", "sidechain", "talking", "speech", "auto duck", "mix", "volume keyframes"])
def ducking_apply_tool(ctx, music=None, dialogue=None, depth_db=None, attack=None, release=None, hold=None,
                       merge_gap=None, method="silence", sensitivity="normal", dry_run=False):
    flag = dry_run if isinstance(dry_run, bool) else str(dry_run).strip().lower() in ("1", "true", "yes", "y")
    return duck(ctx, music=music, dialogue=dialogue, depth=depth_db, attack=attack, release=release, hold=hold,
                merge_gap=merge_gap, method=method, sensitivity=sensitivity, dry_run=flag)


@tool("ducking_clear",
      "Remove music ducking: deletes the volume keyframes on the music clips and puts each back to a flat level at its "
      "normal (highest keyframe) volume. Asks first because all volume keyframes on those clips go.",
      {"music": "audio track of the music, e.g. A2 (default: selected audio clips, else tracks named music)"},
      keywords=["remove ducking", "unduck", "clear keyframes", "reset music volume", "undo ducking"])
def ducking_clear_tool(ctx, music=None):
    return clear(ctx, music=music)
