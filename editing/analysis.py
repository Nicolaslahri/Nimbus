"""Analysis cache: look at the footage ahead of time so every other skill can answer instantly.

What it keeps, per source file (never per clip), in the Nimbus cache folder:
  probe       duration, size, frame rate, has video / has audio                       (ffmpeg, instant)
  levels      loudness envelope: one RMS value (dB) per 50 ms, from a 16 kHz mono audio-only decode
  silences    DERIVED from levels for any threshold and minimum length, so no second pass is ever needed
  loudness    integrated loudness, true peak, loudness range (EBU R128 measure, ffmpeg loudnorm)
  scenes      cut times found on a 160 px wide decode (ffmpeg select=scene)
  transcript  word timestamps from local faster-whisper (video.transcribe; already cached by it, copied here too)

Other skills call it like this (all times are in the SOURCE file's own time):
  from editing import analysis
  analysis.silences(path, noise_db=-35, min_len=0.6)     # [(start, end)], computes once, then instant
  analysis.get(path, "transcript", compute=False)         # None when it is not ready yet (never blocks)
  analysis.map_to_timeline(clip, ranges)                  # source ranges -> timeline ranges for one clip

Cache keys: path + file size + modified time (+ the settings that change the answer). An edited or replaced file
gets a new fingerprint, so a stale answer is never served; the old entry is overwritten.

Background: "prepare this timeline" lists the sources on the timeline and queues the missing steps on ONE daemon
thread (cheap steps for every file first, transcripts last). The command returns at once; the timeline stays
usable; "analysis status" shows progress and "cancel the analysis" stops it (the running ffmpeg is killed).
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import threading
import time
from dataclasses import dataclass, field

from .core import NeedsApproval, SkillError, command, tool

VERSION = 1
STEP = 0.05                      # seconds per level window
SILENT_FLOOR = -120.0            # what "-inf" becomes

# cheap steps first for every file; transcripts (slow, GPU) last
ORDER = ["probe", "levels", "scenes", "loudness", "transcript"]
DEFAULT_KINDS = list(ORDER)
QUICK_KINDS = ["probe", "levels", "scenes", "loudness"]
DEFAULTS = {
    "probe": {},
    "levels": {},
    "scenes": {"threshold": 0.3},
    "loudness": {"target": -14.0},
    "transcript": {"language": ""},
}
DERIVED_DEFAULTS = {"silences": {"noise_db": -35.0, "min_len": 0.6}}
ALIASES = {"silence": "silences", "pauses": "silences", "pause": "silences", "words": "transcript",
           "transcripts": "transcript", "transcription": "transcript", "cuts": "scenes", "scene": "scenes",
           "scene cuts": "scenes", "volume": "levels", "level": "levels", "lufs": "loudness", "info": "probe"}
AUDIO_KINDS = {"levels", "loudness", "transcript"}
VIDEO_KINDS = {"scenes"}
LABELS = {"probe": "file details", "levels": "sound levels", "scenes": "scene cuts", "loudness": "loudness",
          "transcript": "transcript", "silences": "pauses"}


def kind_name(kind: str) -> str:
    k = re.sub(r"\s+", " ", str(kind or "").strip().lower())
    k = ALIASES.get(k, k)
    if k not in DEFAULTS and k not in DERIVED_DEFAULTS:
        raise SkillError(f"unknown analysis {kind!r}; choose from {', '.join(ORDER + ['silences'])}")
    return k


# ================================================================ the cache on disk

def cache_dir() -> str:
    d = os.environ.get("NIMBUS_ANALYSIS_DIR")
    if not d:
        if os.name == "nt":
            base = os.environ.get("LOCALAPPDATA")
        else:
            base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
        d = os.path.join(base or os.path.expanduser("~"), "nimbus", "analysis")
    os.makedirs(d, exist_ok=True)
    return d


def fingerprint(path: str) -> tuple[int, int]:
    """(size, modified seconds): what makes a cached answer stale when it changes."""
    try:
        st = os.stat(path)
    except OSError as e:
        raise SkillError(f"cannot read {os.path.basename(path) or path}: {e.strerror or e}") from e
    return st.st_size, int(st.st_mtime)


def _params(kind: str, given: dict) -> dict:
    base = dict(DEFAULTS.get(kind) or DERIVED_DEFAULTS.get(kind) or {})
    for k, v in given.items():
        if k in base and v is not None:
            base[k] = type(base[k])(v) if not isinstance(base[k], str) else str(v)
    return base


def _entry_file(path: str, kind: str, params: dict) -> str:
    ph = hashlib.sha1(os.path.abspath(path).encode("utf-8", "replace")).hexdigest()[:14]
    qh = hashlib.sha1(json.dumps(params, sort_keys=True).encode()).hexdigest()[:8]
    return os.path.join(cache_dir(), f"{ph}-{kind}-{qh}.json")


def _read(file: str, size: int, mtime: int):
    try:
        with open(file, encoding="utf-8") as f:
            e = json.load(f)
    except (OSError, ValueError):
        return None
    if e.get("v") != VERSION or e.get("size") != size or e.get("mtime") != mtime:
        return None
    return e


def _write(file: str, path: str, kind: str, params: dict, size: int, mtime: int, data) -> None:
    e = {"v": VERSION, "path": os.path.abspath(path), "kind": kind, "params": params, "size": size, "mtime": mtime,
         "at": time.time(), "data": data}
    tmp = f"{file}.{os.getpid()}.{threading.get_ident()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(e, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, file)           # atomic: a reader never sees half a file


_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def _key_lock(file: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(file, threading.Lock())


def cache_stats() -> dict:
    n = size = 0
    for f in _entries():
        try:
            size += os.path.getsize(f)
            n += 1
        except OSError:
            pass
    return {"files": n, "bytes": size, "folder": cache_dir()}


def _entries() -> list[str]:
    d = cache_dir()
    return [os.path.join(d, f) for f in os.listdir(d) if f.endswith(".json")]


def prune(max_age_days: float = 90.0) -> int:
    """Delete entries whose source is gone or changed, or that are older than max_age_days. Returns how many."""
    gone, cutoff = 0, time.time() - max_age_days * 86400
    for f in _entries():
        try:
            with open(f, encoding="utf-8") as fh:
                e = json.load(fh)
            st = os.stat(e["path"])
            keep = e.get("v") == VERSION and e["size"] == st.st_size and e["mtime"] == int(st.st_mtime) and e.get("at", 0) > cutoff
        except (OSError, ValueError, KeyError):
            keep = False
        if not keep:
            try:
                os.remove(f)
                gone += 1
            except OSError:
                pass
    return gone


def clear() -> tuple[int, int]:
    """Delete everything in the analysis cache. Returns (files, bytes) removed."""
    n = size = 0
    for f in _entries():
        try:
            s = os.path.getsize(f)
            os.remove(f)
            n, size = n + 1, size + s
        except OSError:
            pass
    return n, size


# ================================================================ pure logic

def parse_levels(text: str, step: float = STEP) -> dict:
    """ffmpeg ametadata output -> {"step", "db": [one RMS value per window]}."""
    db = []
    for m in re.finditer(r"lavfi\.astats\.Overall\.RMS_level=(\S+)", text):
        try:
            v = float(m.group(1))
        except ValueError:
            v = SILENT_FLOOR
        db.append(round(max(SILENT_FLOOR, v) if v == v else SILENT_FLOOR, 1))
    return {"step": step, "db": db}


def silences_from_levels(levels: dict, noise_db: float = -35.0, min_len: float = 0.6,
                         duration: float | None = None) -> list[tuple[float, float]]:
    """Quiet stretches (start, end) in source seconds: windows below noise_db for at least min_len."""
    step, db = float(levels["step"]), levels["db"]
    end_all = float(duration) if duration else len(db) * step
    out, start = [], None
    for i, v in enumerate(db + [0.0]):             # a loud sentinel closes a trailing run
        quiet = i < len(db) and v < noise_db
        if quiet and start is None:
            start = i
        elif not quiet and start is not None:
            a, b = start * step, min(i * step, end_all)
            if b - a >= min_len - 1e-9:
                out.append((round(a, 3), round(b, 3)))
            start = None
    return out


def parse_scenes(text: str, min_gap: float = 0.25) -> list[float]:
    """ffmpeg showinfo output -> cut times, ignoring flashes closer together than min_gap."""
    cuts: list[float] = []
    for m in re.finditer(r"showinfo.*?pts_time:\s*([\d.]+)", text):
        t = round(float(m.group(1)), 3)
        if t > 0 and (not cuts or t - cuts[-1] >= min_gap):
            cuts.append(t)
    return cuts


def timeline_sources(tl: dict) -> list[dict]:
    """Unique media files on a timeline snapshot: [{path, name, used}] in order of first appearance.
    Clips without a file (nested sequences, titles, adjustment layers) are left out."""
    seen: dict[str, dict] = {}
    for kind in ("video", "audio"):
        for t in tl.get("tracks", {}).get(kind, []):
            for c in t.get("clips", []):
                p = (c.get("mediaPath") or "").strip()
                if not p:
                    continue
                row = seen.setdefault(p, {"path": p, "name": os.path.basename(p), "used": 0.0})
                row["used"] += max(0.0, float(c.get("end", 0)) - float(c.get("start", 0)))
    return list(seen.values())


def map_to_timeline(clip: dict, ranges, clamp: bool = True) -> list[tuple[float, float]]:
    """Source-time ranges [(a, b)] -> timeline-time ranges for one clip (in/out points and speed respected).
    Only the part of each range that is inside the clip's used source span comes back."""
    speed = abs(float(clip.get("speed") or 1.0)) or 1.0
    src_in, src_out = float(clip["inPoint"]), float(clip["outPoint"])
    start = float(clip["start"])
    out = []
    for a, b in ranges:
        a2, b2 = (max(a, src_in), min(b, src_out)) if clamp else (a, b)
        if b2 - a2 <= 1e-6:
            continue
        out.append((round(start + (a2 - src_in) / speed, 4), round(start + (b2 - src_in) / speed, 4)))
    return out


