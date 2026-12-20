"""Live checks for ae/animate.py + host/nimbus/animate.jsx on the real After Effects (Windows laptop).

Each check builds its own scratch solid in the "Nimbus Smoke" comp, so checks never touch each other. A check gets
call(fn_name, args=None, timeout=30) -> host data. Return a detail string = PASS, ("skip", reason) = SKIP, raise = FAIL.
Imports nothing from tools/ (the runner loads this file on its own).
"""
import json

APP = "ae"
TG = "ADBE Transform Group"
SC, POS, OP, ROT = [TG, "ADBE Scale"], [TG, "ADBE Position"], [TG, "ADBE Opacity"], [TG, "ADBE Rotate Z"]
# sides exactly as ae/easing.py produces them
SNAPPY = ({"influence": 20.0, "ratio": 0.0}, {"influence": 100.0, "ratio": 0.0})        # (out of A, in of B)
EXPO = ({"influence": 16.0, "ratio": 6.25}, {"influence": 70.0, "ratio": 0.0})
EASY = {"influence": 33.33, "ratio": 0.0}


def _ok(cond, msg):
    if not cond:
        raise AssertionError(msg)


def _near(a, b, tol, what):
    _ok(abs(a - b) <= tol, f"{what}: got {a}, wanted {b} +/- {tol}")


def _solid(call):
    r = call("aeAnSmokeSolid", {})
    return int(r["layer"])


def _two(out, inn):
    return [{"frac": 0, "v": 0, "in": None, "out": out}, {"frac": 1, "v": 1, "in": inn, "out": None}]


def _animate(call, layer, path, **kw):
    spec = {"targets": [{"layer": layer, "path": path}], "at": "in", "duration": 0.5}
    spec.update(kw)
    r = call("aeAnimate", {"specJson": json.dumps(spec)})
    _ok(r.get("animated") == 1, f"animate failed: {r}")
    return r


def _read(call, layer, path):
    r = call("aeKeysRead", {"specJson": json.dumps({"targets": [{"layer": layer, "path": path}]})})
    return r["props"][0]["keys"] if r["props"] else []


def snappy_scale(call):
    lay = _solid(call)
    r = _animate(call, lay, SC, **{"from": 0, "to": 100, "keys": _two(*SNAPPY)})
    _ok(r["verified"], f"host says the ease did not read back: {r}")
    k = _read(call, lay, SC)
    _ok(len(k) == 2, f"want 2 keys, got {len(k)}")
    _ok(k[0]["value"] == [0, 0] and k[1]["value"] == [100, 100], f"values {k[0]['value']} {k[1]['value']}")
    _ok(len(k[0]["out"]) == 2 and len(k[1]["in"]) == 2, "scale takes 2-element ease arrays")
    _near(k[0]["out"][0]["influence"], 20, 0.1, "out influence")
    _near(k[0]["out"][0]["speed"], 0, 0.01, "out speed")
    _near(k[1]["in"][0]["influence"], 100, 0.1, "in influence")
    _ok(k[0]["outInterp"] == "bezier" and k[1]["inInterp"] == "bezier", "interpolation is not bezier")
    return "scale 0->100 snappy: out 20/0, in 100/0 read back, 2-element arrays"


def easy_ease_existing_keys(call):
    lay = _solid(call)
    _animate(call, lay, OP, **{"from": 0, "to": 100, "interp": "linear", "keys": _two(None, None)})
    k = _read(call, lay, OP)
    _ok(k[0]["outInterp"] == "linear", "setup keys should start linear")
    r = call("aeEaseKeys", {"specJson": json.dumps({"targets": [{"layer": lay, "path": OP}], "interp": "bezier", "in": EASY, "out": EASY})})
    _ok(r["changed"] == 2 and r["verified"], f"easy ease: {r}")
    for kk in _read(call, lay, OP):
        _near(kk["in"][0]["influence"], 33.33, 0.1, "influence in")
        _near(kk["out"][0]["influence"], 33.33, 0.1, "influence out")
        _near(kk["in"][0]["speed"], 0, 0.01, "speed in")
        _near(kk["out"][0]["speed"], 0, 0.01, "speed out")
    return "easy ease = 33.33 / 0 on both sides of both keys"


