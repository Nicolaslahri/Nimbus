"""Caption fix loop: the captions of a sequence live as an SRT file, edits rewrite it and re-apply in one call.

  ~/Videos/Nimbus/Captions/<sequence>.srt   the one source of truth (UTF-8, Roman or Devanagari text)
  ~/Videos/Nimbus/Captions/<sequence>.json  what was last made from it: {"kind": "native"|"overlay", style options}

Commands: "fix caption 14 to say ...", "change <word> to <word> in the captions", "show caption 14", "next caption",
"delete caption 14", "split caption 14", "merge caption 14 and 15", "shift captions by half a second",
"reimport captions", "export captions", "export with burned captions".

Applying an edit:
  native    the SRT is imported and Premiere builds a caption track from it (importFiles + createCaptionTrack, host
            nimbusCaptionsApplySrt; UNVERIFIED on a real Premiere, so it is typeof-guarded and capability "caption_track"
            records what worked); the previous Nimbus caption track is replaced. No re-render, a typo is a text change.
  overlay   when the sequence has burned overlays (or native tracks cannot be made from a script), only the overlay
            files that touch the edited captions are drawn again and placed back.
Burn-in is an export-time option (ffmpeg draws the SRT onto the exported file), not the default.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass

from .core import SkillError, command, num, tool

PREFIX = "nimbus-captions-"


# ================================================================ cues

@dataclass
class Cue:
    n: int
    start: float
    end: float
    text: str

    def copy(self) -> "Cue":
        return Cue(self.n, self.start, self.end, self.text)


_TIME = r"(\d+):(\d{1,2}):(\d{1,2})[,.](\d{1,3})"
_ARROW = re.compile(rf"{_TIME}\s*-->\s*{_TIME}")


def _secs(h, m, s, ms) -> float:
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms.ljust(3, "0")) / 1000.0


def fmt_time(s: float) -> str:
    ms = int(round(max(0.0, s) * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def short_time(s: float) -> str:
    return f"{int(s // 60)}:{s % 60:04.1f}"


def parse_srt(text: str) -> list[Cue]:
    """Tolerant: BOM, CRLF, '.' as the millisecond mark, missing or wrong numbers, blank-line damage."""
    text = (text or "").lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n")
    cues: list[Cue] = []
    for block in re.split(r"\n\s*\n", text.strip()):
        lines = [l for l in block.split("\n")]
        at = next((i for i, l in enumerate(lines) if _ARROW.search(l)), None)
        if at is None:
            continue
        m = _ARROW.search(lines[at])
        a = _secs(*m.group(1, 2, 3, 4))
        b = _secs(*m.group(5, 6, 7, 8))
        body = "\n".join(l.rstrip() for l in lines[at + 1:]).strip("\n")
        cues.append(Cue(len(cues) + 1, a, max(b, a), body))
    cues.sort(key=lambda c: (c.start, c.end))
    return renumber(cues)


def renumber(cues: list[Cue]) -> list[Cue]:
    for i, c in enumerate(cues, 1):
        c.n = i
    return cues


def format_srt(cues: list[Cue]) -> str:
    return "\n".join(f"{i}\n{fmt_time(c.start)} --> {fmt_time(c.end)}\n{c.text}\n" for i, c in enumerate(cues, 1))


# ================================================================ files

def captions_dir() -> str:
    d = os.environ.get("NIMBUS_CAPTIONS_DIR") or os.path.join(os.path.expanduser("~"), "Videos", "Nimbus", "Captions")
    os.makedirs(d, exist_ok=True)
    return d


def safe_name(name: str) -> str:
    """A sequence name as a file name on Windows and Linux; Unicode (Devanagari) stays."""
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "-", str(name or "")).strip(" .-")
    return s or "sequence"


def srt_path(name: str) -> str:
    return os.path.join(captions_dir(), safe_name(name) + ".srt")


def sidecar_path(name: str) -> str:
    return os.path.join(captions_dir(), safe_name(name) + ".json")


def read_cues(path: str) -> list[Cue]:
    with open(path, encoding="utf-8-sig", newline="") as f:
        return parse_srt(f.read())


def write_cues(path: str, cues: list[Cue]) -> str:
    """Atomic write; the file it replaces is kept once as <name>.srt.prev."""
    text = format_srt(renumber(cues))
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    if os.path.isfile(path):
        try:
            with open(path, "rb") as f, open(path + ".prev", "wb") as g:
                g.write(f.read())
        except OSError:
            pass
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(tmp, path)
    return path


def read_sidecar(name: str) -> dict:
    try:
        with open(sidecar_path(name), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def remember(name: str, kind: str, **opts) -> None:
    d = {"kind": kind}
    d.update({k: v for k, v in opts.items() if v is not None})
    try:
        with open(sidecar_path(name), "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False)
    except OSError:
        pass


def sequence_name(ctx) -> str:
    return str(ctx.timeline().get("name") or "sequence")


def load(ctx) -> tuple[str, list[Cue]]:
    path = srt_path(sequence_name(ctx))
    if not os.path.isfile(path):
        raise SkillError("this sequence has no captions yet: say 'add captions' first")
    cues = read_cues(path)
    if not cues:
        raise SkillError(f"{path} has no captions in it")
    return path, cues


def save_words(ctx, words: list[dict]) -> tuple[str, list[Cue]]:
    """Make the sequence's SRT from caption words (what 'add captions' does)."""
    from . import captions as C
    cues = [Cue(0, s, e, t) for s, e, t in C.srt_cues(words)]
    renumber(cues)
    return write_cues(srt_path(sequence_name(ctx)), cues), cues


