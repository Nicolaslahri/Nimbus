"""After Effects link: hand clips to After Effects, bring comps and renders back, check Dynamic Link.

Adobe documents no public "Replace With After Effects Composition" call, so sending a clip is a handoff, not magic:
Nimbus reads the selected clips, writes ~/.nimbus/handoff/pr2ae-<id>.json and the After Effects side picks it up.
Coming back is real scripting: importAEComps / importAllAEComps (UNVERIFIED on a live Premiere, typeof-guarded, see
host/nimbus/dynamiclink.jsx and tools/smoke_checks/pr_aelink.py) and importFiles + overwriteClip for renders.

Handoff files (same format in the After Effects worktree). All times are seconds, track numbers are zero-based:
  pr2ae-<id>.json {"version":1,"id","created","premiereProject","sequence":{"name","fps","width","height"},
                   "clips":[{"name","mediaPath","inPoint","outPoint","start","end","track","trackType"}]}
  ae2pr-<id>.json {"version":1,"id","created","file","comp","alpha":true,"fps","width","height","duration",
                   "placeAt": seconds|null, "track": int|null, "sourceHandoff": "<pr2ae id>"|null}
A placed ae2pr file is renamed to .json.placed so "bring in the render" never places the same render twice.
Names and paths only travel as JSON data to the host; nothing is spliced into script text.
"""
from __future__ import annotations

import glob
import json
import os
import re
import time
import uuid

import premiere

from .core import SkillError, command, tool

VERSION = 1
PR2AE_KEYS = ("version", "id", "created", "premiereProject", "sequence", "clips")
CLIP_KEYS = ("name", "mediaPath", "inPoint", "outPoint", "start", "end", "track", "trackType")
AE2PR_KEYS = ("version", "id", "created", "file", "comp", "alpha", "fps", "width", "height", "duration",
              "placeAt", "track", "sourceHandoff")
RENDER_BIN = "After Effects Renders"
AE_EXT = (".aep", ".aepx")


# ================================================================ handoff files

def handoff_dir() -> str:
    d = os.environ.get("NIMBUS_HANDOFF_DIR") or os.path.join(os.path.expanduser("~"), ".nimbus", "handoff")
    os.makedirs(d, exist_ok=True)
    return d


def new_id() -> str:
    return time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]


def _num(v, what, lo=None):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise SkillError(f"handoff {what} must be a number")
    if lo is not None and v < lo:
        raise SkillError(f"handoff {what} must be {lo} or more")
    return float(v)


def validate_pr2ae(d) -> dict:
    """Raises SkillError naming the first thing wrong; returns d."""
    if not isinstance(d, dict):
        raise SkillError("handoff is not a JSON object")
    for k in PR2AE_KEYS:
        if k not in d:
            raise SkillError(f"handoff is missing {k}")
    if d["version"] != VERSION:
        raise SkillError(f"handoff version {d['version']} is not supported")
    if not isinstance(d["id"], str) or not d["id"]:
        raise SkillError("handoff id must be text")
    seq = d["sequence"]
    if not isinstance(seq, dict) or not all(k in seq for k in ("name", "fps", "width", "height")):
        raise SkillError("handoff sequence needs name, fps, width, height")
    _num(seq["fps"], "sequence fps", 0)
    if not isinstance(d["clips"], list) or not d["clips"]:
        raise SkillError("handoff has no clips")
    for i, c in enumerate(d["clips"]):
        if not isinstance(c, dict) or any(k not in c for k in CLIP_KEYS):
            raise SkillError(f"handoff clip {i + 1} is missing fields")
        if not isinstance(c["mediaPath"], str) or not c["mediaPath"]:
            raise SkillError(f"handoff clip {i + 1} has no media file")
        for k in ("inPoint", "outPoint", "start", "end"):
            _num(c[k], f"clip {i + 1} {k}", 0)
        if c["end"] < c["start"]:
            raise SkillError(f"handoff clip {i + 1} ends before it starts")
        if int(c["track"]) < 0 or c["trackType"] not in ("video", "audio"):
            raise SkillError(f"handoff clip {i + 1} has a bad track")
    return d


def validate_ae2pr(d) -> dict:
    if not isinstance(d, dict):
        raise SkillError("render manifest is not a JSON object")
    for k in ("version", "id", "file"):
        if k not in d:
            raise SkillError(f"render manifest is missing {k}")
    if d["version"] != VERSION:
        raise SkillError(f"render manifest version {d['version']} is not supported")
    if not isinstance(d["file"], str) or not d["file"].strip():
        raise SkillError("render manifest has no file")
    if d.get("placeAt") is not None:
        _num(d["placeAt"], "placeAt", 0)
    if d.get("track") is not None and (isinstance(d["track"], bool) or not isinstance(d["track"], int) or d["track"] < 0):
        raise SkillError("render manifest track must be a whole number, 0 or more")
    if d.get("duration") is not None:
        _num(d["duration"], "duration", 0)
    return d


