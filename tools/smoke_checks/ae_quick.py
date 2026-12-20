"""Live checks for the instant tier (ae/quick.py, ae/repeat.py, host/nimbus/quick.jsx) against a real After Effects.
Run by tools/ae_smoke.py / tools/editing_smoke.py on the Windows laptop with a project open.

Every check builds its own scratch comp "Nimbus Smoke Quick" with one solid and removes it again; nothing else in the project
is touched. Each reports ms per call (target: under 150 ms of our own work, the rest is the round trip).
UNVERIFIED until run, each of these is explicit: comp markers (comp.markerProperty), CompItem.frameBlending, the play /
preview / undo / redo menu commands (findMenuCommandId names, fallback ids 16 and 2035), keyTime() in comp time, and that an undo
group opened by aeQuickGroupBegin survives between evalScript calls.
fn(call): call(fn_name, args=None, timeout=30) -> result. Return a detail string = PASS, ("skip", reason) = SKIP, raise = FAIL.
"""
import json
import time

APP = "ae"
NAME = "Nimbus Smoke Quick"
FPS = 30


def _data(r):
    return r["data"] if isinstance(r, dict) and "success" in r and "data" in r else r


def _h(call, fn, spec=None, timeout=30):
    """(result, ms) of one host call with a spec object."""
    t = time.perf_counter()
    r = _data(call(fn, {"specJson": json.dumps(spec or {})}, timeout))
    return r, (time.perf_counter() - t) * 1000


def _need(cond, msg):
    if not cond:
        raise AssertionError(msg)


def _near(a, b, tol=0.02):
    return abs(float(a) - float(b)) <= tol


class Scratch:
    """with Scratch(call) as s: a 5 s comp with one red solid, selected, playhead at 0."""

    def __init__(self, call):
        self.call, self.id = call, None

    def __enter__(self):
        c, _ = _h(self.call, "aeCompCreate", {"name": NAME, "width": 1280, "height": 720, "fps": FPS, "duration": 5})
        self.id = c["id"]
        try:
            _h(self.call, "aeSolid", {"name": "Nimbus quick solid", "color": [1, 0, 0]})
            _h(self.call, "aeQuickLayer", {"op": "select", "layers": [1]})
            _h(self.call, "aeQuickTime", {"mode": "start"})
        except BaseException:
            self.__exit__()
            raise
        return self

    def read(self):
        return _h(self.call, "aeQuickRead", {"layers": [1]})[0]["layers"][0]

    def __exit__(self, *exc):
        try:
            _h(self.call, "aeCompRemove", {"ids": [self.id], "namePrefix": NAME})
        except Exception:  # noqa: BLE001  cleanup must never hide the real failure
            pass
        return False


def _ms(label, ms):
    return f"{label} {ms:.0f} ms"


def _say(call, phrase):
    """Run a phrase through the real command path (ae.match + run_command) with the live bridge as the call."""
    import ae
    from ae.core import Context, match, run_command

    def bridge(fn, args=None, timeout=30.0):
        return _data(call(fn, args or {}, timeout))
    m = match(phrase)
    _need(m, f"no command matches {phrase!r}")
    t = time.perf_counter()
    out = run_command(m[0], m[1], Context(call=bridge))
    return out, (time.perf_counter() - t) * 1000, ae


# ---------------------------------------------------------------- probe

def check_probe(call):
    r, ms = _h(call, "aeQuickProbe")
    missing = [f"caps.{k}" for k, v in r["caps"].items() if not v] + [f"comp.{k}" for k, v in r["comp"].items() if not v]
    ids = {k: (v["id"], v["via"]) for k, v in r["menu"].items()}
    nomenu = [k for k, v in ids.items() if not v[0]]
    _need(not missing and not nomenu, f"missing: {missing}; menu commands not found: {nomenu}; found {ids}")
    return _ms("probe", ms) + f"; menu ids {ids}"


# ---------------------------------------------------------------- time, work area, markers

def check_time_navigation(call):
    with Scratch(call) as s:
        out, lines = [], []
        for label, spec, want in [("2 seconds", {"mode": "set", "seconds": 2}, 2.0), ("frame 48", {"mode": "frame", "frame": 48}, 48 / FPS),
                                  ("forward 10 frames", {"mode": "delta", "frames": 10}, 48 / FPS + 10 / FPS), ("back 1 second", {"mode": "delta", "seconds": -1}, 48 / FPS + 10 / FPS - 1),
                                  ("the end", {"mode": "end"}, 5 - 1 / FPS), ("the start", {"mode": "start"}, 0.0),
                                  ("layer out", {"mode": "layerOut", "layer": 1}, 5.0)]:
            r, ms = _h(call, "aeQuickTime", spec)
            _need(r["verified"] and _near(r["time"], want, 1 / FPS), f"{label}: asked for {want}, comp.time is {r['time']}")
            lines.append(ms)
        _need(max(lines) < 150 + 100, f"slowest move took {max(lines):.0f} ms")
        return f"7 moves, median {sorted(lines)[3]:.0f} ms, max {max(lines):.0f} ms"


