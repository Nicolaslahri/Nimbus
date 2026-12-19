"""Silence: find the pauses in what is on the timeline and cut them out, every track in sync.

How it works
  1. Listen: ffmpeg silencedetect runs once per source file (video.silences, cached), over the whole file.
  2. Map: each audio clip's silent stretches are mapped from source time to timeline time (in/out points and speed).
  3. Combine: a stretch only counts as a pause when EVERY audio clip playing there is quiet, so a second mic or a
     voice-over keeps a pause alive. A clip we cannot listen to (nested sequence, missing file) counts as sound.
  4. Plan (pure Python, frame-exact): keep pauses shorter than the minimum, keep `pad` seconds of each pause next to
     speech, round inward to whole frames so a word is never clipped.
  5. Show the plan first. Cutting needs a yes (NeedsApproval) and runs on a DUPLICATE of the sequence, so the original
     stays as it was. Every unlocked track is razored at the same times and every clip after a cut moves left by the
     same amount, so linked audio and video (and music) never drift. Locked tracks with content block the job.
  6. Read the timeline back and compare it with the predicted result before saying it worked.

Presets: gentle (-42 dB, pauses over 1.0 s, keep 0.25 s), normal (-35 dB, 0.6 s, 0.15 s), tight (-30 dB, 0.4 s, 0.10 s).
"""
from __future__ import annotations

import copy
import json
import math
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from .core import NeedsApproval, SkillError, command, num, track as parse_track, tool

MICRO = 1e-4              # smaller than this is float noise, not time
MIN_CUT_FRAMES = 3        # never bother cutting less than this
CHUNK = 10                # cuts per bridge call, so progress shows and no call runs for minutes
MAX_MARKERS = 100
BIG_JOB = 40              # more cuts than this is called out in the approval text


# ================================================================ settings

@dataclass
class Preset:
    name: str
    noise_db: float     # quieter than this counts as silence
    min_pause: float    # pauses shorter than this are natural and stay
    pad: float          # how much of each pause stays next to speech


PRESETS = {"gentle": Preset("gentle", -42.0, 1.0, 0.25),
           "normal": Preset("normal", -35.0, 0.6, 0.15),
           "tight": Preset("tight", -30.0, 0.4, 0.10)}
ALIASES = {"low": "gentle", "gently": "gentle", "natural": "gentle", "relaxed": "gentle", "light": "gentle",
           "medium": "normal", "default": "normal", "standard": "normal", "balanced": "normal",
           "high": "tight", "tightly": "tight", "aggressive": "tight", "aggressively": "tight", "tighter": "tight"}


def _number(v, what: str) -> float:
    n = num(v)
    if n is None:
        raise SkillError(f"{what} should be a number, not {v!r}")
    return float(n)


def settings(sensitivity: str | None = None, min_pause=None, pad=None, noise_db=None) -> Preset:
    """A preset with any explicit numbers laid on top. Raises SkillError for nonsense."""
    key = (sensitivity or "normal").strip().lower()
    key = ALIASES.get(key, key)
    if key not in PRESETS:
        raise SkillError(f"sensitivity should be gentle, normal or tight, not {sensitivity!r}")
    p = copy.copy(PRESETS[key])
    if min_pause not in (None, ""):
        p.min_pause = _number(min_pause, "the shortest pause")
    if pad not in (None, ""):
        p.pad = _number(pad, "the pause to keep")
    if noise_db not in (None, ""):
        p.noise_db = _number(noise_db, "the silence level")
    if not 0.15 <= p.min_pause <= 30:
        raise SkillError("the shortest pause to cut must be between 0.15 and 30 seconds")
    if not 0 <= p.pad <= 2:
        raise SkillError("the pause to keep beside speech must be between 0 and 2 seconds")
    if not -80 <= p.noise_db <= -10:
        raise SkillError("the silence level must be between -80 and -10 dB")
    return p


# ================================================================ intervals (seconds)

def merge(iv, eps: float = 0.0) -> list[tuple[float, float]]:
    """Sort and join overlapping or touching (within eps) intervals; empty ones vanish."""
    out: list[list[float]] = []
    for a, b in sorted((a, b) for a, b in iv if b - a > MICRO):
        if out and a <= out[-1][1] + eps:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(a, b) for a, b in out]


