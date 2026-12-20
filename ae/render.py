"""Render a comp in the background with aerender (a child process; After Effects stays usable).

  "render this comp" / "render this comp as prores" / "render with alpha" / "render as png sequence" / "render as mp4" /
  "render all comps" / "render the selected comps" / "render the work area" / "send to media encoder" /
  "render status" / "cancel the render" / "open the render folder" / "ye comp render kar do"; tools ae_render, ae_render_status.

Flow: host aeRenderPrepare (saves the project, finds the comp, lists output-module templates) -> pick a template ->
build the aerender command line -> run it in a worker thread, parsing its PROGRESS lines -> job registry.
The panel never calls renderQueue.render(): it blocks AE's UI past the 30 s bridge timeout.

Everything about aerender here is written from Adobe's documented command line and has never run against a real
After Effects: every such spot is marked VERIFY ON LAPTOP and tools/smoke_checks/ae_render.py checks it live.
"""
from __future__ import annotations

import datetime
import itertools
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from .core import SkillError, command, tool

# ================================================================ templates

# Output-module template names Nimbus asks for (the contract with A11/A13). Scripts cannot create output modules
# reliably, so the user makes them once (Edit > Templates > Output Module).
TEMPLATES = {"prores422": "Nimbus ProRes 422", "prores4444": "Nimbus ProRes 4444 Alpha",
             "png_seq": "Nimbus PNG Sequence", "h264": "Nimbus H264"}

# key -> what the template should be, the container extension, stock names tried when the Nimbus one is missing.
# VERIFY ON LAPTOP: which stock names exist on AE 2026 (the list comes from the template read in aeRenderPrepare).
TEMPLATE_INFO = {
    "prores422": {"ext": "mov", "alpha": False, "label": "ProRes 422",
                  "fallbacks": ["Apple ProRes 422"],
                  "make": "Format QuickTime, Format Options > Video Codec Apple ProRes 422, Channels RGB"},
    "prores4444": {"ext": "mov", "alpha": True, "label": "ProRes 4444 with alpha",
                   "fallbacks": ["High Quality with Alpha", "Lossless with Alpha"],
                   "make": "Format QuickTime, Format Options > Video Codec Apple ProRes 4444, Channels RGB + Alpha, "
                           "Color Straight (Unmatted) so Premiere keeps clean edges (premultiplied only if a plugin asks for it)"},
    "png_seq": {"ext": "png", "alpha": True, "label": "PNG sequence", "sequence": True,
                "fallbacks": ["PNG Sequence", "PNG Sequence with Alpha"],
                "make": "Format PNG Sequence, Channels RGB + Alpha"},
    "h264": {"ext": "mp4", "alpha": False, "label": "H.264",
             "fallbacks": ["H.264 - Match Render Settings - 15 Mbps", "H.264 - Match Render Settings - 5 Mbps"],
             "make": "Format H.264 (modern After Effects only offers it through Media Encoder, so this may not exist)"},
}

ALIASES = {"prores": "prores422", "prores 422": "prores422", "422": "prores422", "prores4444": "prores4444",
           "prores 4444": "prores4444", "4444": "prores4444", "alpha": "prores4444", "png": "png_seq", "png sequence": "png_seq",
           "png seq": "png_seq", "png_seq": "png_seq", "sequence": "png_seq", "mp4": "h264", "h264": "h264", "h.264": "h264",
           "h 264": "h264", "prores422": "prores422"}

RS_TEMPLATE = "Best Settings"          # VERIFY ON LAPTOP: stock render-settings template name on AE 2026

# disk estimate per second of 1080p video, MB (rough; the check only needs the right order of magnitude)
_MB_PER_SEC_1080P = {"prores422": 18.0, "prores4444": 32.0, "png_seq": 45.0, "h264": 2.0}


def resolve_key(template) -> str | None:
    """'prores', 'ProRes 4444', 'mp4', 'png_seq' -> a TEMPLATES key; None when it is not one of ours."""
    t = str(template or "").strip().lower().replace("_", " ") if template else ""
    if not t:
        return None
    if t in TEMPLATES:
        return t
    t2 = re.sub(r"\s+", " ", t.replace("_", " ")).strip()
    if t2 in ALIASES:
        return ALIASES[t2]
    for k, name in TEMPLATES.items():
        if t2 == name.lower():
            return k
    return None


def _how_to(key: str) -> str:
    info = TEMPLATE_INFO[key]
    return (f"There is no {info['label']} output template. Make it once: Edit > Templates > Output Module, New, "
            f"{info['make']}, name it '{TEMPLATES[key]}', OK. Or say 'send to media encoder' to render through Media Encoder")