def applied_copy(path: str, cues: list[Cue]) -> str:
    """The file Premiere imports: a copy whose name changes with the text, so Premiere never serves a stale item.
    The name is ASCII only (a Devanagari sequence name must not reach ExtendScript's File/importFiles path handling) and the
    file is UTF-8 with a BOM when it holds non-ASCII text: Premiere's SRT reader guesses the encoding and garbles Devanagari
    or rupee signs without one."""
    text = format_srt(cues)
    key = hashlib.sha1(text.encode("utf-8")).hexdigest()[:8]
    d = os.path.join(captions_dir(), ".applied")
    os.makedirs(d, exist_ok=True)
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", safe_name(os.path.splitext(os.path.basename(path))[0])).strip("-.") or "sequence"
    out = os.path.join(d, f"{PREFIX}{stem[:40]}-{key}.srt")
    if not os.path.isfile(out):
        with open(out, "w", encoding="utf-8-sig" if not text.isascii() else "utf-8", newline="\n") as f:
            f.write(text)
    return out


# ================================================================ edit operations (pure)

@dataclass
class Edit:
    cues: list[Cue]
    span: tuple[float, float]          # the time range whose pictures changed (old and new)
    said: str
    changed: list[int]


def _cue(cues: list[Cue], n) -> Cue:
    try:
        i = int(n)
    except (TypeError, ValueError):
        raise SkillError("which caption number?")
    if i < 1 or i > len(cues):
        raise SkillError(f"there is no caption {i}: this sequence has {len(cues)}")
    return cues[i - 1]


def _span(*cs: Cue) -> tuple[float, float]:
    return min(c.start for c in cs), max(c.end for c in cs)


def clone(cues: list[Cue]) -> list[Cue]:
    return [c.copy() for c in cues]


def op_set_text(cues: list[Cue], n, text: str) -> Edit:
    text = str(text or "").strip()
    if not text:
        raise SkillError("what should the caption say? (to remove it, say delete caption N)")
    out = clone(cues)
    c = _cue(out, n)
    old = c.text
    c.text = text
    return Edit(out, _span(c), f"Caption {c.n} now says “{text}” (was “{old.replace(chr(10), ' ')}”)", [c.n])


def op_replace(cues: list[Cue], old: str, new: str) -> Edit:
    old, new = str(old or "").strip(), str(new if new is not None else "").strip()
    if not old:
        raise SkillError("which word should change?")
    rx = re.compile(r"(?<!\w)" + re.escape(old) + r"(?!\w)", re.I | re.U)
    out = clone(cues)
    hit, total = [], 0
    for c in out:
        t, k = rx.subn(lambda m: new, c.text)
        if k:
            c.text, total = t, total + k
            hit.append(c)
    if not hit:
        raise SkillError(f"no caption says “{old}”")
    return Edit(out, _span(*hit), f"Changed “{old}” to “{new}” {total} time{'s' if total != 1 else ''} in "
                                   f"{len(hit)} caption{'s' if len(hit) != 1 else ''}", [c.n for c in hit])


def op_delete(cues: list[Cue], n) -> Edit:
    c = _cue(cues, n)
    out = [x.copy() for x in cues if x.n != c.n]
    renumber(out)
    return Edit(out, _span(c), f"Deleted caption {c.n} (“{c.text.replace(chr(10), ' ')}”); the ones after it moved up a number", [])


