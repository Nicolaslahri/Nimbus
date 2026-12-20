"""Ingest by rule and drive remap: "ingest D:\\Shoots\\Acme", "attach proxies", "what is offline", "drive moved from e to f".

Design
- Python scans the folder (never inside Premiere, so no lock is held): classify by extension and ffprobe (video / audio /
  music / still / graphic; mogrt, LUTs and documents are skipped and reported), group by camera (metadata make/model, else
  the clip-name pattern C0001, A001_, DJI_, GX01, IMG_) and shoot date, find existing proxies in 'Proxies'/'Proxy'
  folders (same stem, duration within a frame) and build a plan.
- ONE bridge call applies it (nimbusIngestApply in host/nimbus/ingest.jsx): bin tree from the template, importFiles per
  bin, files already in the project skipped, optional rename of PROJECT ITEMS (never files on disk), proxies attached,
  label colours, item counts read back per bin. A second run imports nothing.
- Remap: every offline (or prefix-matching) item gets its new path by prefix swap; the candidate is verified on disk in
  Python by file size AND duration against what we know of the old file (ingest index, old file if still there,
  Premiere's own duration) before ONE nimbusIngestRemap call (changeMediaPath). Name alone is never enough.
- Nothing here deletes or renames a file, so nothing asks for approval. changeMediaPath/attachProxy are not undoable in
  Premiere (Adobe docs), so a relink journal (~/.nimbus/ingest-journal.json) is kept and "undo the relink" reads it.
- Templates: ~/.nimbus/ingest.json {"default": {...}, "clients": {"acme": {...}}}; keys footage, audio, music, graphics,
  stills, sequences, exports (bin paths, footage may use {camera} and {date}), rename ("{camera}_{date}_{n}" or null),
  labels {kind: label colour name}.
"""
from __future__ import annotations

import concurrent.futures
import datetime as _dt
import json
import os
import re
import shutil
import subprocess
import time

from .core import SkillError, command, tool

try:
    from .project import LABELS
except Exception:  # noqa: BLE001  (project.py is another skill: never let it break this one)
    LABELS = ["Violet", "Iris", "Caribbean", "Lavender", "Cerulean", "Forest", "Rose", "Mango", "Purple", "Blue", "Teal",
              "Magenta", "Tan", "Green", "Brown", "Yellow"]

_HOME = os.path.join(os.path.expanduser("~"), ".nimbus")
CONFIG_PATH = os.path.join(_HOME, "ingest.json")
INDEX_PATH = os.path.join(_HOME, "ingest-index.json")        # normalised path -> {size, duration}: what ingest saw
JOURNAL_PATH = os.path.join(_HOME, "ingest-journal.json")    # the last relinks: [{id, old, new}]

DEFAULT_TEMPLATE = {
    "footage": "Footage/{camera}", "audio": "Audio", "music": "Music", "graphics": "Graphics", "stills": "Stills",
    "sequences": "Sequences", "exports": "Exports", "rename": None,
    "labels": {"video": "Cerulean", "audio": "Forest", "music": "Mango", "graphic": "Violet", "still": "Tan"},
}
KIND_BIN = {"video": "footage", "audio": "audio", "music": "music", "graphic": "graphics", "still": "stills"}

VIDEO_EXT = {"mp4", "mov", "mxf", "avi", "mkv", "m4v", "mts", "m2ts", "mpg", "mpeg", "wmv", "webm", "r3d", "braw",
             "ari", "arx", "flv", "3gp", "ts", "vob", "cine"}
AUDIO_EXT = {"wav", "mp3", "aac", "aif", "aiff", "m4a", "flac", "ogg", "opus", "wma", "bwf", "ac3", "caf"}
COMPRESSED_MUSIC_EXT = {"mp3", "m4a", "aac", "flac", "ogg", "opus", "wma"}
STILL_EXT = {"jpg", "jpeg", "heic", "heif", "webp", "bmp", "gif", "tga", "exr", "dpx", "cr2", "cr3", "nef", "arw", "raf", "dng"}
ALPHA_CHECK_EXT = {"png", "tif", "tiff"}                    # graphic when the file has an alpha channel, else a still
GRAPHIC_EXT = {"psd", "ai", "eps", "svg"}
LUT_EXT = {"cube", "3dl", "look", "lut", "mga", "m3d"}
MUSIC_TAGS = ("artist", "album", "album_artist", "genre", "composer", "isrc", "publisher")
MUSIC_FOLDERS = {"music", "songs", "soundtrack", "tracks", "score", "bgm", "library music"}
PROXY_DIRS = {"proxies", "proxy"}
SKIP_DIRS = {".git", "__macosx", "$recycle.bin", "system volume information", ".trashes", ".spotlight-v100"}
IDENT = r"[\\/:*?\"<>|]"

# camera from the clip name (first match wins). The A-cam style captures the camera letter.
NAME_CAMERAS = [
    (re.compile(r"^([A-Z])\d{3}_"), lambda m: f"{m.group(1)}-Cam"),
    (re.compile(r"^C\d{4}"), lambda m: "Sony"),
    (re.compile(r"^DJI_", re.I), lambda m: "DJI"),
    (re.compile(r"^(?:GX|GH|GP|GOPR)\d", re.I), lambda m: "GoPro"),
    (re.compile(r"^IMG_", re.I), lambda m: "Phone"),
    (re.compile(r"^MVI_", re.I), lambda m: "Canon"),
]
UNKNOWN_CAMERA = "Camera"