def position_is_one_element(call):
    lay = _solid(call)
    spec = {"from": None, "to": {"by": [300, 400]}, "keys": _two(*EXPO), "duration": 1.0}
    r = _animate(call, lay, POS, **spec)
    k = _read(call, lay, POS)
    _ok(len(k[0]["out"]) == 1 and len(k[1]["in"]) == 1, f"position ease must be ONE element, got {len(k[0]['out'])}")
    _near(k[0]["out"][0]["influence"], 16, 0.1, "influence")
    _near(k[0]["out"][0]["speed"], 3125, 31.25, "speed = 6.25 x 500 px/s (1%)")
    return f"position ease 1 element, out speed {k[0]['out'][0]['speed']:.0f} (path 500 px in 1 s)" + ("" if r["verified"] else "; host verified=False")


def overshoot_adds_a_key(call):
    lay = _solid(call)
    seq = [{"frac": 0, "v": 0, "in": None, "out": EASY}, {"frac": 0.6, "v": 1.1, "in": EASY, "out": EASY},
           {"frac": 1, "v": 1, "in": EASY, "out": None}]
    _animate(call, lay, SC, **{"from": 0, "to": 100, "keys": seq, "duration": 1.0})
    k = _read(call, lay, SC)
    _ok(len(k) == 3, f"overshoot needs 3 keys, got {len(k)}")
    _near(k[1]["value"][0], 110, 0.01, "peak")
    _near(k[1]["in"][0]["speed"], 0, 0.01, "peak speed")
    return "3 keys, peak 110% at 60% of the time with speed 0"


def bounce_sequence(call):
    from_ = {"influence": 55.0, "ratio": 0.1545}
    seq = [{"frac": f, "v": v, "in": from_ if 0 < f else None, "out": from_ if f < 1 else None}
           for f, v in ((0, 0), (0.5, 1), (0.65, 0.75), (0.8, 1), (0.9, 0.93), (1, 1))]
    lay = _solid(call)
    _animate(call, lay, OP, **{"from": 0, "to": 100, "keys": seq, "duration": 1.0})
    _ok(len(_read(call, lay, OP)) == 6, "bounce needs 6 keys")
    return "6 keys written and eased"


def reanimate_keyed_property(call):
    lay = _solid(call)
    _animate(call, lay, OP, **{"from": 0, "to": 100})
    r = _animate(call, lay, OP, **{"from": 100, "to": 0, "at": 2.0})        # property already keyed: must not setValue
    _ok(not r["failed"], f"re-animate failed: {r['failed']}")
    _ok(len(_read(call, lay, OP)) == 4, "4 keys after animating twice")
    return "animating an already keyed property works (setValueAtTime only)"


def relative_values(call):
    lay = _solid(call)
    _animate(call, lay, POS, **{"to": {"by": [0, -200]}, "duration": 0.8})
    k = _read(call, lay, POS)
    _near(k[1]["value"][1], k[0]["value"][1] - 200, 0.01, "moved 200 up")
    _near(k[1]["value"][0], k[0]["value"][0], 0.01, "x unchanged")
    _animate(call, lay, ROT, **{"to": {"by": 360}, "duration": 2})
    _near(_read(call, lay, ROT)[1]["value"], 360, 0.01, "rotation")
    return "by [0,-200] on position, by 360 on rotation"


def slide_in_offscreen(call):
    lay = _solid(call)
    _animate(call, lay, POS, **{"from": {"offscreen": "left"}, "duration": 1})
    k = _read(call, lay, POS)
    _ok(k[0]["value"][0] < 0, f"start x should be left of the comp, got {k[0]['value']}")
    return f"slide in from the left starts at x={k[0]['value'][0]:.0f}"


