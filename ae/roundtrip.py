"""Send the active After Effects comp to Premiere as a rendered ProRes file ("send to premiere").

LIMIT, said in every reply that matters: there is no public Dynamic Link replace API, so this is a RENDERED FILE, not a
live link. Edit the comp, then "update the premiere render" re-renders to the same file and asks Premiere to refresh it.

  "send to premiere" / "send this comp to premiere" / "render with alpha and put it in premiere" /
  "update the premiere render" / "import this comp into premiere" / "where did the render go" / "premiere me bhej do"
  tool ae_send_to_premiere (action send|update|import_comp|where|probe)

Flow: aeRoundtripInfo (comp facts, alpha guess, source pr2ae id) -> ae.render.render(ctx, comp, prores4444|prores422,
wait=False) -> when the job finishes: write ~/.nimbus/handoff/ae2pr-<id>.json -> if Premiere answers, place the render
(editing.aelink.place_render when it exists, else catalog calls, UNVERIFIED) -> report where the file is.

Second route: "import this comp into premiere" saves the .aep and asks Premiere to importAEComps (needs the Premiere
worktree's fix; detected and reported).

Policies: no dry run, no approval asks. A timeline edit is one undo group on the Premiere side. Nimbus only ever
replaces its OWN previous render of a comp (a file inside renders_dir(); ae.render never overwrites, so an update renders
beside it and swaps it in); it never deletes user media.
"""
from __future__ import annotations

import glob
import json
import ntpath
import os
import re
import threading
import time
import uuid

from .core import SkillError, command, tool

VERSION = 1
AE2PR_KEYS = ("version", "id", "created", "file", "comp", "alpha", "fps", "width", "height", "duration",
              "placeAt", "track", "sourceHandoff")
RENDER_BIN = "After Effects Renders"   # same bin editing.aelink.place_render / nimbusAePlace use
PREMIERE_BIN = RENDER_BIN
LIMIT = "This is a rendered file, not a live link (After Effects has no public Dynamic Link replace API)."
DONE = {"done", "finished", "complete", "completed", "success", "succeeded", "ok"}
FAILED = {"failed", "error", "errored", "stopped", "cancelled", "canceled", "aborted"}

# Every call below that has not run against a real app. The smoke script (tools/smoke_checks/ae_roundtrip.py) exercises each.
UNVERIFIED = [
    "ae.render.render/status job shape (contract A10: id, state, path)",
    "aerender overwriting the previous render at the same path without a numbered suffix",
    "CompItem.comment / marker comments carrying the pr2ae id (A12)",
    "FootageSource.hasAlpha and Layer.trackMatteType for the alpha guess",
    "Premiere importMedia into a bin, then overwriteClip: the catalog only indexes top-level project items",
    "Premiere refreshMedia / replaceMedia (changeMediaPath to the same path) after a re-render",
    "Premiere importAEComp for a named comp (works only after the Premiere worktree fix)",
]

_SPAWN = lambda fn: threading.Thread(target=fn, name="ae-roundtrip", daemon=True).start()  # noqa: E731  tests run it inline
_SLEEP = time.sleep
_PREMIERE = None          # tests replace: object with ping(), call(), optional map_path()/is_remote()
_LOCK = threading.Lock()
PENDING: dict[str, dict] = {}     # job id -> what is being rendered (so "where did the render go" can answer mid-render)
LAST: dict = {}                   # the newest finished roundtrip: {manifest, path, placed, message}


# ================================================================ paths and files

def handoff_dir() -> str:
    d = os.environ.get("NIMBUS_HANDOFF_DIR") or os.path.join(os.path.expanduser("~"), ".nimbus", "handoff")
    os.makedirs(d, exist_ok=True)
    return d


def renders_dir() -> str:
    """Where Nimbus keeps its own After Effects renders. Only files in here are ever overwritten by 'update'."""
    d = os.environ.get("NIMBUS_AE_RENDER_DIR") or os.path.join(os.path.expanduser("~"), ".nimbus", "ae-renders")
    os.makedirs(d, exist_ok=True)
    return d


def new_id() -> str:
    return time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]


def basename(path: str) -> str:
    """File name of a Windows or POSIX path whichever OS Python runs on (the host hands back Windows paths)."""
    return ntpath.basename(str(path)) if ("\\" in str(path) or re.match(r"^[A-Za-z]:", str(path))) else os.path.basename(str(path))


def safe_name(text: str) -> str:
    s = re.sub(r"[^\w.\- ]+", "_", str(text or ""), flags=re.UNICODE).strip(" ._")
    return re.sub(r"\s+", " ", s)[:60] or "comp"


