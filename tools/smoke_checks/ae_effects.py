"""Real-app smoke checks for ae/effects: run on the Windows laptop with After Effects open (tools/ae_smoke.py loads this).

Every check works on scratch solids called "Nimbus FX scratch" in the comp "Nimbus Smoke" and removes them afterwards.
What it settles: canAddProperty / addProperty().propertyIndex / moveTo / app.effects behave as documented, and the real
parameter matchNames of the effects in ae/effects_table.json (dumped to ~/.nimbus/ae-effects-fixture-<version>.json: copy that
file back into the repo to turn the table's verified:false into facts). Imports nothing from tools/.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

APP = "ae"
TABLE = Path(__file__).resolve().parents[2] / "ae" / "effects_table.json"
BLUR, GLOW = "ADBE Gaussian Blur 2", "ADBE Glo2"


def _timed(call, fn, args=None, timeout=30):
    t = time.perf_counter()
    r = call(fn, args or {}, timeout)
    return r, round((time.perf_counter() - t) * 1000)


def _spec(**kw):
    return {"specJson": json.dumps(kw)}


def _scratch(call, n=1):
    last = None
    for _ in range(n):
        last = call("aeEffectScratch", {"action": "create"})
    return last["layer"]


def _clean(call):
    try:
        call("aeEffectScratch", {"action": "clean"})
    except Exception:  # noqa: BLE001
        pass


def _row(r, i=0):
    row = r["layers"][i]
    if row.get("error"):
        raise AssertionError(row["error"])
    return row


def check_caps(call):
    caps, ms = _timed(call, "aeEffectCaps")
    problems = []
    if not (caps.get("canAddProperty") or {}).get("present"):
        problems.append("parade.canAddProperty is missing")
    elif (caps["canAddProperty"].get("blur") is not True) or (caps["canAddProperty"].get("bogus") is not False):
        problems.append(f"canAddProperty answers {caps['canAddProperty']}")
    if not caps.get("appEffects"):
        problems.append("app.effects is empty or missing (unknown-effect search falls back to matchName only)")
    if problems:
        raise AssertionError("; ".join(problems))
    return (f"AE {caps['version']}, {caps['appEffectsCount']} effects, language {caps.get('language')}, moveTo={caps.get('moveTo')}, "
            f"refsSurvive={caps.get('refsSurvive')} ({ms} ms)")


def check_apply_blur_glow(call):
    try:
        layer = _scratch(call)
        r, ms = _timed(call, "aeEffectApply", _spec(layer=layer, effects=[
            {"matchName": BLUR, "params": [{"alias": "blurriness", "matchName": BLUR + "-0001", "name": "Blurriness", "value": 20}]},
            {"matchName": GLOW, "params": [{"alias": "intensity", "matchName": GLOW + "-0004", "name": "Glow Intensity", "value": 2.5}]}]))
        blur, glow = _row(r, 0), _row(r, 1)
        bad = [s for row in (blur, glow) for s in row["set"] if not s.get("verified")] + blur["failed"] + glow["failed"]
        if (blur["effect"], glow["effect"]) != (1, 2):
            raise AssertionError(f"effect indexes {blur['effect']}, {glow['effect']} (expected 1, 2: the re-fetch by index is wrong)")
        if bad:
            raise AssertionError(f"not verified or failed: {bad}")
        resolved = [x["matchName"] for x in r.get("resolved", [])]
        return f"Gaussian Blur + Glow applied, values verified, {ms} ms" + (f"; found by display name: {resolved}" if resolved else "")
    finally:
        _clean(call)


def check_dump_and_compare(call):
    table = json.loads(TABLE.read_text(encoding="utf-8"))["effects"]
    dump = {}
    try:
        layer = _scratch(call)
        want = [e for e in table.values() if e["matchName"] in (BLUR, GLOW, "ADBE Fill", "ADBE Tint", "ADBE Drop Shadow", "ADBE Turbulent Displace", "ADBE Noise")]
        add, _ = _timed(call, "aeEffectApply", _spec(layer=layer, effects=[{"matchName": e["matchName"]} for e in want]))
        missing = [row["matchName"] + ": " + row["error"] for row in add["layers"] if row.get("error")]
        r, ms = _timed(call, "aeEffectList", _spec(layer=layer, depth=3), 60)
        version = r.get("version")
        for e in _row(r)["effects"]:
            dump[e["matchName"]] = [{"name": p["name"], "matchName": p["matchName"], "kind": p.get("kind"), "value": p.get("value")} for p in e.get("params") or []]
    finally:
        _clean(call)
    out = Path.home() / ".nimbus" / f"ae-effects-fixture-{version}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"version": version, "effects": dump}, indent=1), encoding="utf-8")
    diffs, checked = [], 0
    for e in table.values():
        for alias, p in e["params"].items():
            if e["matchName"] in dump and p.get("matchName"):
                checked += 1
                if p["matchName"] not in {x["matchName"] for x in dump[e["matchName"]]}:
                    diffs.append(f"{e['matchName']}.{alias} {p['matchName']}")
    if missing:
        raise AssertionError("could not add: " + "; ".join(missing))
    return (f"{len(dump)} effects dumped to {out} ({ms} ms); {checked - len(diffs)}/{checked} table param matchNames confirmed" +
            (f"; DIFFER: {diffs[:8]}" if diffs else ""))


def check_set_keys_mul(call):
    try:
        layer = _scratch(call)
        call("aeEffectApply", _spec(layer=layer, effect={"matchName": BLUR}), 30)
        r, ms = _timed(call, "aeEffectSet", _spec(layer=layer, effect=BLUR, params=[{"alias": "b", "matchName": BLUR + "-0001", "value": 30}]))
        eff = _row(r)["effects"][0]
        if eff["failed"] or eff["set"][0]["value"] != 30:
            raise AssertionError(f"set: {eff}")
        r2 = call("aeEffectSet", _spec(layer=layer, effect=BLUR, params=[{"alias": "b", "matchName": BLUR + "-0001", "op": "mul", "value": 2}]), 30)
        v = _row(r2)["effects"][0]["set"][0]["value"]
        if abs(v - 60) > 0.01:
            raise AssertionError(f"mul 2 of 30 gave {v}")
        r3 = call("aeEffectSet", _spec(layer=layer, effect=BLUR, params=[{"alias": "b", "matchName": BLUR + "-0001", "keys": [{"time": 0, "value": 0}, {"time": 1, "value": 50}]}]), 30)
        k = _row(r3)["effects"][0]["set"][0]
        r4 = call("aeEffectSet", _spec(layer=layer, effect=BLUR, params=[{"alias": "b", "matchName": BLUR + "-0001", "value": 10}]), 30)
        e4 = _row(r4)["effects"][0]
        if e4["failed"]:
            raise AssertionError(f"a value on a keyed property must go through setValueAtTime: {e4['failed']}")
        return f"set 30, mul 2 -> {v}, {k.get('keys')} keys, keyed set ok ({ms} ms)"
    finally:
        _clean(call)


def check_toggle_reorder_remove(call):
    try:
        layer = _scratch(call)
        call("aeEffectApply", _spec(layer=layer, effects=[{"matchName": BLUR}, {"matchName": GLOW}]), 30)
        t = call("aeEffectToggle", _spec(layer=layer, effect="ADBE Glo2", enabled=False), 30)
        if t["changed"] != 1 or t["layers"][0]["effects"][0]["enabled"] is not False:
            raise AssertionError(f"toggle: {t}")
        m = call("aeEffectReorder", _spec(layer=layer, effect=GLOW, to="top"), 30)
        if _row(m).get("to") != 1:
            raise AssertionError(f"reorder: {m}")
        order = [e["matchName"] for e in _row(call("aeEffectList", _spec(layer=layer, depth=1), 30))["effects"]]
        if order != [GLOW, BLUR]:
            raise AssertionError(f"moveTo did not reorder: {order}")
        rm = call("aeEffectRemove", _spec(layer=layer, effect=BLUR), 30)
        left = _row(call("aeEffectList", _spec(layer=layer, depth=1), 30))["effects"]
        if rm["removed"] != 1 or [e["matchName"] for e in left] != [GLOW]:
            raise AssertionError(f"remove: {rm} left {left}")
        call("aeEffectRemove", _spec(layer=layer, effect="all"), 30)
        if _row(call("aeEffectList", _spec(layer=layer, depth=1), 30))["effects"]:
            raise AssertionError("remove all left effects behind")
        return "toggle, moveTo, remove by matchName and remove all work"
    finally:
        _clean(call)


def check_cannot_add(call):
    try:
        layer = _scratch(call)
        r, ms = _timed(call, "aeEffectApply", _spec(layer=layer, effect={"matchName": "NIMBUS NOT AN EFFECT"}))
        err = r["layers"][0].get("error", "")
        if "cannot add" not in err:
            raise AssertionError(f"expected the canAddProperty refusal, got {r}")
        return f"canAddProperty false path reports a plain sentence ({ms} ms)"
    finally:
        _clean(call)


def check_copy(call):
    try:
        _scratch(call, 2)
        call("aeEffectApply", _spec(layer=1, effects=[{"matchName": GLOW, "params": [{"alias": "r", "matchName": GLOW + "-0003", "value": 55}]}]), 30)
        r, ms = _timed(call, "aeEffectCopy", _spec(**{"from": {"layer": 1}, "to": [2]}))
        if r["copied"] != 1:
            raise AssertionError(f"copy: {r}")
        got = _row(call("aeEffectList", _spec(layer=2, effect=GLOW), 30))["effects"][0]
        radius = [p["value"] for p in got["params"] if p["matchName"] == GLOW + "-0003"]
        if radius != [55]:
            raise AssertionError(f"copied radius {radius}")
        return f"effect copied to another layer with its values ({ms} ms)"
    finally:
        _clean(call)


def check_catalog(call):
    r, ms = _timed(call, "aeEffectCatalog", {}, 60)
    names = {e["matchName"] for e in r["effects"]}
    if BLUR not in names or GLOW not in names:
        raise AssertionError(f"{r['count']} effects but Gaussian Blur / Glow are missing")
    return f"{r['count']} installed effects listed ({ms} ms)"


CHECKS = [
    ("effects: capability probe", check_caps, {"mutates": True, "needs": ["open_project"]}),
    ("effects: app.effects catalog", check_catalog, {"mutates": False, "needs": ["open_project"]}),
    ("effects: apply Gaussian Blur and Glow to a scratch solid", check_apply_blur_glow, {"mutates": True, "needs": ["open_project"]}),
    ("effects: dump real parameter matchNames, compare with the table", check_dump_and_compare, {"mutates": True, "needs": ["open_project"]}),
    ("effects: set, mul and keyed values", check_set_keys_mul, {"mutates": True, "needs": ["open_project"]}),
    ("effects: toggle, reorder, remove", check_toggle_reorder_remove, {"mutates": True, "needs": ["open_project"]}),
    ("effects: canAddProperty false path", check_cannot_add, {"mutates": True, "needs": ["open_project"]}),
    ("effects: copy effects to another layer", check_copy, {"mutates": True, "needs": ["open_project"]}),
]
