"""Bring a Premiere clip (or the selected clips) into After Effects as a comp (host: host/nimbus/handoff.jsx).

  "send this clip to after effects" / "pick up the premiere clip" / "bring in the clip from premiere" /
  "open the premiere selection here" / "premiere wali clip yahan lao"; tool ae_handoff_from_premiere.

Two sources for the clip list:
  1. the live Premiere selection through premiere.call("nimbusTimeline") (read only), written by us as
     ~/.nimbus/handoff/pr2ae-<id>.json in the contract format;
  2. the newest pr2ae-*.json in that folder younger than 10 minutes, or one named by id or path.
Then ONE host call (aeHandoffImport) does the import, the comp, the layers and the undo group. Names and paths are
sent as JSON data only. The comp comment carries `nimbus-handoff {"id":..,"placeAt":..,"track":..}` so the send-back
skill knows where the render goes in Premiere (parse_comment below is the reader).
"""
from __future__ import annotations

import glob
import json
import os
import re
import time
import uuid

from .core import SkillError, command, tool

VERSION = 1
MAX_AGE = 600.0                       # seconds: a handoff file older than this must be named
COMMENT_TAG = "nimbus-handoff"
CLIP_KEYS = ("name", "mediaPath", "inPoint", "outPoint", "start", "end", "track", "trackType")
OPEN_AE = "open After Effects and the Nimbus AE panel, then ask again"
_DOWN = re.compile(r"not running|not answering|panel|connect|refused|timed out|no response|socket", re.I)


# ================================================================ comment tag (read by A11's send-back)

def format_comment(hid: str, place_at, track) -> str:
    """Same text the host writes: `nimbus-handoff {"id":"..","placeAt":12.5,"track":0}`."""
    return f"{COMMENT_TAG} " + json.dumps({"id": str(hid), "placeAt": place_at, "track": track}, separators=(",", ":"),
                                          ensure_ascii=False)


def parse_comment(text) -> dict | None:
    """{"id","placeAt","track"} from a comp comment, or None when it carries no handoff tag."""
    if not isinstance(text, str):
        return None
    for line in text.splitlines():
        line = line.strip()
        if line.lower().startswith(COMMENT_TAG):
            try:
                d = json.loads(line[len(COMMENT_TAG):].strip())
            except ValueError:
                return None
            if isinstance(d, dict) and d.get("id"):
                return {"id": str(d["id"]), "placeAt": d.get("placeAt"), "track": d.get("track")}
    return None


# ================================================================ handoff files

def handoff_dir() -> str:
    d = os.environ.get("NIMBUS_HANDOFF_DIR") or os.path.join(os.path.expanduser("~"), ".nimbus", "handoff")
    os.makedirs(d, exist_ok=True)
    return d


def new_id() -> str:
    return time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]


def _num(v, what: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise SkillError(f"handoff {what} must be a number")
    return float(v)


def validate(d) -> dict:
    """Raises SkillError naming the first thing wrong; returns d. A clip without a media file is allowed here: the
    host flags it per clip instead of refusing the whole handoff."""
    if not isinstance(d, dict):
        raise SkillError("the handoff is not a JSON object")
    for k in ("version", "id", "sequence", "clips"):
        if k not in d:
            raise SkillError(f"the handoff is missing {k}")
    if d["version"] != VERSION:
        raise SkillError(f"handoff version {d['version']} is not supported (this Nimbus reads version {VERSION})")
    if not isinstance(d["id"], str) or not re.fullmatch(r"[A-Za-z0-9._-]+", d["id"]):
        raise SkillError("the handoff id must be letters, digits, dots, dashes or underscores")
    seq = d["sequence"]
    if not isinstance(seq, dict) or any(k not in seq for k in ("fps", "width", "height")):
        raise SkillError("the handoff sequence needs fps, width and height")
    if _num(seq["fps"], "sequence fps") <= 0 or _num(seq["width"], "sequence width") < 4 or _num(seq["height"], "sequence height") < 4:
        raise SkillError("the handoff sequence size or frame rate is not usable")
    if not isinstance(d["clips"], list) or not d["clips"]:
        raise SkillError("the handoff has no clips")
    for i, c in enumerate(d["clips"], 1):
        if not isinstance(c, dict) or any(k not in c for k in CLIP_KEYS):
            raise SkillError(f"handoff clip {i} is missing fields")
        if not isinstance(c["name"], str) or not isinstance(c["mediaPath"], str):
            raise SkillError(f"handoff clip {i} needs a text name and media path")
        for k in ("inPoint", "outPoint", "start", "end"):
            if _num(c[k], f"clip {i} {k}") < 0:
                raise SkillError(f"handoff clip {i} {k} is negative")
        if c["end"] < c["start"]:
            raise SkillError(f"handoff clip {i} ends before it starts")
        if isinstance(c["track"], bool) or not isinstance(c["track"], int) or c["track"] < 0 or c["trackType"] not in ("video", "audio"):
            raise SkillError(f"handoff clip {i} has a bad track")
    return d


def write_manifest(doc: dict) -> str:
    validate(doc)
    path = os.path.join(handoff_dir(), f"pr2ae-{doc['id']}.json")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)
    return path


