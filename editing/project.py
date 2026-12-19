"""Project organisation: auto-organise bins, find unused media, batch rename, label colours, find media by name,
relink offline media by searching folders, find duplicates, "where is this clip used".

Design
- One scan (nimbusProjectScan in host/nimbus/project.jsx) returns every project item with its bin, media path,
  offline flag, label, usage in sequences (and file size/date when asked). All planning is plain Python below
  (pure, unit-tested without Premiere); the plan is applied in ONE call (nimbusProjectApply) and read back.
- Nothing here deletes media or clips. "Unused" and "duplicate" items are moved to a bin and/or labelled, so the
  editor stays in control. Only empty bins can be deleted, and only after a yes when there are many.
- Items are addressed by nodeId, never by name or path, so repeated names are safe.
"""
from __future__ import annotations

import datetime as _dt
import json
import re

from .core import NeedsApproval, SkillError, command, tool

# ================================================================ constants

APPROVE_MOVES = 40         # moving more items than this asks first
APPROVE_RENAMES = 20       # renaming more items than this asks first
APPROVE_BINS = 5           # deleting more empty bins than this asks first
CHUNK = 300                # operations per bridge call

VIDEO_EXT = {"mp4", "mov", "mxf", "avi", "mkv", "m4v", "mts", "m2ts", "mpg", "mpeg", "wmv", "webm", "r3d", "braw",
             "ari", "arx", "flv", "3gp", "ts", "vob", "dng", "cine", "mp4v", "prores"}
AUDIO_EXT = {"wav", "mp3", "aac", "aif", "aiff", "m4a", "flac", "ogg", "opus", "wma", "bwf", "ac3", "caf"}
IMAGE_EXT = {"jpg", "jpeg", "png", "tif", "tiff", "bmp", "gif", "heic", "heif", "webp", "tga", "exr", "dpx", "cr2",
             "cr3", "nef", "arw", "raf"}
GRAPHIC_EXT = {"psd", "ai", "eps", "svg", "mogrt", "aep", "aepx", "prtl", "pdf", "indd", "lottie"}
TYPE_BINS = {"video": "Video", "audio": "Audio", "image": "Images", "graphic": "Graphics", "sequence": "Sequences",
             "other": "Other"}

# Premiere's 16 default label colours (index = what setColorLabel takes), plus everyday colour words.
LABELS = ["Violet", "Iris", "Caribbean", "Lavender", "Cerulean", "Forest", "Rose", "Mango", "Purple", "Blue", "Teal",
          "Magenta", "Tan", "Green", "Brown", "Yellow"]
LABEL_ALIASES = {"red": "Rose", "pink": "Magenta", "orange": "Mango", "gold": "Mango", "cyan": "Caribbean",
                 "aqua": "Caribbean", "turquoise": "Teal", "navy": "Cerulean", "dark green": "Forest",
                 "lime": "Green", "beige": "Tan", "lilac": "Lavender", "indigo": "Iris"}
COLOR_WORDS = sorted({n.lower() for n in LABELS} | set(LABEL_ALIASES), key=lambda s: -len(s))
COLOR_RX = "|".join(re.escape(c) for c in COLOR_WORDS)


# ================================================================ pure helpers

def split_path(p) -> list[str]:
    return [x for x in str(p or "").replace("\\", "/").split("/") if x]


def basename(p) -> str:
    parts = split_path(p)
    return parts[-1] if parts else ""


def dirname(p) -> str:
    s = str(p or "").replace("\\", "/").rstrip("/")
    i = s.rfind("/")
    return s[:i] if i > 0 else ("/" if i == 0 else "")


def ext_of(name: str) -> str:
    m = re.search(r"\.([A-Za-z0-9]{1,6})$", name or "")
    return m.group(1).lower() if m else ""


def stem_of(name: str) -> str:
    return re.sub(r"\.[A-Za-z0-9]{1,6}$", "", name or "")


def media_type(item: dict) -> str:
    """bin | sequence | video | audio | image | graphic | other (titles, mattes, generated items)."""
    if item.get("isBin"):
        return "bin"
    if item.get("isSequence"):
        return "sequence"
    path = item.get("mediaPath") or ""
    if not path:
        return "graphic" if not item.get("offline") else "other"
    e = ext_of(basename(path))
    if e in VIDEO_EXT:
        return "video"
    if e in AUDIO_EXT:
        return "audio"
    if e in IMAGE_EXT:
        return "image"
    if e in GRAPHIC_EXT:
        return "graphic"
    return "other"


def clean_bin_name(s: str) -> str:
    return re.sub(r"\s+", " ", str(s).replace("/", "-").replace("\\", "-")).strip()


def join_names(names: list[str], limit: int = 4) -> str:
    names = [str(n) for n in names]
    if len(names) <= limit:
        return ", ".join(names[:-1]) + (" and " if len(names) > 1 else "") + names[-1] if names else ""
    return ", ".join(names[:limit]) + f" and {len(names) - limit} more"


def plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


def fmt_time(t: float) -> str:
    t = max(0.0, float(t))
    m, s = divmod(t, 60)
    if m >= 60:
        h, m = divmod(m, 60)
        return f"{int(h)}:{int(m):02d}:{int(s):02d}"
    return f"{int(m)}:{s:04.1f}" if s % 1 else f"{int(m)}:{int(s):02d}"


def real_items(items: list[dict]) -> list[dict]:
    """Everything that is not a bin."""
    return [i for i in items if not i.get("isBin")]


def bin_paths(items: list[dict]) -> list[str]:
    return [(i["bin"] + "/" if i.get("bin") else "") + i["name"] for i in items if i.get("isBin")]