def _split_at(words: list[str], word_index: int) -> tuple[str, str]:
    return " ".join(words[:word_index]), " ".join(words[word_index:])


def op_split(cues: list[Cue], n, after_word: str | None = None, at_seconds=None) -> Edit:
    out = clone(cues)
    c = _cue(out, n)
    words = c.text.split()
    if len(words) < 2:
        raise SkillError(f"caption {c.n} is one word: nothing to split")
    if after_word:
        want = re.sub(r"[^\w]+", "", str(after_word).lower())
        idx = next((i for i, w in enumerate(words[:-1]) if re.sub(r"[^\w]+", "", w.lower()) == want), None)
        if idx is None:
            raise SkillError(f"caption {c.n} has no “{after_word}” to split after")
        k = idx + 1
    elif at_seconds is not None:
        t = float(at_seconds)
        if not (c.start < t < c.end):
            raise SkillError(f"{t:.2f}s is not inside caption {c.n} ({short_time(c.start)} to {short_time(c.end)})")
        share = (t - c.start) / max(c.end - c.start, 1e-6)
        k = min(len(words) - 1, max(1, round(share * len(words))))
    else:                                   # the word boundary nearest the middle of the text
        total = len(" ".join(words))
        best, gap = 1, 10 ** 9
        for i in range(1, len(words)):
            d = abs(len(" ".join(words[:i])) - total / 2)
            if d < gap:
                best, gap = i, d
        k = best
    left, right = _split_at(words, k)
    if at_seconds is not None and not after_word:
        mid = float(at_seconds)
    else:
        share = len(left) / max(len(left) + len(right), 1)
        mid = c.start + (c.end - c.start) * share
    a = Cue(0, c.start, round(mid, 3), left)
    b = Cue(0, round(mid, 3), c.end, right)
    i = out.index(c)
    out[i:i + 1] = [a, b]
    renumber(out)
    return Edit(out, _span(c), f"Split caption {c.n} in two: “{left}” and “{right}”", [a.n, b.n])


def op_merge(cues: list[Cue], first, second) -> Edit:
    a_n, b_n = int(first), int(second)
    if b_n < a_n:
        a_n, b_n = b_n, a_n
    if b_n != a_n + 1:
        raise SkillError(f"only neighbouring captions can be merged: {a_n} and {b_n} are not next to each other")
    out = clone(cues)
    a, b = _cue(out, a_n), _cue(out, b_n)
    span = _span(a, b)
    a.text = (a.text.rstrip() + " " + b.text.lstrip()).replace("\n", " ").strip()
    a.end = b.end
    out.remove(b)
    renumber(out)
    return Edit(out, span, f"Merged captions {a_n} and {b_n}: “{a.text}”", [a.n])


def op_shift(cues: list[Cue], seconds: float) -> Edit:
    s = float(seconds)
    if abs(s) < 0.0005:
        raise SkillError("shift by how much?")
    out = clone(cues)
    first = _span(*out)
    kept = []
    for c in out:
        c.start, c.end = round(c.start + s, 3), round(c.end + s, 3)
        if c.end <= 0:
            continue
        c.start = max(0.0, c.start)
        kept.append(c)
    dropped = len(out) - len(kept)
    renumber(kept)
    span = (min(first[0], first[0] + s), max(first[1], first[1] + s))
    word = "later" if s > 0 else "earlier"
    return Edit(kept, (max(0.0, span[0]), span[1]), f"Moved all {len(kept)} captions {abs(s):g} s {word}"
                + (f" ({dropped} fell before the start and were dropped)" if dropped else ""), [c.n for c in kept])


def next_after(cues: list[Cue], seconds: float) -> Cue:
    for c in cues:
        if c.start > seconds + 0.02:
            return c
    raise SkillError("there are no more captions after the playhead")


def describe(c: Cue, total: int) -> str:
    return f"Caption {c.n} of {total} ({short_time(c.start)} to {short_time(c.end)}): “{c.text.replace(chr(10), ' / ')}”"


# ================================================================ applying to Premiere

def _cap(key):
    try:
        from . import capabilities
        return capabilities.get(key)
    except Exception:  # noqa: BLE001  (module not there yet, or the table is unreadable)
        return None


def _report(key, rung, ok) -> None:
    try:
        from . import capabilities
        capabilities.report(key, rung, ok)
    except Exception:  # noqa: BLE001
        pass