# ================================================================ computing (ffmpeg and whisper)

def _video():
    import video
    return video


def _wrap(fn):
    def run(*a, **k):
        v = _video()
        try:
            return fn(v, *a, **k)
        except v.VideoError as e:
            raise SkillError(str(e)) from e
    return run


def _stop(stopped):
    if stopped and stopped():
        raise SkillError("stopped")


@_wrap
def _c_probe(v, path, params, progress, stopped):
    info = v.probe(path, stopped=stopped)
    return {k: info.get(k) for k in ("duration", "has_video", "has_audio", "width", "height", "fps", "audio_codec")}


@_wrap
def _c_levels(v, path, params, progress, stopped):
    chain = ("aformat=sample_fmts=fltp:sample_rates=16000:channel_layouts=mono,asetnsamples=n=800:p=0,"
             "astats=metadata=1:reset=1,ametadata=print:key=lavfi.astats.Overall.RMS_level:file=-")
    r = v._run([v.ffmpeg_path(), "-hide_banner", "-nostdin", "-i", path, "-vn", "-sn", "-af", chain, "-f", "null", "-"],
               timeout=3600, stopped=stopped)
    _stop(stopped)
    lv = parse_levels(r.stdout or "")
    if not lv["db"]:
        raise SkillError("no sound could be read from " + os.path.basename(path))
    return lv