def subtract(iv, other) -> list[tuple[float, float]]:
    """iv minus other (both already merged)."""
    out = []
    for a, b in iv:
        cur = a
        for c, d in other:
            if d <= cur or c >= b:
                continue
            if c > cur:
                out.append((cur, c))
            cur = max(cur, d)
        if cur < b:
            out.append((cur, b))
    return [(a, b) for a, b in out if b - a > MICRO]


def clamp(iv, lo: float, hi: float) -> list[tuple[float, float]]:
    return [(max(a, lo), min(b, hi)) for a, b in iv if min(b, hi) - max(a, lo) > MICRO]


def total(iv) -> float:
    return sum(b - a for a, b in iv)


def fmt(seconds: float) -> str:
    """12.4 s, or 1:12.4 once past a minute."""
    s = max(0.0, float(seconds))
    return f"{s:.1f} s" if s < 60 else f"{int(s // 60)}:{s % 60:04.1f}"


def fmt_dur(seconds: float) -> str:
    s = int(round(max(0.0, seconds)))
    return f"{s // 60}:{s % 60:02d}"


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


# ================================================================ finding the sound on the timeline

@dataclass
class Source:
    label: str          # "A1"
    kind: str
    track: int
    clip: dict
    path: str


def _label(kind: str, index: int) -> str:
    return ("V" if kind == "video" else "A") + str(index + 1)


def scope_range(tl: dict, scope: str = "auto") -> tuple[float, float, set, str]:
    """(lo, hi, selected audio clips as {(track, index)}, what the range is). scope: auto|all|selection|inout."""
    scope = (scope or "auto").lower()
    ends = [c["end"] for k in ("video", "audio") for t in tl["tracks"][k] for c in t["clips"]]
    if not ends:
        raise SkillError("the timeline is empty")
    sel = [(k, t["index"], c) for k in ("video", "audio") for t in tl["tracks"][k] for c in t["clips"] if c.get("selected")]
    if scope == "auto":
        scope = "selection" if sel else "all"
    if scope == "selection":
        if not sel:
            raise SkillError("select the clips first, or ask for the whole timeline")
        lo, hi = min(c["start"] for _, _, c in sel), max(c["end"] for _, _, c in sel)
        audio = {(t, c["index"]) for k, t, c in sel if k == "audio"}
        return lo, hi, audio, "the selected clips"
    if scope == "inout":
        lo, hi = float(tl.get("inPoint") or 0), float(tl.get("outPoint") or 0)
        if hi - lo <= MICRO:
            raise SkillError("set an In and an Out point first")
        return lo, min(hi, max(ends)), set(), "between In and Out"
    if scope == "all":
        return 0.0, max(ends), set(), "the whole timeline"
    raise SkillError("scope should be all, selection or inout")


def parse_tracks(text: str | None) -> set[int] | None:
    """'A1', 'a1 and a2', 'audio 2, 3' -> {0, 1}; None means every audio track."""
    if not text:
        return None
    import re
    found: set[int] = set()
    for part in re.split(r",|\band\b|&", str(text).lower()):
        part = part.strip()
        if not part:
            continue
        if re.fullmatch(r"\d+", part):
            found.add(int(part) - 1)
            continue
        t = parse_track(part)
        if not t or t[0] != "audio":
            raise SkillError(f"I only listen to audio tracks (A1, A2, ...), not {part!r}")
        found.add(t[1])
    return found or None


def pick_sources(tl: dict, lo: float, hi: float, only: set | None = None, tracks: set[int] | None = None) -> list[Source]:
    """The audio clips that decide where the pauses are: enabled clips on unmuted audio tracks inside the range.
    only: when audio clips are selected, just those. tracks: zero-based audio track numbers to listen to."""
    out = []
    for t in tl["tracks"]["audio"]:
        if t.get("muted") or (tracks is not None and t["index"] not in tracks):
            continue
        for c in t["clips"]:
            if not c.get("enabled", True) or c["end"] <= lo + MICRO or c["start"] >= hi - MICRO:
                continue
            if only and (t["index"], c["index"]) not in only:
                continue
            out.append(Source(_label("audio", t["index"]), "audio", t["index"], c, c.get("mediaPath") or ""))
    return out


