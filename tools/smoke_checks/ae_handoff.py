"""Real-app smoke for the Premiere to After Effects handoff (ae/handoff.py, host/nimbus/handoff.jsx aeHandoffImport).
Run on the machine with After Effects open and the Nimbus panel loaded, a project open. Premiere is NOT needed: the
check feeds a hand-written manifest. It writes a small test clip into the temp folder, imports it through the manifest
into a comp, reads the timing back, imports again to prove footage reuse, then removes the comp it made.
UNVERIFIED until run: ImportOptions on a generated file, items.addComp with 24000/1001, layer.stretch then startTime
then inPoint/outPoint ordering, where LayerCollection.add puts startTime, comp.comment, openInViewer, Project.save(File)."""
import json
import os
import shutil
import struct
import subprocess
import tempfile
import time
import zlib

APP = "ae"
_STATE = {}


def _make_clip():
    """A 3 s 25 fps clip when ffmpeg exists, else a PNG still. Returns (path, kind)."""
    d = os.path.join(tempfile.gettempdir(), "nimbus-handoff-smoke")
    os.makedirs(d, exist_ok=True)
    ff = shutil.which("ffmpeg")
    if ff:
        p = os.path.join(d, "smoke clip é.mp4")
        if not os.path.isfile(p):
            subprocess.run([ff, "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=25:duration=3",
                            "-pix_fmt", "yuv420p", p], check=True, timeout=60)
        return p, "video"
    p = os.path.join(d, "smoke still.png")
    if not os.path.isfile(p):
        w, h = 64, 36
        rows = b"".join(b"\x00" + b"\x30\x80\xc0" * w for _ in range(h))

        def chunk(t, data):
            c = struct.pack(">I", len(data)) + t + data
            return c + struct.pack(">I", zlib.crc32(t + data) & 0xFFFFFFFF)
        png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")
        with open(p, "wb") as f:
            f.write(png)
    return p, "still"


def _manifest(path, kind):
    hid = "smoke-" + time.strftime("%H%M%S")
    clips = [
        {"name": 'smoke "A"\nline', "mediaPath": path, "inPoint": 1.0, "outPoint": 2.5, "start": 10.0, "end": 11.5, "track": 0, "trackType": "video"},
        {"name": "smoke B", "mediaPath": path, "inPoint": 0.5, "outPoint": 1.5, "start": 12.0, "end": 13.0, "track": 1, "trackType": "video"},
    ]
    return {"id": hid, "premiereProject": "", "saveAs": None, "clips": clips,
            "sequence": {"name": "Smoke", "fps": 23.976, "width": 1280, "height": 720}}


def _near(a, b, tol, what):
    assert abs(a - b) <= tol, f"{what}: got {a}, wanted {b}"


def import_and_read_back(call):
    path, kind = _make_clip()
    m = _manifest(path, kind)
    t = time.perf_counter()
    r = call("aeHandoffImport", {"manifestJson": json.dumps(m)}, 60)
    ms = (time.perf_counter() - t) * 1000
    _STATE["comp"] = r["comp"]["id"] if r.get("comp") else None
    _STATE["manifest"], _STATE["path"] = m, path
    assert r.get("comp"), f"no comp came back: missing={r.get('missing')} skipped={r.get('skipped')}"
    c = r["comp"]
    assert (c["width"], c["height"]) == (1280, 720), c
    _near(c["fps"], 24000 / 1001, 0.001, "comp fps")
    _near(c["duration"], 3.0, 0.1, "comp duration (clip A 0-1.5, clip B 2.0-3.0)")
    ls = {x["clip"]: x for x in r["layers"]}
    a, b = ls['smoke "A"\nline'], ls["smoke B"]
    for L, want_in, want_out in ((a, 0.0, 1.5), (b, 2.0, 3.0)):
        _near(L["inPoint"], want_in, 0.05, L["clip"] + " inPoint")
        _near(L["outPoint"], want_out, 0.05, L["clip"] + " outPoint")
        assert L["verified"], f"{L['clip']} timing not confirmed: {L}"
    if kind == "video":
        _near(a["startTime"], -1.0, 0.05, "startTime = -inPoint for the first clip")
    assert b["index"] < a["index"], "track 1 should be above track 0"
    assert r["comment"].startswith("nimbus-handoff "), r["comment"]
    tag = json.loads(r["comment"][len("nimbus-handoff "):])
    assert tag == {"id": m["id"], "placeAt": 10.0, "track": 0}, tag
    return f"{ms:.0f} ms, comp {c['name']!r} {c['duration']:.2f} s, {len(r['layers'])} layers, {kind}, folder {r['folder']!r}"


def reuse_footage(call):
    if not _STATE.get("manifest"):
        return ("skip", "the import check did not run")
    m = dict(_STATE["manifest"], id=_STATE["manifest"]["id"] + "b")
    r = call("aeHandoffImport", {"manifestJson": json.dumps(m)}, 60)
    try:
        assert r["imported"] == 0 and r["reused"] >= 1, f"second import should reuse the footage: imported {r['imported']}, reused {r['reused']}"
    finally:
        if r.get("comp"):
            call("aeHandoffCleanup", {"compId": r["comp"]["id"], "removeFootage": False}, 30)
    return f"reused {r['reused']}, imported {r['imported']}"


def offline_is_per_clip(call):
    m = _manifest(*_make_clip())
    m["id"] += "c"
    m["clips"][1]["mediaPath"] = os.path.join(tempfile.gettempdir(), "nimbus-handoff-smoke", "does not exist.mov")
    r = call("aeHandoffImport", {"manifestJson": json.dumps(m)}, 60)
    try:
        assert len(r["missing"]) == 1 and len(r["layers"]) == 1, r
    finally:
        if r.get("comp"):
            call("aeHandoffCleanup", {"compId": r["comp"]["id"], "removeFootage": False}, 30)
    return "offline clip reported, the other still imported"


def cleanup(call):
    cid = _STATE.pop("comp", None)
    if cid is None:
        return ("skip", "nothing to clean up")
    r = call("aeHandoffCleanup", {"compId": cid, "removeFootage": True}, 30)
    return f"removed comp {r['comp']!r} and {r['footage']} footage item(s)"


CHECKS = [
    ("handoff manifest -> comp with exact timing", import_and_read_back, {"mutates": True, "needs": ["open_project"]}),
    ("handoff reuses existing footage", reuse_footage, {"mutates": True, "needs": ["open_project"]}),
    ("handoff reports offline media per clip", offline_is_per_clip, {"mutates": True, "needs": ["open_project"]}),
    ("handoff cleanup removes its comp", cleanup, {"mutates": True, "needs": ["open_project"]}),
]