def resolve_bin(path: str, existing: list[str]) -> str:
    """Spell a bin path the way an existing bin is spelled (Video vs video), part by part."""
    lower = {p.lower(): p for p in existing}
    out: list[str] = []
    for part in [clean_bin_name(x) for x in path.split("/") if x.strip()]:
        want = "/".join(out + [part])
        out.append(split_path(lower[want.lower()])[-1] if want.lower() in lower else part)
    return "/".join(out)


# ---------------------------------------------------------------- organise

def norm_by(by) -> tuple[str, str]:
    """('type'|'date'|'type_date', granularity) from what a person says."""
    s = str(by or "type").strip().lower().replace("-", " ").replace("_", " ")
    gran = "day" if "day" in s else "year" if "year" in s else "month"
    if ("type" in s or "media" in s) and ("date" in s or "month" in s or "day" in s or "year" in s):
        return "type_date", gran
    if any(w in s for w in ("date", "month", "day", "year", "time")):
        return "date", gran
    if s in ("type", "kind", "media type", "format", ""):
        return "type", gran
    raise SkillError(f"I can organise by type, date, or type and date, not {by!r}")


def date_bin(modified, gran: str) -> str:
    if not modified:
        return "Undated"
    d = _dt.datetime.fromtimestamp(float(modified) / 1000.0)
    return {"year": f"{d:%Y}", "day": f"{d:%Y-%m-%d}"}.get(gran, f"{d:%Y-%m}")


def target_bin(item: dict, by: str, gran: str) -> str:
    t = media_type(item)
    if t == "sequence":
        return TYPE_BINS["sequence"]
    if by == "type":
        return TYPE_BINS[t]
    if by == "date":
        return date_bin(item.get("modified"), gran)
    return TYPE_BINS[t] + "/" + date_bin(item.get("modified"), gran)


def plan_organize(items: list[dict], by: str = "type", scope: str = "loose", gran: str = "month") -> list[dict]:
    """Moves [{id, name, frm, to}] that put items in bins by type and/or date. scope 'loose' only touches items
    sitting at the top level of the project panel; 'all' re-files everything. Items already right stay put."""
    existing = bin_paths(items)
    moves = []
    for it in real_items(items):
        if scope != "all" and it.get("bin"):
            continue
        to = resolve_bin(target_bin(it, by, gran), existing)
        if it.get("bin", "") != to:
            moves.append({"id": it["id"], "name": it["name"], "frm": it.get("bin", ""), "to": to})
    return moves


# ---------------------------------------------------------------- finding

def find_unused(items: list[dict], skip_bin: str | None = None) -> list[dict]:
    """Media in no sequence. Sequences themselves are never called unused; items already in skip_bin are left out."""
    out = []
    for it in real_items(items):
        if it.get("isSequence") or it.get("uses", 0) > 0:
            continue
        if skip_bin and (it.get("bin", "").lower() + "/").startswith(skip_bin.lower() + "/"):
            continue
        out.append(it)
    return out


def _norm_path(p: str) -> str:
    return "/".join(split_path(p)).lower()


def find_duplicates(items: list[dict]) -> list[dict]:
    """Groups of items that are the same media: kind 'same file' (one file imported more than once) or 'copy'
    (same name and size in different folders). Each group: {kind, key, items, keep} where keep is the one to
    keep (the most used, then the first)."""
    by_path: dict[str, list[dict]] = {}
    for it in real_items(items):
        if it.get("mediaPath") and not it.get("isSequence"):
            by_path.setdefault(_norm_path(it["mediaPath"]), []).append(it)
    groups = []
    for key, rows in by_path.items():
        if len(rows) > 1:
            groups.append({"kind": "same file", "key": key, "items": rows})
    by_copy: dict[tuple, list[dict]] = {}
    for key, rows in by_path.items():
        if rows[0].get("size"):
            by_copy.setdefault((basename(rows[0]["mediaPath"]).lower(), rows[0]["size"]), []).extend(rows)
    for (nm, size), rows in by_copy.items():
        if len({_norm_path(r["mediaPath"]) for r in rows}) > 1:
            groups.append({"kind": "copy", "key": f"{nm} ({size} bytes)", "items": rows})
    for g in groups:
        order = sorted(range(len(g["items"])), key=lambda i: (-g["items"][i].get("uses", 0), i))
        g["keep"] = g["items"][order[0]]
    groups.sort(key=lambda g: (g["kind"] != "same file", g["key"]))
    return groups


def _tokens(s: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9]+", str(s).lower()) if t]


def match_name(items: list[dict], query: str, limit: int = 8, include_bins: bool = True) -> list[tuple[int, dict]]:
    """Items whose name (or folder, or file path) fits the words of the query, best first: [(score, item)]."""
    q = _tokens(query)
    if not q:
        return []
    qs = " ".join(q)
    out = []
    for it in items:
        if it.get("isBin") and not include_bins:
            continue
        name_t = _tokens(stem_of(it["name"]))
        name_s = " ".join(name_t)
        path_s = " ".join(_tokens((it.get("bin") or "") + " " + (it.get("mediaPath") or "")))
        score = 0
        if name_s == qs:
            score = 100
        elif name_s.startswith(qs):
            score = 85
        elif all(t in name_s for t in q):
            score = 65 + min(10, 3 * len(q))
        elif all(t in name_s or t in path_s for t in q):
            score = 40
        elif len(q) > 1 and sum(t in name_s for t in q) * 2 > len(q):
            score = 20
        if score:
            out.append((score, it))
    out.sort(key=lambda x: (-x[0], len(x[1]["name"])))
    return out[:limit]