def clip_silences(clip: dict, silences: list, lo: float, hi: float) -> tuple[list, list]:
    """(coverage, silent) of one clip on the timeline: where it plays inside lo..hi, and where it is quiet there."""
    s, e = float(clip["start"]), float(clip["end"])
    cov = clamp([(s, e)], lo, hi)
    if not cov or e - s <= MICRO:
        return [], []
    speed = (float(clip.get("outPoint", 0)) - float(clip.get("inPoint", 0))) / (e - s)
    if speed <= MICRO:                       # reversed or frozen: cannot map, so it counts as sound
        return cov, []
    i0, i1 = float(clip.get("inPoint", 0)), float(clip.get("outPoint", 0))
    mapped = []
    for a, b in silences:
        a, b = max(a, i0), min(b, i1)
        if b - a > MICRO:
            mapped.append((s + (a - i0) / speed, s + (b - i0) / speed))
    return cov, clamp(merge(mapped), cov[0][0], cov[0][1])


def combine(parts: list[tuple[list, list]], eps: float) -> tuple[list, list]:
    """(silent, coverage) over all clips: silent only where every clip playing there is quiet."""
    cov_all = merge([iv for cov, _ in parts for iv in cov], eps)
    loud = merge([iv for cov, sil in parts for iv in subtract(merge(cov), merge(sil))], 0.0)
    return merge(subtract(cov_all, loud), eps), cov_all


# ================================================================ the plan (whole frames)

@dataclass
class Plan:
    fps: float
    cuts: list = field(default_factory=list)       # [(startFrame, endFrame)], sorted, no overlaps
    pauses: int = 0                                 # pauses long enough to count, before padding
    span: float = 0.0                               # seconds of timeline that were listened to
    longest: float = 0.0
    warnings: list = field(default_factory=list)
    preset: Preset | None = None
    rng: tuple = (0.0, 0.0)
    label: str = "the whole timeline"
    skipped: list = field(default_factory=list)     # (label, reason) clips that could not be listened to

    @property
    def cuts_sec(self) -> list[tuple[float, float]]:
        return [(a / self.fps, b / self.fps) for a, b in self.cuts]

    @property
    def removed(self) -> float:
        return sum(b - a for a, b in self.cuts) / self.fps

    @property
    def first(self) -> float:
        return self.cuts[0][0] / self.fps if self.cuts else 0.0


def plan_cuts(silent: list, coverage: list, fps: float, min_pause: float, pad: float) -> tuple[list, int, float]:
    """(cuts as frame ranges, pauses found, longest pause). A pause touching the edge of the sound (start or end of
    the audio, a gap with no audio) is trimmed right to that edge; elsewhere `pad` stays beside the speech."""
    eps = 0.5 / fps
    starts = [a for a, _ in coverage]
    ends = [b for _, b in coverage]
    raw, pauses, longest = [], 0, 0.0
    for a, b in silent:
        if b - a < min_pause - eps:
            continue
        pauses += 1
        longest = max(longest, b - a)
        x = a + (0.0 if any(abs(a - s) <= eps for s in starts) else pad)
        y = b - (0.0 if any(abs(b - e) <= eps for e in ends) else pad)
        sf, ef = math.ceil(x * fps - 1e-6), math.floor(y * fps + 1e-6)   # round inward: never clip a word
        if ef - sf >= MIN_CUT_FRAMES:
            raw.append((sf, ef))
    cuts: list[list[int]] = []
    for sf, ef in sorted(raw):
        if cuts and sf <= cuts[-1][1]:
            cuts[-1][1] = max(cuts[-1][1], ef)
        else:
            cuts.append([sf, ef])
    return [(a, b) for a, b in cuts], pauses, longest