def render_stem(comp: dict, project: str | None = None) -> str:
    cid = comp.get("id")
    proj = safe_name(re.sub(r"\.aepx?$", "", basename(project), flags=re.I)) + "_" if project else ""
    return proj + safe_name(comp.get("name")) + (f"-{cid}" if cid not in (None, "") else "")


def render_path(comp: dict, alpha: bool, project: str | None = None) -> str:
    """Stable per project + comp (id + name), so an update lands on the same file, never piles up _v2, _v3, and two
    projects that both have a comp called "Main" do not share (and overwrite) one file."""
    return os.path.join(renders_dir(), render_stem(comp, project) + ".mov")


def is_ours(path: str) -> bool:
    """True for a file inside renders_dir(): our own output, the only kind 'update' may overwrite."""
    try:
        root = os.path.normcase(os.path.realpath(renders_dir()))
        p = os.path.normcase(os.path.realpath(path))
        return os.path.dirname(p) == root and p.lower().endswith(".mov")
    except (OSError, ValueError):
        return False


def _num(v, what, lo=None):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise SkillError(f"manifest {what} must be a number")
    if lo is not None and v < lo:
        raise SkillError(f"manifest {what} must be {lo} or more")
    return float(v)


def validate_ae2pr(d) -> dict:
    """The ae2pr contract (same checks as the Premiere side). Raises SkillError naming the first problem; returns d."""
    if not isinstance(d, dict):
        raise SkillError("render manifest is not a JSON object")
    for k in AE2PR_KEYS:
        if k not in d:
            raise SkillError(f"render manifest is missing {k}")
    if d["version"] != VERSION:
        raise SkillError(f"render manifest version {d['version']} is not supported")
    if not isinstance(d["id"], str) or not re.fullmatch(r"[A-Za-z0-9._-]+", d["id"]):
        raise SkillError("render manifest id has characters a file name cannot hold")
    if not isinstance(d["file"], str) or not d["file"].strip():
        raise SkillError("render manifest has no file")
    if not isinstance(d["alpha"], bool):
        raise SkillError("render manifest alpha must be true or false")
    if _num(d["fps"], "fps") <= 0:
        raise SkillError("manifest fps must be more than 0")
    for k in ("width", "height"):
        _num(d[k], k, 1)
    _num(d["duration"], "duration", 0)
    if d["placeAt"] is not None:
        _num(d["placeAt"], "placeAt", 0)
    if d["track"] is not None and (isinstance(d["track"], bool) or not isinstance(d["track"], int) or d["track"] < 0):
        raise SkillError("render manifest track must be a whole number, 0 or more")
    if d["sourceHandoff"] is not None and not isinstance(d["sourceHandoff"], str):
        raise SkillError("render manifest sourceHandoff must be text or null")
    return d


def build_manifest(info: dict, file: str, alpha: bool, source: dict | None = None, mid: str | None = None) -> dict:
    c = info["comp"]
    src = source or {}
    return {
        "version": VERSION, "id": mid or new_id(), "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "file": file, "comp": c["name"], "alpha": bool(alpha), "fps": float(c["fps"]), "width": int(c["width"]),
        "height": int(c["height"]), "duration": float(_work_seconds(c)),
        "placeAt": src.get("placeAt"), "track": src.get("track"), "sourceHandoff": src.get("handoff"),
    }


def manifest_path(mid: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9._-]+", mid or ""):
        raise SkillError("handoff id has characters a file name cannot hold")
    return os.path.join(handoff_dir(), f"ae2pr-{mid}.json")


def write_manifest(doc: dict, path: str | None = None) -> str:
    """Validate, then write atomically. path defaults to ae2pr-<id>.json in the handoff folder."""
    validate_ae2pr(doc)
    path = path or manifest_path(doc["id"])
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)
    return path


def read_manifests() -> list[tuple[str, dict]]:
    """Every valid ae2pr manifest (placed ones too), newest first."""
    files = glob.glob(os.path.join(handoff_dir(), "ae2pr-*.json")) + glob.glob(os.path.join(handoff_dir(), "ae2pr-*.json.placed"))
    out = []
    for p in sorted(files, key=os.path.getmtime, reverse=True):
        try:
            with open(p, encoding="utf-8") as f:
                out.append((p, validate_ae2pr(json.load(f))))
        except (OSError, ValueError, SkillError):
            continue
    return out