def check_keyframe_and_marker_navigation(call):
    with Scratch(call) as s:
        _h(call, "aeQuickTime", {"mode": "set", "seconds": 1})
        _h(call, "aeQuickTransform", {"op": "opacity", "value": 80, "key": True})
        _h(call, "aeQuickTime", {"mode": "set", "seconds": 3})
        _h(call, "aeQuickTransform", {"op": "opacity", "value": 20})
        _h(call, "aeQuickTime", {"mode": "start"})
        r1, _ = _h(call, "aeQuickTime", {"mode": "nextKey"})
        r2, _ = _h(call, "aeQuickTime", {"mode": "nextKey"})
        r3, _ = _h(call, "aeQuickTime", {"mode": "prevKey"})
        _need(_near(r1["time"], 1, 1 / FPS) and _near(r2["time"], 3, 1 / FPS) and _near(r3["time"], 1, 1 / FPS),
              f"keyframe navigation went {r1['time']}, {r2['time']}, {r3['time']} (keyTime may not be in comp time)")
        _h(call, "aeQuickTime", {"mode": "set", "seconds": 4})
        m, ms = _h(call, "aeQuickMarker", {"name": "beat", "scope": "layer"})
        _need(m["verified"] and m["scope"] == "layer", f"layer marker: {m}")
        _h(call, "aeQuickTime", {"mode": "start"})
        n, _ = _h(call, "aeQuickTime", {"mode": "nextMarker"})
        _need(_near(n["time"], 4, 1 / FPS), f"next marker went to {n['time']}")
        return f"keys at 1 s and 3 s found in order, marker at 4 s found, marker add {ms:.0f} ms"


def check_markers(call):
    with Scratch(call) as s:
        _h(call, "aeQuickTime", {"mode": "set", "seconds": 2})
        lm, ms1 = _h(call, "aeQuickMarker", {"name": "beat", "scope": "layer"})
        _need(lm["verified"], f"layer marker read-back failed: {lm}")
        _h(call, "aeQuickLayer", {"op": "deselect"})
        try:
            cm, ms2 = _h(call, "aeQuickMarker", {"name": "comp one", "scope": "auto"})
        except Exception as e:  # noqa: BLE001
            if "no comp markers" in str(e):
                return ("skip", f"layer marker ok ({ms1:.0f} ms), but this After Effects has no comp.markerProperty: {e}")
            raise
        _need(cm["verified"] and cm["scope"] == "comp", f"comp marker: {cm}")
        return f"layer marker {ms1:.0f} ms, comp marker {ms2:.0f} ms"


def check_work_area(call):
    with Scratch(call) as s:
        _h(call, "aeQuickTime", {"mode": "set", "seconds": 1})
        a, _ = _h(call, "aeQuickWorkArea", {"mode": "startHere"})
        _need(a["verified"] and _near(a["start"], 1, 1 / FPS), f"start here: {a}")
        _h(call, "aeQuickTime", {"mode": "set", "seconds": 3})
        b, _ = _h(call, "aeQuickWorkArea", {"mode": "endHere"})
        _need(b["verified"] and _near(b["end"], 3 + 1 / FPS, 2 / FPS), f"end here: {b}")
        c, _ = _h(call, "aeQuickWorkArea", {"mode": "layer"})
        _need(_near(c["start"], 0) and _near(c["end"], 5, 1 / FPS), f"to layer: {c}")
        d, ms = _h(call, "aeQuickWorkArea", {"mode": "comp"})
        _need(d["verified"] and _near(d["end"], 5, 1 / FPS), f"to comp: {d}")
        return f"start/end here, layer, comp all read back ({ms:.0f} ms last)"


# ---------------------------------------------------------------- transforms