# ================================================================ small pure helpers

def ext_of(path: str) -> str:
    return os.path.splitext(path)[1].lower().lstrip(".")


def stem_of(path: str) -> str:
    return os.path.splitext(os.path.basename(path.replace("\\", "/")))[0]


def clean_name(s: str, limit: int = 40) -> str:
    s = re.sub(IDENT, "-", str(s or "")).strip()
    s = re.sub(r"\s+", " ", s).strip(" .-")
    return s[:limit].strip() or UNKNOWN_CAMERA


def camera_from_meta(tags: dict) -> str | None:
    make = str(tags.get("make") or tags.get("com.apple.quicktime.make") or "").strip()
    model = str(tags.get("model") or tags.get("com.apple.quicktime.model") or "").strip()
    if not make and not model:
        return None
    if make and model and model.lower().startswith(make.lower()):
        name = model
    else:
        name = f"{make} {model}".strip()
    if name.isupper():
        name = name.title() if " " not in name else " ".join(w.title() if w.isalpha() else w for w in name.split())
    return clean_name(name)


def camera_from_name(path: str) -> str | None:
    base = os.path.basename(path.replace("\\", "/"))
    for rx, make in NAME_CAMERAS:
        m = rx.match(base)
        if m:
            return make(m)
    return None


def shoot_date(tags: dict, mtime: float | None) -> str:
    ct = str(tags.get("creation_time") or tags.get("com.apple.quicktime.creationdate") or "")
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", ct)
    if m and int(m.group(1)) >= 1990:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    if mtime:
        return _dt.datetime.fromtimestamp(mtime).strftime("%Y-%m-%d")
    return "undated"


def label_index(name) -> int | None:
    if name is None or name == "":
        return None
    if isinstance(name, int):
        return name if 0 <= name < 16 else None
    for i, n in enumerate(LABELS):
        if n.lower() == str(name).lower():
            return i
    return None


# ================================================================ probing

def _flags() -> int:
    return 0x08000000 if os.name == "nt" else 0       # CREATE_NO_WINDOW