def _native_missing(msg: str) -> bool:
    m = str(msg).lower()
    return "cannot create caption" in m or "createcaptiontrack" in m or "no caption track api" in m


def apply_native(ctx, path: str, cues: list[Cue], label: str) -> dict | None:
    """Replace the Nimbus caption track with one built from the SRT. None when this Premiere cannot (use overlays)."""
    if _cap("caption_track") is False:
        return None
    copy = applied_copy(path, cues)
    try:
        with ctx.group(label):
            res = ctx.change("nimbusCaptionsApplySrt",
                             {"srtPath": copy, "startSeconds": 0, "format": "subtitle", "replace": True},
                             undo_steps=lambda r: int(r.get("undoSteps", 1)) if isinstance(r, dict) else 1, timeout=90)
    except SkillError as e:
        if _native_missing(str(e)):
            _report("caption_track", "native", False)
            return None
        raise
    _report("caption_track", "native", bool(res.get("verified")))
    remember(sequence_name(ctx), "native")
    return res


def _native_text(res: dict, cue_count: int) -> str:
    if res.get("verified"):
        msg = f"the caption track in Premiere is rebuilt from the file ({cue_count} captions"
        msg += f", {res['cues']} in the track)" if res.get("cues", -1) >= 0 else ")"
        if res.get("staleLeft", 0):
            msg += (f"; {res['staleLeft']} older Nimbus caption track{'s' if res['staleLeft'] != 1 else ''} could not be removed "
                    "by script: delete the old track in Premiere so they do not double up")
        elif res.get("tracksBefore", 0) > 0 and not res.get("replaced", 0):
            msg += (f"; the earlier caption track is still there (a script cannot delete caption tracks): delete or mute it in "
                    f"Premiere, or the old text shows under the fixed one")
        return msg
    return ("sent to Premiere as a caption track, but Premiere would not confirm it (it could not count caption tracks): "
            "check the timeline")


def cue_words(c: Cue) -> list[dict]:
    """A cue's words with the cue's time shared out by length (an SRT has no word times)."""
    parts = c.text.split()
    if not parts:
        return []
    total = sum(len(p) for p in parts) or 1
    t, out = c.start, []
    for p in parts:
        d = (c.end - c.start) * len(p) / total
        out.append({"w": p, "s": round(t, 4), "e": round(t + d, 4)})
        t += d
    return out


def regen_overlays(ctx, cues: list[Cue], span: tuple[float, float], label: str) -> str:
    """Draw again only the overlay files that touch span (widened to whole files), then put them back."""
    import video

    from . import captions as C
    tl = ctx.timeline(fresh=True)
    found = C.overlays_in_range(tl, span[0], span[1])
    a, b = (min(c["start"] for c in found), max(c["end"] for c in found)) if found else span
    seg = [c for c in cues if c.end > a + 1e-6 and c.start < b - 1e-6]
    opts = read_sidecar(sequence_name(ctx))
    style = opts.get("style") if opts.get("style") in C.STYLES else "yellow"
    mode = "word" if opts.get("mode") == "word" else "phrase"
    width, height = C._seq_size(tl)
    vertical = height > width
    mw = int(opts.get("max_words") or (1 if mode == "word" else (3 if vertical else 4)))
    words = [w for c in seg for w in cue_words(c)]
    files, chunks = [], []
    if words:
        phrases = C.group_words(words, max_words=max(1, mw), max_chars=22 if vertical else 32)
        px = C.font_size(width, height, style, mode, float(opts.get("size") or 1.0))
        pos = C.choose_position(width, height, opts.get("position") or "bottom", opts.get("face"),
                                lines=1 if mode == "word" else 2, size_px=px)
        chunks = C.chunk_phrases(phrases, ctx.fps)
        for ch in chunks:       # the hold after the last word must not run into the overlay that was left alone
            ch["end"] = round(min(ch["end"], max(b, ch["start"] + 1.0 / (ctx.fps or 30.0))), 5)
        for i, ch in enumerate(chunks, 1):
            ctx.progress(f"Drawing caption {i} of {len(chunks)}…")
            ass = C.build_ass(ch["phrases"], width, height, style, mode, opts.get("caps"), opts.get("font") or "",
                              float(opts.get("size") or 1.0), C.parse_keywords(opts.get("keywords")),
                              bool(opts.get("auto_keywords")), pos, offset=ch["start"])
            try:
                path = C.render_overlay(ass, width, height, ctx.fps, round(ch["end"] - ch["start"], 5), style,
                                        opts.get("font") or "", ctx.progress, ctx.stopped)
            except video.VideoError as e:
                raise SkillError(str(e))
            files.append({"path": path, "start": ch["start"], "end": ch["end"]})
    if not found and not files:
        return "no overlay on the timeline needed to change"
    spans = [t["index"] for t in tl["tracks"]["video"] for c in t["clips"]
             if not C._is_ours(c) and c["start"] < b and c["end"] > a]
    track_from = (max(spans) + 1) if spans else 0
    with ctx.group(label):
        if found:
            r = ctx.change("nimbusCaptionsRemove", {"remove": True, "fromSec": a, "toSec": b}, undo_steps=max(1, len(found)))
            if int(r.get("removed", 0)) < len(found):
                raise SkillError(f"could not remove the old overlays ({r.get('removed', 0)} of {len(found)}); nothing new was added")
        if files:
            res = ctx.change("nimbusCaptionsPlace", {"itemsJson": json.dumps(files), "binName": C.BIN, "trackFrom": track_from},
                             undo_steps=len(files) + 1, timeout=120)
            if not res.get("verified"):
                raise SkillError(f"only {res.get('verifiedCount', 0)} of {len(files)} redrawn caption overlays landed on the timeline")
    return (f"redrew {len(files)} caption overlay{'s' if len(files) != 1 else ''} "
            f"({short_time(a)} to {short_time(b)}); the rest were left alone")