def find_previous(comp_name: str, comp_id=None, project: str | None = None) -> tuple[str, dict] | None:
    """Our newest earlier render of this comp of this project (file inside renders_dir, named by render_stem)."""
    stem = render_stem({"name": comp_name, "id": comp_id}, project).lower()
    for p, m in read_manifests():
        if m["comp"] != comp_name or not is_ours(m["file"]):
            continue
        if re.fullmatch(re.escape(stem) + r"(?:_v\d+)?", os.path.splitext(basename(m["file"]))[0].lower()):
            return p, m
    return None


# ================================================================ reading the comp

def _work_seconds(c: dict) -> float:
    ws, we = c.get("workStart"), c.get("workEnd")
    if ws is not None and we is not None and we > ws:
        return float(we) - float(ws)
    return float(c.get("duration") or 0)


def comp_info(ctx) -> dict:
    info = ctx.ae("aeRoundtripInfo", {}, timeout=20)
    if not isinstance(info, dict) or not info.get("comp"):
        raise SkillError("open a composition first")
    return info


def detect_alpha(info: dict, force: bool | None = None) -> tuple[bool, str]:
    """(needs alpha, why). A comp needs alpha unless some enabled layer opaquely covers the whole frame (host heuristic).
    force True/False (the user said 'with alpha' / 'without alpha') wins."""
    if force is True:
        return True, "you asked for alpha"
    if force is False:
        return False, "you asked for no alpha"
    cover = info.get("opaqueCover")
    if cover:
        return False, f'"{cover}" covers the whole frame'
    if not info.get("layers"):
        return True, "the comp is empty"
    return True, "no layer covers the whole frame"


_ID = r"([0-9A-Za-z][0-9A-Za-z._-]*)"
TAG = "nimbus-handoff"          # A12 (ae/handoff.py) writes `nimbus-handoff {"id":..,"placeAt":..,"track":..}` into the comp comment


def _tag(texts) -> dict | None:
    for t in texts or []:
        for line in str(t).splitlines():
            line = line.strip()
            if line.lower().startswith(TAG):
                try:
                    d = json.loads(line[len(TAG):].strip())
                except ValueError:
                    continue
                if isinstance(d, dict) and d.get("id"):
                    return {"id": str(d["id"]), "placeAt": d.get("placeAt"), "track": d.get("track")}
    return None


def parse_source_handoff(texts) -> str | None:
    """The pr2ae id A12 left in a comp comment or marker: the `nimbus-handoff {...}` tag first, then looser forms
    ('pr2ae:<id>', 'pr2ae-<id>.json', 'handoff <id>', JSON {"handoff": "<id>"})."""
    tag = _tag(texts)
    if tag:
        return tag["id"]
    for t in texts or []:
        t = str(t)
        try:
            d = json.loads(t)
            if isinstance(d, dict):
                for k in ("sourceHandoff", "handoff", "pr2ae", "id"):
                    if isinstance(d.get(k), str) and d[k]:
                        return d[k]
        except ValueError:
            pass
        m = re.search(r"pr2ae(?:\s+handoff)?[\s:=_-]+(?:id[\s:=]+)?" + _ID, t, re.I)
        if m:
            return re.sub(r"\.json(?:\.placed)?$", "", m.group(1))
        m = re.search(r"handoff[\s:=_-]+" + _ID, t, re.I)
        if m:
            return re.sub(r"\.json(?:\.placed)?$", "", m.group(1))
    return None


def source_of(info: dict) -> dict:
    """{handoff, placeAt, track} for a comp A12 made: from its comment tag, gaps filled from the pr2ae file. track is the
    LOWEST video track of the source clips (the render goes above it). All None when the comp is not from Premiere."""
    texts = info.get("comments")
    tag = _tag(texts)
    hid = tag["id"] if tag else parse_source_handoff(texts)
    out = {"handoff": hid, "placeAt": None, "track": None}
    if tag:
        out["placeAt"], out["track"] = tag.get("placeAt"), tag.get("track")
    if not hid or not re.fullmatch(r"[A-Za-z0-9._-]+", hid):
        return out
    if out["placeAt"] is None or out["track"] is None:
        p = os.path.join(handoff_dir(), f"pr2ae-{hid}.json")
        try:
            with open(p, encoding="utf-8") as f:
                d = json.load(f)
            clips = [c for c in d.get("clips") or [] if c.get("trackType") == "video"] or list(d.get("clips") or [])
            if clips:
                if out["placeAt"] is None:
                    out["placeAt"] = float(min(float(c.get("start") or 0) for c in clips))
                if out["track"] is None:
                    out["track"] = int(min(int(c["track"]) for c in clips))
        except (OSError, ValueError, KeyError, TypeError):
            pass
    return out


