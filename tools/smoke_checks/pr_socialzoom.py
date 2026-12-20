"""Real-app smoke checks for the social zoom and hook skill (P18: host/nimbus/socialzoom.jsx). Run on the Windows laptop through
tools/editing_smoke.py against the scratch sequence "Nimbus Smoke". It needs one video clip of 6 seconds or more on the scratch sequence
(the runner places one); checks that cannot find it SKIP. Imports nothing from tools/.

fn(call) uses call(fn_name, args=None, timeout=30) -> result and raises on a bridge error. Every mutation stays on the scratch sequence.
UNVERIFIED until run (each is a row to check in the log):
  - smooth zoom keys: addKey / setValueAtKey with the clip-time to key-time conversion (zoom.KEY_ORIGIN = source), read back at the right times
  - setInterpolationTypeAtKey with the linear code on Motion Scale keys
  - cut zoom: razor on the video track only (linked audio must stay whole) and a static Motion Scale per piece
  - hook: Sequence.insertClip with the project item's source marks set, ripple of later clips on every track, marker 'Hook'
"""
import json

APP = "premiere"

KEYS = [(0.0, 1.0), (1.5, 1.0), (1.8, 1.12), (3.0, 1.12), (3.3, 1.0)]       # (seconds into the clip, level)


def _clip(call, need=6.0):
    tl = call("nimbusTimeline", {})
    for t in tl["tracks"]["video"]:
        for c in t["clips"]:
            if c.get("enabled", True) and c["end"] - c["start"] >= need:
                return tl, dict(c, track=t["index"])
    return tl, None


def _read(call, clip):
    r = call("nimbusZoomRead", {"specJson": json.dumps({"clips": [{"track": clip["track"], "clip": clip["index"]}]})})
    row = r["clips"][0]
    assert row.get("ok"), f"could not read Motion: {row.get('error')}"
    return row


def _smooth(call, clip, base):
    item = {"track": clip["track"], "start": clip["start"], "end": clip["end"], "speed": 1.0, "origin": "source", "clear": True,
            "scaleKeys": [{"t": t, "v": round(base * lv, 4)} for t, lv in KEYS]}
    return call("nimbusSocialZoomApply", {"planJson": json.dumps({"style": "smooth", "clips": [item]})}, timeout=60), item


def _remove(call, clip, base, pos):
    item = {"track": clip["track"], "start": clip["start"], "clear": True, "scale": base, "position": pos}
    return call("nimbusSocialZoomApply", {"planJson": json.dumps({"style": "remove", "clips": [item]})}, timeout=60)


def smooth_zoom_roundtrip(call):
    """Smooth zoom on a scratch clip: write the keys, read them back, remove them."""
    tl, clip = _clip(call)
    if not clip:
        return ("skip", "no video clip of 6 s or more on the scratch sequence")
    before = _read(call, clip)
    base = float(before["scale"])
    assert not before["scaleKeys"], "the scratch clip already has Scale keyframes"
    r, item = _smooth(call, clip, base)
    row = r["clips"][0]
    assert row["ok"], f"smooth apply failed: {row.get('reason')}"
    assert row["verified"], f"not verified: {row.get('notes') or row.get('reason')}"
    assert row["scaleKeys"] == len(KEYS), f"Premiere kept {row['scaleKeys']} of {len(KEYS)} keys"
    back = _read(call, clip)
    assert len(back["scaleKeys"]) == len(KEYS), f"read back {len(back['scaleKeys'])} keys"
    vals = [round(k["v"], 2) for k in back["scaleKeys"]]
    want = [round(base * lv, 2) for _, lv in KEYS]
    assert vals == want, f"values {vals} != {want}"
    rm = _remove(call, clip, base, before["position"])
    assert rm["clips"][0]["verified"], f"remove not verified: {rm['clips'][0]}"
    after = _read(call, clip)
    assert not after["scaleKeys"], "keys are still there after remove"
    assert abs(float(after["scale"]) - base) < 0.01, f"scale {after['scale']} after remove, was {base}"
    return f"{len(KEYS)} keys written, read back and removed; undoSteps {r.get('undoSteps')} (one Nimbus group)"


def key_time_origin(call):
    """Which clock the keyframe times use: the zoom code assumes source (clip in point + time in clip)."""
    tl, clip = _clip(call)
    if not clip:
        return ("skip", "no video clip of 6 s or more on the scratch sequence")
    base = float(_read(call, clip)["scale"])
    r, _ = _smooth(call, clip, base)
    try:
        assert r["clips"][0]["ok"], r["clips"][0].get("reason")
        back = _read(call, clip)
        t0 = back["scaleKeys"][0]["t"]
        guesses = {"source": clip["inPoint"], "clip": 0.0, "sequence": clip["start"]}
        hit = [k for k, v in guesses.items() if abs(t0 - v) < 0.05]
        assert hit, f"first key at {t0} s matches no origin (in point {clip['inPoint']}, clip start {clip['start']})"
        assert "source" in hit, f"keys count from '{hit[0]}', not 'source': set NIMBUS_ZOOM_KEY_ORIGIN={hit[0]}"
        return f"first key at {t0:.3f} s = in point {clip['inPoint']:.3f} s: origin 'source' confirmed"
    finally:
        _remove(call, clip, base, [0.5, 0.5])