def read_manifest(path: str, *, named: bool, now: float | None = None) -> dict:
    """Load and validate one pr2ae file. Unless named, it must be younger than MAX_AGE."""
    try:
        age = (now or time.time()) - os.path.getmtime(path)
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
    except OSError as e:
        raise SkillError(f"could not read {os.path.basename(path)}: {e.strerror or e}") from e
    except ValueError as e:
        raise SkillError(f"{os.path.basename(path)} is not valid JSON: {e}") from e
    if not named and age > MAX_AGE:
        raise SkillError(f"the newest Premiere handoff ({os.path.basename(path)}) is {int(age // 60)} minutes old: send the clip "
                         "again from Premiere, or name it, e.g. \"pick up handoff " + str(d.get("id", "<id>")) + "\"")
    return validate(d)


def find_manifest(name: str | None = None, now: float | None = None) -> tuple[str, dict]:
    """(path, manifest): the named one (id or path), else the newest valid pr2ae-*.json younger than 10 minutes."""
    if name:
        n = str(name).strip().strip("\"'")
        path = n if os.path.isfile(n) else os.path.join(handoff_dir(), f"pr2ae-{n}.json")
        if not os.path.isfile(path):
            raise SkillError(f"no Premiere handoff named {n!r} in {handoff_dir()}")
        return path, read_manifest(path, named=True, now=now)
    files = sorted(glob.glob(os.path.join(handoff_dir(), "pr2ae-*.json")), key=os.path.getmtime, reverse=True)
    if not files:
        raise SkillError("no Premiere clip is waiting: select a clip in Premiere and say \"send this clip to After Effects\"")
    return files[0], read_manifest(files[0], named=False, now=now)


# ================================================================ live selection from Premiere

def _premiere():
    try:
        import premiere  # type: ignore
        return premiere
    except Exception:  # noqa: BLE001  (not installed or broken: the file path still works)
        return None


def _live_timeline(pr=None) -> dict | None:
    """The active sequence from Premiere's panel, or None when it does not answer. Read only."""
    pr = pr or _premiere()
    if pr is None:
        return None
    try:
        d = pr.call("nimbusTimeline", {}, 10)
    except Exception:  # noqa: BLE001
        return None
    return d if isinstance(d, dict) and isinstance(d.get("tracks"), dict) else None


def _project_path(pr) -> str:
    try:
        d = pr.call("getProjectState", {}, 8)
    except Exception:  # noqa: BLE001
        return ""
    return str(d.get("path") or "") if isinstance(d, dict) else ""


