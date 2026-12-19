"""Live checks for ae/comps.py against a real After Effects (run by tools/ae_smoke.py / tools/editing_smoke.py on the Windows laptop).

Everything here is VERIFY ON LAPTOP: the checks create scratch comps named "Nimbus Smoke ..." and always remove them again.
fn(call): call(fn_name, args=None, timeout=30) -> result. Return a detail string = PASS, ("skip", reason) = SKIP, raise = FAIL.
"""
import json
import time

APP = "ae"
PREFIX = "Nimbus Smoke"
SAFE_REELS = {"top": 0.14, "bottom": 0.25, "left": 0.06, "right": 0.12}


def _data(r):
    return r["data"] if isinstance(r, dict) and "success" in r and "data" in r else r


def _host(call, fn, spec, timeout=30):
    t = time.time()
    r = _data(call(fn, {"specJson": json.dumps(spec)}, timeout))
    return r, int((time.time() - t) * 1000)


def _remove(call, ids):
    if ids:
        try:
            _host(call, "aeCompRemove", {"ids": ids, "namePrefix": PREFIX})
        except Exception:  # noqa: BLE001  cleanup must never hide the real failure
            pass


def _need(cond, msg):
    if not cond:
        raise AssertionError(msg)


def check_caps(call):
    r, ms = _host(call, "aeCompCaps", {})
    missing = [k for k in ("duplicate", "openInViewer", "guideLayer", "addNull", "gaussianBlur", "itemByID") if not r.get(k)]
    _need(not missing, f"this After Effects lacks: {', '.join(missing)} (caps: {json.dumps(r)})")
    return f"{ms} ms; setParentWithJump={'yes' if r.get('setParentWithJump') else 'no'}, project selection={'yes' if r.get('selection') else 'no'}"


def check_create_variant(call):
    ids, lines = [], []
    try:
        c, ms = _host(call, "aeCompCreate", {"name": f"{PREFIX} 9x16", "width": 1080, "height": 1920, "fps": 30, "duration": 5})
        ids.append(c["id"])
        _need(c["verified"] and (c["width"], c["height"]) == (1080, 1920), f"create read back {c['width']}x{c['height']} verified={c['verified']}")
        lines.append(f"create {ms} ms")
        v, ms = _host(call, "aeCompVariant", {"compId": c["id"], "method": "precomp", "mode": "fit",
                                              "targets": [{"key": "square", "label": "Square 1:1", "width": 1080, "height": 1080}]}, 60)
        ids.extend(x["id"] for x in v["variants"])
        _need(len(v["variants"]) == 1 and v["variants"][0]["verified"], f"variant not verified: {v}")
        lines.append(f"variant {ms} ms")
        back, ms = _host(call, "aeCompInfo", {"compId": v["variants"][0]["id"]})
        _need((back["width"], back["height"]) == (1080, 1080), f"variant read back {back['width']}x{back['height']}")
        _need(abs(back["fps"] - 30) < 0.01 and abs(back["duration"] - 5) < 0.05, f"variant fps/duration {back['fps']}/{back['duration']}")
        lines.append(f"read back {ms} ms")
        return "; ".join(lines)
    finally:
        _remove(call, ids)


def check_deep_safe_settings(call):
    ids, lines = [], []
    try:
        c, _ = _host(call, "aeCompCreate", {"name": f"{PREFIX} 16x9", "width": 1920, "height": 1080, "fps": 24, "duration": 4})
        ids.append(c["id"])
        d, ms = _host(call, "aeCompVariant", {"compId": c["id"], "method": "deep", "mode": "fill",
                                              "targets": [{"key": "reels", "label": "Reels", "width": 1080, "height": 1920}]}, 60)
        ids.extend(x["id"] for x in d["variants"])
        _need(d["variants"][0]["verified"], f"deep variant not verified: {d}")
        lines.append(f"deep variant {ms} ms")
        z, ms = _host(call, "aeCompSafeZone", {"compId": d["variants"][0]["id"], "show": True, "safe": SAFE_REELS, "label": "Reels"})
        _need(z["shown"] and z["rect"] == {"x": 65, "y": 269, "w": 885, "h": 1171}, f"safe rect {z.get('rect')}")
        lines.append(f"safe zone on {ms} ms")
        z, ms = _host(call, "aeCompSafeZone", {"compId": d["variants"][0]["id"], "show": False})
        _need(z["removed"] == 1, f"safe zone removal removed {z['removed']}")
        s, ms = _host(call, "aeCompSettings", {"compId": c["id"], "fps": 30, "duration": 6, "bg": [1, 1, 1]})
        _need(s["verified"] and abs(s["fps"] - 30) < 0.01 and abs(s["duration"] - 6) < 0.05, f"settings read back {s}")
        lines.append(f"settings {ms} ms")
        return "; ".join(lines)
    finally:
        _remove(call, ids)


CHECKS = [
    ("comps: capabilities (duplicate, openInViewer, guideLayer, blur)", check_caps, {"mutates": False, "needs": ["open_project"]}),
    ("comps: new 9:16 comp, square variant, read back sizes, remove", check_create_variant, {"mutates": True, "needs": ["open_project"]}),
    ("comps: deep variant, safe-zone guide on/off, comp settings", check_deep_safe_settings, {"mutates": True, "needs": ["open_project"]}),
]