def build_handoff(host_data: dict, hid: str | None = None) -> dict:
    """The pr2ae document from nimbusAeHandoff's answer."""
    return {
        "version": VERSION, "id": hid or new_id(), "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "premiereProject": host_data.get("premiereProject") or "",
        "sequence": {k: host_data["sequence"].get(k) for k in ("name", "fps", "width", "height")},
        "clips": [{k: c.get(k) for k in CLIP_KEYS} for c in host_data.get("clips") or []],
    }


def write_handoff(doc: dict) -> str:
    """Validates, then writes pr2ae-<id>.json atomically. Returns the path."""
    validate_pr2ae(doc)
    if not re.fullmatch(r"[A-Za-z0-9._-]+", doc["id"]):
        raise SkillError("handoff id has characters a file name cannot hold")
    path = os.path.join(handoff_dir(), f"pr2ae-{doc['id']}.json")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)
    return path


def latest_manifest(sourceHandoff: str | None = None) -> tuple[str, dict]:
    """(path, manifest) of the newest valid ae2pr-*.json that was not placed yet."""
    files = sorted(glob.glob(os.path.join(handoff_dir(), "ae2pr-*.json")), key=os.path.getmtime, reverse=True)
    if not files:
        raise SkillError("no After Effects render is waiting: render from After Effects first (it writes ae2pr-*.json "
                         f"into {handoff_dir()})")
    bad = []
    for p in files:
        try:
            with open(p, encoding="utf-8") as f:
                m = validate_ae2pr(json.load(f))
        except (OSError, ValueError, SkillError) as e:
            bad.append(f"{os.path.basename(p)}: {e}")
            continue
        if sourceHandoff and m.get("sourceHandoff") != sourceHandoff:
            continue
        return p, m
    raise SkillError("no usable After Effects render manifest" + (f" ({bad[0]})" if bad else ""))


def _mark_placed(path: str) -> None:
    try:
        os.replace(path, path + ".placed")
    except OSError:
        pass


# ================================================================ helpers

def clock(sec: float) -> str:
    s = max(0.0, float(sec))
    m, r = divmod(s, 60)
    return f"{int(m):02d}:{r:04.1f}" if m or r >= 10 else f"00:{r:04.1f}"


def _original(ctx, pattern: str, fallback: str | None) -> str | None:
    """Commands match lower-cased text; file paths and comp names are case sensitive, so take them from ctx.text."""
    m = re.search(pattern, ctx.text or "", re.I)
    return m.group(1).strip().strip("\"'") if m else fallback


def _ae_module():
    try:
        import aftereffects  # type: ignore
        return aftereffects
    except Exception:  # noqa: BLE001  (not installed or broken: the AE side is optional)
        return None


def _call_ae_handoff(hid: str, path: str):
    """The After Effects bridge's own entry when it exists. Returns its answer text, or None."""
    mod = _ae_module()
    if not mod:
        return None
    for name in ("handoff", "pick_up_handoff", "pickup_handoff", "pickup"):
        fn = getattr(mod, name, None)
        if callable(fn):
            try:
                r = fn(hid) if name != "handoff" else fn(path)
            except Exception as e:  # noqa: BLE001
                raise SkillError(f"After Effects bridge refused the handoff: {e}") from e
            return str(r) if r else "picked up"
    return None


# ================================================================ send to After Effects

def send(ctx, scope: str = "auto") -> str:
    """Collect the clips and write the handoff. Read only on the timeline, so no undo group."""
    d = ctx.pp("nimbusAeHandoff", {"selectionJson": json.dumps({"scope": scope})}, timeout=20)
    doc = build_handoff(d)
    path = write_handoff(doc)
    n = len(doc["clips"])
    what = doc["clips"][0]["name"] if n == 1 else f"{n} clips"
    skipped = d.get("skipped") or []
    extra = f" ({len(skipped)} without a media file skipped)" if skipped else ""
    note = " Premiere is on another machine, so copy it to the After Effects machine." if premiere.is_remote() else ""
    answered = _call_ae_handoff(doc["id"], path)
    if answered:
        return f"Wrote the handoff for {what}{extra} and After Effects picked it up: {answered}."
    return (f"Wrote the handoff for {what}{extra} to {path}. Premiere has no public way to replace a clip with an "
            f'After Effects comp, so After Effects has to pick it up: say "pick up the Premiere clip" in After Effects.' + note)