@_wrap
def _c_scenes(v, path, params, progress, stopped):
    thr = float(params["threshold"])
    r = v._run([v.ffmpeg_path(), "-hide_banner", "-nostdin", "-an", "-sn", "-i", path, "-vf",
                f"scale=160:-2,select='gt(scene,{thr})',showinfo", "-f", "null", "-"], timeout=7200, stopped=stopped)
    _stop(stopped)
    if r.returncode != 0 and "showinfo" not in (r.stderr or ""):
        raise SkillError("could not look for scene cuts in " + os.path.basename(path))
    return {"threshold": thr, "cuts": parse_scenes(r.stderr or "")}


@_wrap
def _c_loudness(v, path, params, progress, stopped):
    m = v.measure_loudness(path, float(params["target"]), stopped=stopped)
    keep = ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset")
    return {k: m.get(k) for k in keep}


@_wrap
def _c_transcript(v, path, params, progress, stopped):
    words = v.transcribe(path, progress=progress, stopped=stopped, language=params["language"])
    return {"language": params["language"], "words": words}


COMPUTE = {"probe": _c_probe, "levels": _c_levels, "scenes": _c_scenes, "loudness": _c_loudness,
           "transcript": _c_transcript}


# ================================================================ the public API

def _abs(path: str) -> str:
    if not path:
        raise SkillError("no file given")
    return os.path.abspath(os.path.expanduser(str(path)))