def summarize_uses(used_at: list[dict], max_places: int = 4) -> str:
    """'Main: V1 0:12-0:20, V2 1:05-1:09; Teaser: V1 0:03-0:06' (video clips; audio only when there is no video)."""
    video = [u for u in used_at if u.get("kind") == "video"]
    rows = video or used_at
    by_seq: dict[str, list[dict]] = {}
    for u in rows:
        by_seq.setdefault(u["seq"], []).append(u)
    parts = []
    for seq, us in by_seq.items():
        us = sorted(us, key=lambda u: u["start"])
        places = [f"{'V' if u['kind'] == 'video' else 'A'}{u['track']} {fmt_time(u['start'])}-{fmt_time(u['end'])}"
                  for u in us[:max_places]]
        more = f" +{len(us) - max_places} more" if len(us) > max_places else ""
        parts.append(f"{seq}: " + ", ".join(places) + more)
    return "; ".join(parts)


# ---------------------------------------------------------------- selecting what to act on

def select_items(items: list[dict], selection: list[str], timeline_ids: list[str], target: str | None = None,
                 query: str | None = None, bin: str | None = None, kind: str | None = None) -> list[dict]:
    """The items an action applies to. Default target is what the user has selected (Project panel, else the
    timeline); giving a query/bin/kind without a target means 'everything that matches'."""
    pool = real_items(items)
    target = (target or ("all" if (query or bin or kind) else "selected")).strip().lower()
    if target in ("selected", "selection", "this", "these"):
        known = {p["id"] for p in pool}
        ids = [i for i in selection if i in known] or [i for i in timeline_ids if i in known]
        if not ids:
            raise SkillError("select items in the Project panel or a clip in the timeline first")
        want = set(ids)
        rows = [p for p in pool if p["id"] in want]
    elif target == "unused":
        rows = find_unused(items)
    elif target == "offline":
        rows = [p for p in pool if p.get("offline")]
    elif target == "all":
        rows = pool
    elif target == "bin":
        rows = pool
        if not bin:
            raise SkillError("which bin?")
    else:
        raise SkillError(f"I don't know what {target!r} refers to: use selected, unused, offline, all or a bin")
    if bin:
        b = clean_bin_name(bin).lower().strip("/")
        rows = [r for r in rows if (r.get("bin", "").lower() == b or r.get("bin", "").lower().startswith(b + "/"))]
    if kind:
        k = _kind(kind)
        rows = [r for r in rows if media_type(r) == k]
    if query:
        hits = {id(it) for _, it in match_name(rows, query, limit=10 ** 6, include_bins=False)}
        rows = [r for r in rows if id(r) in hits]
    return rows


def _kind(kind: str) -> str:
    k = str(kind).strip().lower()
    k = {"videos": "video", "clips": "video", "footage": "video", "images": "image", "pictures": "image",
         "photos": "image", "stills": "image", "graphics": "graphic", "sequences": "sequence", "music": "audio",
         "sound": "audio", "audio files": "audio"}.get(k, k)
    if k not in TYPE_BINS:
        raise SkillError(f"unknown media type {kind!r}: use video, audio, image, graphic or sequence")
    return k


def label_index(color) -> int:
    """'green', 'Rose', 'red', 13, '13' -> label index 0-15."""
    if isinstance(color, (int, float)) or str(color).strip().isdigit():
        i = int(color)
        if 0 <= i < 16:
            return i
        raise SkillError("label colours are numbered 0 to 15")
    s = str(color or "").strip().lower()
    s = LABEL_ALIASES.get(s, s).lower()
    for i, n in enumerate(LABELS):
        if n.lower() == s:
            return i
    raise SkillError(f"unknown label colour {color!r}: try {', '.join(LABELS)} (or red, orange, pink)")


# ---------------------------------------------------------------- rename

MODES = ("prefix", "suffix", "replace", "number", "clean", "upper", "lower", "title", "strip_ext")


def _number_text(pattern: str, n: int, pad: int) -> str:
    def sub(m):
        width = int(m.group(1)) if m.group(1) else pad
        return str(n).zfill(width)
    return re.sub(r"\{n(?::(\d+))?\}", sub, pattern)


def rename_one(name: str, mode: str, text: str = "", find: str = "", replace: str = "") -> str:
    m = re.search(r"\.[A-Za-z0-9]{1,6}$", name)
    stem, ext = (name[:m.start()], m.group(0)) if m else (name, "")
    if mode == "prefix":
        return text + name
    if mode == "suffix":
        return stem + text + ext
    if mode == "replace":
        if not find:
            raise SkillError("what should I replace?")
        return re.sub(re.escape(find), lambda _: replace, name, flags=re.I)
    if mode == "clean":
        s = re.sub(r"[_\.]+", " ", stem)
        s = re.sub(r"\s+", " ", s).strip(" -")
        return (s or stem) + ext
    if mode == "upper":
        return stem.upper() + ext
    if mode == "lower":
        return stem.lower() + ext
    if mode == "title":
        return " ".join(w[:1].upper() + w[1:].lower() for w in stem.split(" ")) + ext
    if mode == "strip_ext":
        return stem
    raise SkillError(f"unknown rename mode {mode!r}: use {', '.join(MODES)}")


def plan_rename(rows: list[dict], mode: str, text: str = "", find: str = "", replace: str = "", pattern: str = "",
                start: int = 1) -> list[dict]:
    """[{id, old, new}] for the items whose name really changes. mode 'number' names them pattern with {n} or
    {n:03} counting from start, in the order given."""
    mode = str(mode or "").strip().lower().replace(" ", "_")
    if mode not in MODES:
        raise SkillError(f"unknown rename mode {mode!r}: use {', '.join(MODES)}")
    if mode in ("prefix", "suffix") and not text:
        raise SkillError(f"what text should I add as the {mode}?")
    out = []
    pad = max(2, len(str(start + len(rows) - 1)))
    for k, r in enumerate(rows):
        if mode == "number":
            pat = pattern or "Clip {n}"
            if "{n" not in pat:
                pat += " {n}"
            new = _number_text(pat, start + k, pad)
        else:
            new = rename_one(r["name"], mode, text, find, replace)
        new = new.strip()
        if not new:
            raise SkillError(f"that would leave {r['name']!r} with no name")
        if new != r["name"]:
            out.append({"id": r["id"], "old": r["name"], "new": new})
    return out