def clips_from_timeline(tl: dict, scope: str = "auto") -> tuple[list[dict], str]:
    """Contract clip rows from a nimbusTimeline answer, plus how they were chosen ('selected' | 'playhead').
    scope: 'auto' (selection, else the clip under the playhead), 'selected', 'playhead'."""
    tracks = tl.get("tracks") or {}
    rows: list[dict] = []

    def row(c, ti, kind):
        r = {"name": str(c.get("name") or ""), "mediaPath": str(c.get("mediaPath") or ""),
             "inPoint": float(c.get("inPoint") or 0), "outPoint": float(c.get("outPoint") or 0),
             "start": float(c.get("start") or 0), "end": float(c.get("end") or 0), "track": int(ti), "trackType": kind}
        sp = c.get("speed")
        if isinstance(sp, (int, float)) and not isinstance(sp, bool) and sp:
            r["_speed"] = float(sp)
        return r

    if scope in ("auto", "selected"):
        for kind in ("video", "audio"):
            for ti, t in enumerate(tracks.get(kind) or []):
                for c in t.get("clips") or []:
                    if c.get("selected") and c.get("enabled", True):
                        rows.append(row(c, t.get("index", ti), kind))
            if rows:
                break                       # selected video clips win; audio only when no video clip is selected
        if rows:
            return rows, "selected"
        if scope == "selected":
            raise SkillError("no clip is selected in Premiere: select one and ask again")
    play = float(tl.get("playhead") or 0)
    best = None
    for ti, t in enumerate(tracks.get("video") or []):
        for c in t.get("clips") or []:
            if float(c.get("start") or 0) <= play < float(c.get("end") or 0) and c.get("enabled", True):
                best = (t.get("index", ti), c)          # the topmost video track wins
    if best is None:
        raise SkillError("nothing is selected in Premiere and the playhead is not on a clip: select a clip first")
    return [row(best[1], best[0], "video")], "playhead"


def read_live(scope: str = "auto", pr=None) -> tuple[dict, list[dict], str] | None:
    """(manifest, extras, how) from the open Premiere sequence, or None when Premiere's panel does not answer.
    The manifest has only contract keys (it is what gets written to disk); extras are per-clip hints (speed)."""
    pr = pr or _premiere()
    tl = _live_timeline(pr)
    if tl is None:
        return None
    clips, how = clips_from_timeline(tl, scope)
    hints = [{"speed": c.pop("_speed")} if "_speed" in c else {} for c in clips]
    doc = {"version": VERSION, "id": new_id(), "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
           "premiereProject": _project_path(pr),
           "sequence": {"name": str(tl.get("name") or ""), "fps": tl.get("fps"), "width": tl.get("width"), "height": tl.get("height")},
           "clips": clips}
    return doc, hints, how


# ================================================================ the import

def save_path(premiere_project: str) -> str | None:
    """'<project>_AE.aep' beside the Premiere project, or None when there is no project path."""
    p = str(premiere_project or "")
    if not p:
        return None
    sep = "\\" if "\\" in p and "/" not in p else "/"
    folder, _, base = p.replace("\\", "/").rpartition("/")
    stem = re.sub(r"\.prproj$", "", base, flags=re.I)
    if not stem:
        return None
    out = (folder + "/" if folder else "") + stem + "_AE.aep"
    return out.replace("/", sep)


def host_manifest(doc: dict, hints: list[dict] | None = None) -> dict:
    clips = []
    for i, c in enumerate(doc["clips"]):
        row = {k: c[k] for k in CLIP_KEYS}
        if hints and i < len(hints):
            row.update(hints[i])
        clips.append(row)
    return {"id": doc["id"], "premiereProject": doc.get("premiereProject") or "", "sequence": doc["sequence"],
            "saveAs": save_path(doc.get("premiereProject") or ""), "clips": clips}