def get(path: str, kind: str, compute: bool = True, progress=None, stopped=None, **params):
    """The analysis of one file. compute=False returns None when it is not cached (never blocks).
    kind: probe | levels | silences | loudness | scenes | transcript. Settings: noise_db, min_len (silences),
    target (loudness), threshold (scenes), language (transcript). Result shapes:
      probe {duration, has_video, has_audio, width, height, fps, audio_codec}   levels {step, db:[...]}
      silences [(start, end)]   loudness {input_i, input_tp, input_lra, ...}   scenes [seconds]
      transcript [{w, s, e}]"""
    kind = kind_name(kind)
    path = _abs(path)
    if kind == "silences":
        p = _params(kind, params)
        lv = get(path, "levels", compute, progress, stopped)
        if lv is None:
            return None
        dur = None
        pr = get(path, "probe", False)
        if pr and pr.get("duration"):
            dur = pr["duration"]
        return silences_from_levels(lv, p["noise_db"], p["min_len"], dur)
    p = _params(kind, params)
    size, mtime = fingerprint(path)
    file = _entry_file(path, kind, p)
    e = _read(file, size, mtime)
    if e is None:
        if not compute:
            return None
        with _key_lock(file):                      # two callers for the same answer: compute once
            e = _read(file, size, mtime)
            if e is None:
                _stop(stopped)
                data = COMPUTE[kind](path, p, progress, stopped)
                _write(file, path, kind, p, size, mtime, data)
                return _shape(kind, data)
    return _shape(kind, e["data"])


def _shape(kind, data):
    if kind == "scenes":
        return list(data["cuts"])
    if kind == "transcript":
        return list(data["words"])
    return data


def peek(path: str, kind: str, **params):
    """Cached answer or None. Never computes, never blocks."""
    return get(path, kind, compute=False, **params)


def has(path: str, kind: str, **params) -> bool:
    try:
        return peek(path, kind, **params) is not None
    except SkillError:
        return False


def silences(path: str, noise_db: float = -35.0, min_len: float = 0.6, compute: bool = True, progress=None,
             stopped=None):
    return get(path, "silences", compute, progress, stopped, noise_db=noise_db, min_len=min_len)


def transcript(path: str, language: str = "", compute: bool = True, progress=None, stopped=None):
    return get(path, "transcript", compute, progress, stopped, language=language)


def loudness(path: str, target: float = -14.0, compute: bool = True, progress=None, stopped=None):
    return get(path, "loudness", compute, progress, stopped, target=target)


def scenes(path: str, threshold: float = 0.3, compute: bool = True, progress=None, stopped=None):
    return get(path, "scenes", compute, progress, stopped, threshold=threshold)


def info(path: str, compute: bool = True, progress=None, stopped=None):
    return get(path, "probe", compute, progress, stopped)


