"""Real-app smoke for the shape builder (ae/shapes.py, host/nimbus/shapes.jsx). Run on the machine with After Effects open, a
scratch comp "Nimbus Smoke" active and the Nimbus panel loaded. Every check builds on a scratch text layer and imports nothing
from Nimbus: the specs below are written out by hand.

UNVERIFIED until run, in the order they bite: where addProperty puts a new vector item (top or bottom; the host moves it with
PropertyBase.moveTo), the match names in EXPECTED_CHILDREN (the star "Roundess" spelling, the repeater transform group, Wiggle
Paths), setting [r, g, b, 1] on colour properties, shape layer position defaults, expression assignment on vector properties,
setTemporalEaseAtKey with one element on the 1-D Trim End, parent assignment keeping the visual transform, and sourceRectAtTime
on a fresh text layer. A failing check prints the real list so the tables in shapes.jsx / EXPECTED_CHILDREN can be corrected.
Latency of each build is part of the detail string."""
import json
import time

APP = "ae"

REQUIRED = ["rect", "ellipse", "star", "path", "stroke", "fill", "trim", "repeater", "roundcorners", "merge"]
OPTIONAL = ["gfill", "offset", "wiggle"]

# what the docs say each item holds (the recorded table the host fields rely on)
EXPECTED_CHILDREN = {
    "ADBE Vector Shape - Rect": ["ADBE Vector Rect Size", "ADBE Vector Rect Position", "ADBE Vector Rect Roundness"],
    "ADBE Vector Shape - Ellipse": ["ADBE Vector Ellipse Size", "ADBE Vector Ellipse Position"],
    "ADBE Vector Graphic - Stroke": ["ADBE Vector Stroke Color", "ADBE Vector Stroke Width", "ADBE Vector Stroke Opacity",
                                     "ADBE Vector Stroke Line Cap", "ADBE Vector Stroke Line Join"],
    "ADBE Vector Graphic - Fill": ["ADBE Vector Fill Color", "ADBE Vector Fill Opacity"],
    "ADBE Vector Filter - Trim": ["ADBE Vector Trim Start", "ADBE Vector Trim End", "ADBE Vector Trim Offset"],
}


def _ms(t):
    return (time.perf_counter() - t) * 1000


def _spec_call(call, fn, spec, timeout=30):
    t = time.perf_counter()
    r = call(fn, {"specJson": json.dumps(spec)}, timeout)
    return r, _ms(t)


def _text(call):
    return call("aeShapeSmokeText", {}, 20)["index"]


def _bounds(call, idx):
    r, ms = _spec_call(call, "aeShapeBounds", {"layer": idx})
    rc = r["rect"]
    assert rc["width"] > 0 and rc["height"] > 0, f"empty bounds {rc}"
    return r, ms


def _ease(n=1):
    return {"in": [{"speed": 0, "influence": 33.33}] * n, "out": [{"speed": 0, "influence": 33.33}] * n}


def _draw_on(t0, t1):
    return {"keys": [{"t": t0, "v": 0, "interp": "bezier", "ease": _ease()}, {"t": t1, "v": 100, "interp": "bezier", "ease": _ease()}]}


def _path(vs, closed=False):
    z = [[0, 0]] * len(vs)
    return {"type": "path", "vertices": vs, "inTangents": z, "outTangents": z, "closed": closed}


def _stroke(color=(1, 0.8, 0), width=8):
    return {"type": "stroke", "color": list(color), "width": width, "cap": "round", "join": "round", "opacity": 100}


def _layer(target, place, name, t0=0.0, out=8.0, parent=False):
    return {"target": target, "place": place, "parent": parent, "inPoint": t0, "outPoint": out}


def _assert_built(r, ms, what):
    assert r["verified"], f"{what}: read-back differs from the tree: {json.dumps(r['contents'])} warnings {r['warnings']}"
    return f"{what} built in {ms:.0f} ms ({r['items']} items, {len(r['warnings'])} warnings{': ' + '; '.join(r['warnings'][:3]) if r['warnings'] else ''})"