# ================================================================ rendering

def _render_module():
    try:
        from . import render
        return render
    except ImportError:
        return None


def _job_id(job) -> str | None:
    if isinstance(job, dict):
        v = job.get("id") or job.get("job_id") or job.get("jobId")
        return None if v is None else str(v)
    return None if job is None else str(job)


def _job_state(job: dict) -> str:
    return str(job.get("state") or job.get("status") or "").lower()


def _job_error(job: dict) -> str:
    return str(job.get("error") or job.get("message") or job.get("reason") or "the render failed")


def start_render(ctx, info: dict, alpha: bool, out_path: str):
    """Queue the render without waiting. Returns the job dict. Says so plainly when ae.render is not there."""
    mod = _render_module()
    if mod is None or not hasattr(mod, "render"):
        raise SkillError("the After Effects render skill (ae.render) is not installed in this build, so Nimbus cannot "
                         "render the comp for Premiere yet")
    template = "prores4444" if alpha else "prores422"
    # work_area=True: the alpha guess, the manifest duration and placement all use the work area, so render exactly that
    job = mod.render(ctx, info["comp"], template, out_path=out_path, wait=False, work_area=True)
    if not isinstance(job, dict):
        job = {"id": _job_id(job)}
    return job


def wait_for(job: dict, timeout: float = 3600.0, every: float = 1.0) -> dict:
    """Poll ae.render.status until the job ends. Returns the final job dict; raises SkillError when it failed."""
    mod = _render_module()
    end = time.monotonic() + timeout
    jid = _job_id(job)
    cur = dict(job)
    while True:
        st = _job_state(cur)
        if st in DONE:
            return cur
        if st in FAILED:
            raise SkillError(_job_error(cur))
        if mod is None or not hasattr(mod, "status") or jid is None:
            return cur                    # a render module without status: trust the file check that follows
        if time.monotonic() > end:
            raise SkillError("the render is still running; check the render queue in After Effects")
        _SLEEP(every)
        got = mod.status(jid)
        if got is None:
            raise SkillError("the render job is gone from the queue")
        cur = dict(cur, **got) if isinstance(got, dict) else cur


# ================================================================ Premiere side

def _pm():
    if _PREMIERE is not None:
        return _PREMIERE
    try:
        import premiere
        return premiere
    except Exception:  # noqa: BLE001
        return None


def premiere_up() -> bool:
    pm = _pm()
    try:
        return bool(pm and pm.ping())
    except Exception:  # noqa: BLE001
        return False


def _aelink(name: str):
    """editing.aelink.<name> when the Premiere skill is in this build, else None."""
    try:
        from editing import aelink
        fn = getattr(aelink, name, None)
        return fn if callable(fn) else None
    except Exception:  # noqa: BLE001
        return None


def _premiere_ctx(pm):
    from editing.core import Context
    return Context(call=pm.call)


def _map(pm, path: str) -> str:
    f = getattr(pm, "map_path", None)
    return f(path) if callable(f) else path


def _batch(pm, steps, timeout=60):
    """nimbusBatch in one round trip (same wire form editing.core.Context.batch uses). Returns the rows."""
    r = pm.call("nimbusBatch", {"stepsJson": json.dumps([{"fn": f, "args": a} for f, a in steps]), "stopOnError": True}, timeout=timeout)
    rows = (r or {}).get("results") if isinstance(r, dict) else None
    if rows is None:
        raise SkillError("Premiere did not answer the batch")
    return rows


def _row(rows, i, what):
    if i >= len(rows):
        raise SkillError(f"Premiere stopped before {what}")
    r = rows[i]
    if not r.get("ok"):
        raise SkillError(f"Premiere could not {what}: {r.get('error')}")
    return r.get("data") or {}


def _video_tracks(tl: dict) -> list[dict]:
    if isinstance(tl.get("videoTracks"), list):
        return tl["videoTracks"]
    t = tl.get("tracks")
    if isinstance(t, dict):
        return list(t.get("video") or [])
    return [x for x in (t or []) if x.get("type", "video") == "video"]


def first_free_track(tl: dict, at: float, length: float, above: int | None) -> int | None:
    """Index of the first video track (counting up from above+1, or 0) with no clip inside [at, at+length)."""
    first = 0 if above is None else above + 1
    end = at + max(length, 0.04)
    for i, tr in enumerate(_video_tracks(tl)):
        idx = int(tr.get("index", i))
        if idx < first:
            continue
        busy = any(float(c.get("start", 0)) < end and float(c.get("end", 0)) > at for c in tr.get("clips") or [])
        if not busy:
            return idx
    return None