def applicable(kind: str, probe: dict | None) -> bool:
    """Does it make sense to run this step on a file? (no sound -> no levels; no picture -> no scene cuts)"""
    if not probe:
        return True
    if kind in AUDIO_KINDS and not probe.get("has_audio"):
        return False
    if kind in VIDEO_KINDS and not probe.get("has_video"):
        return False
    return True


def coverage(sources: list[dict], kinds: list[str] | None = None) -> dict:
    """How ready a set of sources is, without computing anything:
    {sources, ready, steps, cached, missing: [(path, kind)], offline: [path]}"""
    kinds = [kind_name(k) for k in (kinds or DEFAULT_KINDS)]
    missing, offline, steps, cached, ready = [], [], 0, 0, 0
    for s in sources:
        p = s["path"]
        if not os.path.isfile(p):
            offline.append(p)
            continue
        pr = peek(p, "probe")
        todo = [k for k in kinds if applicable(k, pr)]
        miss = [k for k in todo if not has(p, k)]
        steps += len(todo)
        cached += len(todo) - len(miss)
        missing += [(p, k) for k in miss]
        ready += 0 if miss else 1
    return {"sources": len(sources), "ready": ready, "steps": steps, "cached": cached, "missing": missing,
            "offline": offline}


# ================================================================ the background worker

@dataclass
class Job:
    id: int
    pending: list = field(default_factory=list)       # [(path, kind)]
    total: int = 0
    done: int = 0
    cached: int = 0
    skipped: int = 0
    failed: list = field(default_factory=list)         # [(path, kind, reason)]
    current: str = ""
    state: str = "running"                             # running | done | cancelled
    started: float = field(default_factory=time.time)
    finished: float = 0.0
    cancel: threading.Event = field(default_factory=threading.Event)


_lock = threading.Lock()
_job: Job | None = None
_thread: threading.Thread | None = None
_next_id = 1
_listeners: list = []


def subscribe(fn) -> None:
    """fn(event: dict) is called from the worker: {"type": "task"|"finished", ...}. Errors in fn are ignored."""
    if fn not in _listeners:
        _listeners.append(fn)


def unsubscribe(fn) -> None:
    if fn in _listeners:
        _listeners.remove(fn)


def _emit(ev: dict) -> None:
    for fn in list(_listeners):
        try:
            fn(ev)
        except Exception:  # noqa: BLE001
            pass


def _sort_tasks(tasks):
    return sorted(tasks, key=lambda t: ORDER.index(t[1]))      # stable: files keep their order inside a kind


def prepare(paths: list[str], kinds: list[str] | None = None) -> Job:
    """Queue the missing analysis for these files on the background thread and return at once.
    A job already running takes the new work too (no second thread, no duplicate steps)."""
    global _job, _thread, _next_id
    want = {kind_name(k) for k in (kinds or DEFAULT_KINDS)}
    if "silences" in want:
        want.add("levels")                      # pauses are derived from the levels
    ks = [k for k in ORDER if k in want]
    new, cached = [], 0
    for p in paths:
        p = _abs(p)
        if not os.path.isfile(p):
            continue
        pr = peek(p, "probe")
        for k in ks:
            if not applicable(k, pr):
                continue
            if has(p, k):
                cached += 1
            else:
                new.append((p, k))
    with _lock:
        created = _job is None or _job.state != "running"
        if created:
            _job = Job(id=_next_id)
            _next_id += 1
        job = _job
        queued = {(a, b) for a, b in job.pending}
        fresh = [t for t in new if t not in queued and not (job.current == t[0] + "|" + t[1])]
        job.pending = _sort_tasks(job.pending + fresh)
        job.total += len(fresh)
        job.cached += cached
        if created and not fresh:
            job.state, job.finished = "done", time.time()      # nothing to do: no thread
        elif created:
            _thread = threading.Thread(target=_worker, args=(job,), name="nimbus-analysis", daemon=True)
            _thread.start()
    return job