def _has_overlays(ctx, span) -> bool:
    from . import captions as C
    return bool(C.overlays_in_range(ctx.timeline(), span[0], span[1]))


def apply(ctx, path: str, cues: list[Cue], span: tuple[float, float], label: str) -> str:
    """Re-apply the SRT to Premiere in one go. Returns the plain sentence about what Premiere now has."""
    kind = read_sidecar(sequence_name(ctx)).get("kind")          # None: nothing remembered, look at the timeline
    if kind == "overlay" or (kind is None and _has_overlays(ctx, span)):
        return regen_overlays(ctx, cues, span, label)
    res = apply_native(ctx, path, cues, label)
    if res is not None:
        return _native_text(res, len(cues))
    if _has_overlays(ctx, span) or kind == "overlay":
        return regen_overlays(ctx, cues, span, label)
    return (f"Premiere cannot build caption tracks from a script here, so import the file yourself (File > Import): {path}")


# ================================================================ handlers

def _edit(ctx, label: str, op) -> str:
    path, cues = load(ctx)
    e = op(cues)
    write_cues(path, e.cues)
    cur = _CURSOR
    cur[path] = e.changed[0] if e.changed else cur.get(path, 0)
    done = apply(ctx, path, e.cues, e.span, label)
    return f"{e.said}. File: {path}; {done}."


_CURSOR: dict[str, int] = {}


def fix_caption(ctx, n, text) -> str:
    return _edit(ctx, f"Fix caption {n}", lambda cues: op_set_text(cues, n, text))


def change_word(ctx, old, new) -> str:
    return _edit(ctx, "Change caption word", lambda cues: op_replace(cues, old, new))


def delete_caption(ctx, n) -> str:
    return _edit(ctx, f"Delete caption {n}", lambda cues: op_delete(cues, n))


def split_caption(ctx, n, after_word=None, at_seconds=None) -> str:
    return _edit(ctx, f"Split caption {n}", lambda cues: op_split(cues, n, after_word, at_seconds))


def merge_captions(ctx, a, b) -> str:
    return _edit(ctx, f"Merge captions {a} and {b}", lambda cues: op_merge(cues, a, b))


def shift_captions(ctx, seconds) -> str:
    return _edit(ctx, "Shift captions", lambda cues: op_shift(cues, seconds))


def show_caption(ctx, n) -> str:
    path, cues = load(ctx)
    c = _cue(cues, n)
    _CURSOR[path] = c.n
    ctx.pp("setPlayheadPosition", {"seconds": c.start})
    return describe(c, len(cues)) + ". The playhead is on it."


def next_caption(ctx) -> str:
    path, cues = load(ctx)
    c = next_after(cues, ctx.playhead())
    _CURSOR[path] = c.n
    ctx.pp("setPlayheadPosition", {"seconds": c.start})
    return describe(c, len(cues)) + ". The playhead is on it."


def reimport_captions(ctx) -> str:
    path, cues = load(ctx)
    done = apply(ctx, path, cues, _span(*cues), "Reimport captions")
    return f"Read {len(cues)} captions from {path}; {done}."