def _fallback_place(pm, m: dict) -> tuple[str, str]:
    """Catalog calls only (importMedia, getTimelineState, getProjectItems, overwriteClip, getClipsOnTrack). UNVERIFIED:
    overwriteClip indexes top-level project items, so the render is imported into the project root (not a bin)."""
    path = _map(pm, m["file"])
    step1 = [("getTimelineState", {"sequenceIndex": -1}),
             ("importMedia", {"filePath": path, "binPath": ""}),     # root: overwriteClip only indexes top-level items
             ("getProjectItems", {})]
    if m.get("placeAt") is None:
        step1.append(("getPlayheadPosition", {}))
    rows = _batch(pm, step1)
    tl = _row(rows, 0, "read the timeline")
    imp = _row(rows, 1, "import the render")
    items = (_row(rows, 2, "list project items")).get("items") or []
    at = m.get("placeAt")
    if at is None:
        at = float((_row(rows, 3, "read the playhead")).get("seconds") or 0)
    length = float(m.get("duration") or 0)
    track = first_free_track(tl, float(at), length, m.get("track"))
    if track is None:
        return "imported", (f'Imported the render into the project, but there is no free video track above '
                            f"{_clock(at)}: add a video track and place it (UNVERIFIED path).")
    name = imp.get("name") or os.path.splitext(basename(m["file"]))[0]
    idx = next((int(i["index"]) for i in items if i.get("name") == name and "index" in i), None)
    if idx is None:
        return "imported", (f'Imported "{name}" but could not find it among the top-level project items to place it: Premiere\'s catalog only '
                            f"reaches top-level project items. Drag it onto V{track + 1} at {_clock(at)}, or update the Premiere "
                            "panel so 'bring in the after effects render' can place it (UNVERIFIED).")
    rows = _batch(pm, [("overwriteClip", {"projectItemIndex": idx, "time": float(at), "vTrackIndex": track, "aTrackIndex": 0}),
                       ("getClipsOnTrack", {"trackType": "video", "trackIndex": track})])
    ow = _row(rows, 0, "place the render")
    clips = (_row(rows, 1, "read the track back")).get("clips") or []
    seen = any(abs(float(c.get("start", -1)) - float(at)) < 0.1 for c in clips)
    ok = ow.get("verified") is True and seen
    try:                   # one Nimbus undo operation for "undo everything you just did" (import + overwrite)
        from editing.core import HISTORY
        HISTORY.push("Place After Effects render", 1 if imp.get("alreadyPresent") else 2)
    except Exception:  # noqa: BLE001
        pass
    return ("placed" if ok else "unverified"), (f'Placed "{name}" on V{track + 1} at {_clock(at)}'
                                               + ("" if ok else ", but could not read it back: check the timeline") + " (UNVERIFIED path: catalog calls).")


def place_in_premiere(m: dict) -> tuple[str, str]:
    """(state, sentence). state: placed | unverified | imported | down | error. Never raises for a Premiere problem."""
    pm = _pm()
    if pm is None or not premiere_up():
        return "down", ("Premiere is not answering, so the render is not placed. Say 'bring in the after effects render' "
                        f"in Premiere and it will place {m['file']}.")
    fn = _aelink("place_render")
    try:
        if fn is not None:
            try:
                return "placed", fn(_premiere_ctx(pm), m)
            except (AttributeError, TypeError):
                pass                     # an older editing.Context without what place_render needs: use the catalog
        return _fallback_place(pm, m)
    except SkillError as e:
        return "error", f"Premiere could not place the render: {e}. The file is at {m['file']}; 'bring in the after effects render' in Premiere will retry."
    except Exception as e:  # noqa: BLE001
        return "error", f"Premiere could not place the render ({type(e).__name__}: {e}). The file is at {m['file']}."