@command("ae_send",
         r"(?:send|take|move|hand) (?:this|that|it|these|the selected|the selected clips?|the current|the clip|this clip|these clips|the selection)"
         r"(?: clips?)? (?:to|over to|into) (?:after effects|ae)",
         r"(?:open|edit|work on) (?:this|that|it|these|the selected|the selected clips?|the current|the clip|this clip|these clips|the selection)"
         r"(?: clips?)? in (?:after effects|ae)",
         r"send (?:to|over to) (?:after effects|ae)",
         examples=["send this clip to after effects", "open this in after effects", "send the selected clips to after effects"])
def ae_send_cmd(ctx):
    return send(ctx)


@tool("ae_send", "Send the selected clips (or the clip under the playhead) to After Effects by writing a handoff file the "
      "After Effects side picks up. There is no public Replace With After Effects Composition API.",
      {"scope": "auto|selected|playhead|all, default auto"}, keywords=["after effects", "ae", "dynamic link", "handoff", "send"])
def ae_send_tool(ctx, scope="auto"):
    if scope not in ("auto", "selected", "playhead", "all"):
        raise SkillError("scope is auto, selected, playhead or all")
    return send(ctx, scope)


# ================================================================ import comps

def _check_aep(path: str) -> str:
    p = (path or "").strip().strip("\"'")
    if not p.lower().endswith(AE_EXT) or len(os.path.basename(p)) <= len(os.path.splitext(p)[1]):
        raise SkillError("that is not an After Effects project (.aep or .aepx)")
    if not premiere.is_remote() and not os.path.isfile(p):
        raise SkillError(f"{p} does not exist")
    return p


def _import_report(r: dict, what: str) -> str:
    new = r.get("newItems") or []
    if not r.get("verified"):
        return f"Asked Premiere to import {what} but no new project item showed up: unverified, check the project panel."
    return f"Imported {what}: {', '.join(new[:4])}{' and more' if len(new) > 4 else ''} (in {r.get('targetBin') or 'root'})."


def import_comp(ctx, aep: str, comp: str, bin: str = "") -> str:
    aep = _check_aep(aep)
    comp = (comp or "").strip().strip("\"'")
    if not comp:
        raise SkillError("which comp?")
    with ctx.group("Import After Effects comp"):
        r = ctx.change("importAEComp", {"aepPath": premiere.map_path(aep), "compName": comp, "targetBin": bin or ""},
                       undo_steps=None, timeout=60)
    return _import_report(r, f'comp "{comp}"')


def import_all(ctx, aep: str, bin: str = "", comps: list | None = None) -> str:
    aep = _check_aep(aep)
    args = {"aepPath": premiere.map_path(aep), "targetBin": bin or ""}
    if comps:
        args["compNamesJson"] = json.dumps([str(c) for c in comps])
    with ctx.group("Import After Effects comps"):
        r = ctx.change("importAllAEComps", args, undo_steps=None, timeout=120)
    return _import_report(r, "the comps of " + os.path.basename(aep))


@command("ae_import_comp",
         r"import (?:the )?comp(?:osition)? (?P<comp>.+?) from (?:the )?(?:after effects )?(?:project |file )?(?P<aep>.+\.aepx?)",
         examples=["import comp Lower Third from /home/me/title.aep"])
def ae_import_comp_cmd(ctx, comp, aep):
    comp = _original(ctx, r"comp(?:osition)? (.+?) from ", comp)
    aep = _original(ctx, r" from (?:the )?(?:after effects )?(?:project |file )?(.+\.aepx?)\s*[.!?]*$", aep)
    return import_comp(ctx, aep, comp)


@command("ae_import_all",
         r"import (?:all|every) (?:the )?comp(?:osition)?s(?: in| from) (?:the )?(?:after effects )?(?:project |file )?(?P<aep>.+\.aepx?)",
         examples=["import all comps from /home/me/title.aep"])
def ae_import_all_cmd(ctx, aep):
    aep = _original(ctx, r"(?:in|from) (?:the )?(?:after effects )?(?:project |file )?(.+\.aepx?)\s*[.!?]*$", aep)
    return import_all(ctx, aep)


@tool("ae_import_comp", "Import one named composition (or all of them) from an After Effects .aep into the Premiere project.",
      {"aep": "path to the .aep/.aepx", "comp": "composition name, empty imports all comps", "bin": "target bin name, optional"},
      keywords=["after effects", "comp", "composition", "aep", "dynamic link", "import"])
def ae_import_comp_tool(ctx, aep, comp="", bin=""):
    return import_comp(ctx, aep, comp, bin) if comp else import_all(ctx, aep, bin)