# ---------------------------------------------------------------- relink

def _depth_below_root(parts: list[str]) -> int:
    """Folders under the drive or volume: D:/Shoot -> 1, /mnt/DriveD/Shoot -> 1, /home/me/x -> 1, /Volumes/SSD/a/b -> 2."""
    p = list(parts)
    if p and re.fullmatch(r"[A-Za-z]:", p[0]):
        return len(p) - 1
    if p and p[0].lower() in ("mnt", "media", "volumes", "run", "home", "users"):
        return max(0, len(p) - 2)
    return len(p)


def guess_roots(items: list[dict], limit: int = 12) -> list[str]:
    """Where lost media probably moved to: the folders (and their parent) of media that is still online.
    Never a drive root. Folders inside another root are dropped."""
    cand: list[str] = []
    for it in real_items(items):
        if it.get("mediaPath") and not it.get("offline"):
            d = dirname(it["mediaPath"])
            if d and d not in cand:
                cand.append(d)
    roots: list[str] = []
    for d in cand:
        for c in (dirname(d), d):
            if c and _depth_below_root(split_path(c)) >= 1 and c not in roots:
                roots.append(c)
    roots.sort(key=lambda r: len(split_path(r)))
    kept: list[str] = []
    for r in roots:
        n = _norm_path(r)
        if not any(n == _norm_path(k) or n.startswith(_norm_path(k) + "/") for k in kept):
            kept.append(r)
    return kept[:limit]


def _tail_match(a: str, b: str) -> int:
    """How many trailing folders two paths share (case-insensitive)."""
    x, y = [p.lower() for p in reversed(split_path(a))], [p.lower() for p in reversed(split_path(b))]
    n = 0
    for p, q in zip(x, y):
        if p != q:
            break
        n += 1
    return n


def plan_relink(offline: list[dict], found: list[dict], approximate: bool = False) -> dict:
    """Match offline items to files found on disk by name. Returns {matches, ambiguous, approximate, missing}.
    Several same-named files: the one whose folders look most like the old path wins; a tie is ambiguous.
    A file that only matches without its extension (a transcode) counts only when approximate=True."""
    exact: dict[str, list[dict]] = {}
    stems: dict[str, list[dict]] = {}
    for f in found:
        exact.setdefault(f["name"].lower(), []).append(f)
        stems.setdefault(stem_of(f["name"]).lower(), []).append(f)
    out = {"matches": [], "ambiguous": [], "approximate": [], "missing": []}

    def pick(cands, old_path):
        uniq = list({_norm_path(c["path"]): c for c in cands}.values())
        if len(uniq) == 1:
            return uniq[0], []
        scored = sorted(((_tail_match(dirname(old_path), dirname(c["path"])), c) for c in uniq), key=lambda x: -x[0])
        if scored[0][0] > scored[1][0]:
            return scored[0][1], []
        return None, [c["path"] for s, c in scored if s == scored[0][0]]

    for it in offline:
        old = it.get("mediaPath", "")
        name = basename(old).lower()
        cands = exact.get(name, [])
        how = "name"
        if not cands:
            cands = [c for c in stems.get(stem_of(name), []) if c["name"].lower() != name]
            how = "stem"
        if not cands:
            out["missing"].append(it)
            continue
        chosen, tied = pick(cands, old)
        if not chosen:
            out["ambiguous"].append({"item": it, "options": tied})
        elif how == "stem" and not approximate:
            out["approximate"].append({"item": it, "path": chosen["path"]})
        else:
            out["matches"].append({"item": it, "path": chosen["path"], "how": how})
    return out


def empty_bins(items: list[dict]) -> list[dict]:
    """Bins with no media anywhere inside them (nested empty bins too), deepest first."""
    bins = [i for i in items if i.get("isBin")]
    full = {(b["bin"] + "/" if b["bin"] else "") + b["name"]: b for b in bins}
    used = set()
    for it in real_items(items):
        parts = split_path(it.get("bin", ""))
        for k in range(1, len(parts) + 1):
            used.add("/".join(parts[:k]).lower())
    out = [b for p, b in full.items() if p.lower() not in used]
    out.sort(key=lambda b: -len(split_path(b["bin"])))
    return out


# ================================================================ talking to Premiere

def scan(ctx, usage: str = "count", files: bool = False) -> dict:
    return ctx.pp("nimbusProjectScan", {"specJson": json.dumps({"usage": usage, "files": files})}, timeout=90)


def _timeline_ids(ctx) -> list[str]:
    """Project items behind the selected timeline clips, else the clip under the playhead."""
    try:
        rows = ctx.selected("video") + ctx.selected("audio")
        if not rows:
            c = ctx.clip_at(ctx.playhead(), "video") or ctx.clip_at(ctx.playhead(), "audio")
            rows = [c] if c else []
    except SkillError:
        return []
    return [r["nodeId"] for r in rows if r.get("nodeId")]


def apply_ops(ctx, ops: list[dict]) -> dict:
    """Run project operations (chunked). Counts exactly the undo steps Premiere recorded."""
    merged = {"results": [], "undoSteps": 0, "binsCreated": 0}
    for i in range(0, len(ops), CHUNK):
        r = ctx.change("nimbusProjectApply", {"specJson": json.dumps({"ops": ops[i:i + CHUNK]})}, undo_steps=0, timeout=180)
        merged["results"] += r.get("results", [])
        merged["undoSteps"] += int(r.get("undoSteps", 0))
        merged["binsCreated"] += int(r.get("binsCreated", 0))
        ctx.steps += int(r.get("undoSteps", 0))
    return merged


