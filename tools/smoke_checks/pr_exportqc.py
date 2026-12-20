"""Real-app smoke for post-export QC. Pure file analysis: needs ffmpeg/ffprobe on the laptop and a finished export.
Set NIMBUS_SMOKE_EXPORT to the exported file; without it every check skips. The Premiere marker step is the only
host call (nimbusMarkersAdd, UNVERIFIED on a real sequence until this runs)."""
import os
import sys

APP = "premiere"


def _file():
    p = os.environ.get("NIMBUS_SMOKE_EXPORT")
    return p if p and os.path.isfile(p) else None


def _imp():
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    if root not in sys.path:
        sys.path.insert(0, root)
    from editing import exportqc
    return exportqc


def full_check(call):
    p = _file()
    if not p:
        return ("skip", "set NIMBUS_SMOKE_EXPORT to an exported file")
    q = _imp()
    r = q.check(p)
    names = {c["name"] for c in r["checks"]}
    for need in ("exists", "moov", "codec", "dimensions", "complete", "loudness"):
        if need not in names and not (need == "moov" and not p.lower().endswith((".mp4", ".mov", ".m4v"))):
            raise AssertionError(f"check {need} missing: {r['summary']}")
    return f"{'ok' if r['ok'] else 'problems'} in {r['seconds_taken']:.1f} s: " + r["summary"].splitlines()[0]


def speed_budget(call):
    p = _file()
    if not p:
        return ("skip", "set NIMBUS_SMOKE_EXPORT to an exported file")
    q = _imp()
    r = q.check(p)
    dur = None
    import json
    try:
        dur = float(q.probe(p)["format"]["duration"])
    except Exception:  # noqa: BLE001
        pass
    if not dur:
        return ("skip", "no duration")
    ratio = r["seconds_taken"] / dur
    if ratio > 0.3:
        raise AssertionError(f"{ratio:.2f}x realtime, target is under 0.3x")
    return f"{ratio:.2f}x realtime"


def quick_check(call):
    p = _file()
    if not p:
        return ("skip", "set NIMBUS_SMOKE_EXPORT to an exported file")
    r = _imp().check(p, quick=True)
    return f"quick {r['seconds_taken']:.1f} s, {len(r['checks'])} checks"


def mark_problems_batch(call):
    p = _file()
    if not p:
        return ("skip", "set NIMBUS_SMOKE_EXPORT to an exported file")
    r = call("nimbusMarkersAdd", {"markers": [{"time": 1.0, "duration": 0, "name": "Export: smoke", "comment": "smoke", "color": 1, "kind": "comment"}]})
    if not r.get("created"):
        raise AssertionError(f"no marker created: {r}")
    return f"created {r.get('created')}, verified={r.get('verified')}"


CHECKS = [
    ("exportqc full check", full_check, {"mutates": False}),
    ("exportqc under 0.3x realtime", speed_budget, {"mutates": False}),
    ("exportqc quick check", quick_check, {"mutates": False}),
    ("exportqc red marker batch", mark_problems_batch, {"mutates": True, "needs": ["open_sequence"]}),
]