def summarize(r: dict, how: str = "") -> str:
    comp = r.get("comp")
    if not comp:
        why = [f'{m["name"]}: {m["reason"]}' for m in (r.get("missing") or []) + (r.get("skipped") or [])]
        raise SkillError("nothing could be brought in. " + "; ".join(why[:4]))
    n = len(r.get("layers") or [])
    out = f'Brought {n} clip{"s" if n != 1 else ""} into the comp "{comp["name"]}" ({comp["width"]}x{comp["height"]}, ' \
          f'{round(comp["fps"], 3):g} fps, {comp["duration"]:.2f} s) in the folder "{r.get("folder", "From Premiere")}"'
    if r.get("reused"):
        out += f", {r['reused']} footage item{'s' if r['reused'] != 1 else ''} reused"
    out += "."
    for m in r.get("missing") or []:
        out += f' Missing: {m["name"]} ({m["reason"]}).'
    for s in r.get("skipped") or []:
        out += f' Not brought in: {s["name"]} ({s["reason"]}).'
    for f in r.get("flagged") or []:
        out += f' {f["name"]}: {"; ".join(f["lost"])}.'
    bad = [x["name"] for x in r.get("layers") or [] if not x.get("verified")]
    if bad:
        out += f" Timing could not be confirmed for {', '.join(bad)}: check their in and out points."
    if r.get("saved"):
        out += f" Project saved as {r['saved']}."
    elif r.get("saveNote"):
        out += f" {r['saveNote']}."
    out += " Premiere effects, color and opacity do not come across; undo is one step."
    return out


def pickup(ctx, name: str | None = None, scope: str = "auto") -> str:
    """The whole flow: clip list, then one host call."""
    hints: list[dict] | None = None
    how = ""
    doc = None
    if not name:
        live, live_err = None, None
        try:
            live = read_live(scope)
        except SkillError as e:
            live_err = e
        if live:
            doc, hints, how = live
            write_manifest(doc)
        else:
            try:
                _, doc = find_manifest(None)
            except SkillError as e:
                raise (live_err or e) from None
    else:
        _, doc = find_manifest(name)
    try:
        with ctx.group("bring in from Premiere"):
            r = ctx.change("aeHandoffImport", {"manifestJson": json.dumps(host_manifest(doc, hints), ensure_ascii=False)},
                           undo_steps=None, timeout=60)
    except SkillError as e:
        if _DOWN.search(str(e)):
            raise SkillError(f"{OPEN_AE} ({e})") from e
        raise
    return summarize(r, how)


# ================================================================ phrases and tool

_CLIP = r"(?:the |this |that |these )?(?:selected |current )?(?:premiere )?(?:clip|clips|selection)"
_AE = r"(?:after effects|ae)"


@command("ae_pickup_premiere",
         rf"(?:send|take|move|hand) {_CLIP}(?: from premiere)? (?:to|over to|into) {_AE}",
         rf"(?:pick up|pickup|grab|get) {_CLIP}(?: from premiere)?(?: here)?",
         rf"(?:bring|pull|load|import) (?:in |over )?{_CLIP}(?: in)?(?: from premiere)?(?: here)?",
         rf"(?:open|edit) {_CLIP}(?: in)? (?:here|{_AE})",
         r"premiere (?:wali|ki|ka|waali) (?:clip|clips|selection) (?:yahan|yaha|idhar|ae mein|ae me) (?:lao|le aao|kholo|do|bhejo)",
         examples=["send this clip to after effects", "pick up the premiere clip", "bring in the clip from premiere",
                   "open the premiere selection here", "premiere wali clip yahan lao"])
def pickup_cmd(ctx):
    return pickup(ctx)


@tool("ae_handoff_from_premiere",
      "Bring the clip(s) selected in Premiere (or the one under its playhead) into After Effects as a comp with the "
      "sequence's size and frame rate, trimmed to the range used on the timeline. Reads Premiere live, else the newest "
      "handoff file.",
      {"handoff": "optional pr2ae handoff id or file path (default: live Premiere selection, else newest file under 10 minutes)",
       "scope": "auto|selected|playhead (default auto: selection, else the clip under the playhead)"},
      keywords=["premiere", "handoff", "send", "clip", "bring", "after effects", "pick up", "selection", "comp"])
def pickup_tool(ctx, handoff="", scope="auto"):
    if scope not in ("auto", "selected", "playhead"):
        raise SkillError("scope is auto, selected or playhead")
    text = pickup(ctx, handoff or None, scope)
    return {"summary": text}