def probe(call):
    t = time.perf_counter()
    r = call("aeShapeProbe", {}, 40)
    ms = _ms(t)
    bad = [k for k in REQUIRED if not r["items"].get(k, {}).get("ok")]
    assert not bad, f"After Effects refused these items: {bad}. Table: {json.dumps(r['items'])}"
    opt = {k: bool(r["items"].get(k, {}).get("ok")) for k in OPTIONAL}
    wig = r["items"].get("wiggle", {}).get("matchName")
    star = r["items"]["star"]["children"]
    repx = r["items"]["repeater"].get("transformChildren", [])
    notes = []
    if not any("Roundess" in c or "Roundness" in c for c in star):
        notes.append("star has no roundness property under either spelling")
    if len(repx) < 5:
        notes.append(f"repeater transform group looks wrong: {repx}")
    assert not notes, "; ".join(notes) + f" (star {star}, repeater {repx})"
    return (f"{ms:.0f} ms. optional {opt}, wiggle={wig}, group transform {r['groupTransform']}, "
            f"moveTo {'ok' if r['caps'].get('moveTo') else r['caps'].get('warnings')}, expressions {r['caps'].get('expressions')}")


def _children_table(call, layer):
    r = call("aeShapeRead", {"specJson": json.dumps({"layer": layer, "props": True})}, 20)
    return r["contents"]


def underline_and_circle(call):
    """Underline + circle on a scratch text layer; the contents are read back and the matchName table is compared."""
    txt = _text(call)
    b, bms = _bounds(call, txt)
    rc = b["rect"]
    y = rc["top"] + rc["height"] + 10
    under = {"name": "Smoke Underline", "layer": _layer(txt, "above", "u"), "text": None, "contents": [{"type": "group", "name": "Underline", "transform": {}, "contents": [
        _path([[rc["left"], y], [rc["left"] + rc["width"], y]]), _stroke(), {"type": "trim", "start": 0, "end": _draw_on(0, 0.6), "offset": 0}]}]}
    r1, ms1 = _spec_call(call, "aeShapeBuild", under)
    d1 = _assert_built(r1, ms1, "underline")
    rows = _children_table(call, r1["layer"])
    kids = [c["m"] for c in rows[0]["children"]]
    assert kids == ["ADBE Vector Shape - Group", "ADBE Vector Graphic - Stroke", "ADBE Vector Filter - Trim"], f"order/match names: {kids}"
    trim = rows[0]["children"][2]["props"]
    miss_trim = [m for m in EXPECTED_CHILDREN["ADBE Vector Filter - Trim"] if m not in [p["m"] for p in trim]]      # real AE adds Trim Multiple Shapes
    assert not miss_trim, f"trim lacks {miss_trim}; it has {[p['m'] for p in trim]}"
    end = [p for p in trim if p["m"] == "ADBE Vector Trim End"][0]
    assert end["keys"] == 2, f"trim end has {end['keys']} keys, expected 2"
    stroke = rows[0]["children"][1]["props"]
    got = [p["m"] for p in stroke]
    missing = [m for m in EXPECTED_CHILDREN["ADBE Vector Graphic - Stroke"] if m not in got]
    assert not missing, f"stroke lacks {missing}; it has {got}"
    width = [p for p in stroke if p["m"] == "ADBE Vector Stroke Width"][0].get("v")
    assert width == 8, f"stroke width reads back {width}"

    cx, cy = rc["left"] + rc["width"] / 2, rc["top"] + rc["height"] / 2
    circ = {"name": "Smoke Circle", "layer": _layer(txt, "above", "c"), "text": None, "contents": [{"type": "group", "name": "Circle", "transform": {"position": [cx, cy], "rotation": -6}, "contents": [
        {"type": "ellipse", "size": [rc["width"] * 1.41 + 28, rc["height"] * 1.41 + 28], "position": [0, 0]}, _stroke((1, 0.2, 0.2), 6),
        {"type": "trim", "start": 0, "end": _draw_on(0, 0.7), "offset": 0}]}]}
    r2, ms2 = _spec_call(call, "aeShapeBuild", circ)
    d2 = _assert_built(r2, ms2, "circle")
    rows2 = _children_table(call, r2["layer"])
    el = [c for c in rows2[0]["children"] if c["m"] == "ADBE Vector Shape - Ellipse"][0]["props"]
    miss_el = [m for m in EXPECTED_CHILDREN["ADBE Vector Shape - Ellipse"] if m not in [p["m"] for p in el]]         # real AE adds Shape Direction
    assert not miss_el, f"ellipse lacks {miss_el}; it has {[p['m'] for p in el]}"
    size = [p for p in el if p["m"] == "ADBE Vector Ellipse Size"][0].get("v")
    assert size and abs(size[0] - (rc["width"] * 1.41 + 28)) < 1, f"ellipse size reads back {size}"
    return f"bounds {bms:.0f} ms; {d1}; {d2}; recorded stroke children {got}"