def tally(r: dict) -> tuple[int, int, list[dict]]:
    res = r["results"]
    ok = [x for x in res if x.get("ok")]
    return len(ok), len([x for x in ok if x.get("verified")]), [x for x in res if not x.get("ok")]


def caveats(r: dict, verb: str) -> str:
    """'' when everything was applied and read back; otherwise what went wrong, plainly."""
    ok, verified, failed = tally(r)
    s = ""
    if ok > verified:
        s += f" I could not confirm {ok - verified} of them."
    if failed:
        why = sorted({str(f.get("error") or "unknown reason") for f in failed})[:2]
        s += f" {plural(len(failed), 'item')} failed to {verb} ({'; '.join(why)})."
    return s


def label_name(i: int) -> str:
    return LABELS[i] if 0 <= i < len(LABELS) else "none"


def _where(it: dict) -> str:
    return it.get("bin") or "project root"


def _display(it: dict, dup_names: set | None = None) -> str:
    return f"{it['name']} ({_where(it)})" if dup_names and it["name"] in dup_names else it["name"]


# ================================================================ organise

@tool("project_organize", "Auto-organise the Project panel into bins by media type (Video, Audio, Images, Graphics, "
      "Sequences), by file date, or both. By default only loose top-level items move; scope 'all' re-files everything.",
      {"by": "type | date | type_date (default type)", "scope": "loose | all (default loose)",
       "granularity": "for date: year | month | day (default month)"},
      keywords=["bins", "folders", "sort", "tidy", "auto organise", "project panel", "clean up project"])
@command("project_do_organize",
         r"(?:auto[- ])?(?:organi[sz]e|sort)(?: (?:the|my|this))? (?:project|bins|media|footage|clips|project panel)"
         r"(?: into bins)?(?: by (?P<by>type|date|month|day|year|type and date|date and type))?",
         examples=["organize the project", "organise my bins by date", "sort my media into bins by type", "auto organize bins"])
def organize(ctx, by="type", scope="loose", granularity=None):
    by_n, gran = norm_by(by or "type")
    gran = granularity or gran
    if gran not in ("year", "month", "day"):
        raise SkillError("granularity is year, month or day")
    scope = "all" if str(scope).lower() == "all" else "loose"
    items = scan(ctx, usage="none", files=by_n != "type")["items"]
    moves = plan_organize(items, by_n, scope, gran)
    if not moves:
        loose = len([i for i in real_items(items) if not i.get("bin")])
        return f"Nothing to move: {'every item is already in the right bin' if scope == 'all' else plural(loose, 'loose item') + ' left at the top'}."
    dests: dict[str, int] = {}
    for m in moves:
        dests[m["to"]] = dests.get(m["to"], 0) + 1
    shown = join_names([f"{k} ({v})" for k, v in sorted(dests.items())], 6)
    if (scope == "all" or len(moves) > APPROVE_MOVES) and not ctx.approved:
        raise NeedsApproval(f"Move {plural(len(moves), 'item')} into {plural(len(dests), 'bin')} by {by_n.replace('_', ' ')}?",
                            [shown, "Undo takes it all back."])
    with ctx.group("Organise project"):
        r = apply_ops(ctx, [{"op": "move", "id": m["id"], "bin": m["to"]} for m in moves])
    ok, verified, failed = tally(r)
    moved = len([x for x in r["results"] if x.get("changed")])
    made = r["binsCreated"]
    msg = f"Moved {plural(moved, 'item')} into {plural(len(dests), 'bin')} ({shown})"
    if made:
        msg += f", {made} new"
    return msg + "." + caveats(r, "move")


# ================================================================ unused

@tool("project_unused", "Find media that is in no sequence. action: list (default), bin (move it into a bin so it is "
      "out of the way, nothing is deleted), or label (colour it).",
      {"action": "list | bin | label", "bin": "bin name for action bin (default Unused)",
       "color": "label colour for action label (default Mango)"},
      keywords=["unused", "not used", "orphan", "clips not in timeline", "declutter"])
@command("project_do_unused_list", r"(?:show|find|list|what are|which are) (?:me )?(?:the |my |all )?unused (?:clips|media|footage|items|files)",
         examples=["show unused clips", "find unused media", "list the unused footage"])
def unused(ctx, action="list", bin="Unused", color=None):
    action = str(action or "list").lower()
    if action not in ("list", "bin", "label"):
        raise SkillError("action is list, bin or label")
    items = scan(ctx, usage="count")["items"]
    skip = clean_bin_name(bin or "Unused") if action == "bin" else None
    rows = find_unused(items, skip_bin=skip)
    total = len([i for i in real_items(items) if not i.get("isSequence")])
    if not rows:
        return "Every clip in the project is used in a sequence." if action != "bin" else f"Nothing to move: no unused media outside {skip}."
    names = join_names([r["name"] for r in rows], 5)
    if action == "list":
        return f"{plural(len(rows), 'item')} of {total} not used in any sequence: {names}."
    if action == "bin":
        dest = resolve_bin(skip, bin_paths(items))
        if len(rows) > APPROVE_MOVES and not ctx.approved:
            raise NeedsApproval(f"Move {plural(len(rows), 'unused item')} into the {dest} bin?", [names, "Nothing is deleted; undo restores them."])
        with ctx.group("Move unused media"):
            r = apply_ops(ctx, [{"op": "move", "id": x["id"], "bin": dest} for x in rows])
        moved = len([x for x in r["results"] if x.get("changed")])
        return f"Moved {plural(moved, 'unused item')} into the {dest} bin ({names})." + caveats(r, "move")
    idx = label_index(color or "Mango")
    with ctx.group("Label unused media"):
        r = apply_ops(ctx, [{"op": "label", "id": x["id"], "color": idx} for x in rows])
    return f"Labelled {plural(len(rows), 'unused item')} {label_name(idx)}." + caveats(r, "label")