def refresh_in_premiere(m: dict) -> tuple[str, str]:
    """After an update: ask Premiere to re-read the same path. UNVERIFIED (refreshMedia, then changeMediaPath to the same file)."""
    pm = _pm()
    if pm is None or not premiere_up():
        return "down", f"Premiere is not answering. Right-click the render in its project panel and choose Refresh Media ({m['file']})."
    try:
        name = os.path.splitext(basename(m["file"]))[0]
        items = _row(_batch(pm, [("getProjectItems", {})]), 0, "list project items").get("items") or []
        idx = next((int(i["index"]) for i in items if i.get("name") in (name, basename(m["file"])) and "index" in i), None)
        if idx is None:
            return "manual", (f'Premiere has "{name}" inside a bin or not at all, and the catalog only refreshes top-level items: '
                              "right-click it and choose Refresh Media (UNVERIFIED path).")
        rows = _batch(pm, [("refreshMedia", {"projectItemIndex": idx}),
                           ("replaceMedia", {"projectItemIndex": idx, "newFilePath": _map(pm, m["file"])})], timeout=60)
        r1 = rows[0] if rows else {}
        r2 = rows[1] if len(rows) > 1 else {}
        if r1.get("ok") or r2.get("ok"):
            return "refreshed", f'Asked Premiere to refresh "{name}" (UNVERIFIED: check the clip shows the new render).'
        return "manual", f"Premiere would not refresh it ({r1.get('error') or r2.get('error')}): right-click it and choose Refresh Media."
    except SkillError as e:
        return "manual", f"Premiere could not refresh the render: {e}. Right-click it and choose Refresh Media."


def _clock(sec) -> str:
    s = float(sec)
    return f"{int(s // 60)}:{s % 60:05.2f}" if s >= 60 else f"{s:.2f}".rstrip("0").rstrip(".") + " s"


# ================================================================ the flows

def _finish(ctx, job: dict, info: dict, alpha: bool, out_path: str, source: dict, place: bool, update_of: tuple | None) -> str:
    """Order matters: render ends -> file checked -> manifest written -> Premiere told. Each step only after the last."""
    jid = _job_id(job)
    try:
        job = wait_for(job)
        done_path = next((job[k] for k in ("result", "out", "path", "output") if isinstance(job.get(k), str) and job[k]), out_path)
        if not os.path.isfile(done_path) or os.path.getsize(done_path) == 0:
            raise SkillError(f"the render finished but {done_path} is missing or empty")
        if update_of and os.path.normcase(done_path) != os.path.normcase(update_of[1]["file"]):
            # ae.render never overwrites (it would add _v2), so the update rendered beside the old file: replace OUR OWN
            # previous render with it. Windows refuses while Premiere holds the old file open.
            final = update_of[1]["file"]
            try:
                os.replace(done_path, final)
            except OSError as e:
                raise SkillError(f"the new render is at {done_path} but could not replace {final} ({e}); close it in Premiere and "
                                 "move it over by hand, or say 'send to premiere' for a new file")
            done_path = final
        if update_of:
            prev_path, prev = update_of
            m = dict(prev, created=time.strftime("%Y-%m-%dT%H:%M:%S%z"), file=done_path, alpha=bool(alpha),
                     fps=float(info["comp"]["fps"]), width=int(info["comp"]["width"]), height=int(info["comp"]["height"]),
                     duration=float(_work_seconds(info["comp"])))
            mpath = write_manifest(m, prev_path)          # same id and file name, so a .placed manifest stays placed
        else:
            m = build_manifest(info, done_path, alpha, source)
            mpath = write_manifest(m)
        if not place:
            state, sentence = "skipped", f"Not sent to Premiere. 'bring in the after effects render' in Premiere will place {done_path}."
        elif update_of:
            state, sentence = refresh_in_premiere(m)
        else:
            state, sentence = place_in_premiere(m)
            if state == "placed":      # editing.aelink.bring_in skips .placed manifests, so it never places this render twice
                try:
                    os.replace(mpath, mpath + ".placed")
                    mpath += ".placed"
                except OSError:
                    pass
        text = f"Rendered {info['comp']['name']} ({'ProRes 4444 with alpha' if alpha else 'ProRes 422'}) to {done_path}. {sentence} {LIMIT}"
        with _LOCK:
            LAST.clear()
            LAST.update(manifest=m, manifestPath=mpath, state=state, message=text)
        ctx.progress(text)
        return text
    except SkillError as e:
        text = f"The render for Premiere failed: {e}"
        with _LOCK:
            LAST.clear()
            LAST.update(state="failed", message=text)
        ctx.progress(text)
        return text
    finally:
        with _LOCK:
            PENDING.pop(jid or "", None)