def choose_template(key_or_name, available: list[str]) -> dict:
    """Pick the output-module template to use from the names After Effects offers.

    -> {"key", "name", "exact" (the Nimbus one), "ext", "alpha", "sequence", "note"}. A name that is not one of the
    four keys is used as typed when After Effects has it (case-insensitive). Raises SkillError saying how to make it."""
    have = [str(a) for a in available or []]
    lower = {h.lower(): h for h in have}
    key = resolve_key(key_or_name)
    if key is None:
        raw = str(key_or_name or "").strip()
        if raw.lower() in lower:
            return {"key": None, "name": lower[raw.lower()], "exact": True, "ext": "mov", "alpha": None, "sequence": False,
                    "note": ""}
        raise SkillError(f"no output template called {raw!r}. Ask for prores, prores with alpha, png sequence or mp4, "
                         f"or name a template from Edit > Templates > Output Module")
    info = TEMPLATE_INFO[key]
    base = {"key": key, "ext": info["ext"], "alpha": info["alpha"], "sequence": bool(info.get("sequence"))}
    want = TEMPLATES[key]
    if want.lower() in lower:
        return dict(base, name=lower[want.lower()], exact=True, note="")
    for fb in info["fallbacks"]:
        if fb.lower() in lower:
            note = f"used the stock template '{lower[fb.lower()]}' because '{want}' does not exist yet"
            if key == "prores4444" and "alpha" in fb.lower():
                note += " (alpha is kept, but it may not be ProRes)"
            return dict(base, name=lower[fb.lower()], exact=False, note=note)
    raise SkillError(_how_to(key))


# ================================================================ naming, disk

def render_dir() -> Path:
    return Path(os.path.expanduser("~")) / "Videos" / "Nimbus" / "AE Renders"


_BAD = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def clean_name(s: str) -> str:
    s = _BAD.sub("_", str(s or "").strip()).strip(" .")
    return re.sub(r"\s+", " ", s)[:80] or "comp"


def pick_output(project: str, comp: str, key: str, folder=None, today: datetime.date | None = None) -> Path:
    """'<project>_<comp>_<date>.<ext>' under Videos/Nimbus/AE Renders, never overwriting (_v2, _v3). A PNG sequence
    gets its own folder holding '<base>_[#####].png'; the returned path is that pattern. Does not create anything."""
    info = TEMPLATE_INFO[key]
    proj = clean_name(re.sub(r"\.aepx?$", "", str(project or ""), flags=re.I)) if project else "Untitled"
    base = f"{proj}_{clean_name(comp)}_{(today or datetime.date.today()).isoformat()}"
    root = Path(folder) if folder else render_dir()
    n = 1
    while True:
        stem = base if n == 1 else f"{base}_v{n}"
        if info.get("sequence"):
            d = root / stem
            if not d.exists():
                return d / f"{stem}_[#####].{info['ext']}"
        else:
            p = root / f"{stem}.{info['ext']}"
            if not p.exists() and not (root.exists() and list(root.glob(f"{glob_escape(stem)}.*"))):
                return p
        n += 1


def glob_escape(s: str) -> str:
    return re.sub(r"([\[\]*?])", r"[\1]", s)


def unique_path(path: str | Path, sequence: bool = False) -> Path:
    """An explicit output the caller chose: still never overwrites (adds _v2). For a sequence the folder is what counts."""
    p = Path(path)
    if sequence:
        d, n = p.parent, 1
        cand = d
        while cand.exists() and any(cand.iterdir()):
            n += 1
            cand = d.with_name(f"{d.name}_v{n}")
        return cand / p.name.replace(d.name, cand.name) if cand != d else p
    n, cand = 1, p
    while cand.exists():
        n += 1
        cand = p.with_name(f"{p.stem}_v{n}{p.suffix}")
    return cand


def estimate_bytes(key: str, seconds: float, width: int = 1920, height: int = 1080) -> int:
    scale = max(width * height, 1) / (1920 * 1080)
    return int(_MB_PER_SEC_1080P[key] * 1_000_000 * max(float(seconds), 0.04) * scale)


def check_disk(folder: Path, need: int, usage=shutil.disk_usage) -> None:
    probe = folder
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    free = usage(str(probe)).free
    if free < need * 1.2:
        raise SkillError(f"not enough disk space for the render: about {need / 1e9:.1f} GB needed, "
                         f"{free / 1e9:.1f} GB free on {probe.anchor or probe}. Free some space or pick another folder")


# ================================================================ the command line

_BASIC_FLAGS = {"-project", "-comp", "-OMtemplate", "-RStemplate", "-output", "-s", "-e", "-sound", "-continueOnMissingFootage"}