@command("project_do_unused_move", r"(?:move|put|collect|gather) (?:the |all |my )?unused (?:clips|media|footage|items|files)"
         r"(?: (?:into|to) (?:a |an |the )?(?:unused )?bin)?",
         examples=["move unused clips to a bin", "gather the unused media", "put all unused footage into the unused bin"])
def unused_move(ctx):
    return unused(ctx, action="bin")


# ================================================================ find / where used

def _sequences_text(item: dict) -> str:
    seqs = item.get("sequences") or {}
    return f"{plural(item.get('uses', 0), 'time')} in {plural(len(seqs), 'sequence')}" if seqs else "not used in any sequence"


@tool("project_find", "Find media in the project by name (words, any order). Says which bin it is in, where the "
      "file is on disk, whether it is offline, and where it is used.",
      {"query": "words from the clip, file or bin name", "kind": "optional: video | audio | image | graphic | sequence"},
      keywords=["find media", "search project", "locate clip", "where is file", "which bin"])
@command("project_do_find", r"(?:find|locate|search for|look for) (?:the |my )?(?:clip |media |file |footage |sequence )?(?P<query>.+?) in (?:the |my )?(?:project|bins|project panel)",
         r"where(?: is|'s) (?:the |my )?(?P<query>.+?) (?:clip|file|footage|media)",
         examples=["find interview in the project", "locate the drone shot in the project panel", "where is the intro clip"])
def find(ctx, query=None, kind=None):
    if not query:
        raise SkillError("what should I look for?")
    if str(query).strip().lower() in ("this", "that", "it", "this one", "that one", "the selected", "selected"):
        return where_used(ctx)
    items = scan(ctx, usage="count")["items"]
    pool = items if not kind else [i for i in items if media_type(i) == _kind(kind)]
    hits = match_name(pool, query, limit=6)
    if not hits:
        return f"Nothing in the project matches {query!r}."
    best = hits[0][0]
    hits = [h for h in hits if h[0] >= min(best, 60) or h[0] == best][:5]
    dup = {n for n in (h[1]["name"] for h in hits) if [h[1]["name"] for h in hits].count(n) > 1}
    lines = []
    for score, it in hits:
        if it.get("isBin"):
            lines.append(f"{it['name']}: a bin ({_where(it)}, {plural(it.get('children', 0), 'item')})")
        else:
            state = "OFFLINE, " if it.get("offline") else ""
            disk = f", file {it['mediaPath']}" if it.get("mediaPath") else ""
            lines.append(f"{_display(it, dup)}: bin {_where(it)}{disk}, {state}{_sequences_text(it)}")
    head = f"{plural(len(hits), 'match', 'matches')} for {query!r}:"
    return head + "\n" + "\n".join(lines)


@tool("project_where_used", "Say where a clip is used: which sequences, which tracks and at what times. With no query "
      "it uses the selected project item, else the selected timeline clip, else the clip under the playhead.",
      {"query": "optional clip name words"},
      keywords=["where used", "usage", "which sequence", "is this clip used", "find in timeline"])
@command("project_do_where_used",
         r"where (?:is|are) (?:this|that|it|these|the selected|the current)(?: clip| clips| media| footage| file)?(?: being)? used(?: anywhere)?",
         r"(?:show|find|tell me) where (?:this|that|it)(?: clip| media| footage| file)? is used",
         r"is (?:this|that)(?: clip| media| footage| file)? used (?:anywhere|in any sequence)",
         examples=["where is this clip used", "where is this used", "is this clip used anywhere"])
def where_used(ctx, query=None):
    data = scan(ctx, usage="full")
    items = data["items"]
    if query:
        hits = match_name(items, query, limit=3, include_bins=False)
        if not hits:
            return f"Nothing in the project matches {query!r}."
        rows = [h[1] for h in hits if h[0] == hits[0][0]][:3]
    else:
        ids = [i for i in data.get("selection", [])] or _timeline_ids(ctx)
        by_id = {i["id"]: i for i in real_items(items)}
        rows = [by_id[i] for i in ids if i in by_id][:5]
        if not rows:
            raise SkillError("select a clip in the project or the timeline, or tell me its name")
    lines = []
    for it in rows:
        if not it.get("uses"):
            lines.append(f"{it['name']} is not used in any sequence (bin {_where(it)}).")
        else:
            lines.append(f"{it['name']}: {_sequences_text(it)}. {summarize_uses(it.get('usedAt', []))}")
    return "\n".join(lines)


# ================================================================ labels

@tool("project_label", "Set label colours on project items (also shows on timeline clips). Targets: the selection "
      "(default), or unused / offline / all items, optionally filtered by name words, bin or media type.",
      {"color": "Premiere label name (Violet Iris Caribbean Lavender Cerulean Forest Rose Mango Purple Blue Teal Magenta "
                "Tan Green Brown Yellow) or red, orange, pink, 0-15",
       "target": "selected | unused | offline | all (default selected; all when a filter is given)",
       "query": "optional name words", "bin": "optional bin path", "kind": "optional video | audio | image | graphic | sequence"},
      keywords=["label", "colour", "color label", "tag", "mark clips"])
@command("project_do_label",
         r"(?:label|tag) (?:the |all |my )?(?:selected )?project (?:items?|clips?|media|footage) (?:as |with |in )?(?P<color>" + COLOR_RX + r")(?: label)?",
         r"(?:label|tag) (?:all |the |my )?(?P<target>unused|offline) (?:clips|media|footage|items|files) (?:as |with |in )?(?P<color>" + COLOR_RX + r")(?: label)?",
         examples=["label the selected project items red", "label unused clips mango", "tag offline media yellow"])