# ================================================================ render comes back

def place_render(ctx, manifest: dict) -> str:
    """Import the AE render named by an ae2pr manifest and overwrite it onto the first free video track above placeAt
    (above the source clip's track when the manifest names one). Everything is one undo group; the host reads the clip back."""
    m = validate_ae2pr(manifest)
    path = m["file"]
    if not premiere.is_remote() and not os.path.isfile(path):
        raise SkillError(f"the After Effects render is missing: {path}")
    at = m.get("placeAt")
    if at is None:
        at = ctx.playhead()
    args = {"path": premiere.map_path(path), "bin": RENDER_BIN, "placeAt": float(at),
            "track": -1 if m.get("track") is None else int(m["track"]),
            "seconds": float(m.get("duration") or 0), "label": str(m.get("comp") or "")}
    with ctx.group("Place After Effects render"):
        r = ctx.change("nimbusAePlace", args, undo_steps=None, timeout=60)
    name = r.get("name") or os.path.basename(path)
    ok = r.get("verified") is True
    got = (f'Placed "{name}" on V{int(r["trackIndex"]) + 1} at {clock(r.get("start", at))}'
           + (f" to {clock(r['end'])}" if r.get("end") is not None else ""))
    return got + ("." if ok else ", unverified: check the timeline.")


def bring_in(ctx, source: str | None = None) -> str:
    path, m = latest_manifest(source)
    out = place_render(ctx, m)
    _mark_placed(path)
    return out


@command("ae_bring_in_render",
         r"(?:bring|put|place|drop) (?:in|back) (?:the )?(?:after effects|ae) (?:render|comp|export|result)",
         r"(?:bring|put|place|drop) (?:the )?(?:after effects|ae) (?:render|comp|export|result)(?: (?:in|back))?(?: in)?",
         r"(?:bring|put|place|drop) (?:in|back) (?:the )?(?:render|result) from (?:after effects|ae)",
         examples=["bring in the after effects render", "place the ae render"])
def ae_bring_in_cmd(ctx):
    return bring_in(ctx)


@tool("ae_place_render", "Place the newest After Effects render (ae2pr manifest) on the timeline, on the first free "
      "video track above the playhead or the source clip.", {"handoff": "pr2ae id to match, optional"},
      keywords=["after effects", "render", "ae", "place", "bring in"])
def ae_place_render_tool(ctx, handoff=""):
    return bring_in(ctx, handoff or None)


# ================================================================ Dynamic Link status

def status(ctx) -> str:
    d = ctx.pp("getDynamicLinkStatus", {}, timeout=30)
    rows = d.get("linkedItems") or []
    if not rows:
        return f"No Dynamic Link items in the project ({d.get('scanned', 0)} items checked)."
    off = [r["name"] for r in rows if r.get("offline")]
    names = ", ".join(r["name"] for r in rows[:5]) + (" and more" if len(rows) > 5 else "")
    return (f"{len(rows)} After Effects link{'s' if len(rows) != 1 else ''}: {names}." +
            (f" Offline: {', '.join(off[:5])}." if off else "") + " (Whether a link is live is unverified; Premiere only reports the .aep file.)")


def refresh(ctx) -> str:
    with ctx.group("Refresh After Effects comps"):
        d = ctx.change("refreshAllDynamicLinks", {}, undo_steps=0, timeout=60)
    if not d.get("linked"):
        return "No After Effects comps in the project to refresh."
    bad = d.get("failed") or []
    out = f"Refreshed {d.get('refreshedCount', 0)} of {d['linked']} After Effects comps."
    return out + (f" Could not refresh: {', '.join(bad[:5])}." if bad else "")


@command("ae_link_status", r"dynamic link status", r"(?:show|check|list) (?:the )?dynamic links?(?: status)?",
         r"(?:are there|do i have) any (?:after effects|ae) (?:links|comps)",
         examples=["dynamic link status", "list the dynamic links"])
def ae_status_cmd(ctx):
    return status(ctx)


@command("ae_refresh", r"refresh (?:all )?(?:the )?(?:after effects|ae) comps", r"refresh (?:all )?(?:the )?dynamic links?",
         examples=["refresh after effects comps", "refresh dynamic links"])
def ae_refresh_cmd(ctx):
    return refresh(ctx)


@tool("ae_link_status", "List the After Effects (Dynamic Link) items in the project, or refresh them all.",
      {"refresh_all": "true to refresh every linked comp"}, keywords=["dynamic link", "after effects", "refresh", "status"])
def ae_link_status_tool(ctx, refresh_all=False):
    return refresh(ctx) if refresh_all in (True, "true", "True", 1) else status(ctx)