def parse_help(text: str) -> set[str]:
    """Flags named in `aerender -help` output (recorded by the smoke check). Returns the set seen."""
    return set(re.findall(r"(?<![\w-])(-[A-Za-z][A-Za-z0-9_]*)", text or ""))


_HELP_CACHE: dict[str, set[str]] = {}


def aerender_flags(aerender, refresh: bool = False) -> set[str]:
    """The flags this aerender understands, read once from `aerender -help`. If it cannot be read, only the
    long-documented basics are assumed (so -mfr is never sent blind). VERIFY ON LAPTOP: whether -help works at all."""
    key = " ".join(_prefix(aerender))
    if not refresh and key in _HELP_CACHE:
        return _HELP_CACHE[key]
    flags: set[str] = set(_BASIC_FLAGS)
    try:
        r = subprocess.run(_prefix(aerender) + ["-help"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=30, creationflags=_no_window())
        seen = parse_help((r.stdout or "") + "\n" + (r.stderr or ""))
        if "-project" in seen:
            flags = seen
    except Exception:  # noqa: BLE001
        pass
    _HELP_CACHE[key] = flags
    return flags


def _prefix(aerender) -> list[str]:
    return [str(a) for a in aerender] if isinstance(aerender, (list, tuple)) else [str(aerender)]


def _no_window() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0


def build_command(aerender, aep: str, comp: str, template: str, out: str, start: int | None = None, end: int | None = None,
                  rs_template: str = RS_TEMPLATE, flags: set[str] | None = None, mfr: bool = True) -> list[str]:
    """argv for aerender (a list: subprocess quotes spaces and non-ASCII for CreateProcess, see cmdline()).

    -mfr ON 100 (multi-frame rendering, AE 22.x+) goes in only when `aerender -help` listed it. -mp, -reuse and
    -sound are never needed: -mp changed meaning with multi-frame rendering. VERIFY ON LAPTOP: -mfr, -sound OFF,
    -continueOnMissingFootage and that -s/-e are frame numbers (this builder treats them as frames)."""
    flags = flags if flags is not None else set(_BASIC_FLAGS)
    cmd = _prefix(aerender) + ["-project", str(aep), "-comp", str(comp), "-OMtemplate", str(template),
                               "-RStemplate", str(rs_template), "-output", str(out)]
    if start is not None:
        cmd += ["-s", str(int(start))]
    if end is not None:
        cmd += ["-e", str(int(end))]
    if mfr and "-mfr" in flags:
        cmd += ["-mfr", "ON", "100"]
    if "-v" in flags:
        cmd += ["-v", "ERRORS_AND_PROGRESS"]      # explicit: the PROGRESS lines are how percent works
    if "-continueOnMissingFootage" in flags:
        cmd.append("-continueOnMissingFootage")
    if "-sound" in flags:
        cmd += ["-sound", "OFF"]
    return cmd


def cmdline(cmd: list[str]) -> str:
    """The command as one string, quoted the way Windows CreateProcess reads it (what a user could paste)."""
    return subprocess.list2cmdline(cmd)


# ================================================================ reading aerender's output

_TC = r"(\d+):(\d{2}):(\d{2})[:;](\d{2})"
_FRAME = re.compile(r"^PROGRESS:\s*" + _TC + r"\s*\((\d+)\)")
_RANGE = re.compile(r"^PROGRESS:\s*(Start|End|Duration):\s*" + _TC, re.I)
_TOTAL = re.compile(r"^PROGRESS:\s*Total Time Elapsed:\s*(.+?)\s*$", re.I)
_OUTPUT = re.compile(r"^PROGRESS:\s*Output To:\s*(.+?)\s*$", re.I)
_ERROR = re.compile(r"^(?:aerender (?:ERROR|Error)\s*:?|After Effects error\s*:)\s*(.*)$", re.I)
# a warning (missing footage with -continueOnMissingFootage) must not fail a render that kept going
_WARN = re.compile(r"^(?:aerender WARNING\s*:?|After Effects warning\s*:)\s*(.*)$", re.I)


def tc_frames(h, m, s, f, fps: float) -> int:
    """h:mm:ss:ff -> frame count at this (integer-rounded) frame rate."""
    return int(round((int(h) * 3600 + int(m) * 60 + int(s)) * round(fps))) + int(f)


def parse_elapsed(text: str) -> float | None:
    t = str(text).strip()
    m = re.fullmatch(r"(\d+):(\d{2}):(\d{2})", t)
    if m:
        return int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3])
    total, found = 0.0, False
    for n, u in re.findall(r"(\d+(?:\.\d+)?)\s*(hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)\b", t, re.I):
        found = True
        total += float(n) * (3600 if u[0].lower() == "h" else 60 if u.lower().startswith("m") else 1)
    return total if found else None


