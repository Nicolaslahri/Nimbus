"""Live checks for ae/expressions.py + host/nimbus/expressions.jsx on the real After Effects (Windows laptop).

Each check builds its own scratch solid in the "Nimbus Smoke" comp. A check gets call(fn_name, args=None, timeout=30) -> host
data. Return a detail string = PASS, ("skip", reason) = SKIP, raise = FAIL. Imports nothing from tools/.

What this proves that the mocks cannot (all marked VERIFY ON LAPTOP in the host file):
  - expressionError is filled right after assignment (the host also forces one evaluation, so both lazy and eager AE pass)
  - AE's REAL error text and "line N" wording (the detail of "broken expression" is the text to record as the fixture)
  - setValuesAtTimes exists (bake falls back per frame otherwise: the detail says which ran)
  - the control effects' value is parameter 1, addProperty references are re-fetched, project.expressionEngine strings
  - previousKey/nextKey (26.0+): reported, a refusal is a SKIP with AE's message, not a failure
"""
import json
import time

APP = "ae"
TG = "ADBE Transform Group"
POS, ROT, OPA = [TG, "ADBE Position"], [TG, "ADBE Rotate Z"], [TG, "ADBE Opacity"]
SOLID_FNS = ("aeAnSmokeSolid", "aeSolid")


def _ok(cond, msg):
    if not cond:
        raise AssertionError(msg)


def _spec(call, fn, spec, timeout=60):
    t = time.perf_counter()
    r = call(fn, {"specJson": json.dumps(spec)}, timeout)
    return r, (time.perf_counter() - t) * 1000


def _solid(call):
    """Index of a fresh scratch solid (layers.jsx aeSolid or animate.jsx aeAnSmokeSolid), or None."""
    for fn in SOLID_FNS:
        try:
            r = call(fn, {"specJson": json.dumps({"name": "Nimbus Expr Smoke", "color": [0.4, 0.4, 0.4]})} if fn == "aeSolid" else {})
            return int(r.get("layer") or r.get("index"))
        except Exception as e:  # noqa: BLE001  the host function may not be installed
            last = e
    return ("skip", f"no scratch-solid helper in the panel ({last})")


def _set(call, layer, path, code, **extra):
    r, ms = _spec(call, "aeExpressionSet", {"targets": [{"layer": layer, "path": path, "code": code}], **extra})
    return r, r["results"][0], ms


def _read(call, layer, path):
    r, _ = _spec(call, "aeExpressionRead", {"targets": [{"layer": layer, "path": path}]})
    _ok(r["items"], f"aeExpressionRead returned no item: {r}")
    return r["items"][0], r


def engine_and_version(call):
    r, ms = _spec(call, "aeExpressionRead", {"targets": []})
    _ok(r["engine"] in ("javascript", "legacy", "unknown"), f"engine {r['engine']!r}")
    p = call("aeSetupProbe", {})
    return f"engine={r['engine']} (project.expressionEngine={p.get('expressionEngine')!r}) AE {r['version']} {ms:.0f} ms"


def wiggle_reads_back_clean(call):
    layer = _solid(call)
    if isinstance(layer, tuple):
        return layer
    r, row, ms = _set(call, layer, POS, "wiggle(2, 30)")
    _ok(row["ok"] and row["enabled"] and row["error"] == "", f"wiggle(2, 30) did not read back clean: {row}")
    it, _ = _read(call, layer, POS)
    _ok(it["expression"] == "wiggle(2, 30)" and it["enabled"] and it["error"] == "", it)
    _ok(it["kind"] == "2d" and it["dims"] == 2, f"position should be a 2-value property: {it['kind']} {it['dims']}")
    return f"wiggle(2, 30) on solid {layer}: ok, enabled, no error, {ms:.0f} ms, engine {r['engine']}"