def build_plan(tl: dict, silences_by_path: dict, preset: Preset, lo: float, hi: float, label: str,
               only: set | None = None, tracks: set[int] | None = None, errors: dict | None = None) -> Plan:
    """Everything pure: which timeline ranges to cut. silences_by_path: {file: [(start, end), ...] in file time}."""
    fps = float(tl.get("fps") or 30)
    errors = errors or {}
    plan = Plan(fps=fps, preset=preset, rng=(lo, hi), label=label)
    sources = pick_sources(tl, lo, hi, only, tracks)
    if not sources:
        raise SkillError("there is no audio on those tracks to listen to")
    parts, by_track = [], {}
    for src in sources:
        why = errors.get(src.path) if src.path else "it is not a media file (a nested sequence?)"
        if why or src.path not in silences_by_path:
            plan.skipped.append((src.label, f"{src.clip.get('name', 'a clip')}: {why or 'not analysed'}"))
            part = (clamp([(src.clip["start"], src.clip["end"])], lo, hi), [])          # unknown = treat as sound
        else:
            part = clip_silences(src.clip, silences_by_path[src.path], lo, hi)
        parts.append(part)
        cov, sil = by_track.setdefault(src.label, ([], []))
        cov.extend(part[0])
        sil.extend(part[1])
    silent, coverage = combine(parts, 0.5 / fps)
    plan.span = total(coverage)
    plan.cuts, plan.pauses, plan.longest = plan_cuts(silent, coverage, fps, preset.min_pause, preset.pad)
    plan.warnings = blocker_warnings(by_track, silent)
    for lab, why in plan.skipped[:3]:
        plan.warnings.append(f"{lab} {why}: treated as sound, so nothing is cut through it")
    return plan


def blocker_warnings(by_track: dict, silent: list) -> list[str]:
    """When one track never goes quiet (music), it hides the pauses of the others: say so."""
    if len(by_track) < 2:
        return []
    ratio = {}
    for lab, (cov, sil) in by_track.items():
        c = total(merge(cov))
        ratio[lab] = total(merge(sil)) / c if c > MICRO else 0.0
    top = max(ratio.values())
    if top < 0.1:
        return []
    return [f"{lab} is almost never quiet, so it keeps pauses alive on the other tracks; "
            f"say 'only track {max(ratio, key=ratio.get)}' to ignore it" for lab, r in sorted(ratio.items()) if r < 0.03]


# ================================================================ what the timeline should look like afterwards

def apply_cuts(tl: dict, cuts: list[tuple[int, int]]) -> dict:
    """The timeline after every track is razored at the cuts, the insides deleted and later clips moved left.
    Used to check what Premiere really did (and by the tests' fake Premiere)."""
    fps = float(tl.get("fps") or 30)
    out = copy.deepcopy(tl)
    tol = 0.45 / fps
    cs = [(a / fps, b / fps) for a, b in cuts]
    for kind in ("video", "audio"):
        for t in out["tracks"][kind]:
            rows = []
            for c in t["clips"]:
                s, e = c["start"], c["end"]
                v = (c["outPoint"] - c["inPoint"]) / (e - s) if e > s else 1.0
                for ps, pe in subtract([(s, e)], cs):
                    if pe - ps <= tol:
                        continue
                    gone = sum(b - a for a, b in cs if b <= ps + tol)
                    row = dict(c, start=ps - gone, end=pe - gone, inPoint=c["inPoint"] + (ps - s) * v)
                    row["outPoint"] = row["inPoint"] + (pe - ps) * v
                    rows.append(row)
            for i, r in enumerate(rows):
                r["index"] = i
            t["clips"] = rows
    out["seconds"] = max([c["end"] for k in ("video", "audio") for t in out["tracks"][k] for c in t["clips"]] or [0])
    return out


def compare(expected: dict, actual: dict, fps: float) -> list[str]:
    """Problems between the predicted and the real timeline (empty = they match to within half a frame)."""
    tol = 0.55 / fps
    bad = []
    for kind in ("video", "audio"):
        want = {t["index"]: t["clips"] for t in expected["tracks"][kind]}
        got = {t["index"]: t["clips"] for t in actual["tracks"][kind]}
        for idx in sorted(set(want) | set(got)):
            lab = _label(kind, idx)
            w, g = want.get(idx, []), got.get(idx, [])
            if len(w) != len(g):
                bad.append(f"{lab} has {len(g)} clips, expected {len(w)}")
                continue
            for a, b in zip(w, g):
                if abs(a["start"] - b["start"]) > tol or abs(a["end"] - b["end"]) > tol:
                    bad.append(f"{lab} '{b.get('name', '')}' is at {b['start']:.2f}-{b['end']:.2f} s, expected {a['start']:.2f}-{a['end']:.2f} s")
                    break
    return bad


