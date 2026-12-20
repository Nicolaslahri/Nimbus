"""Real-app smoke checks for the razor ladder (host/nimbus/01_razor.jsx). Run on the Windows laptop through tools/editing_smoke.py.

fn(call) uses call(fn_name, args=None, timeout=30) -> result and raises on a bridge error. All of these mutate the SCRATCH sequence
only (the runner makes "Nimbus Smoke"); the three-rate check creates extra scratch sequences named "Nimbus Smoke <fps>" and leaves them.
UNVERIFIED until run: that track.razor('HH;MM;SS;FF', true, true) works on Premiere 26.x, that DF timecode is accepted at 29.97,
that the timecode wants the ruler time (incl. a non-zero sequence start), that clone_trim (overwriteClip of the same item with
source marks set) fills exactly the trimmed room. Every response is recorded by the runner under tests/fixtures/real/premiere/.
"""
import json

APP = "premiere"

FORMS = ("timecode", "ticks", "clone_trim")
RATES = (23.976, 25, 29.97)


def _run(call, fractions=None, force=None):
    opts = {}
    if fractions is not None:
        opts["fractions"] = fractions
    if force:
        opts["force"] = force
    return call("nimbusRazorSmoke", {"optionsJson": json.dumps(opts)}, timeout=60)


def _line(r):
    ms = [x["ms"] for x in r["results"]]
    forms = sorted({str(x.get("form")) for x in r["results"]})
    return f"{r['fps']:.3f} fps{' DF' if r.get('drop') else ''} (display format {r.get('displayFormat')}): form {'/'.join(forms)}, " \
           f"{len(ms)} cut(s), {max(ms) if ms else 0} ms max / {int(sum(ms) / len(ms)) if ms else 0} ms avg"


def razor_ladder_active(call):
    r = _run(call)
    if not r.get("ok"):
        return ("skip", r.get("error") or "no clip to cut")
    bad = [x for x in r["results"] if not x["ok"]]
    assert not bad, "razor failed: " + json.dumps(bad)
    cuts = sum(1 for x in r["results"] if x["ok"])
    assert r["clips"] == r.get("clipsBefore", 1) + cuts, f"{r['clips']} clips after {cuts} cuts (before: {r.get('clipsBefore')})"
    return _line(r) + ("; placed a clip first" if r.get("placed") else "")


def razor_each_form(call):
    """Try every rung alone (the helper forces one form), at different times, so the log shows which forms this build accepts."""
    out, worked = [], []
    spots = {"timecode": [0.12], "ticks": [0.37], "clone_trim": [0.62]}
    for form in FORMS:
        r = _run(call, spots[form], force=form)
        if not r.get("ok"):
            return ("skip", r.get("error") or "no clip to cut")
        x = r["results"][0]
        out.append(f"{form}: {'OK' if x['ok'] else 'no (' + str(x.get('error'))[:60] + ')'} {x['ms']} ms")
        if x["ok"]:
            worked.append(form)
    assert worked, "no razor form worked: " + "; ".join(out)
    return "; ".join(out) + f"; working: {', '.join(worked)}"


def _scratch_at(call, fps):
    """The id of a scratch sequence at this frame rate (made when missing), or None."""
    listing = call("nimbusSequencesList", {})
    name = f"Nimbus Smoke {fps:g}"
    for s in listing.get("sequences", []):
        if s.get("name") == name and abs(float(s.get("fps") or 0) - fps) < 0.01:
            return s["id"]
    call("createSequence", {"paramsJson": json.dumps({"name": name, "width": 1920, "height": 1080, "fps": fps})}, timeout=60)
    for s in call("nimbusSequencesList", {}).get("sequences", []):
        if s.get("name") == name and abs(float(s.get("fps") or 0) - fps) < 0.01:
            return s["id"]
    return None


def razor_three_rates(call):
    lines, skipped = [], []
    for fps in RATES:
        sid = _scratch_at(call, fps)
        if not sid:
            skipped.append(f"{fps:g}")
            continue
        call("nimbusSequencesOpen", {"sequenceID": sid})
        r = _run(call)
        if not r.get("ok"):
            skipped.append(f"{fps:g} ({r.get('error')})")
            continue
        if abs(r["fps"] - fps) >= 0.01:     # createSequence did not give this rate: not a razor failure
            skipped.append(f"{fps:g} (sequence runs at {r['fps']})")
            continue
        bad = [x for x in r["results"] if not x["ok"]]
        assert not bad, f"{fps:g} fps: razor failed: " + json.dumps(bad)
        lines.append(_line(r) + f" e.g. {r['results'][0]['timecode']}")
    if not lines:
        return ("skip", "could not make scratch sequences at the three rates: " + ", ".join(skipped))
    return " | ".join(lines) + (f" | skipped: {', '.join(skipped)}" if skipped else "")


def razor_tools_redeclared(call):
    """razorClip and razorAllTracks (same names and parameters as before) ride the ladder and report the form."""
    r = _run(call, [])
    if not r.get("ok"):
        return ("skip", r.get("error") or "no clip to cut")
    total = float(r["trackSeconds"])
    one = call("razorClip", {"trackType": "video", "trackIndex": 0, "time": round(total * 0.05, 3)})
    assert one.get("verified") and one.get("form"), "razorClip: " + json.dumps(one)
    allr = call("razorAllTracks", {"time": round(total * 0.93, 3)})
    assert allr.get("tracksRazored", 0) >= 1 and allr.get("form"), "razorAllTracks: " + json.dumps(allr)
    return f"razorClip form {one['form']}; razorAllTracks cut {allr['tracksRazored']} track(s) with {allr['form']}"


CHECKS = [
    ("razor ladder on the scratch sequence", razor_ladder_active, {"mutates": True, "needs": ["open_sequence"]}),
    ("razor: each form alone", razor_each_form, {"mutates": True, "needs": ["open_sequence"]}),
    ("razor at 23.976, 25 and 29.97 DF", razor_three_rates, {"mutates": True, "needs": ["open_sequence"]}),
    ("razorClip and razorAllTracks on the ladder", razor_tools_redeclared, {"mutates": True, "needs": ["open_sequence"]}),
]