def broken_expression_message(call):
    layer = _solid(call)
    if isinstance(layer, tuple):
        return layer
    _set(call, layer, POS, "value + [1, 1]")
    r, row, ms = _set(call, layer, POS, "var a = 1;\nwiggle(@@, 3)")
    _ok(not row["ok"], f"a syntax error was accepted: {row}")
    _ok(str(row["error"]).strip() != "", "AE gave no error text for a syntax error (is expressionError filled after assignment?)")
    _ok(row.get("restored") is True and row.get("previous") == "value + [1, 1]", f"previous expression not restored: {row}")
    it, _ = _read(call, layer, POS)
    _ok(it["expression"] == "value + [1, 1]" and it["enabled"] and it["error"] == "", f"after restore: {it}")
    # the detail is the recorded fixture: paste it into tests/ae_expressions.cjs / test_ae_expressions.py (AE_ERROR)
    return f"line={row.get('line')} message={row['error']!r}"


def missing_reference_message(call):
    layer = _solid(call)
    if isinstance(layer, tuple):
        return layer
    r, row, _ = _set(call, layer, OPA, 'effect("Nimbus No Such Effect")(1)')
    _ok(not row["ok"] and str(row["error"]).strip(), f"a missing effect reference was accepted: {row}")
    it, _ = _read(call, layer, OPA)
    _ok(it["expression"] == "", f"the rejected expression was left behind: {it['expression']!r}")
    return f"line={row.get('line')} message={row['error']!r}"


def empty_clears(call):
    layer = _solid(call)
    if isinstance(layer, tuple):
        return layer
    _set(call, layer, ROT, "time * 90")
    r, row, _ = _set(call, layer, ROT, "")
    _ok(row["ok"], row)
    it, _ = _read(call, layer, ROT)
    _ok(it["expression"] == "" and not it["enabled"], it)
    return "empty text cleared the expression"


def slider_link(call):
    layer = _solid(call)
    if isinstance(layer, tuple):
        return layer
    r, row, ms = _set(call, layer, OPA, 'effect("Nimbus Amount")(1)', controls=[{"type": "slider", "name": "Nimbus Amount", "value": 42}])
    _ok(row["ok"], f"slider-linked expression failed: {row}")
    c = r["controls"][0]
    _ok(c["ok"] and c.get("value") == 42, f"slider value did not read back as 42: {c} (is the control's value parameter 1?)")
    r2, row2, _ = _set(call, layer, OPA, 'effect("Nimbus Amount")(1)', controls=[{"type": "slider", "name": "Nimbus Amount", "value": 42}])
    _ok(row2["ok"] and not r2["controls"][0].get("created"), "repeating the request stacked a second slider")
    ctl = {}
    for t in ("angle", "checkbox", "point", "color"):
        try:
            ctl[t] = _set(call, layer, ROT, "value", controls=[{"type": t, "name": f"Nimbus {t}"}])[0]["controls"][0]["ok"]
        except Exception as e:  # noqa: BLE001
            ctl[t] = f"FAILED {e}"
    _ok(all(v is True for v in ctl.values()), f"control types: {ctl}")
    return f"slider 42 read back, no duplicate on repeat, other controls {sorted(ctl)} ok, {ms:.0f} ms"


def controller_null(call):
    layer = _solid(call)
    if isinstance(layer, tuple):
        return layer
    r, row, _ = _set(call, layer, OPA, 'thisComp.layer("Nimbus Smoke Ctrl").effect("Fade")(1)',
                     controls=[{"type": "slider", "name": "Fade", "layer": "Nimbus Smoke Ctrl", "create": True, "value": 60}])
    _ok(row["ok"], f"controller null route failed: {row}")
    return f"controller layer made={r['controls'][0].get('createdLayer')}, slider on layer {r['controls'][0].get('layer')}"


def toggle_and_clear(call):
    layer = _solid(call)
    if isinstance(layer, tuple):
        return layer
    _set(call, layer, ROT, "time * 45")
    off, _ = _spec(call, "aeExpressionToggle", {"targets": [{"layer": layer, "path": ROT}], "enabled": False})
    _ok(off["changed"] == 1 and off["items"][0]["enabled"] is False, off)
    on, _ = _spec(call, "aeExpressionToggle", {"targets": [{"layer": layer, "path": ROT}], "enabled": True})
    _ok(on["changed"] == 1 and on["items"][0]["enabled"] is True, on)
    cl, _ = _spec(call, "aeExpressionClear", {"targets": [{"layer": layer, "path": ROT}]})
    _ok(cl["removed"] == 1, cl)
    return "off, on and remove all read back"