def export_current(ctx, out_path=None) -> str | None:
    """Copy the sequence's SRT to out_path (or Videos/Nimbus/Exports). None when the sequence has no saved captions."""
    p = srt_path(sequence_name(ctx))
    if not os.path.isfile(p):
        return None
    cues = read_cues(p)
    if out_path:
        out = os.path.abspath(os.path.expanduser(str(out_path)))
        if os.path.isdir(out):
            out = os.path.join(out, os.path.basename(p))
        if not out.lower().endswith(".srt"):
            out += ".srt"
        if os.path.exists(out):
            raise SkillError(f"{out} already exists; pick another name")
        os.makedirs(os.path.dirname(out), exist_ok=True)
    else:
        out = p
    if out != p:
        with open(out, "x", encoding="utf-8", newline="\n") as f:
            f.write(format_srt(cues))
    return f"Saved {len(cues)} caption{'s' if len(cues) != 1 else ''} to {out}."


# ---- burned captions at export time

def ff_filter_path(path: str) -> str:
    """A file path inside an ffmpeg filter argument (subtitles=...): forward slashes, drive colon and quotes escaped."""
    p = str(path).replace("\\", "/")
    for ch in (":", "'", "[", "]", ",", ";"):
        p = p.replace(ch, "\\" + ch)
    return p


def burn_args(video_in: str, srt: str, out: str, style: str = "") -> list[str]:
    """ffmpeg command that draws the SRT on the video (audio copied)."""
    force = style or "FontName=Arial,FontSize=22,PrimaryColour=&H00FFFFFF&,OutlineColour=&H00000000&,BorderStyle=1,Outline=2,Shadow=0,MarginV=40"
    return ["-hide_banner", "-nostdin", "-y", "-i", video_in, "-vf", f"subtitles=filename='{ff_filter_path(srt)}':force_style='{force}'",
            "-map", "0:v:0", "-map", "0:a?", "-c:a", "copy", out]


def _burn_style(srt: str, video) -> str:
    """force_style for the SRT: Arial has no Devanagari glyphs, so Devanagari captions get a font that does."""
    try:
        with open(srt, encoding="utf-8-sig") as f:
            dev = any("ऀ" <= ch <= "ॿ" for ch in f.read())
    except OSError:
        return ""
    if not dev:
        return ""
    font = "Nirmala UI" if getattr(video, "WIN", False) else "Noto Sans Devanagari"
    return (f"FontName={font},FontSize=22,PrimaryColour=&H00FFFFFF&,OutlineColour=&H00000000&,BorderStyle=1,Outline=2,"
            "Shadow=0,MarginV=40")


def burn_into(video_path: str, srt: str, ctx=None) -> str:
    """Draw the SRT on a finished export. The SRT is copied to a plain temp name first: sequence names can hold quotes,
    brackets or Devanagari that are painful inside an ffmpeg filter argument."""
    import shutil
    import tempfile

    import video
    base, ext = os.path.splitext(video_path)
    out = f"{base} (burned captions){ext or '.mp4'}"
    n = 2
    while os.path.exists(out):
        out = f"{base} (burned captions {n}){ext or '.mp4'}"
        n += 1
    with tempfile.TemporaryDirectory(prefix="nimbus-burn-") as d:
        plain = os.path.join(d, "captions.srt")
        shutil.copyfile(srt, plain)
        args = [video.ffmpeg_path()] + burn_args(video_path, plain, out, _burn_style(plain, video))
        try:
            r = video._run(args, timeout=4 * 3600, stopped=getattr(ctx, "stopped", None))
        except video.VideoError as e:
            raise SkillError(str(e))
    if r.returncode != 0 or not os.path.isfile(out):
        tail = (r.stderr or "").strip().splitlines()
        raise SkillError("could not draw the captions on the export: " + (tail[-1] if tail else f"ffmpeg exit {r.returncode}"))
    return out


def export_burned(ctx, preset="youtube_1080") -> str:
    """Export the sequence the usual way (Premiere, direct, so we know the file is finished), then draw the SRT on it."""
    from . import export as E
    path, cues = load(ctx)
    before = len(E.JOBS)
    msg = E.run_export(ctx, preset, mode="direct", wait=True)
    job = next((j for j in reversed(E.JOBS[before:]) if j.get("path")), None)
    if not job or not os.path.isfile(job["path"]):
        raise SkillError("the export finished but its file could not be found to draw captions on: " + msg)
    ctx.progress("Drawing the captions on the export…")
    out = burn_into(job["path"], path, ctx)
    return f"{msg} Burned the {len(cues)} captions in: {out}"


