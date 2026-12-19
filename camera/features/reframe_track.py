"""Reframe track: follow my face in a video file and give back crop keyframes for 9:16, 1:1 and 4:5.

Runs on a FILE the user owns. It does not open the live camera (no lease, so no indicator), but it detects faces, so it
is switched on in Settings like the others (entry 'reframe-track'). Nothing is uploaded, only keyframe numbers are kept
(in memory, for the card's buttons), and the result JSON is written only when the user presses "Save JSON".

  "track my face in this clip"   "auto reframe this for vertical"   "follow me in <file>"   "smooth zoom on my face"
"""
from __future__ import annotations

import atexit
import itertools
import os
import re
import tempfile
from collections import OrderedDict

from .. import reframe_track as rt
from ..errors import CameraError
from . import FeatureSpec, Result, register_card_action, register_feature

FEATURE_ID = rt.FEATURE_ID
TONE = "#91e7c0"
SHAPES = {"9:16": ("9:16", "vertical", "portrait", "tiktok", "reels", "shorts", "story", "stories"),
          "1:1": ("1:1", "square"), "4:5": ("4:5",)}
SEARCH = ("~/Videos", "~/Downloads", "~/Desktop", "~/Documents", "~/Movies")

_ids = itertools.count(1)
_STORE: "OrderedDict[str, dict]" = OrderedDict()     # card id -> {"result", "aspect", "preview"}; numbers only, last few
_KEEP = 6


# ================================================================ reading the request

def parse_aspect(text: str) -> str:
    t = text.lower()
    for name, words in SHAPES.items():
        if any(re.search(rf"(?<![\w:]){re.escape(w)}(?![\w:])", t) for w in words):
            return name
    return "9:16"


def parse_mode(text: str) -> str:
    return "zoom" if re.search(r"\bzoom\b", text, re.I) else "follow"


def parse_file(text: str) -> str | None:
    """The file named in the request ('in <file>', quoted or not), or None for 'this clip'."""
    m = re.search(r"""["'](.+?)["']""", text)
    if m:
        cand = m.group(1)
    else:
        m = re.search(r"\b(?:in|on|from|of)\s+(.+?)\s*$", text, re.I)
        if not m:
            return None
        cand = m.group(1)
        cand = re.sub(r"\s+(?:for|to|as|into)\s+(?:a\s+|the\s+)?(?:vertical|portrait|9:16|1:1|4:5|square|tiktok|reels|shorts)\W*$", "", cand, flags=re.I)
    cand = cand.strip().strip(".,!?")
    if re.fullmatch(r"(?:this|it|the|that|the selected|my)(?:\s+(?:clip|video|footage|file|one))?s?", cand, re.I):
        return None
    return cand or None


def resolve_file(name: str) -> str | None:
    p = os.path.expanduser(name)
    if os.path.isfile(p):
        return os.path.abspath(p)
    if not os.path.isabs(p):
        for d in (os.getcwd(),) + tuple(os.path.expanduser(x) for x in SEARCH):
            q = os.path.join(d, p)
            if os.path.isfile(q):
                return os.path.abspath(q)
    return None


def selected_clip_path() -> str | None:
    """The media file of the clip selected in Premiere, if Premiere answers. Best effort."""
    try:
        import editing  # noqa: PLC0415
        from editing import reframe as rf  # noqa: PLC0415
        ectx = editing.Context()
        t = rf._targets(ectx)
        return str(t[0].get("mediaPath") or "") or None
    except Exception:  # noqa: BLE001
        return None


# ================================================================ the card

def _spark(keys: list[dict], n: int = 40) -> list[list[float]]:
    """A few (t, cx, cy) points for the card's little path drawing."""
    if len(keys) <= n:
        return [[k["t"], k["cx"], k["cy"]] for k in keys]
    step = (len(keys) - 1) / (n - 1)
    return [[keys[round(i * step)]["t"], keys[round(i * step)]["cx"], keys[round(i * step)]["cy"]] for i in range(n)]