def _worker(job: Job) -> None:
    try:
        prune()
    except Exception:  # noqa: BLE001
        pass
    while True:
        with _lock:
            if job.cancel.is_set() or not job.pending:
                job.state = "cancelled" if job.cancel.is_set() else "done"
                job.finished = time.time()
                job.current = ""
                break
            path, kind = job.pending.pop(0)
            job.current = f"{path}|{kind}"
        ok, reason = _run_task(job, path, kind)
        with _lock:
            job.done += 1
            job.current = ""
            if reason == "skipped":
                job.skipped += 1
            elif not ok and reason != "stopped":
                job.failed.append((path, kind, reason))
        _emit({"type": "task", "job": job.id, "path": path, "kind": kind, "ok": ok, "reason": reason,
               "done": job.done, "total": job.total})
    _emit({"type": "finished", "job": job.id, "state": job.state, "done": job.done, "total": job.total,
           "failed": len(job.failed)})


def _run_task(job: Job, path: str, kind: str) -> tuple[bool, str]:
    try:
        if kind != "probe":
            pr = get(path, "probe", True, stopped=job.cancel.is_set)
            if not applicable(kind, pr):
                return True, "skipped"
        get(path, kind, True, stopped=job.cancel.is_set)
        return True, ""
    except SkillError as e:
        return False, str(e)
    except Exception as e:  # noqa: BLE001  one bad file must not end the whole job
        return False, f"{type(e).__name__}: {e}"


def cancel() -> bool:
    with _lock:
        if _job is not None and _job.state == "running":
            _job.cancel.set()
            return True
    return False


def wait(timeout: float = 30.0) -> bool:
    """Block up to timeout seconds for the current job to end. True when nothing is running."""
    end = time.time() + timeout
    while time.time() < end:
        with _lock:
            if _job is None or _job.state != "running":
                return True
        time.sleep(0.05)
    with _lock:
        return _job is None or _job.state != "running"


def status() -> dict:
    with _lock:
        j = _job
        if j is None:
            return {"state": "idle", "total": 0, "done": 0}
        cur = j.current.split("|")
        return {"state": j.state, "id": j.id, "total": j.total, "done": j.done, "cached": j.cached,
                "skipped": j.skipped, "failed": [list(f) for f in j.failed],
                "current": {"path": cur[0], "kind": cur[1]} if len(cur) == 2 else None,
                "seconds": round((j.finished or time.time()) - j.started, 1)}


def _name(path: str) -> str:
    return os.path.basename(path) or path


def describe(st: dict | None = None) -> str:
    """The status in plain words."""
    st = st or status()
    if st["state"] == "idle":
        return "Nothing is being analysed."
    left = st["total"] - st["done"]
    fails = st["failed"]
    tail = ""
    if fails:
        first = fails[0]
        tail = f" {len(fails)} could not be done ({_name(first[0])}: {first[2]})."
    if st["state"] == "running":
        cur = st["current"]
        now = f" Now: {LABELS.get(cur['kind'], cur['kind'])} of {_name(cur['path'])}." if cur else ""
        return f"Analysing in the background: {st['done']} of {st['total']} steps done, {left} to go.{now}{tail}"
    word = "Stopped" if st["state"] == "cancelled" else "Finished"
    return f"{word}: {st['done'] - len(fails) - st['skipped']} steps done in {st['seconds']:.0f} s" \
           f"{', ' + str(st['skipped']) + ' not applicable' if st['skipped'] else ''}.{tail}"


# ================================================================ instant commands

def _kinds_from(quick) -> list[str]:
    return list(QUICK_KINDS if quick else DEFAULT_KINDS)


def _timeline_sources(ctx) -> list[dict]:
    srcs = timeline_sources(ctx.timeline())
    if not srcs:
        raise SkillError("there are no media files on this timeline to analyse")
    return srcs