# ================================================================ instant commands

def _orig(ctx, captured: str) -> str:
    """The user's own capitals for text the command matcher lower-cased."""
    cap = str(captured or "").strip()
    src = str(getattr(ctx, "text", "") or "")
    i = src.lower().find(cap.lower())
    return src[i:i + len(cap)] if i >= 0 and cap else cap


_Q = r"[\"“”'‘’]?"
_CAP = r"(?:caption|subtitle)s?"
_ALLCAPS = r"(?:the |all the |all |my )?(?:captions|subtitles)"
_DIR_LATER = {"later", "late", "forward", "forwards", "delay", "after"}
_DIR_EARLIER = {"earlier", "early", "back", "backward", "backwards", "before"}


def _amount(amt: str, unit: str | None) -> float:
    a = (amt or "").strip().lower()
    table = {"half a": 0.5, "a half": 0.5, "quarter of a": 0.25, "a quarter of a": 0.25}
    v = table.get(a, num(a))
    if v is None:
        raise SkillError(f"I could not read “{amt}” as an amount of time")
    u = (unit or "seconds").lower()
    if u.startswith(("ms", "milli")):
        return v / 1000.0
    return v


def _frames_to_seconds(ctx, v: float, unit: str | None) -> float:
    if unit and unit.lower().startswith("frame"):
        return v * (1.0 / ctx.fps)
    return v


@command("srtloop_fix",
         rf"(?:fix|change|correct|edit|set|rewrite|make) {_CAP} (?P<n>\d+) (?:to say|to read|to be|to|say|so it says) {_Q}(?P<text>.+?){_Q}",
         examples=["fix caption 14 to say Shopify", "change caption 3 to read hello there", "fix subtitle 7 to say haan toh aaj"])
def srtloop_fix_cmd(ctx, n, text):
    return fix_caption(ctx, int(n), _orig(ctx, text))


@command("srtloop_replace",
         rf"(?:change|replace|swap|correct) {_Q}(?P<old>.+?){_Q} (?:to|with|by|into) {_Q}(?P<new>.+?){_Q} (?:in|across|throughout) {_ALLCAPS}",
         rf"(?:change|replace|swap|correct) {_Q}(?P<old>.+?){_Q} (?:to|with|by|into) {_Q}(?P<new>.+?){_Q} everywhere in {_ALLCAPS}",
         examples=["change shopyfy to Shopify in the captions", "replace kya to kyaa in all the captions"])
def srtloop_replace_cmd(ctx, old, new):
    return change_word(ctx, _orig(ctx, old), _orig(ctx, new))


@command("srtloop_show",
         rf"(?:show|read|go to|jump to|find|open) {_CAP} (?P<n>\d+)",
         examples=["show caption 14", "go to caption 3", "jump to subtitle 20"])
def srtloop_show_cmd(ctx, n):
    return show_caption(ctx, int(n))


@command("srtloop_next",
         r"(?:next|the next|go to the next|jump to the next|show the next|show next) (?:caption|subtitle)",
         examples=["next caption", "go to the next subtitle"])
def srtloop_next_cmd(ctx):
    return next_caption(ctx)


@command("srtloop_delete",
         rf"(?:delete|remove|drop|cut|kill) {_CAP} (?P<n>\d+)",
         examples=["delete caption 14", "remove subtitle 2"])
def srtloop_delete_cmd(ctx, n):
    return delete_caption(ctx, int(n))


@command("srtloop_split",
         rf"split {_CAP} (?P<n>\d+)(?: (?:after|at) (?:the word )?{_Q}(?P<after>[^\s\"“”]+){_Q})?",
         examples=["split caption 14", "split caption 3 after hello"])
def srtloop_split_cmd(ctx, n, after=None):
    return split_caption(ctx, int(n), _orig(ctx, after) if after else None)


@command("srtloop_merge",
         rf"(?:merge|join|combine) {_CAP} (?P<a>\d+) (?:and|with|\+|&|to) (?:{_CAP} )?(?P<b>\d+)",
         examples=["merge caption 14 and 15", "join captions 3 and 4"])
def srtloop_merge_cmd(ctx, a, b):
    return merge_captions(ctx, int(a), int(b))