def label(ctx, color=None, target=None, query=None, bin=None, kind=None):
    idx = label_index(color)
    data = scan(ctx, usage="count")
    sel_ids = data.get("selection", [])
    rows = select_items(data["items"], sel_ids, [] if sel_ids else _timeline_ids(ctx), target, query, bin, kind)
    if not rows:
        return "Nothing matches, so nothing was labelled."
    with ctx.group("Label items"):
        r = apply_ops(ctx, [{"op": "label", "id": x["id"], "color": idx} for x in rows])
    ok, verified, failed = tally(r)
    what = rows[0]["name"] if len(rows) == 1 else plural(len(rows), "item")
    return f"Labelled {what} {label_name(idx)}." + caveats(r, "label")


# ================================================================ rename

@tool("project_rename", "Batch rename project items (not bins). mode: prefix/suffix (text), replace (find, replace), "
      "number (pattern like 'Shot_{n:03}', start), clean (underscores and dots to spaces), upper, lower, title, strip_ext. "
      "Targets: the selection (default) or all/unused/offline, filtered by query, bin or kind.",
      {"mode": "prefix | suffix | replace | number | clean | upper | lower | title | strip_ext", "text": "for prefix/suffix",
       "find": "for replace", "replace": "for replace (may be empty)", "pattern": "for number, e.g. Interview {n:02}",
       "start": "first number (default 1)", "target": "selected | unused | offline | all",
       "query": "optional name words", "bin": "optional bin path", "kind": "optional media type"},
      keywords=["rename", "batch rename", "names", "numbering", "prefix", "clean names"])
@command("project_do_clean_names", r"clean(?: up)? (?:the |my )?(?:selected )?(?:clip|file|item|media) names",
         examples=["clean up the clip names", "clean selected file names"])
def rename(ctx, mode="clean", text="", find="", replace="", pattern="", start=1, target=None, query=None, bin=None, kind=None):
    data = scan(ctx, usage="none")
    sel_ids = data.get("selection", [])
    rows = select_items(data["items"], sel_ids, [] if sel_ids else _timeline_ids(ctx), target, query, bin, kind)
    try:
        first = int(float(start))
    except (TypeError, ValueError):
        raise SkillError(f"{start!r} is not a number to start counting from")
    plan = plan_rename(rows, mode, text, find, replace, pattern, first)
    if not plan:
        return f"No names would change on {plural(len(rows), 'item')}."
    if len(plan) > APPROVE_RENAMES and not ctx.approved:
        raise NeedsApproval(f"Rename {plural(len(plan), 'item')}?", [f"{p['old']} -> {p['new']}" for p in plan[:5]] + ["Undo restores the old names."])
    with ctx.group("Rename project items"):
        r = apply_ops(ctx, [{"op": "rename", "id": p["id"], "name": p["new"]} for p in plan])
    names = [p["new"] for p in plan]
    repeats = len(names) - len(set(names))
    msg = f"Renamed {plural(len([x for x in r['results'] if x.get('changed')]), 'item')}: {plan[0]['old']} is now {plan[0]['new']}" + (f" and {len(plan) - 1} more" if len(plan) > 1 else "")
    return msg + "." + (f" {plural(repeats, 'name')} now repeat." if repeats else "") + caveats(r, "rename")


# ================================================================ duplicates

@tool("project_duplicates", "Find duplicate media: the same file imported more than once, or copies with the same name "
      "and size in different folders. action list (default) or bin (move the unused duplicates into a Duplicates bin "
      "and keep the most used one in place; nothing is deleted).",
      {"action": "list | bin", "bin": "bin name (default Duplicates)"},
      keywords=["duplicate", "duplicates", "copies", "same file", "imported twice"])
@command("project_do_duplicates", r"(?:find|show|list|check for) (?:me )?(?:the |any |all )?duplicate(?:s| media| clips| files| footage| items)(?: in the project)?",
         examples=["find duplicates", "find duplicate media", "check for duplicate clips"])
def duplicates(ctx, action="list", bin="Duplicates"):
    action = str(action or "list").lower()
    if action not in ("list", "bin"):
        raise SkillError("action is list or bin")
    items = scan(ctx, usage="count", files=True)["items"]
    groups = find_duplicates(items)
    if not groups:
        return "No duplicate media in the project."
    extra = sum(len(g["items"]) - 1 for g in groups)
    lines = [f"{g['keep']['name']} x{len(g['items'])} ({g['kind']}; in {join_names(sorted({_where(i) for i in g['items']}), 3)})" for g in groups[:5]]
    head = f"{plural(len(groups), 'duplicate group')}, {plural(extra, 'extra item')}: "
    if action == "list":
        return head + "; ".join(lines) + ("" if len(groups) <= 5 else f"; and {len(groups) - 5} more") + "."
    dest = resolve_bin(clean_bin_name(bin or "Duplicates"), bin_paths(items))
    keeps = {g["keep"]["id"] for g in groups}
    extras = list({i["id"]: i for g in groups for i in g["items"] if i["id"] not in keeps}.values())
    movable = [i for i in extras if not i.get("uses") and i.get("bin") != dest]
    used = [i for i in extras if i.get("uses")]
    if not movable:
        return head + f"none can be moved: the extra copies are all used in sequences ({plural(len(used), 'item')}) or already in {dest}."
    with ctx.group("Bin duplicates"):
        r = apply_ops(ctx, [{"op": "move", "id": i["id"], "bin": dest} for i in movable])
    moved = len([x for x in r["results"] if x.get("changed")])
    keep_note = f" {plural(len(used), 'extra copy', 'extra copies')} stay put because sequences use them." if used else ""
    return f"Moved {plural(moved, 'unused duplicate')} into the {dest} bin.{keep_note}" + caveats(r, "move")


# ================================================================ relink