def _start(ctx, quick) -> str:
    srcs = _timeline_sources(ctx)
    kinds = _kinds_from(quick)
    before = coverage(srcs, kinds)
    online = [s["path"] for s in srcs if s["path"] not in before["offline"]]
    off = f" {len(before['offline'])} file{'s are' if len(before['offline']) != 1 else ' is'} offline and skipped." if before["offline"] else ""
    if not online:
        raise SkillError("every media file on this timeline is offline" )
    if not before["missing"]:
        return f"Already prepared: all {len(online)} source files on this timeline are analysed.{off}"
    job = prepare(online, kinds)
    n = len(before["missing"])
    ctx.progress(f"Preparing {len(online)} files in the background")
    return (f"Preparing {len(online)} source file{'s' if len(online) != 1 else ''} in the background: {n} step"
            f"{'s' if n != 1 else ''} to do, {before['cached']} already cached.{off} You can keep editing; "
            f"say 'analysis status' to check." + (" Transcripts come last." if "transcript" in kinds and n > 1 else ""))


@command("analysis_prepare_timeline",
         r"(?:prepare|analy[sz]e|pre-?analy[sz]e|scan) (?:this|the|my) (?:timeline|sequence)"
         r"(?: (?P<quick>without transcripts?|without transcribing|quickly))?",
         r"(?:get|make) (?:this|the|my) (?:timeline|sequence) ready",
         examples=["prepare this timeline", "analyze the timeline", "prepare the sequence without transcripts",
                   "get the timeline ready"])
def analysis_prepare_timeline(ctx, quick=None):
    return _start(ctx, quick)


@command("analysis_check",
         r"(?:analysis|preparation|prep) (?:status|progress)",
         r"how is the (?:analysis|preparation) going",
         r"(?:is|are) (?:the )?(?:timeline|sequence|footage) (?:ready|prepared|analy[sz]ed)",
         r"are you done (?:analy[sz]ing|preparing)",
         examples=["analysis status", "how is the analysis going", "is the timeline ready", "are you done analyzing"])
def analysis_check(ctx):
    st = status()
    text = describe(st)
    try:
        cov = coverage(timeline_sources(ctx.timeline()))
    except SkillError:
        return text
    if cov["sources"]:
        text += f" Timeline: {cov['ready']} of {cov['sources'] - len(cov['offline'])} source files fully analysed."
    return text


@command("analysis_cancel",
         r"(?:cancel|stop) (?:the )?(?:analysis|preparation|preparing)(?: of the timeline)?",
         r"stop analy[sz]ing(?: the timeline)?",
         examples=["cancel the analysis", "stop analyzing", "stop the preparation"])
def analysis_cancel(ctx):
    if not cancel():
        return "Nothing is being analysed."
    wait(5)
    st = status()
    return f"Stopped the analysis after {st['done']} of {st['total']} steps. What finished stays cached."


@command("analysis_clear_cache",
         r"(?:clear|empty|wipe|delete) (?:the )?analysis cache",
         examples=["clear the analysis cache", "wipe the analysis cache"])
def analysis_clear_cache(ctx):
    return _clear(ctx)


def _clear(ctx) -> str:
    s = cache_stats()
    if s["files"] == 0:
        return "The analysis cache is already empty."
    if not ctx.approved:
        raise NeedsApproval(f"Delete the analysis cache ({s['files']} entries, {s['bytes'] / 1e6:.1f} MB)?",
                            ["Transcripts and loudness would have to be computed again.",
                             "Your media and project are not touched."])
    cancel()
    wait(5)
    n, size = clear()
    left = cache_stats()["files"]
    if left:
        return f"Deleted {n} entries ({size / 1e6:.1f} MB), but {left} could not be removed."
    return f"Deleted the analysis cache: {n} entries, {size / 1e6:.1f} MB."


# ================================================================ AI tools

def _kinds_arg(kinds) -> list[str] | None:
    if kinds in (None, "", [], "all"):
        return None
    if isinstance(kinds, str):
        kinds = [k for k in re.split(r"[,\s]+", kinds) if k]
    return [kind_name(k) for k in kinds]