def linear_interpolation(call):
    """setInterpolationTypeAtKey with the linear code on Motion Scale keys (the zoom ramps depend on it)."""
    tl, clip = _clip(call)
    if not clip:
        return ("skip", "no video clip of 6 s or more on the scratch sequence")
    before = _read(call, clip)
    base = float(before["scale"])
    r, _ = _smooth(call, clip, base)
    try:
        row = r["clips"][0]
        assert row["ok"], row.get("reason")
        lin = row.get("interpolation") or {}
        assert lin.get("failed", 1) == 0, f"linear not set on {lin.get('failed')} key(s) (code {lin.get('code')}): {row.get('notes')}"
        return f"linear code {lin.get('code')} set on {lin.get('set')} key(s), read back on {lin.get('confirmed')} (a getter that always says 0 cannot prove it: see the interp_* probe rows)"
    finally:
        _remove(call, clip, base, before["position"])


def cut_zoom_pieces(call):
    """Cut zoom: razor the video track twice, set a static Scale on each piece, read the three pieces back; audio must stay whole."""
    tl, clip = _clip(call)
    if not clip:
        return ("skip", "no video clip of 6 s or more on the scratch sequence")
    base = float(_read(call, clip)["scale"])
    a, b = clip["start"] + 2.0, clip["start"] + 4.0
    pieces = [{"t0": clip["start"], "t1": a, "scale": base, "position": [0.5, 0.5]}, {"t0": a, "t1": b, "scale": round(base * 1.12, 4), "position": [0.5, 0.5]},
              {"t0": b, "t1": clip["end"], "scale": base, "position": [0.5, 0.5]}]
    audio_before = sum(len(t["clips"]) for t in tl["tracks"]["audio"])
    item = {"track": clip["track"], "start": clip["start"], "end": clip["end"], "clear": True, "pieces": pieces}
    r = call("nimbusSocialZoomApply", {"planJson": json.dumps({"style": "cut", "clips": [item]})}, timeout=90)
    row = r["clips"][0]
    assert row["ok"], f"cut zoom failed: {row.get('reason')}"
    assert len(row["pieces"]) == 3, f"{len(row['pieces'])} pieces read back, planned 3"
    scales = [round(p["scale"], 2) for p in row["pieces"]]
    assert scales == [round(base, 2), round(base * 1.12, 2), round(base, 2)], f"scales {scales}"
    assert row["verified"], f"not verified: {row.get('notes')}"
    audio_after = sum(len(t["clips"]) for t in call("nimbusTimeline", {})["tracks"]["audio"])
    assert audio_after == audio_before, f"audio clips went from {audio_before} to {audio_after}: the razor cut the linked audio"
    return f"2 splits, 3 pieces at {scales}, audio clips unchanged ({audio_after}); {r.get('splits')} cut(s), undoSteps {r.get('undoSteps')}"


def hook_insert(call):
    """Hook: copy a 2 s range of the first clip to the sequence start (insert), later clips ripple right, marker 'Hook' is added."""
    tl, clip = _clip(call)
    if not clip:
        return ("skip", "no video clip of 6 s or more on the scratch sequence")
    seconds = 2.0
    audio_idx = None
    for t in tl["tracks"]["audio"]:
        if any(abs(c["start"] - clip["start"]) < 0.05 and c.get("mediaPath") == clip.get("mediaPath") for c in t["clips"]):
            audio_idx = t["index"]
            break
    plan = {"track": clip["track"], "audioTrack": audio_idx, "clipStart": clip["start"], "srcIn": clip["inPoint"] + 0.5, "srcOut": clip["inPoint"] + 0.5 + seconds,
            "seconds": seconds, "at": 0.0, "marker": "Hook"}
    r = call("nimbusSocialHookApply", {"planJson": json.dumps(plan)}, timeout=90)
    assert r["ok"], f"insert failed: {r.get('problems')}"
    assert r["inserted"], "no inserted clip reported"
    assert r["marker"], "marker not added"
    assert r["verified"], f"unverified: {r.get('problems')}"
    after = call("nimbusTimeline", {})
    assert abs(after["seconds"] - (tl["seconds"] + seconds)) < 0.1, f"sequence is {after['seconds']} s, expected {tl['seconds'] + seconds}"
    v = after["tracks"]["video"][clip["track"]]["clips"]
    assert abs(v[0]["start"]) < 0.05 and abs(v[0]["end"] - seconds) < 0.1, f"first clip {v[0]['start']}-{v[0]['end']}"
    assert abs(v[1]["start"] - (clip["start"] + seconds)) < 0.05, "the original clip did not move right"
    return f"hook {r['inserted']['start']:.2f}-{r['inserted']['end']:.2f} s, shifted {json.dumps(r['shifted'])}, marker ok, undoSteps {r.get('undoSteps')}"


def hook_marker_present(call):
    """The 'Hook' marker is readable back from the sequence (getSequenceMarkers)."""
    r = call("getSequenceMarkers", {})
    if isinstance(r, str):
        r = json.loads(r)
    rows = r.get("markers", r) if isinstance(r, dict) else r
    names = [str(m.get("name")) for m in rows] if isinstance(rows, list) else []
    if "Hook" not in names:
        return ("skip", "no 'Hook' marker (the hook check did not run first)")
    return f"{names.count('Hook')} 'Hook' marker(s) among {len(names)}"


CHECKS = [
    ("social zoom: smooth zoom round trip (write, read back keys, remove)", smooth_zoom_roundtrip, {"mutates": True, "needs": ["open_sequence"]}),
    ("social zoom: keyframe time origin is source", key_time_origin, {"mutates": True, "needs": ["open_sequence"]}),
    ("social zoom: linear interpolation on Scale keys", linear_interpolation, {"mutates": True, "needs": ["open_sequence"]}),
    ("social zoom: cut zoom splits video only, static Scale per piece", cut_zoom_pieces, {"mutates": True, "needs": ["open_sequence"]}),
    ("social hook: insert at start, ripple, marker", hook_insert, {"mutates": True, "needs": ["open_sequence"]}),
    ("social hook: marker readable", hook_marker_present, {"mutates": False, "needs": ["open_sequence"]}),
]