def same_layout(a: dict, b: dict, fps: float) -> bool:
    """Is b (the duplicate) the same edit as a?"""
    return not compare(a, b, fps)


def blocked_tracks(tl: dict, first_cut: float) -> list[str]:
    """Locked tracks with anything after the first cut: they cannot shift, so the edit would drift apart."""
    return [_label(k, t["index"]) for k in ("video", "audio") for t in tl["tracks"][k]
            if t.get("locked") and any(c["end"] > first_cut + 0.001 for c in t["clips"])]


# ================================================================ listening (ffmpeg), cached

_CACHE: dict = {}
_LOCK = threading.Lock()


def _detect(path: str, noise_db: float, min_pause: float, stopped=None) -> list:
    """The pauses of one file, via the shared video helper (swapped out in tests)."""
    import video
    return video.silences(path, noise_db, min_pause, stopped)


def listen(paths: list[str], preset: Preset, progress=None, stopped=None) -> tuple[dict, dict]:
    """({path: silences}, {path: why it failed}). Files run side by side; results are cached per file version."""
    found, failed = {}, {}
    todo = []
    for p in dict.fromkeys(paths):
        try:
            st = os.stat(p)
        except OSError:
            failed[p] = "the file is offline or missing"
            continue
        key = (p, st.st_mtime_ns, st.st_size, preset.noise_db, preset.min_pause)
        with _LOCK:
            hit = _CACHE.get(key)
        if hit is not None:
            found[p] = hit
        else:
            todo.append((p, key))
    if todo:
        if progress:
            progress(f"Listening to {_plural(len(todo), 'file')}…")

        def one(item):
            p, key = item
            try:
                r = [(float(a), float(b)) for a, b in _detect(p, preset.noise_db, preset.min_pause, stopped)]
                with _LOCK:
                    _CACHE[key] = r
                return p, r, None
            except Exception as e:  # noqa: BLE001 (a bad file must not sink the others)
                return p, None, str(e) or type(e).__name__

        with ThreadPoolExecutor(max_workers=min(4, len(todo))) as ex:
            for p, r, err in ex.map(one, todo):
                if err:
                    failed[p] = err
                else:
                    found[p] = r
    if stopped and stopped():
        raise SkillError("stopped")
    return found, failed


# ================================================================ describing

def describe(plan: Plan) -> tuple[str, list[str]]:
    """(one-line summary, detail lines) for a plan."""
    p = plan.preset
    if not plan.cuts:
        why = (f"{_plural(plan.pauses, 'pause')} found but too short to cut after keeping {p.pad:g} s beside speech"
               if plan.pauses else f"no pauses of {p.min_pause:g} s or longer at {p.noise_db:g} dB")
        return f"Nothing to cut in {plan.label}: {why}.", list(plan.warnings)
    pct = 100 * plan.removed / plan.span if plan.span > 0 else 0
    summary = (f"Cut {_plural(len(plan.cuts), 'pause')} in {plan.label}: {fmt(plan.removed)} of {fmt_dur(plan.span)} "
               f"({pct:.0f}%), leaving {fmt_dur(plan.span - plan.removed)}")
    lines = [f"Pauses of {p.min_pause:g} s or longer below {p.noise_db:g} dB ({p.name}); {p.pad:g} s of each stays beside speech."]
    for a, b in plan.cuts_sec[:8]:
        lines.append(f"{fmt(a)} to {fmt(b)} ({b - a:.1f} s)")
    if len(plan.cuts) > 8:
        lines.append(f"... and {len(plan.cuts) - 8} more")
    lines.append(f"Longest pause: {plan.longest:.1f} s.")
    if len(plan.cuts) > BIG_JOB:
        lines.append(f"That is a lot of cuts ({len(plan.cuts)}); 'gentle' keeps more of the natural rhythm.")
    return summary, lines + list(plan.warnings)


# ================================================================ operations