def parse_line(line: str, fps: float = 24.0) -> dict | None:
    """One aerender stdout line -> {"kind": "frame"|"range"|"total"|"output"|"error"|"info", ...} or None.
    Documented shapes: 'PROGRESS: 0:00:01:05 (36): 0 Seconds', 'PROGRESS: Total Time Elapsed: 5 Seconds',
    'PROGRESS: Output To: <path>', 'aerender ERROR: <why>'. VERIFY ON LAPTOP: exact spacing and the Start/End lines."""
    s = line.strip()
    if not s:
        return None
    m = _ERROR.match(s)
    if m:
        return {"kind": "error", "text": m.group(1).strip() or s}
    m = _WARN.match(s)
    if m:
        return {"kind": "warning", "text": m.group(1).strip() or s}
    m = _FRAME.match(s)
    if m:
        return {"kind": "frame", "frame": int(m.group(5)), "timecode": ":".join(m.groups()[:4]),
                "tc_frames": tc_frames(*m.groups()[:4], fps)}
    m = _RANGE.match(s)
    if m:
        return {"kind": "range", "what": m.group(1).lower(), "tc_frames": tc_frames(*m.groups()[1:5], fps)}
    m = _TOTAL.match(s)
    if m:
        return {"kind": "total", "seconds": parse_elapsed(m.group(1)), "text": m.group(1)}
    m = _OUTPUT.match(s)
    if m:
        return {"kind": "output", "path": m.group(1)}
    return {"kind": "info", "text": s} if s.startswith("PROGRESS:") else None


def percent(frame: int, first: int, total: int) -> float:
    """frame is aerender's 1-based counter; first the counter of the first frame asked for; total how many frames."""
    if total <= 0:
        return 0.0
    return max(0.0, min(99.0, 100.0 * (frame - first + 1) / total))


# ================================================================ the job registry

MAX_PARALLEL = max(1, int(os.environ.get("NIMBUS_AE_RENDER_JOBS", "1") or 1))   # VERIFY ON LAPTOP: seats / concurrency
POLL_SECONDS = 1.0
_TAIL = 25

_lock = threading.RLock()
_jobs: dict[str, dict] = {}
_procs: dict[str, subprocess.Popen] = {}
_events: dict[str, threading.Event] = {}
_ids = itertools.count(1)
DONE_HOOKS: list = []          # callables(job_dict) run when a job ends (done or failed)

_PUBLIC = ("id", "comp", "template", "template_name", "out", "aep", "state", "percent", "error", "tail", "started", "ended",
           "elapsed", "frame", "frames", "bytes", "note", "route", "cancelled", "result", "cmd", "queued_at", "warnings")


def _pub(job: dict) -> dict:
    return {k: (list(v) if isinstance(v, list) else v) for k, v in job.items() if k in _PUBLIC}


def jobs() -> list[dict]:
    with _lock:
        return [_pub(j) for j in _jobs.values()]


def status(job_id: str | None = None) -> dict | None:
    """One job's public record (the newest when job_id is empty); None when unknown."""
    with _lock:
        if not job_id:
            return _pub(list(_jobs.values())[-1]) if _jobs else None
        j = _jobs.get(str(job_id))
        return _pub(j) if j else None


def reset() -> None:
    """Forget finished jobs (tests, and 'clear renders')."""
    with _lock:
        for k in [k for k, j in _jobs.items() if j["state"] in ("done", "failed")]:
            _jobs.pop(k, None)
            _events.pop(k, None)


def wait_for(job_id: str, timeout: float | None = None) -> dict | None:
    ev = _events.get(str(job_id))
    if ev:
        ev.wait(timeout)
    return status(job_id)


def _running() -> int:
    return sum(1 for j in _jobs.values() if j["state"] == "rendering")


def _pump() -> None:
    """Start queued jobs while there is room."""
    with _lock:
        for j in _jobs.values():
            if _running() >= MAX_PARALLEL:
                return
            if j["state"] == "queued":
                j["state"] = "rendering"
                j["started"] = time.time()
                threading.Thread(target=_work, args=(j["id"],), name=f"ae-render-{j['id']}", daemon=True).start()