def make_card(rid: str, result: dict, aspect: str, *, state: str = "ready", text: str = "", preview: str = "",
              json_path: str = "") -> dict:
    tr = result["tracks"][aspect]
    s = rt.summary(tr)
    return {"type": "reframe", "icon": "crop_portrait", "tone": TONE, "id": rid, "state": state, "title": "Face track",
            "name": result["source"]["name"], "aspect": aspect, "aspects": list(result["tracks"]), "mode": result["mode"],
            "keys": s["keys"], "start": s["start"], "end": s["end"], "duration": result["source"]["duration"],
            "coverage": result["coverage"], "crop": tr["crop"], "path": _spark(tr["keyframes"]), "text": text,
            "preview": preview, "json_path": json_path}


def _remember(result: dict, aspect: str) -> str:
    rid = f"rt{next(_ids)}"
    _STORE[rid] = {"result": result, "aspect": aspect, "preview": ""}
    while len(_STORE) > _KEEP:
        _drop(next(iter(_STORE)))
    return rid


def _drop(rid: str) -> None:
    e = _STORE.pop(rid, None)
    if e and e.get("preview"):
        try:
            os.unlink(e["preview"])
        except OSError:
            pass


@atexit.register
def _cleanup() -> None:
    for rid in list(_STORE):
        _drop(rid)


# ================================================================ run

def run(ctx, text: str) -> Result:
    name = parse_file(text)
    path = resolve_file(name) if name else None
    if name and path is None:
        msg = f"I cannot find {name}. Give me the full path to the video."
        ctx.say(msg)
        return Result(ok=False, text=msg)
    if path is None:
        path = selected_clip_path()
        if path and not os.path.isfile(path):
            path = None
    if path is None:
        msg = "Which clip? Select it in Premiere, or say: follow me in, and the file name."
        ctx.say(msg)
        return Result(ok=False, text=msg)
    chk = rt.ready()
    if not chk.ok:
        ctx.say(chk.why)
        return Result(ok=False, text=chk.why)
    aspect, mode = parse_aspect(text), parse_mode(text)
    ctx.status(f"Looking at {os.path.basename(path)}")
    result = rt.track_file(path, mode=mode, progress=ctx.status)
    rid = _remember(result, aspect)
    s = rt.summary(result["tracks"][aspect])
    if result["coverage"] == 0:
        said = f"I did not find a face in {result['source']['name']}, so the crop stays centred."
    else:
        said = f"Tracked your face in {result['source']['name']}: {s['keys']} keyframes for {aspect}."
    ctx.card(make_card(rid, result, aspect, text=said))
    ctx.say(said)
    return Result(ok=True, text=said, data={"id": rid, "aspect": aspect, "keys": s["keys"]})


SPEC = FeatureSpec(
    id=FEATURE_ID, title="Reframe track", icon="crop_portrait", default_fps=0,
    phrases=[r"^\W*(?:please\s+)?track (?:my|the) face(?:\s+(?:in|on|from)\s+.+)?\W*$",
             r"^\W*(?:please\s+)?auto[- ]?reframe\s+.*\b(?:vertical|portrait|9:16|1:1|square|4:5|tiktok|reels|shorts)\b.*$",
             r"^\W*(?:please\s+)?follow me in\s+.+$",
             r"^\W*(?:please\s+)?smooth zoom (?:on|to) my face\b.*$"],
    needs_vision=False, cloud_capable=False, run=run, defer_when_off=True,
    description="Follow your face in a video file and make crop keyframes for vertical, square and 4:5. Works on the file "
                "only: nothing is uploaded and no frame is kept.")


# ================================================================ the card's buttons