def make_plan(ctx, sensitivity=None, min_pause=None, pad=None, noise_db=None, scope="auto", tracks=None) -> Plan:
    preset = settings(sensitivity, min_pause, pad, noise_db)
    tl = ctx.timeline()
    lo, hi, only, label = scope_range(tl, scope)
    wanted = parse_tracks(tracks)
    sources = pick_sources(tl, lo, hi, only or None, wanted)
    if not sources:
        raise SkillError("there is no audio on the timeline to listen to" if wanted is None
                         else "none of those audio tracks has clips there")
    found, failed = listen([s.path for s in sources if s.path], preset, ctx.progress, ctx.stopped)
    return build_plan(tl, found, preset, lo, hi, label, only or None, wanted, failed)


def _result(message: str, plan: Plan | None = None, **data) -> dict:
    out = {"ok": True, "message": message, **data}
    if plan is not None:
        out.update(pauses=plan.pauses, cuts=len(plan.cuts), removed_seconds=round(plan.removed, 2),
                   cut_ranges=[[round(a, 3), round(b, 3)] for a, b in plan.cuts_sec[:60]], warnings=plan.warnings)
    return out


def op_plan(ctx, **kw) -> dict:
    """Dry run: what would be cut. Changes nothing."""
    plan = make_plan(ctx, **kw)
    summary, lines = describe(plan)
    if not plan.cuts:
        return _result(summary, plan, changed=False)
    note = "Nothing was changed." + (" " + " ".join(plan.warnings) if plan.warnings else "")
    return _result(f"Would {summary[0].lower() + summary[1:]}. {note}", plan, changed=False)


def op_remove(ctx, in_place: bool = False, name: str | None = None, **kw) -> dict:
    """Plan, ask, then razor and ripple-delete the pauses on a duplicate sequence (or in place when told to)."""
    plan = make_plan(ctx, **kw)
    summary, lines = describe(plan)
    if not plan.cuts:
        return _result(summary, plan, changed=False)
    tl = ctx.timeline()
    locked = blocked_tracks(tl, plan.first)
    if locked:
        raise SkillError(f"{', '.join(locked)} {'is' if len(locked) == 1 else 'are'} locked and "
                         f"{'has' if len(locked) == 1 else 'have'} clips after the first pause; unlock "
                         f"{'it' if len(locked) == 1 else 'them'} first so nothing drifts out of sync")
    copy_name = ((name or "").strip() or f"{tl.get('name', 'Sequence')} (no silence)")
    if not ctx.approved:
        where = ("Edits THIS sequence directly (undo with 'undo everything you just did')." if in_place
                 else f"Works on a copy called '{copy_name}'; the original stays untouched.")
        raise NeedsApproval(summary + ".", [where] + lines)
    fps = plan.fps
    cuts = plan.cuts_sec
    cuts_json = json.dumps([[round(a, 6), round(b, 6)] for a, b in cuts])
    shown = tl.get("name", "the sequence")
    with ctx.group("Remove silences"):
        base = tl
        if not in_place:
            ctx.progress("Making a copy of the sequence…")
            r = ctx.pp("nimbusSilenceDuplicate", {"sequenceID": tl.get("id", ""), "newName": copy_name})
            ctx.steps += 1
            ctx.stale()
            if not r.get("opened"):       # never cut unless the copy is the open sequence
                raise SkillError("I made a copy but could not open it, so I cut nothing: "
                                 + "; ".join(r.get("problems") or ["unknown reason"]))
            shown = r.get("name") or copy_name
            base = ctx.timeline(fresh=True)
            if not same_layout(tl, base, fps):
                raise SkillError(f"the copy '{shown}' does not match the original, so I cut nothing (delete the copy)")
        expected = apply_cuts(base, plan.cuts)
        done = 0
        for i in range(0, len(cuts), CHUNK):
            part = json.dumps([[round(a, 6), round(b, 6)] for a, b in cuts[i:i + CHUNK]])
            ctx.progress(f"Cutting pauses… {done}/{len(cuts)}")
            r = ctx.pp("nimbusSilenceCut", {"cutsJson": part}, timeout=600)
            ctx.steps += int(r.get("razored", 0)) + int(r.get("removed", 0))
            ctx.stale()
            if not r.get("verified"):
                raise SkillError(_partial(shown, in_place, done, r.get("problems")))
            done += len(cuts[i:i + CHUNK])
        moved = 0
        now = ctx.timeline(fresh=True)
        for kind in ("video", "audio"):
            for t in now["tracks"][kind]:
                if t.get("locked") or not any(c["end"] > plan.first - 0.001 for c in t["clips"]):
                    continue
                ctx.progress(f"Closing the gaps on {_label(kind, t['index'])}…")
                r = ctx.pp("nimbusSilenceShift", {"cutsJson": cuts_json, "type": kind, "index": t["index"]}, timeout=600)
                ctx.steps += int(r.get("moved", 0))
                ctx.stale()
                if not r.get("verified"):
                    raise SkillError(_partial(shown, in_place, done, r.get("problems")))
                moved += int(r.get("moved", 0))
        after = ctx.timeline(fresh=True)
        bad = compare(expected, after, fps)
    if bad:
        raise SkillError(f"I cut the pauses in '{shown}' but the result does not match what I planned ({'; '.join(bad[:3])}). "
                         + ("Undo it with 'undo everything you just did'." if in_place else "Check the copy before using it; the original is untouched."))
    tracks = [_label(k, t["index"]) for k in ("video", "audio") for t in after["tracks"][k] if t["clips"]]
    msg = (f"Cut {_plural(len(cuts), 'pause')} ({fmt(plan.removed)}) " + (f"in '{shown}'" if in_place else f"on the copy '{shown}'")
           + f". {', '.join(tracks)} moved together and match the plan." + ("" if in_place else " The original is untouched."))
    return _result(msg, plan, changed=True, sequence=shown, verified=True, tracks=tracks, clips_moved=moved)