def _finish(job: dict, state: str, error: str = "") -> None:
    with _lock:
        if job["state"] in ("done", "failed"):
            return
        job["state"], job["error"], job["ended"] = state, error, time.time()
        if state == "done":
            job["percent"] = 100.0
        job["elapsed"] = job.get("elapsed") or round(job["ended"] - (job.get("started") or job["ended"]), 2)
        _procs.pop(job["id"], None)
        ev = _events.get(job["id"])
    if ev:
        ev.set()
    for h in list(DONE_HOOKS):
        try:
            h(_pub(job))
        except Exception:  # noqa: BLE001
            pass
    _pump()


def _out_bytes(out: str, sequence: bool) -> int:
    p = Path(out)
    try:
        if sequence:
            return sum(f.stat().st_size for f in p.parent.iterdir() if f.is_file())
        if p.exists():
            return p.stat().st_size
        return sum(f.stat().st_size for f in p.parent.glob(glob_escape(p.stem) + ".*") if f.is_file())
    except OSError:
        return 0


def _find_result(out: str, sequence: bool) -> str | None:
    """The file (or folder, for a sequence) aerender actually wrote. VERIFY ON LAPTOP: aerender may change the extension."""
    p = Path(out)
    try:
        if sequence:
            return str(p.parent) if p.parent.is_dir() and any(f.is_file() for f in p.parent.iterdir()) else None
        if p.exists():
            return str(p)
        hits = sorted(p.parent.glob(glob_escape(p.stem) + ".*"))
        return str(hits[0]) if hits else None
    except OSError:
        return None


def _work(job_id: str) -> None:
    job = _jobs[job_id]
    cmd = job["_argv"]
    seq = job["_sequence"]
    first = job["_first_frame"]
    fps = job["_fps"]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, text=True,
                                encoding="utf-8", errors="replace", bufsize=1, creationflags=_no_window())
    except OSError as e:
        _finish(job, "failed", f"could not start aerender: {e}")
        return
    with _lock:
        _procs[job_id] = proc
        if job.get("cancelled"):
            _kill(proc)
    alive = threading.Event()

    def poll():
        while not alive.wait(POLL_SECONDS):
            job["bytes"] = _out_bytes(job["out"], seq)

    threading.Thread(target=poll, name=f"ae-render-size-{job_id}", daemon=True).start()
    errors: list[str] = []
    total_seen = False
    try:
        for raw in proc.stdout:                                  # type: ignore[union-attr]
            line = raw.rstrip("\r\n")
            if line.strip():
                with _lock:
                    job["tail"] = (job["tail"] + [line])[-_TAIL:]
            ev = parse_line(line, fps)
            if not ev:
                continue
            with _lock:
                if ev["kind"] == "frame":
                    job["frame"] = ev["frame"]
                    job["percent"] = round(percent(ev["frame"], first, job["frames"]), 1)
                elif ev["kind"] == "error":
                    errors.append(ev["text"])
                elif ev["kind"] == "warning":
                    job["warnings"] = (job.get("warnings") or []) + [ev["text"]]
                elif ev["kind"] == "total":
                    total_seen = True
                    job["elapsed"] = ev["seconds"]
        code = proc.wait()
    finally:
        alive.set()
        try:
            proc.stdout.close()                                  # type: ignore[union-attr]
        except Exception:  # noqa: BLE001
            pass
    job["bytes"] = _out_bytes(job["out"], seq)
    if job.get("cancelled"):
        _finish(job, "failed", "cancelled")
        return
    result = _find_result(job["out"], seq)
    if errors:
        _finish(job, "failed", errors[-1])
    elif code != 0:
        _finish(job, "failed", f"aerender exited with code {code}: " + (job["tail"][-1] if job["tail"] else "no output"))
    elif not result:
        _finish(job, "failed", "aerender finished but wrote no output file" +
                ("" if total_seen else " (it never reported Total Time Elapsed)") + ": " + (job["tail"][-1] if job["tail"] else ""))
    else:
        job["result"] = result
        _finish(job, "done")


def _kill(proc: subprocess.Popen) -> None:
    """End the child and what it spawned. Windows: taskkill /T takes the AfterFX render workers too."""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, timeout=15,
                           creationflags=_no_window())
        else:
            proc.terminate()
    except Exception:  # noqa: BLE001
        pass
    try:
        proc.wait(timeout=5)
    except Exception:  # noqa: BLE001
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass


def cancel_jobs(job_id: str | None = None) -> list[dict]:
    """Stop one job (or every queued/rendering one when job_id is empty). Partial output stays on disk."""
    out = []
    with _lock:
        targets = [_jobs[str(job_id)]] if job_id and str(job_id) in _jobs else \
            [] if job_id else [j for j in _jobs.values() if j["state"] in ("queued", "rendering")]
        for j in targets:
            if j["state"] == "queued":
                j["cancelled"] = True
            elif j["state"] == "rendering":
                j["cancelled"] = True
                p = _procs.get(j["id"])
                if p:
                    threading.Thread(target=_kill, args=(p,), daemon=True).start()
            out.append(j)
    for j in out:
        if j["state"] == "queued":
            _finish(j, "failed", "cancelled")
    return [_pub(j) for j in out]