def box_follows_text_by_expression(call):
    """The highlight box's size and position are expressions on the target (toComp, sourceRectAtTime)."""
    txt = _text(call)
    b, _ = _bounds(call, txt)
    rc = b["rect"]
    name = b["name"]
    base = f"var L = thisComp.layer({json.dumps(name)}); var r = L.sourceRectAtTime(time, false); "
    spec = {"name": "Smoke Box", "layer": _layer(txt, "below", "b"), "text": None, "contents": [{"type": "group", "name": "Highlight", "transform": {}, "contents": [
        {"type": "rect", "size": {"v": [rc["width"] + 24, rc["height"] + 24], "expr": base + "[r.width + 24, r.height + 24];"},
         "position": {"v": [rc["left"] + rc["width"] / 2, rc["top"] + rc["height"] / 2], "expr": base + "L.toComp([r.left + r.width / 2, r.top + r.height / 2]);"},
         "roundness": 10}, {"type": "fill", "color": [1, 0.8, 0], "opacity": 100}]}]}
    r, ms = _spec_call(call, "aeShapeBuild", spec)
    d = _assert_built(r, ms, "box")
    props = _children_table(call, r["layer"])[0]["children"][0]["props"]
    size = [p for p in props if p["m"] == "ADBE Vector Rect Size"][0]
    assert "sourceRectAtTime" in size.get("expr", ""), f"the size expression did not stick: {size}"
    pos = [p for p in props if p["m"] == "ADBE Vector Rect Position"][0]
    assert "toComp" in pos.get("expr", ""), f"the position expression did not stick: {pos}"
    return d


def every_item_type(call):
    """One layer holding every item type the presets use (star, repeater, merge, round corners, dashes, gradient, wiggle)."""
    txt = _text(call)
    spec = {"name": "Smoke Everything", "layer": _layer(None, "top", "e"), "text": None, "contents": [{"type": "group", "name": "All", "transform": {"position": [400, 300], "rotation": 10}, "contents": [
        {"type": "rect", "size": [120, 60], "position": [0, 0], "roundness": 8},
        {"type": "ellipse", "size": [50, 50], "position": [80, 0]},
        {"type": "star", "points": 16, "outer": 60, "inner": 50, "position": [0, 0], "rotation": 0, "polygon": False, "outerRoundness": 0, "innerRoundness": 0},
        _path([[0, 0], [40, 40], [80, 0]], True),
        {"type": "merge", "mode": "add"}, {"type": "roundcorners", "radius": 6},
        {"type": "stroke", "color": [1, 1, 1], "width": 4, "cap": "round", "join": "round", "dashes": [10, 6], "opacity": 100},
        {"type": "fill", "color": [0, 0.5, 1], "opacity": 50},
        {"type": "repeater", "copies": 4, "offset": 0, "position": [20, 0], "rotation": 2, "scale": [100, 100], "startOpacity": 100, "endOpacity": 40}]}]}
    r, ms = _spec_call(call, "aeShapeBuild", spec)
    return _assert_built(r, ms, "all item types") + f"; text layer {txt} left as scratch"