def _partial(shown: str, in_place: bool, done: int, problems) -> str:
    why = "; ".join(problems or ["Premiere would not do it"])
    tail = ("Undo with 'undo everything you just did'." if in_place
            else f"'{shown}' is only part-edited: delete it, your original is untouched.")
    return f"Stopped after {done} cuts: {why}. {tail}"


def op_mark(ctx, **kw) -> dict:
    """Drop a marker over every pause that would be cut, so they can be reviewed first. Needs no approval."""
    plan = make_plan(ctx, **kw)
    if not plan.cuts:
        return _result(describe(plan)[0], plan, changed=False)
    if len(plan.cuts) > MAX_MARKERS:
        raise SkillError(f"{len(plan.cuts)} pauses is too many to mark; try 'gentle' or a longer minimum pause")
    steps = [("addSequenceMarker", {"paramsJson": json.dumps({
        "time": round(a, 3), "duration": round(b - a, 3), "name": f"Pause {b - a:.1f} s", "color": 4,
        "comment": f"Silence {fmt(a)} to {fmt(b)}"})}) for a, b in plan.cuts_sec]
    with ctx.group("Mark pauses"):
        made = 0
        for i in range(0, len(steps), 25):
            res = ctx.batch(steps[i:i + 25])
            made += len(res)
            ctx.steps += len(res)
    return _result(f"Marked {_plural(made, 'pause')} ({fmt(plan.removed)} in all). Cut them with 'remove the silences'.", plan,
                   changed=True, markers=made)


# ================================================================ the AI's tools

_COMMON = {"sensitivity": "gentle | normal | tight (default normal): how short a pause may be and still go",
           "min_pause": "seconds: shortest pause to cut (overrides the preset)",
           "pad": "seconds of each pause to keep beside speech (overrides the preset)",
           "noise_db": "level in dB below which counts as silence, e.g. -35 (overrides the preset)",
           "scope": "auto | all | selection | inout (auto = selected clips, else the whole timeline)",
           "tracks": "audio tracks to listen to, e.g. 'A1' or 'A1, A2' (default: all unmuted audio tracks)"}


@tool("silence_plan", "Dry run: find the silences and pauses in the timeline and say what removing them would cut. Changes nothing.",
      dict(_COMMON), keywords=["silence", "pauses", "dead air", "jump cut", "tighten", "podcast", "interview", "preview"])
def silence_plan(ctx, sensitivity="normal", min_pause=None, pad=None, noise_db=None, scope="auto", tracks=None):
    return op_plan(ctx, sensitivity=sensitivity, min_pause=min_pause, pad=pad, noise_db=noise_db, scope=scope, tracks=tracks)