# ================================================================ rendering

def _aerender(override=None):
    if override:
        return override
    try:
        import aftereffects
        found = aftereffects.aerender_path()
    except Exception:  # noqa: BLE001
        found = ""
    if not found:
        raise SkillError("aerender was not found next to After Effects. Reinstall After Effects with the command-line "
                         "renderer, or say 'send to media encoder'")
    return found


def _spec_comp(comp) -> dict:
    if comp in (None, "", "this", "active", "current"):
        return {"comp": "active"}
    if isinstance(comp, (list, tuple)):
        return {"comp": list(comp)}
    if isinstance(comp, dict):
        return {"comp": comp.get("id") if comp.get("id") is not None else comp.get("name")}
    if str(comp).lower() in ("all", "selected"):
        return {"comp": str(comp).lower()}
    return {"comp": comp}


def prepare(ctx, comp=None) -> dict:
    """Host aeRenderPrepare: saves the project, finds the comp(s), lists the templates. -> {aep, project, comps, templates,
    renderSettings, canQueueInAME, aerender}. Raises SkillError (untitled project, no comp, ...)."""
    return ctx.ae("aeRenderPrepare", _spec_comp(comp), timeout=60)


def render(ctx, comp=None, template="prores422", out_path=None, wait=False, work_area: bool = False,
           start: float | None = None, end: float | None = None, aerender=None, folder=None, mfr: bool = True,
           flags: set[str] | None = None, prepared: dict | None = None) -> dict:
    """Queue a background aerender job and return its record (state queued|rendering; done|failed when wait=True).

    comp: None/'active', a name, an id, 'all', 'selected' or a list. For more than one comp the first job is returned with
    a "jobs" list. template: a TEMPLATES key, an alias ('prores', 'mp4', 'png sequence') or an output-module name.
    out_path: a file (never overwritten: _v2) or, with several comps, ignored. start/end in seconds, work_area=True
    uses the comp's work area. Rendering never asks."""
    prep = prepared or prepare(ctx, comp)
    comps = prep.get("comps") or ([prep["comp"]] if prep.get("comp") else [])
    if not comps:
        raise SkillError("no composition to render: open one or name it")
    aep = prep.get("aep")
    if not aep:
        raise SkillError("save the project first (File > Save), After Effects renders from the saved file")
    ar = _aerender(aerender)
    chosen = choose_template(template, prep.get("templates") or [])
    key = chosen["key"] or "prores422"
    flag_set = flags if flags is not None else aerender_flags(ar)
    made = []
    for c in comps:
        fps = float(c.get("fps") or 30)
        total_frames = max(1, int(round(float(c.get("duration") or 0) * fps)))
        s_frame = e_frame = None
        if work_area:
            s_frame = int(round(float(c.get("workStart", 0)) * fps))
            e_frame = max(s_frame, int(round(float(c.get("workEnd", c.get("duration", 0))) * fps)) - 1)
        if start is not None:
            s_frame = int(round(float(start) * fps))
        if end is not None:
            e_frame = max(s_frame or 0, int(round(float(end) * fps)) - 1)
        if s_frame is not None or e_frame is not None:
            frames = (e_frame if e_frame is not None else total_frames - 1) - (s_frame or 0) + 1
        else:
            frames = total_frames
        seconds = frames / fps
        if out_path and len(comps) == 1:
            out = unique_path(out_path, chosen["sequence"])
        else:
            out = pick_output(prep.get("project") or Path(aep).stem, c["name"], key, folder)
        out.parent.mkdir(parents=True, exist_ok=True)
        check_disk(out.parent, estimate_bytes(key, seconds, int(c.get("width") or 1920), int(c.get("height") or 1080)))
        argv = build_command(ar, aep, c["name"], chosen["name"], str(out), s_frame, e_frame, flags=flag_set, mfr=mfr)
        with _lock:
            jid = f"r{next(_ids)}"
            job = {"id": jid, "comp": c["name"], "template": key, "template_name": chosen["name"], "out": str(out),
                   "aep": aep, "state": "queued", "percent": 0.0, "error": "", "tail": [], "started": None, "ended": None,
                   "elapsed": None, "frame": 0, "frames": frames, "bytes": 0, "note": chosen["note"], "route": "aerender",
                   "cancelled": False, "result": None, "warnings": [], "cmd": cmdline(argv), "queued_at": time.time(),
                   "_argv": argv, "_sequence": chosen["sequence"], "_fps": fps, "_first_frame": (s_frame or 0) + 1}
            _jobs[jid] = job
            _events[jid] = threading.Event()
        made.append(jid)
    _pump()
    if wait:
        for jid in made:
            wait_for(jid)
    first = status(made[0])
    if len(made) > 1:
        first["jobs"] = [status(j) for j in made]
    return first