@command("srtloop_shift",
         rf"(?:shift|move|nudge|push|offset|delay) {_ALLCAPS}(?: (?P<d1>later|earlier|forward|forwards|back|backward|backwards))? "
         rf"by (?P<amt>half a|quarter of a|{{num}}|\d+(?:\.\d+)?) ?(?P<unit>milliseconds?|ms|seconds?|secs?|s|frames?)?(?: (?P<d2>later|earlier|forward|forwards|back|backward|backwards))?",
         examples=["shift captions by half a second", "move the captions earlier by 0.2 seconds", "push all the captions by 250 ms"])
def srtloop_shift_cmd(ctx, amt, unit=None, d1=None, d2=None):
    secs = _frames_to_seconds(ctx, _amount(amt, unit), unit)
    word = (d1 or d2 or "later").lower()
    return shift_captions(ctx, -secs if word in _DIR_EARLIER else secs)


@command("srtloop_reimport",
         r"(?:re-?import|reload|refresh|re-?apply|rebuild) (?:the |my )?(?:captions|subtitles)(?: (?:from|from the) (?:the )?(?:file|srt))?",
         examples=["reimport captions", "reload the subtitles from the file"])
def srtloop_reimport_cmd(ctx):
    return reimport_captions(ctx)


@command("srtloop_export_burned",
         r"export (?:this |it |the sequence )?(?:with|including|and burn in|and burn) (?:the )?(?:burned|burnt|burned-in|burnt-in|burned in|burnt in|hard|open|baked)[ -]?(?:in )?(?:captions|subtitles)",
         r"export (?:this |it )?(?:with )?(?:captions|subtitles) (?:burned|burnt|baked) in",
         examples=["export with burned captions", "export with burnt-in subtitles"])
def srtloop_export_burned_cmd(ctx):
    return export_burned(ctx)


# ================================================================ tools the AI can call

@tool("captions_srt_edit",
      "Edit the sequence's captions as text and re-apply them in one call (no re-render for a typo): the SRT beside "
      "the project is rewritten and Premiere's caption track is rebuilt from it (burned overlays: only the touched ones are redrawn).",
      {"action": "fix | replace | show | next | delete | split | merge | shift | reimport | export",
       "n": "caption number (fix, show, delete, split; first one for merge)", "text": "fix: the new caption text",
       "old": "replace: word or phrase to find", "new": "replace: what to put instead",
       "with_n": "merge: the neighbouring caption number", "after_word": "split: split after this word (default: the middle)",
       "at_seconds": "split: split at this time on the timeline", "seconds": "shift: seconds to move all captions (negative = earlier)",
       "path": "export: where to save the .srt (default: the Captions folder)"},
      keywords=["fix caption", "typo", "subtitle text", "edit subtitles", "srt", "merge captions", "split caption", "shift captions", "reimport"])
def srtloop_tool(ctx, action="show", n=None, text=None, old=None, new=None, with_n=None, after_word=None, at_seconds=None,
                 seconds=None, path=None):
    a = str(action or "").strip().lower()
    if a in ("fix", "set", "edit", "text"):
        return fix_caption(ctx, n, text)
    if a in ("replace", "change", "swap"):
        return change_word(ctx, old, new)
    if a == "show":
        return show_caption(ctx, n)
    if a == "next":
        return next_caption(ctx)
    if a == "delete":
        return delete_caption(ctx, n)
    if a == "split":
        return split_caption(ctx, n, after_word, at_seconds)
    if a == "merge":
        return merge_captions(ctx, n, with_n if with_n is not None else int(n) + 1)
    if a == "shift":
        if seconds is None:
            raise SkillError("shift by how many seconds?")
        return shift_captions(ctx, float(seconds))
    if a in ("reimport", "reload", "apply"):
        return reimport_captions(ctx)
    if a == "export":
        r = export_current(ctx, path)
        if r is None:
            raise SkillError("this sequence has no captions yet: say 'add captions' first")
        return r
    raise SkillError(f"action {action!r} is not one of fix, replace, show, next, delete, split, merge, shift, reimport, export")


@tool("captions_export_burned", "Export the sequence and draw the captions onto the exported file (burn-in at export time).",
      {"preset": "export preset, e.g. youtube_1080, youtube_4k, vertical (default youtube_1080)"},
      keywords=["burned captions", "burn in", "hardcode subtitles", "export with captions"])
def srtloop_export_burned_tool(ctx, preset="youtube_1080"):
    return export_burned(ctx, preset or "youtube_1080")
