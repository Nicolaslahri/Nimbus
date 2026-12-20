"""Real-app smoke checks for keyframes (host/nimbus/keyframes.jsx). Run on the Windows laptop through tools/editing_smoke.py.

fn(call) uses call(fn_name, args=None, timeout=30) -> result and raises on a bridge error. Every check mutates clips in the SCRATCH
sequence only ("Nimbus Smoke") and needs footage on V1 (a plain clip) and, for the generated-media checks, an adjustment layer or
title on any video track (its in-point is one hour). A check skips with the reason when the scratch sequence lacks them.

UNVERIFIED until run on Premiere 26.x (each one has a check below, the answer is in the PASS detail):
- interpolation codes 0 linear, 4 hold, 5 bezier, 6 time are accepted and read back (1-3 are obsolete and never written);
- which call order keeps keys: setTimeVarying(true) then addKey (tv_first) or addKey first (add_first) -> capability time_varying_first;
- which time base the keys use on footage (media = in-point + offset) and on generated media (a one-hour in-point): media or clip;
- that sampled linear keys survive (the ease is real whatever Bezier handles do) and read back with the right values;
- that keys which read back also show in Effect Controls: a script cannot see this. The detail line says "readbackProof null" and the
  person at the laptop must look at Effect Controls once and tell the capability table (keys_readback) if they are there.
Every response is recorded by the runner under tests/fixtures/real/premiere/.
"""
import json

APP = "premiere"

CODES = {"linear": 0, "hold": 4, "bezier": 5, "time": 6}


def _clips(call):
    tl = call("nimbusTimeline", {})
    out = []
    for t in tl["tracks"]["video"]:
        for c in t["clips"]:
            out.append(dict(c, track=t["index"]))
    return tl, out


def _generated(c):
    n = str(c.get("name", "")).lower()
    return "adjustment" in n or "title" in n or (not c.get("mediaPath") and float(c.get("inPoint", 0)) >= 3000)


def _pick(call, generated):
    tl, clips = _clips(call)
    pool = [c for c in clips if _generated(c) == generated and c["end"] - c["start"] >= 1.0]
    return (tl, pool[0]) if pool else (tl, None)


def _args(c, **extra):
    return dict({"trackType": "video", "trackIndex": c["track"], "clipIndex": c["index"]}, **extra)


def _span(c, fps):
    """First and last frame of the clip, whole seconds apart when the clip allows (keys 1 s in and 1 s before the end)."""
    lo = c["start"]
    hi = max(lo + 1.0 / fps, c["end"] - 1.0 / fps)
    if hi - lo > 4.0:
        lo, hi = lo + 1.0, hi - 1.0
    return lo, hi


def _clear(call, c, prop):
    call("nimbusKeyframesClear", _args(c, prop=prop, fromSec=-1, toSec=-1, atSec=-1))