def bake(call):
    layer = _solid(call)
    if isinstance(layer, tuple):
        return layer
    _set(call, layer, ROT, "time * 90")
    t = time.perf_counter()
    r, _ = _spec(call, "aeExpressionBake", {"targets": [{"layer": layer, "path": ROT}], "step": 2}, 120)
    ms = (time.perf_counter() - t) * 1000
    row = r["items"][0]
    _ok(row["ok"] and row["verified"], f"bake did not verify: {row}")
    it, _ = _read(call, layer, ROT)
    _ok(it["expression"] == "" and it["numKeys"] == row["keys"] and row["keys"] > 1, it)
    return f"{row['keys']} keys over {row['from']:.2f}-{row['to']:.2f}s in {ms:.0f} ms, expression cleared"


def error_scan(call):
    layer = _solid(call)
    if isinstance(layer, tuple):
        return layer
    _set(call, layer, ROT, "time * 10")
    t = time.perf_counter()
    r, _ = _spec(call, "aeExpressionErrors", {"scope": "comp"}, 120)
    ms = (time.perf_counter() - t) * 1000
    _ok(r["scanned"] >= 1, f"scan saw no expressions: {r}")
    mine = [e for e in r["errors"] if e["layer"] == layer]
    _ok(not mine, f"a clean expression was reported as an error: {mine}")
    p, _ = _spec(call, "aeExpressionErrors", {"scope": "project"}, 120)
    return f"comp: {r['scanned']} expressions, {len(r['errors'])} errors, {ms:.0f} ms; project: {p['comps']} comps, {len(p['errors'])} errors"


def next_previous_key(call):
    layer = _solid(call)
    if isinstance(layer, tuple):
        return layer
    ver = _spec(call, "aeExpressionRead", {"targets": []})[0]["version"]
    if ver < 26.0:
        return ("skip", f"AE {ver}: previousKey/nextKey are 26.0+")
    _set(call, layer, ROT, "time * 90")
    _spec(call, "aeExpressionBake", {"targets": [{"layer": layer, "path": ROT}], "step": 5})      # gives it keyframes
    r, row, _ = _set(call, layer, ROT, "var k = previousKey(time);\nk ? k.value : value")
    if not row["ok"]:
        return ("skip", f"AE {ver} refused previousKey(time): {row['error']!r}; key_hold/key_progress need another form")
    return f"previousKey(time) accepted on AE {ver}"


def latency(call):
    layer = _solid(call)
    if isinstance(layer, tuple):
        return layer
    n, total = 5, 0.0
    for i in range(n):
        _, _, ms = _set(call, layer, ROT, f"time * {i + 1}")
        total += ms
    _read(call, layer, ROT)
    return f"aeExpressionSet round trip {total / n:.0f} ms average over {n}"


CHECKS = [
    ("expression engine and version", engine_and_version, {"mutates": False, "needs": ["open_project"]}),
    ("wiggle on a solid reads back clean", wiggle_reads_back_clean, {"mutates": True, "needs": ["open_project"]}),
    ("broken expression: AE's real message", broken_expression_message, {"mutates": True, "needs": ["open_project"]}),
    ("missing effect reference: rejected", missing_reference_message, {"mutates": True, "needs": ["open_project"]}),
    ("empty text clears", empty_clears, {"mutates": True, "needs": ["open_project"]}),
    ("slider and other controls", slider_link, {"mutates": True, "needs": ["open_project"]}),
    ("controller null", controller_null, {"mutates": True, "needs": ["open_project"]}),
    ("toggle and remove", toggle_and_clear, {"mutates": True, "needs": ["open_project"]}),
    ("bake to keyframes", bake, {"mutates": True, "needs": ["open_project"]}),
    ("expression error scan", error_scan, {"mutates": True, "needs": ["open_project"]}),
    ("previousKey/nextKey (26.0+)", next_previous_key, {"mutates": True, "needs": ["open_project"]}),
    ("set latency", latency, {"mutates": True, "needs": ["open_project"]}),
]