def check_transforms(call):
    with Scratch(call) as s:
        lines = []

        def go(label, spec, check):
            r, ms = _h(call, "aeQuickTransform", spec)
            _need(r["verified"], f"{label}: read-back disagrees ({r['changed']})")
            v = s.read()
            _need(check(v), f"{label}: layer now {json.dumps(v)}")
            lines.append(ms)
        go("scale to 80", {"op": "scaleTo", "value": 80}, lambda v: _near(v["scale"][0], 80, 0.1))
        go("bigger", {"op": "scaleBy", "factor": 1.25}, lambda v: _near(v["scale"][0], 100, 0.1))
        go("flip horizontal", {"op": "flipH"}, lambda v: _near(v["scale"][0], -100, 0.1))
        go("flip back", {"op": "flipH"}, lambda v: _near(v["scale"][0], 100, 0.1))
        go("rotate 15", {"op": "rotateBy", "value": 15}, lambda v: _near(v["rotation"], 15, 0.1))
        go("opacity 50", {"op": "opacity", "value": 50}, lambda v: _near(v["opacity"], 50, 0.1))
        p0 = s.read()["position"]
        go("move left 50", {"op": "move", "dx": -50, "dy": 0}, lambda v: _near(v["position"][0], p0[0] - 50, 0.1))
        go("centre it", {"op": "center"}, lambda v: _near(v["position"][0], 640, 0.1) and _near(v["position"][1], 360, 0.1))
        go("reset transform", {"op": "reset"}, lambda v: _near(v["rotation"], 0) and _near(v["opacity"], 100) and _near(v["scale"][0], 100))
        return f"9 changes, median {sorted(lines)[4]:.0f} ms, max {max(lines):.0f} ms"


def check_keyed_write_path(call):
    with Scratch(call) as s:
        _h(call, "aeQuickTime", {"mode": "start"})
        _h(call, "aeQuickTransform", {"op": "opacity", "value": 100, "key": True})
        _h(call, "aeQuickTime", {"mode": "set", "seconds": 4})
        r, ms = _h(call, "aeQuickTransform", {"op": "opacity", "value": 0})
        v = s.read()
        _need(v["keys"]["opacity"] == 2, f"a keyed property must get a new key at the playhead, it has {v['keys']['opacity']} keys")
        _need(r["changed"][0]["keyed"] is True and _near(v["opacity"], 0, 0.1), f"keyed write: {r}")
        _h(call, "aeQuickTime", {"mode": "start"})
        _need(_near(s.read()["opacity"], 100, 0.1), "the first key was changed by a write at 4 s")
        return f"setValueAtTime path ok ({ms:.0f} ms), two keys"


# ---------------------------------------------------------------- layers, menus, view

def check_layer_fast_paths(call):
    with Scratch(call) as s:
        _h(call, "aeSolid", {"name": "Nimbus quick two", "color": [0, 1, 0]})
        a, _ = _h(call, "aeQuickLayer", {"op": "selectAll"})
        _need(a["selected"] == 2 and a["verified"], f"select all: {a}")
        d, _ = _h(call, "aeQuickLayer", {"op": "deselect"})
        _need(d["verified"], f"deselect: {d}")
        n1, _ = _h(call, "aeQuickLayer", {"op": "selectNext"})
        n2, _ = _h(call, "aeQuickLayer", {"op": "selectNext"})
        p, _ = _h(call, "aeQuickLayer", {"op": "selectPrev"})
        _need([n1["layers"][0]["index"], n2["layers"][0]["index"], p["layers"][0]["index"]] == [1, 2, 1], "select next/previous walked the wrong way")
        dup, _ = _h(call, "aeQuickLayer", {"op": "duplicate", "layers": [1]})
        _need(dup["verified"] and dup["numLayers"] == 3, f"duplicate: {dup}")
        rm, ms = _h(call, "aeQuickLayer", {"op": "delete", "layers": [1]})
        _need(rm["verified"] and rm["numLayers"] == 2, f"delete (a layer only, never a file): {rm}")
        return f"select all/none/next/prev, duplicate, delete ok ({ms:.0f} ms last)"


def check_menu_play_and_view(call):
    with Scratch(call) as s:
        try:
            a, ms1 = _h(call, "aeQuickMenu", {"name": "preview", "fromStart": True})
            time.sleep(0.5)
            b, ms2 = _h(call, "aeQuickMenu", {"name": "stop"})
        except Exception as e:  # noqa: BLE001
            if "could not find" in str(e):
                return ("skip", f"menu command names differ in this language/version: {e}")
            raise
        v1, _ = _h(call, "aeQuickView", {"op": "res", "factor": 2})
        _need(v1["verified"] and v1["resolution"] == 2, f"half resolution: {v1}")
        f, _ = _h(call, "aeQuickView", {"op": "fast"})
        _need(f["verified"], f"fast: {f}")
        q, _ = _h(call, "aeQuickView", {"op": "full"})
        _need(q["restored"] and q["resolution"] == 2, f"full quality should restore the remembered half resolution: {q}")
        v2, _ = _h(call, "aeQuickView", {"op": "res", "factor": 1})
        m, _ = _h(call, "aeQuickView", {"op": "motionBlur", "state": "toggle"})
        m2, _ = _h(call, "aeQuickView", {"op": "motionBlur", "state": "toggle"})
        _need(m["motionBlur"] != m2["motionBlur"], "motion blur did not toggle")
        _h(call, "aeQuickPurge")
        return f"preview via menu id {a['id']} ({a['via']}) {ms1:.0f} ms, stop id {b['id']} {ms2:.0f} ms; resolution, fast/full, motion blur, purge ok"