@tool("project_relink", "Relink offline (missing) media by searching folders for files with the same name. With no "
      "folder it searches next to the media that is still linked. Same-named files are told apart by folder "
      "similarity; ties are reported, not guessed. approximate=true also accepts a file that differs only in extension.",
      {"folder": "optional folder to search (the whole tree under it)", "approximate": "true to accept different extensions",
       "apply": "false to only preview what would be relinked (default true)"},
      keywords=["relink", "offline", "missing media", "reconnect", "media offline", "find files", "locate media"])
@command("project_do_relink", r"(?:relink|reconnect|fix|find) (?:the |all |my )?(?:offline|missing|broken) (?:media|clips|files|footage)",
         examples=["relink offline media", "reconnect missing clips", "fix the offline media"])
def relink(ctx, folder=None, approximate=False, apply=True):
    items = scan(ctx, usage="none")["items"]
    offline = [i for i in real_items(items) if i.get("offline") and i.get("mediaPath")]
    if not offline:
        return "Nothing is offline: all media is linked."
    folder = str(folder).strip().strip("\"'") if folder else ""
    roots = [folder] if folder else guess_roots(items)
    if not roots:
        raise SkillError(f"{plural(len(offline), 'item')} offline, but nothing is linked to search beside: tell me which folder to look in")
    names = sorted({basename(i["mediaPath"]) for i in offline})
    ctx.progress(f"Searching {plural(len(roots), 'folder')} for {plural(len(names), 'file')}")
    res = ctx.pp("nimbusProjectFindFiles", {"specJson": json.dumps({"roots": roots, "names": names, "maxDepth": 10, "maxSeconds": 25})}, timeout=60)
    if folder and res.get("badRoots"):
        raise SkillError(f"I can't open the folder {folder}")
    approx = str(approximate).lower() in ("true", "1", "yes")
    plan = plan_relink(offline, res.get("found", []), approx)
    m = plan["matches"]
    notes = []
    if plan["ambiguous"]:
        a = plan["ambiguous"][0]
        notes.append(f"{plural(len(plan['ambiguous']), 'item')} ambiguous (for {a['item']['name']}: {len(a['options'])} equally good files)")
    if plan["approximate"]:
        notes.append(f"{plural(len(plan['approximate']), 'item')} only match with another extension (say 'approximate' to use them)")
    if plan["missing"]:
        notes.append(f"{plural(len(plan['missing']), 'item')} not found: {join_names([i['name'] for i in plan['missing']], 3)}")
    if res.get("truncated"):
        notes.append("the search stopped at its time limit, so a deeper folder may hold more")
    tail = (" " + "; ".join(notes) + ".") if notes else ""
    if not m:
        return f"Relinked nothing of {plural(len(offline), 'offline item')}." + tail
    if str(apply).lower() in ("false", "0", "no"):
        return f"Would relink {plural(len(m), 'of ' + str(len(offline)) + ' offline item')}: {join_names([x['item']['name'] for x in m], 4)}." + tail
    with ctx.group("Relink offline media"):
        r = apply_ops(ctx, [{"op": "relink", "id": x["item"]["id"], "path": x["path"]} for x in m])
    ok, verified, failed = tally(r)
    return f"Relinked {verified} of {plural(len(offline), 'offline item')}." + tail + caveats(r, "relink")


# ================================================================ summary and empty bins

@tool("project_summary", "A quick health check of the project: items, bins, sequences, offline and unused media, duplicates.",
      {}, keywords=["project summary", "overview", "health", "how many clips offline", "problems"])
@command("project_do_summary", r"(?:project|media) (?:summary|overview)", r"check (?:the |my )?project(?: for problems)?",
         r"how many (?:clips|items|files) are (?:offline|unused|missing)",
         examples=["project summary", "check the project for problems", "how many clips are offline"])
def summary(ctx):
    items = scan(ctx, usage="count", files=True)["items"]
    media = [i for i in real_items(items) if not i.get("isSequence")]
    seqs = [i for i in real_items(items) if i.get("isSequence")]
    off = [i for i in media if i.get("offline")]
    unu = find_unused(items)
    dup = find_duplicates(items)
    loose = [i for i in media if not i.get("bin")]
    kinds: dict[str, int] = {}
    for i in media:
        kinds[media_type(i)] = kinds.get(media_type(i), 0) + 1
    mix = ", ".join(f"{v} {k}" for k, v in sorted(kinds.items(), key=lambda kv: -kv[1]))
    lines = [f"{plural(len(media), 'media item')} ({mix}), {plural(len(seqs), 'sequence')}, {plural(len([i for i in items if i.get('isBin')]), 'bin')}."]
    lines.append(f"Offline: {len(off)}" + (f" ({join_names([i['name'] for i in off], 3)})" if off else "") +
                 f". Unused: {len(unu)}. Duplicate groups: {len(dup)}. Loose at the top: {len(loose)}.")
    return " ".join(lines)


@tool("project_empty_bins", "Delete bins that hold nothing (nested empty bins too). Asks first when there are many.",
      {}, keywords=["empty bins", "delete bins", "remove folders", "tidy"])
@command("project_do_empty_bins", r"(?:delete|remove|clear|clean up) (?:all |the |any )?empty bins",
         examples=["delete empty bins", "remove all empty bins", "clear the empty bins"])
def empty_bins_cmd(ctx):
    items = scan(ctx, usage="none")["items"]
    bins = empty_bins(items)
    if not bins:
        return "No empty bins."
    names = [b["name"] for b in bins]
    if len(bins) > APPROVE_BINS and not ctx.approved:
        raise NeedsApproval(f"Delete {plural(len(bins), 'empty bin')}?", [join_names(names, 8)])
    with ctx.group("Delete empty bins"):
        r = apply_ops(ctx, [{"op": "deleteBin", "id": b["id"]} for b in bins])
    gone = len([x for x in r["results"] if x.get("changed") and x.get("verified")])
    return f"Deleted {plural(gone, 'empty bin')} ({join_names(names, 4)})." + caveats(r, "delete")