def probe_file(path: str) -> dict:
    """ffprobe: duration, streams, alpha, tags. Raises SkillError when the file is unreadable."""
    exe = shutil.which("ffprobe")
    if not exe:
        raise SkillError("ffprobe is not installed (it ships with ffmpeg)")
    try:
        r = subprocess.run([exe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path],
                           capture_output=True, text=True, timeout=45, creationflags=_flags(), encoding="utf-8", errors="replace")
        data = json.loads(r.stdout or "{}")
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        raise SkillError(f"ffprobe failed on {os.path.basename(path)}: {e}") from e
    streams = data.get("streams") or []
    fmt = data.get("format") or {}
    if not streams and not fmt:
        raise SkillError(f"unreadable media: {os.path.basename(path)}")
    tags = {}
    for src in [fmt.get("tags") or {}] + [s.get("tags") or {} for s in streams]:
        for k, v in src.items():
            tags.setdefault(str(k).lower(), v)
    vids = [s for s in streams if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")]
    auds = [s for s in streams if s.get("codec_type") == "audio"]
    v = vids[0] if vids else {}
    fps = 0.0
    m = re.match(r"(\d+)/(\d+)", str(v.get("avg_frame_rate") or v.get("r_frame_rate") or ""))
    if m and int(m.group(2)):
        fps = int(m.group(1)) / int(m.group(2))
    try:
        dur = float(fmt.get("duration") or v.get("duration") or (auds[0].get("duration") if auds else 0) or 0)
    except (TypeError, ValueError):
        dur = 0.0
    pix = str(v.get("pix_fmt") or "")
    return {"duration": round(dur, 3), "has_video": bool(vids), "has_audio": bool(auds), "fps": round(fps, 3),
            "width": int(v.get("width") or 0), "height": int(v.get("height") or 0), "pix_fmt": pix,
            "alpha": bool(re.search(r"rgba|bgra|argb|abgr|gbrap|yuva|ya8|ya16", pix)),
            "tags": tags, "size": int(fmt.get("size") or 0)}


# ================================================================ classification

def is_music(path: str, info: dict, rel_dirs=()) -> bool:
    tags = info.get("tags") or {}
    if any(str(tags.get(t) or "").strip() for t in MUSIC_TAGS):
        return True
    if any(d.lower() in MUSIC_FOLDERS for d in rel_dirs):
        return True
    return ext_of(path) in COMPRESSED_MUSIC_EXT and float(info.get("duration") or 0) >= 90


def classify(path: str, info: dict | None = None, rel_dirs=()) -> tuple[str, str]:
    """(kind, reason). kind: video|audio|music|still|graphic|skip. info is needed for video/audio/png/tif only."""
    name = os.path.basename(path.replace("\\", "/"))
    e = ext_of(path)
    if name.startswith("."):
        return "skip", "hidden or sidecar file"
    if e == "mogrt":
        return "skip", "motion graphics template (install it in Essential Graphics, it is not project media)"
    if e in LUT_EXT:
        return "skip", "LUT (use it in Lumetri, it is not project media)"
    if e in GRAPHIC_EXT:
        return "graphic", e
    if e in STILL_EXT:
        return "still", e
    if e in ALPHA_CHECK_EXT:
        if info is None:
            return "still", e
        return ("graphic", "alpha channel") if info.get("alpha") else ("still", e)
    if e in VIDEO_EXT or e in AUDIO_EXT:
        if info is None:
            return "skip", "unreadable"
        if info.get("has_video") and e in VIDEO_EXT:
            return "video", e
        if info.get("has_audio"):
            return ("music", "tags or length") if is_music(path, info, rel_dirs) else ("audio", e)
        return "skip", "no audio or video stream"
    return "skip", "not media" if e else "no extension"


# ================================================================ scanning a folder

class Found:
    __slots__ = ("path", "kind", "info", "camera", "date", "mtime", "size", "proxy", "reason")

    def __init__(self, path, kind, info, mtime, size, reason=""):
        self.path, self.kind, self.info, self.mtime, self.size, self.reason = path, kind, info or {}, mtime, size, reason
        self.camera = self.date = self.proxy = None

    def as_dict(self):
        return {"path": self.path, "kind": self.kind, "camera": self.camera, "date": self.date, "proxy": self.proxy}


def _needs_probe(path: str) -> bool:
    e = ext_of(path)
    return e in VIDEO_EXT or e in AUDIO_EXT or e in ALPHA_CHECK_EXT


def scan_folder(root: str, probe=None, workers: int = 8) -> dict:
    """{items: [Found], skipped: [{path, reason}], proxies: {(dir_lower, stem_lower): [paths]}}. Never raises per file."""
    probe = probe or probe_file
    root = os.path.abspath(os.path.expanduser(root))
    if not os.path.isdir(root):
        raise SkillError(f"no such folder: {root}")
    files, proxies = [], {}
    for d, dirs, names in os.walk(root):
        dirs[:] = sorted(x for x in dirs if x.lower() not in SKIP_DIRS)
        in_proxy = os.path.basename(d).lower() in PROXY_DIRS
        parent = os.path.dirname(d)
        for n in sorted(names):
            p = os.path.join(d, n)
            if in_proxy:
                if ext_of(p) in VIDEO_EXT:
                    proxies.setdefault((parent.lower(), stem_of(p).lower()), []).append(p)
                continue
            files.append(p)
    skipped, found = [], []

    def one(p):
        e_info = None
        if _needs_probe(p):
            try:
                e_info = probe(p)
            except SkillError as e:
                return p, None, ("skip", str(e))
        rel = os.path.relpath(os.path.dirname(p), root).replace("\\", "/").split("/")
        return p, e_info, classify(p, e_info, rel)

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        rows = list(ex.map(one, files))
    for p, info, (kind, reason) in rows:
        if kind == "skip":
            skipped.append({"path": p, "reason": reason})
            continue
        try:
            st = os.stat(p)
            mtime, size = st.st_mtime, st.st_size
        except OSError:
            skipped.append({"path": p, "reason": "cannot read file"})
            continue
        f = Found(p, kind, info, mtime, size, reason)
        tags = (info or {}).get("tags") or {}
        if kind == "video":
            f.camera = camera_from_meta(tags) or camera_from_name(p) or UNKNOWN_CAMERA
        f.date = shoot_date(tags, mtime)
        found.append(f)
    return {"items": found, "skipped": skipped, "proxies": proxies}


def find_proxy(path: str, fps: float, duration: float, proxies: dict, probe=None) -> str | None:
    """An existing proxy for this clip: same stem in a Proxies/Proxy folder beside the clip or beside its folder, with a
    duration within a frame of the original (the tolerance premiere_proxies._verify uses: 1/fps + 0.011 s)."""
    probe = probe or probe_file
    d = os.path.dirname(path)
    stem = stem_of(path).lower()
    tol = (1.0 / fps if fps else 1.0 / 24) + 0.011
    for base in (d, os.path.dirname(d)):
        for key_stem in (stem, stem + "_proxy", stem + "-proxy", stem + "_proxy1"):
            for cand in proxies.get((base.lower(), key_stem), []):
                if os.path.normcase(cand) == os.path.normcase(path):
                    continue
                try:
                    pd = float(probe(cand).get("duration") or 0)
                except SkillError:
                    continue
                if duration and abs(pd - duration) <= tol:
                    return cand
    return None


# ================================================================ templates and the plan

def load_config(path: str | None = None) -> dict:
    try:
        with open(path or CONFIG_PATH, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def get_template(client: str | None = None, config: dict | None = None) -> tuple[dict, str]:
    """(template, note). The client's template overrides the default key by key."""
    cfg = load_config() if config is None else config
    tpl = json.loads(json.dumps(DEFAULT_TEMPLATE))
    default = cfg.get("default") or {}
    tpl.update({k: v for k, v in default.items() if k != "labels"})
    tpl["labels"].update(default.get("labels") or {})
    note = ""
    if client:
        clients = {str(k).lower(): v for k, v in (cfg.get("clients") or {}).items()}
        mine = clients.get(client.strip().lower())
        if mine:
            tpl.update({k: v for k, v in mine.items() if k != "labels"})
            tpl["labels"].update(mine.get("labels") or {})
        else:
            note = f"no template for client '{client}' in {CONFIG_PATH}: used the default"
    return tpl, note


def _fill(pattern: str, **kw) -> str:
    out = str(pattern)
    for k, v in kw.items():
        out = out.replace("{" + k + "}", clean_name(v) if k == "camera" else str(v))
    return "/".join(clean_name(p, 60) for p in out.replace("\\", "/").split("/") if p.strip())


def static_bins(tpl: dict) -> list[str]:
    """The bins a template always creates (footage's camera/date levels need real clips)."""
    bins = []
    foot = re.split(r"/(?=[^/]*\{)", str(tpl.get("footage") or "Footage"))[0]
    for key in ("footage", "audio", "music", "graphics", "stills", "sequences", "exports"):
        val = foot if key == "footage" else tpl.get(key)
        if val:
            bins.append(_fill(val))
    return _with_parents(bins)


def _with_parents(bins: list[str]) -> list[str]:
    out = []
    for b in bins:
        parts = b.split("/")
        for i in range(1, len(parts) + 1):
            p = "/".join(parts[:i])
            if p and p not in out:
                out.append(p)
    return out


def rename_name(rule: str, camera: str, date: str, n: int, stem: str = "") -> str:
    return clean_name(rule.replace("{camera}", clean_name(camera).replace(" ", "-")).replace("{date}", date)
                      .replace("{n}", f"{n:03d}").replace("{stem}", stem), 80)


def build_plan(scan: dict, template: dict | None = None, rename: str | None = None, proxies: bool = True,
               probe=None, root: str = "") -> dict:
    """The whole ingest as data. rename: a rule like '{camera}_{date}_{n}' (video items only) or None."""
    tpl = template or json.loads(json.dumps(DEFAULT_TEMPLATE))
    rule = rename if rename is not None else tpl.get("rename")
    items = sorted(scan["items"], key=lambda f: (f.camera or "", f.date or "", f.mtime or 0, f.path))
    bins = static_bins(tpl)
    counters, rows, groups, counts = {}, [], {}, {}
    for f in items:
        pat = tpl.get(KIND_BIN[f.kind]) or KIND_BIN[f.kind].title()
        binp = _fill(pat, camera=f.camera or "", date=f.date or "")
        for b in _with_parents([binp]):
            if b not in bins:
                bins.append(b)
        key = (f.camera, f.date)
        counters[key] = counters.get(key, 0) + 1
        n = counters[key]
        proxy = None
        if proxies and f.kind == "video":
            proxy = find_proxy(f.path, f.info.get("fps") or 0, f.info.get("duration") or 0, scan.get("proxies") or {}, probe)
            f.proxy = proxy
        name = rename_name(rule, f.camera or UNKNOWN_CAMERA, f.date or "", n, stem_of(f.path)) if rule and f.kind == "video" else None
        rows.append({"path": f.path, "kind": f.kind, "bin": binp, "camera": f.camera, "date": f.date, "n": n, "name": name,
                     "label": label_index((tpl.get("labels") or {}).get(f.kind)), "proxy": proxy})
        groups.setdefault(binp, []).append(f.path)
        counts[f.kind] = counts.get(f.kind, 0) + 1
    return {"root": root, "template": tpl, "bins": bins, "imports": [{"bin": b, "paths": p} for b, p in groups.items()],
            "items": rows, "skipped": scan.get("skipped") or [], "counts": counts, "rename": rule}


def host_plan(plan: dict) -> dict:
    """What the host needs (no skipped list, no template)."""
    return {"bins": plan["bins"], "imports": plan["imports"],
            "items": [{k: r[k] for k in ("path", "name", "label", "proxy")} for r in plan["items"]]}


# ================================================================ the ingest index and journal

def _read_json(path: str, default):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def _write_json(path: str, data) -> None:
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(tmp, path)
    except OSError:
        pass            # the index is an aid: never fail an ingest because ~/.nimbus is read-only


def norm_key(p: str) -> str:
    s = str(p or "").replace("\\", "/")
    unc = s.startswith("//")
    s = re.sub(r"/{2,}", "/", s)
    if unc:
        s = "/" + s
    return s.rstrip("/").lower()


def record_index(found: list) -> None:
    idx = _read_json(INDEX_PATH, {})
    for f in found:
        idx[norm_key(f.path)] = {"size": f.size, "duration": f.info.get("duration") or 0, "fps": f.info.get("fps") or 0}
    _write_json(INDEX_PATH, idx)


# ================================================================ drive remap (pure)

def _tokens(p: str):
    s = str(p or "").replace("\\", "/")
    lead = "//" if s.startswith("//") else ("/" if s.startswith("/") else "")
    return lead, [x for x in s.split("/") if x]


def _winlike(lead: str, parts: list) -> bool:
    return lead == "//" or bool(parts and re.fullmatch(r"[A-Za-z]:", parts[0]))


def parse_prefix(text: str) -> str:
    """'e', 'E:', 'e drive', 'drive e:' -> 'E:'; anything else is a path prefix, kept as typed."""
    t = str(text or "").strip().strip("\"'")
    m = re.fullmatch(r"(?:the )?(?:drive )?([A-Za-z]):?[\\/]?(?: drive)?", t, re.I)
    if m:
        return m.group(1).upper() + ":"
    return t


def swap_prefix(path: str, old: str, new: str) -> str | None:
    """path with its leading old prefix replaced by new, or None when path is not under old.
    Windows-style prefixes (drive letters, UNC) match case-insensitively. The result keeps the path's own separator."""
    lead, parts = _tokens(path)
    olead, oparts = _tokens(old)
    nlead, nparts = _tokens(new)
    if lead != olead or len(parts) < len(oparts) or not oparts and not olead:
        return None
    win = _winlike(olead, oparts)
    for a, b in zip(parts, oparts):
        if (a.lower() != b.lower()) if win else (a != b):
            return None
    sep = "\\" if "\\" in str(new) else ("/" if "/" in str(new) else ("\\" if "\\" in str(path) else "/"))
    rest = parts[len(oparts):]
    head = (sep * 2 if nlead == "//" else sep if nlead == "/" else "")
    return head + sep.join(nparts + rest)


def swap_drive(path: str, letter: str) -> str | None:
    """E:\\a\\b -> F:\\a\\b for a path that starts with a different drive letter; None otherwise."""
    lead, parts = _tokens(path)
    if lead or not parts or not re.fullmatch(r"[A-Za-z]:", parts[0]) or parts[0][0].upper() == letter[0].upper():
        return None
    return swap_prefix(path, parts[0], letter[0].upper() + ":")


def plan_remap(items: list[dict], old: str | None = None, new: str | None = None, drive: str | None = None,
               offline_only: bool | None = None) -> list[dict]:
    """[{id, name, old, new}] for the items a prefix swap applies to. old+new: every item under old (online ones too,
    unless offline_only). drive only: offline items on any other drive."""
    out = []
    for it in items:
        path = it["path"]
        if drive and not old:
            if not it.get("offline"):
                continue
            np_ = swap_drive(path, drive)
        else:
            if offline_only and not it.get("offline"):
                continue
            np_ = swap_prefix(path, old, new) if old and new else None
        if np_ and norm_key(np_) != norm_key(path):
            out.append({"id": it["id"], "name": it.get("name", ""), "old": path, "new": np_, "duration": it.get("duration") or 0})
    return out


def verify_candidate(row: dict, index: dict, probe=None) -> tuple[str, str]:
    """('ok'|'missing'|'mismatch'|'unverified', detail). A relink is only ok when the new file exists and matches the
    old one by SIZE and DURATION. Reference, best first: the old file on disk, the ingest index, Premiere's duration
    (then only the duration can be checked, which is reported in the detail)."""
    probe = probe or probe_file
    new = row["new"]
    if not os.path.isfile(new):
        return "missing", "not found"
    try:
        nsize = os.path.getsize(new)
    except OSError:
        return "missing", "cannot read"
    ref = None
    if os.path.isfile(row["old"]):
        try:
            ref = {"size": os.path.getsize(row["old"]), "src": "old file"}
        except OSError:
            ref = None
    if ref is None:
        rec = index.get(norm_key(row["old"]))
        if rec:
            ref = {"size": rec.get("size"), "duration": rec.get("duration"), "src": "ingest index"}
    media = ext_of(new) in VIDEO_EXT or ext_of(new) in AUDIO_EXT
    ndur, nfps = 0.0, 0.0
    if media:
        try:
            info = probe(new)
            ndur, nfps = float(info.get("duration") or 0), float(info.get("fps") or 0)
        except SkillError:
            return "mismatch", "unreadable media"
    ref_dur = None
    if ref and ref["src"] == "old file" and media:
        try:
            ref_dur = float(probe(row["old"]).get("duration") or 0)
        except SkillError:
            ref_dur = None
    elif ref and ref.get("duration"):
        ref_dur = float(ref["duration"])
    if ref_dur is None and row.get("duration") and media:
        ref_dur = float(row["duration"])
        ref = ref or {"size": None, "src": "Premiere duration"}
    if ref is None:
        return "unverified", "nothing to compare against"
    tol = (1.0 / nfps if nfps else 1.0 / 24) + 0.011
    if ref.get("size") is not None and int(ref["size"]) != nsize:
        return "mismatch", f"size {nsize} vs {ref['size']} ({ref['src']})"
    if media and ref_dur is not None and abs(ndur - ref_dur) > tol:
        return "mismatch", f"duration {ndur:.2f}s vs {ref_dur:.2f}s ({ref['src']})"
    if media and ref_dur is None:
        return "unverified", "size matches but duration unknown"
    if ref.get("size") is None:
        return "ok", "duration matches, size unverified"
    return "ok", f"size and duration match ({ref['src']})"


# ================================================================ talking to Premiere

def _scan_project(ctx) -> dict:
    return ctx.pp("nimbusIngestScan", {"optionsJson": "{}"}, timeout=90)


def _raw(ctx, value: str | None) -> str | None:
    """The user's own capitals for a captured (lower-cased) value, from the request text."""
    if not value:
        return value
    v = value.strip().strip("\"'")
    text = re.sub(r"\s+", " ", getattr(ctx, "text", "") or "")
    i = text.lower().find(v.lower())
    return text[i:i + len(v)] if i >= 0 else v


def _project_folder(ctx) -> str:
    data = _scan_project(ctx)
    proj = data.get("project") or ""
    if not proj:
        raise SkillError("the project is not saved yet: say 'ingest <folder>' with the folder path")
    return os.path.dirname(proj)


def _folder(ctx, path):
    if path:
        p = os.path.expanduser(_raw(ctx, path))
        if not os.path.isdir(p):
            raise SkillError(f"no such folder: {p}")
        return p
    return _project_folder(ctx)


def _say_plan(plan, r, note, started) -> str:
    c = plan["counts"]
    parts = [f"{n} {k}" for k, n in c.items()]
    out = [f"Ingested {sum(c.values())} files ({', '.join(parts) or 'nothing to import'})"]
    out.append(f"{r.get('imported', 0)} imported, {r.get('skippedExisting', 0)} already in the project")
    if r.get("binsCreated"):
        out.append(f"{r['binsCreated']} bins created")
    if r.get("renamed"):
        out.append(f"{r['renamed']} items renamed (project only, files untouched)")
    if r.get("proxiesAttached"):
        out.append(f"{r['proxiesAttached']} proxies attached")
    if plan["skipped"]:
        out.append(f"{len(plan['skipped'])} skipped ({_skip_summary(plan['skipped'])})")
    bad = list(r.get("missing") or []) + list(r.get("failed") or [])
    if bad:
        out.append(f"{len(bad)} did not import")
    if r.get("errors"):
        out.append("problems: " + "; ".join(r["errors"][:3]))
    if r.get("unverified"):
        out.append("unverified: " + "; ".join(r["unverified"]))
    if note:
        out.append(note)
    out.append(f"{(time.time() - started) * 1000:.0f} ms")
    return ". ".join(out) + "."


def _skip_summary(skipped: list) -> str:
    seen = {}
    for s in skipped:
        seen[s["reason"].split(" (")[0]] = seen.get(s["reason"].split(" (")[0], 0) + 1
    return ", ".join(f"{n} {r}" for r, n in seen.items())


def ingest_folder(ctx, path=None, client=None, rename=None, proxies=True) -> str:
    started = time.time()
    root = _folder(ctx, path)
    tpl, note = get_template(client)
    if isinstance(rename, bool):
        rename = (tpl.get("rename") or "{camera}_{date}_{n}") if rename else None
    scan = scan_folder(root)
    plan = build_plan(scan, tpl, rename=rename, proxies=proxies, root=root)
    if not plan["items"]:
        return f"Nothing to import in {root}" + (f" ({_skip_summary(plan['skipped'])} skipped)" if plan["skipped"] else "") + "."
    with ctx.group("Ingest folder", snapshot=False):
        r = ctx.change("nimbusIngestApply", {"planJson": json.dumps(host_plan(plan))}, undo_steps=lambda x: int(x.get("undoSteps", 1)), timeout=600)
    record_index([f for f in scan["items"]])
    expected = sum(len(g["paths"]) for g in plan["imports"])
    msg = _say_plan(plan, r, note, started)
    seen = int(r.get("imported", 0)) + int(r.get("skippedExisting", 0))
    if seen != expected:
        msg += f" Only {seen} of {expected} confirmed in the project."
    return msg


def make_bins(ctx, client=None) -> str:
    tpl, note = get_template(client)
    bins = static_bins(tpl)
    with ctx.group("Make bin structure", snapshot=False):
        r = ctx.change("nimbusIngestApply", {"planJson": json.dumps({"bins": bins, "imports": [], "items": []})},
                       undo_steps=lambda x: int(x.get("undoSteps", 1)))
    made = int(r.get("binsCreated", 0))
    return (f"Bin structure ready: {', '.join(bins)}. {made} created, {len(bins) - made} already there." + (" " + note if note else ""))


def attach_proxies(ctx) -> str:
    started = time.time()
    data = _scan_project(ctx)
    probe = probe_file
    todo = [i for i in data["items"] if not i.get("offline") and not i.get("hasProxy") and i.get("canProxy", True)
            and ext_of(i["path"]) in VIDEO_EXT]
    if not todo:
        return "No clips need a proxy attached."
    proxy_map = {}
    for d in {os.path.dirname(i["path"]) for i in todo}:
        for base in (d, os.path.dirname(d)):
            for pd in PROXY_DIRS | {"Proxies", "Proxy"}:
                full = os.path.join(base, pd)
                if os.path.isdir(full):
                    for n in os.listdir(full):
                        p = os.path.join(full, n)
                        if ext_of(p) in VIDEO_EXT:
                            proxy_map.setdefault((base.lower(), stem_of(p).lower()), []).append(p)
    rows = []

    def one(i):
        try:
            info = probe(i["path"])
        except SkillError:
            return None
        pr = find_proxy(i["path"], info.get("fps") or 0, info.get("duration") or i.get("duration") or 0, proxy_map, probe)
        return {"id": i["id"], "proxy": pr, "name": i["name"]} if pr else None

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        rows = [r for r in ex.map(one, todo) if r]
    if not rows:
        return f"No matching proxies found for {len(todo)} clips (looked in Proxies/Proxy folders, same name, same duration)."
    with ctx.group("Attach proxies", snapshot=False):
        r = ctx.change("nimbusIngestAttach", {"planJson": json.dumps({"items": [{"id": x["id"], "proxy": x["proxy"]} for x in rows]})},
                       undo_steps=0, timeout=300)
    bad = [x for x in r.get("results", []) if not x.get("ok")]
    msg = f"{r.get('attached', 0)} proxies attached to {len(todo)} clips without one"
    if bad:
        msg += f", {len(bad)} failed ({bad[0].get('error')})"
    if r.get("unverified"):
        msg += ". Unverified: this Premiere cannot confirm proxies with hasProxy()"
    return msg + f". {(time.time() - started) * 1000:.0f} ms. Attached proxies cannot be undone with Ctrl+Z."


def offline_report(ctx) -> dict:
    data = _scan_project(ctx)
    off = [i for i in data["items"] if i.get("offline")]
    roots = {}
    for i in off:
        lead, parts = _tokens(i["path"])
        key = (("//" + "/".join(parts[:2])) if lead == "//" else (parts[0] if parts and re.fullmatch(r"[A-Za-z]:", parts[0]) else
                                                                  "/" + "/".join(parts[:2]) if lead else "/".join(parts[:1])))
        roots.setdefault(key, []).append(i)
    return {"total": len(data["items"]), "offline": len(off), "roots": roots, "items": off}


def say_offline(rep: dict) -> str:
    if not rep["offline"]:
        return f"Nothing is offline: all {rep['total']} media items are linked."
    lines = []
    for root, rows in sorted(rep["roots"].items(), key=lambda kv: -len(kv[1])):
        here = os.path.exists(root + ("\\" if re.fullmatch(r"[A-Za-z]:", root) else ""))
        names = ", ".join(r["name"] for r in rows[:3]) + (" ..." if len(rows) > 3 else "")
        lines.append(f"{len(rows)} under {root} ({'drive is there, files are not' if here else 'not connected'}): {names}")
    return f"{rep['offline']} of {rep['total']} media items are offline. " + "; ".join(lines) + "."


def remap(ctx, old=None, new=None, drive=None, offline_only=None, probe=None) -> str:
    started = time.time()
    data = _scan_project(ctx)
    rows = plan_remap(data["items"], old, new, drive, offline_only)
    if not rows:
        what = f"under {old}" if old else (f"offline and not on {drive}" if drive else "to move")
        return f"No project items {what}."
    index = _read_json(INDEX_PATH, {})
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        verdicts = list(ex.map(lambda r: verify_candidate(r, index, probe), rows))
    good = [r for r, (s, _d) in zip(rows, verdicts) if s == "ok"]
    notes = {s: [] for s in ("missing", "mismatch", "unverified")}
    for r, (s, d) in zip(rows, verdicts):
        if s != "ok":
            notes[s].append(f"{r['name'] or os.path.basename(r['old'])} ({d})")
    done, failed = 0, []
    weak = sum(1 for r, (st, d) in zip(rows, verdicts) if st == "ok" and "size unverified" in d)
    if good:
        _write_json(JOURNAL_PATH, {"time": time.time(), "items": [{"id": g["id"], "old": g["old"], "new": g["new"]} for g in good]})
        with ctx.group("Relink drive", snapshot=False):
            res = ctx.change("nimbusIngestRemap", {"planJson": json.dumps({"items": [{"id": g["id"], "path": g["new"]} for g in good]})},
                             undo_steps=0, timeout=300)
        done = int(res.get("relinked", 0))
        failed = [x for x in res.get("results", []) if not x.get("ok")]
    msg = f"Relinked {done} of {len(rows)}"
    if weak:
        msg += f" ({weak} checked by duration only: the old file is gone and was never ingested here)"
    if notes["missing"]:
        msg += f". Not found: {len(notes['missing'])} ({'; '.join(notes['missing'][:3])})"
    if notes["mismatch"]:
        msg += f". Mismatched, left alone: {len(notes['mismatch'])} ({'; '.join(notes['mismatch'][:3])})"
    if notes["unverified"]:
        msg += f". Could not verify, left alone: {len(notes['unverified'])} ({'; '.join(notes['unverified'][:3])})"
    if failed:
        msg += f". Premiere refused {len(failed)} ({failed[0].get('error')})"
    return msg + f". {(time.time() - started) * 1000:.0f} ms. Relinks cannot be undone with Ctrl+Z: say 'undo the relink' to restore the old paths."


def undo_relink(ctx) -> str:
    j = _read_json(JOURNAL_PATH, None)
    if not j or not j.get("items"):
        return "No relink on record to undo."
    items = [{"id": x["id"], "path": x["old"]} for x in j["items"] if os.path.exists(x["old"])]
    if not items:
        return "The old paths do not exist on this machine, so nothing can be restored."
    with ctx.group("Undo relink", snapshot=False):
        res = ctx.change("nimbusIngestRemap", {"planJson": json.dumps({"items": items})}, undo_steps=0, timeout=300)
    return f"Restored {res.get('relinked', 0)} of {len(j['items'])} old paths."


# ================================================================ commands and tools

_ABS = r"[\"']?(?:[a-z]:[\\/]|\\\\|/|~).+"


@command("ingest_here", r"ingest (?:this|the current|the project|my) (?:project )?folder", r"ingest here", r"ingest (?:the )?project folder",
         examples=["ingest this folder", "ingest the project folder"])
def _ingest_here(ctx):
    return ingest_folder(ctx)


@command("ingest_path", r"ingest (?:the )?(?:folder )?(?P<path>" + _ABS + r")",
         r"import (?:all )?(?:of )?(?:the )?(?:footage|media|clips|files|shots) (?:from|in|at) (?P<path>.+)",
         examples=["ingest D:\\Shoots\\Acme", "ingest /mnt/media/shoot1", "import the footage from E:\\Day 1"])
def _ingest_path(ctx, path):
    return ingest_folder(ctx, path)


@command("ingest_client", r"set ?up (?:the |a |my |new )*project for (?:client )?(?P<client>.+)",
         examples=["set up project for client Acme"])
def _ingest_client(ctx, client):
    return make_bins(ctx, _raw(ctx, client))


@command("ingest_bins", r"(?:make|create|build|set up|add) (?:the |a |my )?(?:default |standard )?bin (?:structure|tree|layout)",
         examples=["make the bin structure", "create the bin tree"])
def _ingest_bins(ctx):
    return make_bins(ctx)


@command("ingest_proxies", r"attach (?:the |any |all |my |existing )*proxies(?: to (?:the )?(?:project|footage|clips))?",
         examples=["attach proxies", "attach the existing proxies"])
def _ingest_proxies(ctx):
    return attach_proxies(ctx)


@command("ingest_offline", r"(?:what|which (?:clips|files|media|items)?)(?:'s| is| are) offline", r"(?:show |give me |run )?(?:the |an )?offline report",
         examples=["what is offline", "offline report"])
def _ingest_offline(ctx):
    return say_offline(offline_report(ctx))


@command("ingest_remap_drive",
         r"(?:the )?drive (?P<old>[a-z]):?(?: drive)? (?:has |was )?moved to (?P<new>[a-z]):?(?: drive)?",
         r"(?:the )?(?:drive|disk) moved from (?P<old>[a-z]):?(?: drive)? to (?P<new>[a-z]):?(?: drive)?",
         r"(?:the )?(?P<old>[a-z]):?(?: drive)? (?:drive )?(?:has |was )?moved to (?P<new>[a-z]):?(?: drive)?",
         examples=["drive moved from e to f", "the E: drive moved to F:"])
def _ingest_remap_drive(ctx, old, new):
    return remap(ctx, parse_prefix(old), parse_prefix(new))


@command("ingest_relink_drive", r"relink (?:everything |all |it |the project )?to (?:the |drive )?(?P<drive>[a-z]):?(?: drive)?",
         examples=["relink to f drive", "relink to drive g"])
def _ingest_relink_drive(ctx, drive):
    return remap(ctx, drive=parse_prefix(drive), offline_only=True)


@command("ingest_relink_prefix", r"relink from (?P<old>.+?) to (?P<new>.+)",
         examples=["relink from E:\\Shoots to F:\\Archive\\Shoots"])
def _ingest_relink_prefix(ctx, old, new):
    return remap(ctx, parse_prefix(_raw(ctx, old)), parse_prefix(_raw(ctx, new)))


@command("ingest_undo_relink", r"undo (?:the |that |my )?(?:last )?(?:relink|drive remap)",
         examples=["undo the relink"])
def _ingest_undo_relink(ctx):
    return undo_relink(ctx)


@tool("ingest_folder", "Ingest a folder into the project by rule: scan, classify (video, audio, music, stills, graphics), group by camera and date, "
      "create the bin tree from the client template, import, skip files already there, optionally rename project items, attach existing proxies.",
      {"path": "folder to ingest; omitted = the project's own folder", "client": "client template name from ~/.nimbus/ingest.json",
       "rename": "true or a rule like '{camera}_{date}_{n}' to rename project items (files are never renamed)", "proxies": "attach found proxies (default true)"},
      keywords=["import", "footage", "bins", "organize", "client", "folder", "cameras"])
def ingest_folder_tool(ctx, path=None, client=None, rename=None, proxies=True):
    return ingest_folder(ctx, path, client, rename, proxies)


@tool("ingest_bins", "Create the standard bin structure (Footage, Audio, Music, Graphics, Stills, Sequences, Exports or a client's template).",
      {"client": "client template name"}, keywords=["bin", "structure", "project setup"])
def ingest_bins_tool(ctx, client=None):
    return make_bins(ctx, client)


@tool("ingest_attach_proxies", "Attach existing proxy files (same name, same duration, in Proxies/Proxy folders) to the project's clips.", {},
      keywords=["proxy", "proxies", "attach"])
def ingest_proxies_tool(ctx):
    return attach_proxies(ctx)


@tool("ingest_offline_report", "List the offline media in the project grouped by folder or drive, and say whether the drive is connected.", {},
      keywords=["offline", "missing", "media", "report"])
def ingest_offline_tool(ctx):
    rep = offline_report(ctx)
    return {"summary": say_offline(rep), "total": rep["total"], "offline": rep["offline"],
            "folders": {k: [r["name"] for r in v] for k, v in rep["roots"].items()}}


@tool("ingest_remap", "Relink media after a drive or folder moved: swap a path prefix, verify each new file by size AND duration, then relink in one batch.",
      {"old": "old prefix or drive letter, e.g. E: or \\\\nas\\share", "new": "new prefix or drive letter", "drive": "only this: relink offline items to this drive letter",
       "offline_only": "true to leave online items alone"}, keywords=["relink", "drive", "moved", "offline", "path"])
def ingest_remap_tool(ctx, old=None, new=None, drive=None, offline_only=None):
    if not (old and new) and not drive:
        raise SkillError("say which prefix moved: old and new, or the drive to relink to")
    return remap(ctx, parse_prefix(old) if old else None, parse_prefix(new) if new else None, parse_prefix(drive) if drive else None,
                 bool(offline_only))


@tool("ingest_undo_relink", "Put the media paths back as they were before the last relink (Premiere cannot undo relinks itself).", {},
      keywords=["undo", "relink", "revert"])
def ingest_undo_tool(ctx):
    return undo_relink(ctx)