def stagger_two_layers(call):
    a, b = _solid(call), _solid(call)
    spec = {"targets": [{"layer": a, "path": OP}, {"layer": b, "path": OP}], "from": 0, "to": 100, "duration": 0.4, "at": "in",
            "stagger": 0.2}
    r = call("aeAnimate", {"specJson": json.dumps(spec)})
    _ok(r["animated"] == 2, str(r))
    ta, tb = _read(call, a, OP)[0]["time"], _read(call, b, OP)[0]["time"]
    _near(abs(tb - ta), 0.2, 0.05, "stagger offset")
    return "second layer starts 0.2 s after the first (frame snapped)"


def hold_and_linear(call):
    lay = _solid(call)
    _animate(call, lay, OP, **{"from": 0, "to": 100})
    spec = {"targets": [{"layer": lay, "path": OP}]}
    call("aeEaseKeys", {"specJson": json.dumps(dict(spec, interp="hold"))})
    _ok(all(k["inInterp"] == "hold" and k["outInterp"] == "hold" for k in _read(call, lay, OP)), "hold did not stick")
    call("aeEaseKeys", {"specJson": json.dumps(dict(spec, interp="linear"))})
    _ok(all(k["inInterp"] == "linear" for k in _read(call, lay, OP)), "linear did not stick")
    return "hold then linear read back"


def shift_stretch_reverse_delete(call):
    lay = _solid(call)
    _animate(call, lay, OP, **{"from": 0, "to": 100, "keys": _two(*SNAPPY), "duration": 1.0})
    t = {"targets": [{"layer": lay, "path": OP}]}
    t0 = _read(call, lay, OP)[0]["time"]
    call("aeKeysShift", {"specJson": json.dumps(dict(t, seconds=1.0))})
    k = _read(call, lay, OP)
    _near(k[0]["time"], t0 + 1.0, 0.05, "shifted")
    _near(k[0]["out"][0]["influence"], 20, 0.1, "ease survives a shift")
    call("aeKeysScale", {"specJson": json.dumps(dict(t, factor=2.0))})
    k = _read(call, lay, OP)
    _near(k[1]["time"] - k[0]["time"], 2.0, 0.05, "stretched span")
    call("aeKeysReverse", {"specJson": json.dumps(t)})
    k = _read(call, lay, OP)
    _ok(k[0]["value"] == 100 and k[1]["value"] == 0, f"reverse values {k[0]['value']} {k[1]['value']}")
    _near(k[1]["in"][0]["influence"], 20, 0.1, "reverse swapped the sides")
    d = call("aeKeysDelete", {"specJson": json.dumps(t)})
    _ok(d["deleted"] == 2 and _read(call, lay, OP) == [], "delete")
    return "shift, stretch x2, reverse (ease sides swapped), delete all on one property"


CHECKS = [
    ("snappy scale 0 to 100: ease reads back", snappy_scale, {"mutates": True, "needs": ["open_project"]}),
    ("easy ease on existing linear keys", easy_ease_existing_keys, {"mutates": True, "needs": ["open_project"]}),
    ("position ease is one element", position_is_one_element, {"mutates": True, "needs": ["open_project"]}),
    ("overshoot adds a third key", overshoot_adds_a_key, {"mutates": True, "needs": ["open_project"]}),
    ("bounce key sequence", bounce_sequence, {"mutates": True, "needs": ["open_project"]}),
    ("animate an already keyed property", reanimate_keyed_property, {"mutates": True, "needs": ["open_project"]}),
    ("relative values (by)", relative_values, {"mutates": True, "needs": ["open_project"]}),
    ("slide in from off screen", slide_in_offscreen, {"mutates": True, "needs": ["open_project"]}),
    ("stagger two layers", stagger_two_layers, {"mutates": True, "needs": ["open_project"]}),
    ("hold and linear interpolation", hold_and_linear, {"mutates": True, "needs": ["open_project"]}),
    ("shift, stretch, reverse, delete keys", shift_stretch_reverse_delete, {"mutates": True, "needs": ["open_project"]}),
]