def send(ctx, alpha: bool | None = None, place: bool = True, wait: bool = False) -> str:
    info = comp_info(ctx)
    needs, why = detect_alpha(info, alpha)
    out = render_path(info["comp"], needs, (info.get("project") or {}).get("path"))       # ae.render never overwrites: a second send lands in <name>_v2.mov
    source = source_of(info)
    job = start_render(ctx, info, needs, out)
    jid = _job_id(job) or "unknown"
    with _LOCK:
        PENDING[jid] = {"comp": info["comp"]["name"], "file": out, "alpha": needs}
    kind = "ProRes 4444 with alpha" if needs else "ProRes 422"
    head = f"Rendering {info['comp']['name']} as {kind} ({why}) to {out}."
    run = lambda: _finish(ctx, job, info, needs, out, source, place, None)  # noqa: E731
    if wait:
        return run()
    _SPAWN(run)
    return head + (" I will put it in Premiere when it finishes." if place else "") + " " + LIMIT


def update(ctx, wait: bool = False) -> str:
    info = comp_info(ctx)
    prev = find_previous(info["comp"]["name"], info["comp"].get("id"), (info.get("project") or {}).get("path"))
    if not prev:
        raise SkillError(f'no earlier Nimbus render of "{info["comp"]["name"]}" to update: say "send to premiere" first')
    p, m = prev
    out = m["file"]
    if not is_ours(out):
        raise SkillError(f"{out} is not one of Nimbus's own renders, so I will not overwrite it")
    needs = bool(m["alpha"])           # keep the format Premiere already has
    stage = os.path.splitext(out)[0] + ".new.mov"
    for stale in (stage, ):             # a leftover of a failed update; ours, so replacing it is fine
        if is_ours(stale) and os.path.isfile(stale):
            os.remove(stale)
    job = start_render(ctx, info, needs, stage)
    jid = _job_id(job) or "unknown"
    with _LOCK:
        PENDING[jid] = {"comp": info["comp"]["name"], "file": out, "alpha": needs}
    run = lambda: _finish(ctx, job, info, needs, out, {}, True, (p, m))  # noqa: E731
    if wait:
        return run()
    _SPAWN(run)
    return f"Re-rendering {info['comp']['name']} over {out}; I will ask Premiere to refresh it when it finishes. {LIMIT}"


def import_comp(ctx) -> str:
    """Second route: save the .aep, then Premiere importAEComps for this comp. Needs the Premiere worktree's fix."""
    saved = ctx.ae("aeRoundtripSaveProject", {}, timeout=60)
    aep, name = saved["path"], saved["compName"]
    pm = _pm()
    if pm is None or not premiere_up():
        return f'Saved {aep}. Premiere is not answering: in Premiere use File > Import and pick the "{name}" composition from it.'
    fn = _aelink("import_comp")
    try:
        if fn is not None:
            return fn(_premiere_ctx(pm), aep, name, PREMIERE_BIN)
        # No editing.aelink.import_comp in this build: the raw catalog call. UNVERIFIED, and the old host function
        # imports the whole project file, so say so.
        r = pm.call("importAEComp", {"aepPath": _map(pm, aep), "compName": name, "targetBin": PREMIERE_BIN}, timeout=120)
        return (f'Asked Premiere to import "{name}" from {aep} (UNVERIFIED: this Premiere panel predates the importAEComps fix, '
                f"so check the project panel; {(r or {}).get('message', '') if isinstance(r, dict) else ''}".rstrip() + ").")
    except SkillError as e:
        return f'Saved {aep}, but Premiere could not import "{name}": {e}. That route needs the Premiere worktree\'s importAEComps fix.'
    except Exception as e:  # noqa: BLE001
        msg = str(e)
        if re.search(r"unsupported|not found|unknown", msg, re.I):
            return f"Saved {aep}. This Premiere panel has no importAEComp yet (needs the Premiere worktree's fix): {msg}"
        return f'Saved {aep}, but Premiere could not import "{name}": {msg}'


def where(ctx=None) -> str:
    with _LOCK:
        pend = list(PENDING.values())
        last = dict(LAST)
    if pend:
        p = pend[-1]
        return f"{p['comp']} is still rendering to {p['file']}."
    if last.get("message"):
        return last["message"]
    ms = read_manifests()
    if not ms:
        return "No After Effects render for Premiere yet: say 'send to premiere' first."
    p, m = ms[0]
    placed = p.endswith(".placed")
    return (f"Last render: {m['file']} ({m['comp']}{', with alpha' if m['alpha'] else ''}). "
            + ("Premiere already placed it." if placed else "Say 'bring in the after effects render' in Premiere to place it.") + f" {LIMIT}")