@tool("silence_remove",
      "Remove silences and dead air from the timeline: finds pauses, keeps natural ones, razors and ripple-deletes the rest "
      "on every track so audio and video stay in sync. Works on a duplicate sequence and asks first.",
      dict(_COMMON, in_place="true to edit the open sequence instead of a duplicate (default false)",
           name="name for the duplicate sequence"),
      keywords=["silence", "pauses", "dead air", "jump cut", "tighten", "remove silence", "podcast", "interview", "ripple delete"])
def silence_remove(ctx, sensitivity="normal", min_pause=None, pad=None, noise_db=None, scope="auto", tracks=None,
                   in_place=False, name=None):
    return op_remove(ctx, in_place=bool(in_place) and str(in_place).lower() != "false", name=name, sensitivity=sensitivity,
                     min_pause=min_pause, pad=pad, noise_db=noise_db, scope=scope, tracks=tracks)


@tool("silence_mark", "Put a marker over every pause that silence_remove would cut, so they can be reviewed first.",
      dict(_COMMON), keywords=["silence", "pauses", "mark", "marker", "review", "dead air"])
def silence_mark(ctx, sensitivity="normal", min_pause=None, pad=None, noise_db=None, scope="auto", tracks=None):
    return op_mark(ctx, sensitivity=sensitivity, min_pause=min_pause, pad=pad, noise_db=noise_db, scope=scope, tracks=tracks)


# ================================================================ instant commands

_SIL = r"(?:silences?|pauses|dead air|silent parts|quiet parts|dead space)"
_WHERE = (r"(?: (?:from|in|on|out of|across) (?:the |this |my |these |those )?"
          r"(?:timeline|sequence|edit|clips?|selection|selected clips?|footage|video|interview|podcast))?")
_VERB = r"(?:remove|cut|delete|take out|strip|trim)(?: out)?(?: all)?(?: the)? "
_LEVEL = r"(?P<level>gentle|natural|normal|tight|aggressive|low|high)"
_ADV = {"gently": "gentle", "tightly": "tight", "aggressively": "tight"}


def _say(r: dict) -> str:
    return r["message"]


def _level(level):
    return _ADV.get(level, level) if level else None


@command("silence_cut",
         _VERB + _SIL + _WHERE,
         _VERB + _SIL + _WHERE + r" (?P<level>gently|tightly|aggressively)",
         _VERB + _SIL + _WHERE + r" (?:with|on|using) (?:a )?" + _LEVEL + r"(?: (?:setting|sensitivity|mode|pass))?",
         r"(?:do|run|apply)(?: a| an)? " + _LEVEL + r" (?:silence|pause) (?:removal|cleanup|clean up|pass)",
         _VERB + _SIL + _WHERE + r" (?:longer|over|more) than (?P<secs>{num}) (?:seconds?|secs?|s)",
         _VERB + _SIL + _WHERE + r" (?P<inplace>in place|directly|without (?:a )?(?:copy|duplicate))",
         examples=["remove the silences from the timeline", "cut the dead air out of this sequence",
                   "remove the pauses tightly", "remove the silences with a gentle setting",
                   "remove pauses longer than 1 second", "remove the silences in place",
                   "do a tight silence removal"])
def silence_cut_cmd(ctx, level=None, secs=None, inplace=None):
    return _say(op_remove(ctx, in_place=bool(inplace), sensitivity=_level(level) or "normal", min_pause=num(secs)))


@command("silence_check",
         r"(?:show|preview|find|list|check|scan)(?: me)?(?: all)?(?: the)? " + _SIL + _WHERE,
         r"how (?:much|many) (?:silence|dead air|pauses)(?: is| are)?(?: there)?" + _WHERE,
         examples=["show me the silences", "preview the pauses in the timeline", "how much dead air is there",
                   "how many pauses are there in this sequence"])
def silence_check_cmd(ctx):
    return _say(op_plan(ctx))


@command("silence_flag",
         r"(?:mark|flag|label|highlight)(?: all)?(?: the)? " + _SIL + _WHERE,
         examples=["mark the silences", "flag the pauses in the timeline"])
def silence_flag_cmd(ctx):
    return _say(op_mark(ctx))
