"""Real-app smoke checks for ripple delete (host/nimbus/02_ripple.jsx). Run on the Windows laptop through tools/editing_smoke.py.

fn(call) uses call(fn_name, args=None, timeout=30) -> result and raises on a bridge error. All checks mutate the SCRATCH sequence only
("Nimbus Smoke", made by the runner); the host helper nimbusRippleSmoke places runs of five clips after anything already there, so
nothing needs cleaning up. Each run: ripple delete clip 2 (with its audio) forcing ONE rung, then read every later clip back.

UNVERIFIED until run on Premiere 26.x: that trackItem.remove(true, true) ripples (rung remove_ripple), that trackItem.move(Time) is a
shift by that amount (or a position: the helper tries both and reports moveForm), that insertClip(item, time, 0, 0) places the
linked pair, that Date.now() timings are meaningful through the CEP bridge (they include the whole ExtendScript call).
A rung that does NOT work is reported, not failed: the ladder exists for exactly that. The check FAILS only when no rung works,
a rung that reports success leaves a clip in the wrong place, or the capability table claims a rung that just failed.
"""
import json

APP = "premiere"

METHODS = ("remove_ripple", "move", "rewrite")


def _smoke(call, methods, gap):
    return call("nimbusRippleSmoke", {"optionsJson": json.dumps({"methods": list(methods), "gap": bool(gap)})}, timeout=180)


def _fmt(rows):
    out = []
    for r in rows:
        if r["ok"]:
            extra = f", moveForm {r['moveForm']}" if r.get("moveForm") else ""
            tr = r.get("transitions") or {}
            tx = f", transitions {tr.get('before')}->{tr.get('after')}" if tr.get("known") else ""
            out.append(f"{r['method']} {r['ms']} ms ({r.get('shifted')} clips{extra}{tx})")
        else:
            out.append(f"{r['method']} FAILED in {r['ms']} ms: {str(r.get('error'))[:90]}")
    return "; ".join(out)


def ripple_each_method(call):
    """5-clip run, ripple delete clip 2 with each rung forced in turn: PASS/fail per rung, time per rung."""
    r = _smoke(call, METHODS, gap=False)
    if not r.get("ok"):
        return ("skip", r.get("error") or "cannot place clips")
    rows = r["results"]
    worked = [x for x in rows if x["ok"]]
    assert worked, "no ripple rung worked: " + _fmt(rows)
    wrong = [x for x in worked if not x.get("exact") or abs(float(x["lastClipShiftedBy"]) - float(x["expectedShift"])) > 0.05]
    assert not wrong, "a rung claimed success but later clips are not where they should be: " + json.dumps(wrong)
    fastest = min(worked, key=lambda x: x["ms"])
    return f"{_fmt(rows)}; fastest {fastest['method']}; Premiere {r.get('version')}"


def ripple_native_remove(call):
    """trackItem.remove(true, true) alone: the signature is UNVERIFIED, so a failure here is information, not an error."""
    r = _smoke(call, ["remove_ripple"], gap=False)
    if not r.get("ok"):
        return ("skip", r.get("error") or "cannot place clips")
    x = r["results"][0]
    if not x["ok"]:
        return ("skip", "remove(ripple) does not shift on this build, the ladder falls back to move: " + str(x.get("error"))[:120])
    assert x.get("exact"), "remove(ripple) reported success but the later clips are wrong: " + json.dumps(x)
    return f"remove(true, true) ripples natively in {x['ms']} ms"


def ripple_native_move(call):
    """trackItem.move(Time): delta or absolute form, in/out and transitions untouched."""
    r = _smoke(call, ["move"], gap=False)
    if not r.get("ok"):
        return ("skip", r.get("error") or "cannot place clips")
    x = r["results"][0]
    if not x["ok"]:
        return ("skip", "trackItem.move did not move clips on this build: " + str(x.get("error"))[:120])
    assert x.get("exact"), "move reported success but the later clips are wrong: " + json.dumps(x)
    tr = x.get("transitions") or {}
    if tr.get("known"):
        assert tr.get("kept") is not False, "move changed the transition count: " + json.dumps(tr)
    return f"move({x.get('moveForm')} form) closes the gap in {x['ms']} ms for {x.get('shifted')} clips"


def ripple_close_gap(call):
    """rippleDeleteGap (re-declared on the ladder): a real gap left by a non-ripple remove is closed on one track."""
    r = _smoke(call, [], gap=True)
    if not r.get("ok"):
        return ("skip", r.get("error") or "cannot place clips")
    g = r["results"][-1]
    assert g["ok"], "gap not closed: " + json.dumps(g)
    return f"gap closed with {g['method'].split(':')[-1]} in {g['ms']} ms ({g.get('shifted')} clips)"


def ripple_capability_agrees(call):
    """The capability table's ripple_remove must not name a rung that just failed on this machine."""
    caps = call("nimbusCapsGet", {}).get("caps") or {}
    cap = caps.get("ripple_remove")
    if not cap:
        return ("skip", "no capability table yet (run the capabilities probe first)")
    r = _smoke(call, [cap], gap=False)
    if not r.get("ok"):
        return ("skip", r.get("error") or "cannot place clips")
    x = r["results"][0]
    assert x["ok"], f"capability table says ripple_remove={cap} but it failed: {x.get('error')}"
    return f"ripple_remove={cap} confirmed in {x['ms']} ms"


def ripple_names_redeclared(call):
    """rippleDeleteAllGaps / rippleDeleteEmptySpaces keep their names and now ride the ladder."""
    a = call("rippleDeleteAllGaps", {})
    assert a.get("verified") and "gapsClosed" in a, "rippleDeleteAllGaps: " + json.dumps(a)
    e = call("rippleDeleteEmptySpaces", {})
    assert e.get("verified") and "gapsRemoved" in e, "rippleDeleteEmptySpaces: " + json.dumps(e)
    return f"rippleDeleteAllGaps closed {a['gapsClosed']} ({a.get('method')}), rippleDeleteEmptySpaces closed {e['gapsRemoved']}"


CHECKS = [
    ("ripple delete: time every rung", ripple_each_method, {"mutates": True, "needs": ["open_sequence"]}),
    ("ripple: native remove(true, true)", ripple_native_remove, {"mutates": True, "needs": ["open_sequence"]}),
    ("ripple: native trackItem.move", ripple_native_move, {"mutates": True, "needs": ["open_sequence"]}),
    ("ripple: close a gap on one track", ripple_close_gap, {"mutates": True, "needs": ["open_sequence"]}),
    ("ripple: capability table agrees", ripple_capability_agrees, {"mutates": True, "needs": ["open_sequence"]}),
    ("ripple: inherited gap names on the ladder", ripple_names_redeclared, {"mutates": True, "needs": ["open_sequence"]}),
]