def _scale_ease(call, generated):
    tl, c = _pick(call, generated)
    if c is None:
        return ("skip", "no adjustment layer / title on the scratch sequence" if generated else "no footage clip on the scratch sequence")
    fps = float(tl.get("fps") or 30)
    lo, hi = _span(c, fps)
    _clear(call, c, "scale")
    r = call("nimbusKeyframesSet", _args(c, prop="scale", keysJson=json.dumps([{"time": lo, "value": 100}, {"time": hi, "value": 112}]),
                                         interp="linear", timeBase="media"))
    assert r.get("verified"), "scale keys did not read back: " + json.dumps({k: r.get(k) for k in ("failed", "tried", "keys")})
    e = call("nimbusKeyframesEase", _args(c, prop="scale", style="in_out", fromSec=lo - 0.01, toSec=hi + 0.01))
    assert e.get("verified") is not False, "ease did not read back: " + json.dumps(e.get("properties"))
    back = call("nimbusKeyframesInspect", _args(c, prop="scale"))
    keys = sorted(back["keys"], key=lambda k: k["time"])
    vals = [float(k["value"]) for k in keys]
    assert len(keys) > 2, f"only {len(keys)} keys after the ease (the move is {hi - lo:.2f} s)"
    assert len(keys) <= 16, f"{len(keys)} keys: more than the 16 allowed"
    assert abs(vals[0] - 100) < 0.01 and abs(vals[-1] - 112) < 0.01, f"ends moved: {vals[0]} .. {vals[-1]}"
    assert all(b >= a - 1e-6 for a, b in zip(vals, vals[1:])), "eased values are not monotonic: " + json.dumps(vals)
    mid = vals[len(vals) // 2]
    return (f"{'generated media (in-point ' + format(c['inPoint'], 'g') + ' s)' if generated else 'footage'} '{c['name']}': {len(keys)} keys, "
            f"100 -> {vals[-1]:g}, middle {mid:.1f}; write order {r.get('order')} (tried {len(r.get('tried', []))}), time base {r.get('timeBase')}, "
            f"ease order {e.get('order')}, readbackProof {r.get('readbackProof')}: look at Effect Controls once to confirm the keys show")


def scale_ease_footage(call):
    return _scale_ease(call, False)


def scale_ease_adjustment_layer(call):
    return _scale_ease(call, True)


def interp_codes(call):
    """Every documented code on a real key, and the obsolete ones refused by us before Premiere sees them."""
    tl, c = _pick(call, False)
    if c is None:
        return ("skip", "no footage clip on the scratch sequence")
    fps = float(tl.get("fps") or 30)
    lo, hi = _span(c, fps)
    _clear(call, c, "opacity")
    r = call("nimbusKeyframesSet", _args(c, prop="opacity", keysJson=json.dumps([{"time": lo, "value": 100}, {"time": hi, "value": 60}]),
                                         interp="", timeBase="media"))
    assert r.get("verified"), "opacity keys did not read back: " + json.dumps(r.get("failed"))
    got, bad = [], []
    for mode, code in CODES.items():
        i = call("nimbusKeyframesInterp", _args(c, prop="opacity", mode=mode, side="both", fromSec=-1, toSec=-1))
        # ExtendScript may have no getInterpolationTypeAtKey: verified null = accepted without a throw, not confirmed
        if i.get("applied", 0) > 0 and i.get("verified") is not False:
            got.append(f"{mode}={code}" + ("" if i.get("verified") else " (unconfirmed: no read-back)"))
        else:
            bad.append(f"{mode}={code} applied {i.get('applied')} verified {i.get('verified')}")
    for guess in ("ease", "auto_bezier", "continuous_bezier"):
        try:
            call("nimbusKeyframesInterp", _args(c, prop="opacity", mode=guess, side="both", fromSec=-1, toSec=-1))
        except Exception:
            continue
        raise AssertionError(f"unknown mode {guess!r} was accepted")
    _clear(call, c, "opacity")
    assert len(got) >= 3, "codes accepted: " + ", ".join(got) + "; not: " + "; ".join(bad)
    return "accepted " + ", ".join(got) + ("; not confirmed: " + "; ".join(bad) if bad else "") + "; unknown names refused"


def write_order_and_time_base(call):
    """Which call order and time base this Premiere keeps, on footage and (when there is one) generated media: for the capability table."""
    tl, c = _pick(call, False)
    if c is None:
        return ("skip", "no footage clip on the scratch sequence")
    fps = float(tl.get("fps") or 30)
    notes = []
    for generated in (False, True):
        tl, c = _pick(call, generated)
        if c is None:
            notes.append("generated media: none on the sequence")
            continue
        lo, hi = _span(c, fps)
        _clear(call, c, "rotation")
        r = call("nimbusKeyframesSet", _args(c, prop="rotation", keysJson=json.dumps([{"time": lo, "value": 0}, {"time": (lo + hi) / 2, "value": 10}, {"time": hi, "value": 20}]),
                                             interp="linear", timeBase="media"))
        tried = ", ".join(f"{t['order']}/{t['timeBase']}: missing {t['missing']}" for t in r.get("tried", []))
        _clear(call, c, "rotation")
        assert r.get("verified"), f"{'generated' if generated else 'footage'}: no order/time base kept the keys ({tried})"
        notes.append(f"{'generated' if generated else 'footage'}: order {r.get('order')}, time base {r.get('timeBase')} [{tried}]")
    return "; ".join(notes)


def transform_scale_blur_ready(call):
    """Animating on the Transform effect (adds it) and reading shutter angle: the motion-blur path."""
    tl, c = _pick(call, False)
    if c is None:
        return ("skip", "no footage clip on the scratch sequence")
    fps = float(tl.get("fps") or 30)
    lo, hi = _span(c, fps)
    r = call("nimbusKeyframesSet", _args(c, prop="transform scale", keysJson=json.dumps([{"time": lo, "value": 100}, {"time": hi, "value": 108}]),
                                         interp="linear", timeBase="media"))
    assert r.get("verified"), "transform scale keys did not read back: " + json.dumps(r.get("failed"))
    s = call("nimbusKeyframesShutter", {"trackIndex": c["track"], "clipIndex": c["index"], "angle": 180})
    assert s.get("verified"), "shutter angle did not read back"
    _clear(call, c, "transform scale")
    return f"Transform scale keys written ({r.get('order')}), shutter angle {s.get('angle')} read back, animatedOnTransform {s.get('animatedOnTransform')}"


CHECKS = [
    ("keyframes: interpolation codes 0/4/5/6", interp_codes, {"mutates": True, "needs": ["open_sequence"]}),
    ("keyframes: write order and time base (footage and generated media)", write_order_and_time_base, {"mutates": True, "needs": ["open_sequence"]}),
    ("keyframes: scale A to B with ease on footage", scale_ease_footage, {"mutates": True, "needs": ["open_sequence"]}),
    ("keyframes: scale A to B with ease on an adjustment layer", scale_ease_adjustment_layer, {"mutates": True, "needs": ["open_sequence"]}),
    ("keyframes: transform scale and shutter angle", transform_scale_blur_ready, {"mutates": True, "needs": ["open_sequence"]}),
]