@tool("analysis_prepare",
      "Analyse the media on the timeline (or given files) in the background so later edits are instant: sound levels "
      "(pauses), scene cuts, loudness, transcripts. Returns at once; poll analysis_status.",
      {"kinds": "optional list or comma text from levels,silences,scenes,loudness,transcript (default all)",
       "paths": "optional list of media file paths (default: every file on the active timeline)",
       "wait_seconds": "optional 0-30: wait this long for it to finish before answering"},
      keywords=["prepare", "analyse", "analyze", "transcribe", "background", "cache", "precompute", "scan footage"])
def analysis_prepare_tool(ctx, kinds=None, paths=None, wait_seconds=0):
    ks = _kinds_arg(kinds)
    if paths:
        srcs = [{"path": _abs(p)} for p in ([paths] if isinstance(paths, str) else paths)]
    else:
        srcs = _timeline_sources(ctx)
    cov = coverage(srcs, ks)
    online = [s["path"] for s in srcs if s["path"] not in cov["offline"]]
    if not online:
        raise SkillError("none of those media files can be found on disk")
    if cov["missing"]:
        prepare(online, ks)
        w = max(0.0, min(30.0, float(wait_seconds or 0)))
        if w:
            wait(w)
    return describe() if cov["missing"] else f"Already analysed: {len(online)} files."


@tool("analysis_status", "How far the background analysis is, and how much of the timeline is already analysed.",
      {}, keywords=["progress", "analysis", "ready", "background"])
def analysis_status_tool(ctx):
    return analysis_check(ctx)


def _preview_words(words, start, end, cap=400):
    sel = [w for w in words if (start is None or w["e"] >= start) and (end is None or w["s"] <= end)]
    return sel[:cap], len(sel)


@tool("analysis_get",
      "Read cached analysis of one media file: probe, levels (summary), silences, loudness, scenes, transcript. "
      "Times are in the file's own time. compute=false (default) never waits: it says when the answer is not ready.",
      {"path": "media file path", "kind": "probe|levels|silences|loudness|scenes|transcript",
       "compute": "true to do the analysis now (can take minutes for transcripts)",
       "noise_db": "silences: below this dB counts as quiet (default -35)", "min_len": "silences: shortest pause in seconds (default 0.6)",
       "target": "loudness target LUFS (default -14)", "threshold": "scenes: 0-1, lower finds more cuts (default 0.3)",
       "start": "transcript: only words from this second", "end": "transcript: only words up to this second"},
      keywords=["silences", "pauses", "transcript", "words", "loudness", "scene cuts", "cached"])
def analysis_get_tool(ctx, path, kind, compute=False, noise_db=None, min_len=None, target=None, threshold=None,
                      start=None, end=None):
    k = kind_name(kind)
    given = {"noise_db": noise_db, "min_len": min_len, "target": target, "threshold": threshold}
    data = get(path, k, bool(compute), ctx.progress, ctx.stopped, **{a: b for a, b in given.items() if b is not None})
    if data is None:
        return {"ready": False, "kind": k, "hint": "not analysed yet: call analysis_prepare, or analysis_get with compute=true"}
    out = {"ready": True, "kind": k}
    if k == "silences":
        out.update(count=len(data), total_seconds=round(sum(b - a for a, b in data), 2),
                   silences=[[a, b] for a, b in data[:200]], truncated=len(data) > 200)
    elif k == "scenes":
        out.update(count=len(data), cuts=data[:300], truncated=len(data) > 300)
    elif k == "levels":
        db = data["db"]
        out.update(step=data["step"], windows=len(db), average_db=round(sum(db) / len(db), 1), loudest_db=max(db),
                   quietest_db=min(db))
    elif k == "transcript":
        s = float(start) if start is not None else None
        e = float(end) if end is not None else None
        sel, n = _preview_words(data, s, e)
        out.update(word_count=n, text=" ".join(w["w"] for w in sel), words=sel, truncated=n > len(sel))
    else:
        out["data"] = data
    return out


@tool("analysis_clear", "Delete the analysis cache (asks first). Use only when the user asks to free space or reset it.",
      {}, keywords=["cache", "clear", "reset"])
def analysis_clear_tool(ctx):
    return _clear(ctx)