def queue_in_ame(ctx, comp=None, template=None) -> dict:
    """Hand the comp to Adobe Media Encoder (host aeQueueInAME). For H.264 / anything AE cannot write itself.
    VERIFY ON LAPTOP: renderQueue.canQueueInAME and queueInAME(true) behaviour."""
    spec = dict(_spec_comp(comp), template=TEMPLATES.get(resolve_key(template) or "", template) if template else None)
    return ctx.ae("aeQueueInAME", spec, timeout=90)


def open_folder(path=None, opener=None) -> str:
    """Show the render folder in the file manager. Returns the folder opened."""
    target = Path(path) if path else render_dir()
    target.mkdir(parents=True, exist_ok=True)
    if opener:
        opener(str(target))
    elif os.name == "nt":
        os.startfile(str(target))                                # type: ignore[attr-defined]
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(target)],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return str(target)


# ================================================================ words

def describe(j: dict) -> str:
    if j["state"] == "queued":
        return f"{j['comp']} is waiting for its turn"
    if j["state"] == "rendering":
        size = f", {j['bytes'] / 1e6:.0f} MB so far" if j.get("bytes") else ""
        return f"{j['comp']} is rendering, {j['percent']:.0f}% (frame {j['frame']} of {j['frames']}){size}"
    if j["state"] == "done":
        took = f" in {j['elapsed']:.0f} s" if j.get("elapsed") else ""
        return f"{j['comp']} rendered{took}: {j.get('result') or j['out']}"
    return f"{j['comp']} render {'was cancelled' if j.get('cancelled') else 'failed: ' + (j['error'] or 'unknown error')}"


def status_text() -> str:
    js = jobs()
    if not js:
        return "No renders yet."
    live = [j for j in js if j["state"] in ("queued", "rendering")]
    show = live or js[-3:]
    return ". ".join(describe(j) for j in show) + "."


def _start_text(j: dict) -> str:
    s = f"Rendering {j['comp']} as {TEMPLATE_INFO.get(j['template'], {}).get('label', j['template_name'])} to {j['out']}"
    if j.get("jobs") and len(j["jobs"]) > 1:
        s = f"Rendering {len(j['jobs'])} comps one after another into {Path(j['out']).parent}"
    if j["state"] == "queued":
        s += " (queued behind the current render)"
    return s + (". " + j["note"] if j.get("note") else ".")


def _tell(ctx, fn, **kw) -> str:
    return _start_text(render(ctx, **kw))


# ================================================================ commands

_KIND = r"(?:prores 4444|prores 422|prores|png sequence|png seq|mp4|h\.?264|alpha)"


def _tpl(kind):
    return resolve_key(kind) if kind else None


@command("ae_render", r"render (?:this |the |my |current |active )?comp(?:osition)?(?: (?:as|to|in) (?:a |an )?(?P<kind>" + _KIND + r"))?",
         r"render (?:this |the |my )?comp(?:osition)? with alpha(?P<alpha>)", r"render with alpha(?P<alpha2>)",
         r"render (?:it )?(?:as|to) (?:a |an )?(?P<kind2>" + _KIND + r")",
         r"export (?:this |the )?comp(?:osition)? (?:as|to) (?:a |an )?(?P<kind3>" + _KIND + r")",
         r"ye comp render kar do", r"comp render kar do", r"render kar do",
         examples=["render this comp", "render this comp as prores", "render with alpha", "render as mp4",
                   "render as png sequence", "ye comp render kar do"], priority=5)
def render_command(ctx, kind=None, kind2=None, kind3=None, alpha=None, alpha2=None):
    k = kind or kind2 or kind3
    template = "prores4444" if (alpha is not None or alpha2 is not None) else (_tpl(k) or "prores422")
    return _start_text(render(ctx, None, template))


@command("ae_render_all", r"render (?:all|every) (?:the |my )?comps?(?:ositions)?(?: (?:as|to|in) (?:a |an )?(?P<kind>" + _KIND + r"))?",
         r"render (?:the )?whole project(?: (?:as|to|in) (?:a |an )?(?P<kind2>" + _KIND + r"))?",
         examples=["render all comps"], priority=5)