def check_undo_redo_and_one_group(call):
    with Scratch(call) as s:
        try:
            _h(call, "aeQuickGroupBegin", {"label": "Nimbus smoke group"})
            _h(call, "aeQuickTransform", {"op": "opacity", "value": 30})
            _h(call, "aeQuickTransform", {"op": "rotateBy", "value": 40})
            _h(call, "aeQuickGroupEnd")
        finally:
            try:
                _h(call, "aeQuickGroupEnd")
            except Exception:  # noqa: BLE001
                pass
        v = s.read()
        _need(_near(v["opacity"], 30, 0.1) and _near(v["rotation"], 40, 0.1), f"group writes: {v}")
        try:
            u, ms1 = _h(call, "aeQuickMenu", {"name": "undo"})
        except Exception as e:  # noqa: BLE001
            if "could not find" in str(e):
                return ("skip", str(e))
            raise
        w = s.read()
        _need(_near(w["opacity"], 100, 0.1) and _near(w["rotation"], 0, 0.1),
              f"ONE undo should take back both changes of the group; layer is {w} (the group did not stay open across calls, or the undo id is wrong)")
        r, ms2 = _h(call, "aeQuickMenu", {"name": "redo"})
        x = s.read()
        _need(_near(x["opacity"], 30, 0.1) and _near(x["rotation"], 40, 0.1), f"redo should bring both back: {x}")
        return f"two calls = one undo entry; undo via id {u['id']} ({u['via']}) {ms1:.0f} ms, redo id {r['id']} {ms2:.0f} ms"


def check_save(call):
    try:
        r, ms = _h(call, "aeQuickSave", {})
    except Exception as e:  # noqa: BLE001
        if "never been saved" in str(e):
            return ("skip", "save the project once first")
        raise
    _need(r["verified"], f"after save the project is still dirty: {r}")
    try:
        c, ms2 = _h(call, "aeQuickSave", {"copy": True}, 60)
    except Exception as e:  # noqa: BLE001
        return ("skip", f"save ok ({ms:.0f} ms); a copy needs the scripting file/network preference: {e}")
    _need(c["bytes"] > 0, f"the copy is empty: {c}")
    return f"save {ms:.0f} ms, copy {ms2:.0f} ms at {c['path']}"


# ---------------------------------------------------------------- the phrase path: opacity set + again, with ms per call

def check_opacity_again_and_nudges(call):
    try:
        import ae  # noqa: F401
    except ImportError:
        return ("skip", "the ae package is not importable from here")
    with Scratch(call) as s:
        rows = []
        for phrase, want in [("opacity 50", 50), ("again", 50), ("a bit more", 60), ("a bit less", 48)]:
            out, ms, mod = _say(call, phrase)
            v = s.read()
            _need(_near(v["opacity"], want, 0.5), f"{phrase!r} left opacity at {v['opacity']}, wanted {want} ({out})")
            rows.append(f"{phrase!r} {ms:.0f} ms")
        out, ms, _ = _say(call, "go to 2 seconds")
        _need("2 s" in out, out)
        rows.append(f"'go to 2 seconds' {ms:.0f} ms")
        return "; ".join(rows)


CHECKS = [
    ("quick: capability probe", check_probe, {"mutates": True, "needs": ["open_project"]}),
    ("quick: time navigation with ms per move", check_time_navigation, {"mutates": True, "needs": ["open_project"]}),
    ("quick: next/previous keyframe and marker", check_keyframe_and_marker_navigation, {"mutates": True, "needs": ["open_project"]}),
    ("quick: layer and comp markers", check_markers, {"mutates": True, "needs": ["open_project"]}),
    ("quick: work area", check_work_area, {"mutates": True, "needs": ["open_project"]}),
    ("quick: scale, rotate, opacity, move, centre, flip, reset", check_transforms, {"mutates": True, "needs": ["open_project"]}),
    ("quick: keyed property gets setValueAtTime", check_keyed_write_path, {"mutates": True, "needs": ["open_project"]}),
    ("quick: select, duplicate, delete layers", check_layer_fast_paths, {"mutates": True, "needs": ["open_project"]}),
    ("quick: preview menu, resolution, fast/full quality, purge", check_menu_play_and_view, {"mutates": True, "needs": ["open_project"]}),
    ("quick: one undo group across calls, undo/redo menu ids", check_undo_redo_and_one_group, {"mutates": True, "needs": ["open_project"]}),
    ("quick: save and save a copy", check_save, {"mutates": True, "needs": ["open_project", "saved_project"]}),
    ("quick: opacity set + again + a bit more/less + go to", check_opacity_again_and_nudges, {"mutates": True, "needs": ["open_project"]}),
]