def apply_to_premiere(result: dict, aspect: str, ectx) -> str:
    """Set Position keyframes on the selected clip made from this file, through the editing skill's own bridge call."""
    from editing import reframe as rf  # noqa: PLC0415
    from editing.core import SkillError  # noqa: PLC0415
    tr = result["tracks"][aspect]
    src_path = os.path.realpath(result["source"]["path"])
    targets = rf._targets(ectx)
    mine = [c for c in targets if c.get("mediaPath") and os.path.realpath(str(c["mediaPath"])) == src_path]
    if not mine:
        raise SkillError(f"select the clip made from {result['source']['name']} in Premiere")
    st = rf._read(ectx, mine[:1])[0]
    rf._check_shape(st, tr["aspect"])
    if st.row.get("scaleAnimated"):
        raise SkillError(f"{st.name} has an animated Scale: reset the zoom first")
    s0, length = st.source_range()
    keys = rt.window_keys(tr["keyframes"], s0, length, st.speed)
    src = st.src()
    if not src:
        raise SkillError(f"{st.name}: I cannot tell the picture size")
    zooms = sorted(k["zoom"] for k in keys)
    zoom = zooms[len(zooms) // 2] if zooms else 1.0       # Premiere's path keeps one Scale; the zoom ramp is in the JSON
    scale = round(rf.fill_scale(src, st.seq) * max(1.0, zoom), 3)
    fr = st.framing(scale)
    pos = [{"t": round(k["t"], 6), "v": [round(fr.position(k["cx"], 0, 0.5), 6), round(fr.position(k["cy"], 1, 0.5), 6)]} for k in keys]
    item = {"track": st.clip["track"], "clip": st.clip["index"], "start": float(st.clip["start"]), "scale": scale,
            "origin": rf.KEY_ORIGIN, "speed": st.speed, "clearPosition": True}
    if len(pos) < 2 or rf.is_static([(p["t"], p["v"][0], p["v"][1]) for p in pos]):
        item["position"] = pos[0]["v"]
    else:
        item["positionKeys"] = pos
    import json  # noqa: PLC0415
    with ectx.group("Reframe track"):
        rf._BEFORE.setdefault(st.key, {"scale": st.scale, "position": list(st.position)})
        data = ectx.change("nimbusReframeApply", {"specJson": json.dumps({"clips": [item]})},
                           undo_steps=max(1, 2 + 2 * len(pos)), timeout=60)
    row = (data.get("clips") or [{}])[0]
    if not row.get("ok"):
        raise SkillError(row.get("reason") or "Premiere did not accept the keyframes")
    if not row.get("verified"):
        raise SkillError("; ".join(row.get("notes") or ["Premiere read back different values"]))
    return f"Set {len(pos)} keyframes on {st.name}."


def _entry(rid) -> dict:
    e = _STORE.get(str(rid))
    if e is None:
        raise CameraError("that track is gone; run it again")
    return e


def on_apply(ctx, rid) -> None:
    e = _entry(rid)
    result, aspect = e["result"], e["aspect"]
    try:
        import editing  # noqa: PLC0415
        ectx = editing.Context(progress=ctx.status)
        done = apply_to_premiere(result, aspect, ectx)
    except Exception as exc:  # noqa: BLE001  (no Premiere, wrong clip, a refusal: all lead to the JSON offer)
        why = str(exc) or type(exc).__name__
        path = rt.json_path_for(result["source"]["path"])
        text = f"Could not apply it in Premiere ({why}). Save the keyframes to {os.path.basename(path)} next to the clip?"
        ctx.card(make_card(str(rid), result, aspect, state="confirm_save", text=text, preview=e["preview"], json_path=path))
        return
    ctx.card(make_card(str(rid), result, aspect, state="applied", text=done, preview=e["preview"]))
    ctx.say(done)


def on_save(ctx, rid) -> None:
    """Pressed after the card asked "Save the keyframes next to the clip?": that press is the confirmation."""
    e = _entry(rid)
    path = rt.save_json(e["result"], confirmed=True)
    ctx.card(make_card(str(rid), e["result"], e["aspect"], state="saved", text=f"Saved {os.path.basename(path)} next to the clip.",
                       preview=e["preview"], json_path=path))
    ctx.say(f"Saved {os.path.basename(path)}.")


def on_preview(ctx, rid) -> None:
    e = _entry(rid)
    result = e["result"]
    if e["preview"]:
        try:
            os.unlink(e["preview"])
        except OSError:
            pass
        e["preview"] = ""
    fd, out = tempfile.mkstemp(prefix="nimbus-reframe-", suffix=".png")
    os.close(fd)
    try:
        rt.preview_still(result["source"]["path"], result, e["aspect"], out)
    except BaseException:
        try:
            os.unlink(out)
        except OSError:
            pass
        raise
    e["preview"] = out
    ctx.card(make_card(str(rid), result, e["aspect"], state="ready", text="The line is where the crop centre goes.", preview=out))


register_card_action(FEATURE_ID, "reframe_apply", on_apply)
register_card_action(FEATURE_ID, "reframe_save", on_save)
register_card_action(FEATURE_ID, "reframe_preview", on_preview)
register_feature(SPEC)