def render_all_command(ctx, kind=None, kind2=None):
    return _start_text(render(ctx, "all", _tpl(kind or kind2) or "prores422"))


@command("ae_render_selected", r"render (?:the )?selected comps?(?:ositions)?(?: (?:as|to|in) (?:a |an )?(?P<kind>" + _KIND + r"))?",
         examples=["render the selected comps"], priority=5)
def render_selected_command(ctx, kind=None):
    return _start_text(render(ctx, "selected", _tpl(kind) or "prores422"))


@command("ae_render_work_area", r"render (?:just )?(?:the |this )?work ?area(?: (?:as|to|in) (?:a |an )?(?P<kind>" + _KIND + r"))?",
         examples=["render the work area"], priority=6)
def render_work_area_command(ctx, kind=None):
    return _start_text(render(ctx, None, _tpl(kind) or "prores422", work_area=True))


@command("ae_send_ame", r"send (?:this |the )?(?:comp(?:osition)? )?to (?:adobe )?media encoder", r"queue (?:this |the )?(?:comp(?:osition)? )?in (?:adobe )?media encoder",
         examples=["send to media encoder"], priority=5)
def send_ame_command(ctx):
    r = queue_in_ame(ctx, None)
    return r.get("message") or f"Queued {r.get('queued', 1)} comp in Media Encoder."


@command("ae_render_status", r"(?:render|rendering) status", r"how(?:'s| is) the render(?:ing)?(?: going)?", r"render progress",
         r"is (?:the|my) render (?:done|finished)", examples=["render status"], priority=5)
def render_status_command(ctx):
    return status_text()


@command("ae_render_cancel", r"(?:cancel|stop|abort|kill) (?:the |this |my |all )?render(?:ing)?s?", examples=["cancel the render"], priority=5)
def render_cancel_command(ctx):
    done = cancel_jobs(None)
    if not done:
        return "Nothing is rendering."
    return "Cancelled " + ", ".join(j["comp"] for j in done) + ". Partly written files stay on disk."


@command("ae_render_folder", r"open (?:the |my )?(?:ae )?render(?:s| output)? (?:folder|directory)", r"show (?:me )?(?:the )?renders?",
         examples=["open the render folder"], priority=5)
def render_folder_command(ctx):
    live = [j for j in jobs() if j.get("out")]
    folder = Path(live[-1]["out"]).parent if live else None
    if folder is not None and "[#" in Path(live[-1]["out"]).name:
        folder = folder.parent
    return "Opened " + open_folder(folder)


# ================================================================ tools

@tool("ae_render", "Render a comp in the background with aerender (After Effects stays usable). Saves the project first. "
      "Output goes to Videos/Nimbus/AE Renders and never overwrites. Returns a job; poll it with ae_render_status. "
      "Use route=ame for Media Encoder (H.264).",
      {"comp": "name, id, 'active' (default), 'all' or 'selected'", "template": "prores422|prores4444 (alpha)|png_seq|h264, or an "
       "output-module name", "out": "output path (optional)", "work_area": "bool, only the work area", "start": "seconds (optional)",
       "end": "seconds (optional)", "route": "aerender (default) | ame", "wait": "bool, block until done (default false)"},
      keywords=["render", "aerender", "export", "prores", "alpha", "png", "sequence", "mp4", "h264", "media encoder", "queue"])
def render_tool(ctx, comp=None, template="prores422", out=None, work_area=False, start=None, end=None, route="aerender", wait=False):
    if str(route or "").lower() in ("ame", "media encoder", "media_encoder"):
        return queue_in_ame(ctx, comp, template)
    j = render(ctx, comp, template or "prores422", out, bool(wait), bool(work_area), start, end)
    j["summary"] = describe(j) if wait else _start_text(j)
    return j


@tool("ae_render_status", "Status of After Effects renders (all, or one job), or cancel one. Each job: id, comp, state "
      "(queued|rendering|done|failed), percent, out, error, tail.",
      {"job": "job id (default: all jobs)", "cancel": "bool, stop the job (or all running ones)"},
      keywords=["render", "status", "progress", "cancel", "stop", "jobs", "done"])
def render_status_tool(ctx, job=None, cancel=False):
    if cancel:
        done = cancel_jobs(job)
        return {"cancelled": done, "summary": "Cancelled " + ", ".join(j["comp"] for j in done) if done else "Nothing to cancel"}
    if job:
        j = status(job)
        if not j:
            raise SkillError(f"no render job {job!r}")
        j["summary"] = describe(j)
        return j
    return {"jobs": jobs(), "summary": status_text()}