def draw_on_modify_roundtrip(call):
    """thicker, recolour and animate-out on a built underline."""
    txt = _text(call)
    b, _ = _bounds(call, txt)
    rc = b["rect"]
    spec = {"name": "Smoke Modify", "layer": _layer(txt, "above", "m"), "text": None, "contents": [{"type": "group", "name": "Line", "transform": {}, "contents": [
        _path([[rc["left"], rc["top"] + rc["height"] + 8], [rc["left"] + rc["width"], rc["top"] + rc["height"] + 8]]), _stroke((0, 1, 0), 4),
        {"type": "trim", "start": 0, "end": _draw_on(0, 0.5), "offset": 0}]}]}
    r, _ = _spec_call(call, "aeShapeBuild", spec)
    layer = r["layer"]
    m1, ms1 = _spec_call(call, "aeShapeModify", {"op": "stroke_width", "layers": [layer], "factor": 2})
    assert m1["verified"], f"thicker: {m1}"
    m2, _ = _spec_call(call, "aeShapeModify", {"op": "color", "layers": [layer], "color": [1, 0, 0]})
    assert m2["verified"], f"colour: {m2}"
    props = _children_table(call, layer)[0]["children"][1]["props"]
    width = [p for p in props if p["m"] == "ADBE Vector Stroke Width"][0].get("v")
    col = [p for p in props if p["m"] == "ADBE Vector Stroke Color"][0].get("v")
    assert width == 8, f"stroke width after x2: {width}"
    assert col and col[0] == 1 and col[1] == 0, f"stroke colour after red: {col}"
    m3, ms3 = _spec_call(call, "aeShapeModify", {"op": "animate_out", "layers": [layer], "start": 2.0, "duration": 0.4})
    assert m3["verified"], f"animate out: {m3}"
    end = [p for p in _children_table(call, layer)[0]["children"][2]["props"] if p["m"] == "ADBE Vector Trim End"][0]
    assert end["keys"] == 4, f"trim end has {end['keys']} keys after animate out, expected 4"
    return f"thicker {ms1:.0f} ms, animate out {ms3:.0f} ms, width {width}, colour {col}"


def parent_keeps_the_target_in_place(call):
    """parent=True: the shape layer follows the text without jumping (assumes parent assignment keeps the visual transform)."""
    txt = _text(call)
    b, _ = _bounds(call, txt)
    rc = b["rect"]
    spec = {"name": "Smoke Parented", "layer": _layer(txt, "above", "p", parent=True), "text": None, "contents": [{"type": "group", "name": "Line", "transform": {}, "contents": [
        _path([[rc["left"], rc["top"]], [rc["left"] + rc["width"], rc["top"]]]), _stroke(), ]}]}
    r, ms = _spec_call(call, "aeShapeBuild", spec)
    assert r["verified"], r
    assert not [w for w in r["warnings"] if "not parented" in w], r["warnings"]
    return f"parented in {ms:.0f} ms (check by eye that the line did not move)"


CHECKS = [
    ("shape capability probe (match names, moveTo, expressions)", probe, {"mutates": True, "needs": ["open_project"]}),
    ("underline + circle on a text layer, contents read back", underline_and_circle, {"mutates": True, "needs": ["open_project"]}),
    ("highlight box follows the text by expression", box_follows_text_by_expression, {"mutates": True, "needs": ["open_project"]}),
    ("every item type in one layer (star, repeater, merge, dashes)", every_item_type, {"mutates": True, "needs": ["open_project"]}),
    ("thicker, recolour, animate out", draw_on_modify_roundtrip, {"mutates": True, "needs": ["open_project"]}),
    ("parented shape layer", parent_keeps_the_target_in_place, {"mutates": True, "needs": ["open_project"]}),
]