def probe(ctx) -> dict:
    """Capability probe: what the host and Premiere say they have, plus every call that is still UNVERIFIED."""
    out: dict = {"unverified": list(UNVERIFIED), "limit": LIMIT, "render": bool(_render_module() and hasattr(_render_module(), "render"))}
    try:
        info = comp_info(ctx)
        out["host"] = info.get("caps")
    except SkillError as e:
        out["host"] = f"unavailable: {e}"
    out["premiere"] = premiere_up()
    out["place_render"] = _aelink("place_render") is not None
    out["import_comp"] = _aelink("import_comp") is not None
    return out


# ================================================================ phrases and tool

@command("ae_send_to_premiere",
         r"send (?:it |this |the |that |this comp |the comp |the active comp |the current comp )?(?:comp |composition )?(?:over )?to premiere(?: pro)?",
         r"(?:send|put|drop|place) (?:this |the )?(?:comp |composition )?(?:in|into) premiere(?: pro)?",
         r"premiere me bhej (?:do|de|dena|dijiye)", r"(?:ye |is )?comp (?:ko )?premiere (?:me|mein) bhej (?:do|de)",
         examples=["send to premiere", "send this comp to premiere", "premiere me bhej do"])
def send_cmd(ctx):
    return send(ctx)


@command("ae_send_to_premiere_alpha",
         r"(?:render|send) (?:this |the )?(?:comp |composition )?with alpha(?: channel)?(?: and| then)? (?:put|send|place|drop|bring) (?:it |this )?(?:in|into|to) premiere(?: pro)?",
         r"send (?:this |the )?(?:comp |composition )?to premiere with alpha(?: channel)?",
         examples=["render with alpha and put it in premiere"])
def send_alpha_cmd(ctx):
    return send(ctx, alpha=True)


@command("ae_send_to_premiere_opaque",
         r"send (?:this |the )?(?:comp |composition )?to premiere without alpha(?: channel)?",
         r"(?:render|send) (?:this |the )?(?:comp |composition )?without alpha(?: channel)?(?: and| then)? (?:put|send|place|drop|bring) (?:it |this )?(?:in|into|to) premiere(?: pro)?",
         examples=["send to premiere without alpha"])
def send_opaque_cmd(ctx):
    return send(ctx, alpha=False)


@command("ae_update_premiere_render",
         r"update (?:the |my )?premiere render", r"refresh (?:the |my )?premiere render", r"re-?render (?:it |this |the comp )?(?:for|to|into) premiere(?: pro)?",
         examples=["update the premiere render"])
def update_cmd(ctx):
    return update(ctx)


@command("ae_import_comp_to_premiere",
         r"import (?:this |the |that )?comp(?:osition)? (?:in)?to premiere(?: pro)?",
         examples=["import this comp into premiere"])
def import_cmd(ctx):
    return import_comp(ctx)


@command("ae_where_render",
         r"where(?: did| is| was|'s) (?:the |my |that )?(?:premiere |after effects |ae )?render(?: go| saved| put| end up)?",
         r"where (?:did|is|was) (?:the |my )?(?:premiere |ae )?render (?:file )?(?:go|saved|put)",
         examples=["where did the render go"])
def where_cmd(ctx):
    return where(ctx)


@tool("ae_send_to_premiere",
      "Send the active comp to Premiere as a rendered ProRes file (ProRes 4444 when it has transparency, else ProRes 422), "
      "write the ae2pr handoff, and place it in Premiere when Premiere is up. Also update that render after edits, import the "
      "comp itself via importAEComps, say where the render went, or probe capabilities. A rendered file, not a live link.",
      {"action": "send|update|import_comp|where|probe (default send)", "alpha": "auto|true|false (default auto)",
       "place": "bool, put it in Premiere when done (default true)", "wait": "bool, block until the render is done (default false)"},
      keywords=["premiere", "send", "render", "prores", "alpha", "roundtrip", "dynamic link", "handoff", "update", "import comp",
                "where", "after effects", "export"])
def send_tool(ctx, action: str = "send", alpha="auto", place=True, wait=False):
    action = (action or "send").lower()
    if action not in ("send", "update", "import_comp", "where", "probe"):
        raise SkillError("action must be send, update, import_comp, where or probe")
    force = None if str(alpha).lower() in ("auto", "none", "") else str(alpha).lower() in ("true", "1", "yes", "alpha")
    if action == "send":
        summary = send(ctx, force, bool(place), bool(wait))
    elif action == "update":
        summary = update(ctx, bool(wait))
    elif action == "import_comp":
        summary = import_comp(ctx)
    elif action == "where":
        summary = where(ctx)
    else:
        return {"action": "probe", **probe(ctx)}
    return {"action": action, "summary": summary, "limit": LIMIT}
