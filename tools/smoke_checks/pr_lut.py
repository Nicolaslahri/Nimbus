"""Real-app smoke for the Lumetri LUT recipe (host/nimbus/lut.jsx: path property + dropdown index, both read back).
Runs on the scratch sequence the runner makes; needs a video clip on V1 (the runner's scratch sequence or the open one).
Every call form marked UNVERIFIED in lut.jsx is exercised here: the lookup that hit is part of the detail line, so
the capability table (lut_recipe) can be filled from the real answer. The identity .cube lives in a folder with a
space and a non-ASCII letter on purpose. Leaves the clip as it found it (slots cleared)."""
import json
import os
import tempfile

APP = "premiere"


def _identity_cube(folder, name="Nimbus Smoke Identity Ünï.cube", size=2):
    os.makedirs(folder, exist_ok=True)
    p = os.path.join(folder, name)
    lines = ['TITLE "Nimbus smoke identity"', f"LUT_3D_SIZE {size}", "DOMAIN_MIN 0.0 0.0 0.0", "DOMAIN_MAX 1.0 1.0 1.0"]
    for b in range(size):
        for g in range(size):
            for r in range(size):
                lines.append(f"{r / (size - 1):.6f} {g / (size - 1):.6f} {b / (size - 1):.6f}")
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    return p


def _first_clip(call):
    tl = call("nimbusTimeline")
    for t in tl["tracks"]["video"]:
        if t["clips"]:
            c = t["clips"][0]
            return {"t": t["index"], "c": c["index"], "name": c["name"], "start": c["start"]}
    return None


def _need_clip(call):
    ref = _first_clip(call)
    return ref


def probe_slots(call):
    ref = _need_clip(call)
    if not ref:
        return ("skip", "no video clip on the sequence")
    r = call("nimbusLutProbe", {"trackIndex": ref["t"], "clipIndex": ref["c"]})
    if not r.get("hasLumetri"):
        return ("skip", "the clip has no Lumetri Color yet (the apply checks add it)")
    bad = [k for k, v in r["slots"].items() if not v.get("ok")]
    if bad:
        raise AssertionError("slot layout not found for " + ", ".join(bad) + ": " + json.dumps(r["slots"]))
    return "lookup input=%s look=%s" % (r["slots"]["input"]["lookup"], r["slots"]["look"]["lookup"])


def _round_trip(call, slot):
    ref = _need_clip(call)
    if not ref:
        return ("skip", "no video clip on the sequence")
    cube = _identity_cube(os.path.join(tempfile.gettempdir(), "Nimbus Smoke LUTs"))
    try:
        if slot == "input":
            r = call("lumetriApplyLUT", {"trackIndex": ref["t"], "clipIndex": ref["c"], "lutPath": cube})
            verified, shows, lookup = r.get("verified"), r.get("shows"), r.get("lookup")
        else:
            r = call("nimbusColorlogApply", {"opsJson": json.dumps([dict(ref, lut={"slot": "look", "path": cube})])})
            row = r["results"][0]
            verified, shows, lookup = row.get("lutVerified"), row.get("lutAfter"), row.get("lutLookup")
            if not verified:
                raise AssertionError("not verified (%s): %s" % (row.get("lutState"), row.get("lutError")))
        if not verified:
            raise AssertionError("not verified: " + json.dumps(r))
        back = call("nimbusColorlogRead", {"clipsJson": json.dumps([ref])})["results"][0]
        key = "inputLut" if slot == "input" else "look"
        got = os.path.basename(str(back.get(key, "")).rstrip("/\\"))
        if got != os.path.basename(cube):
            raise AssertionError("read back %r, wanted %r" % (back.get(key), os.path.basename(cube)))
        return "%s slot shows %s (lookup %s)" % (slot, shows, lookup)
    finally:
        try:
            gone = call("nimbusLutClearSlot", {"trackIndex": ref["t"], "clipIndex": ref["c"], "slot": slot})
            if not gone.get("cleared"):
                raise AssertionError("could not clear the %s slot afterwards" % slot)
        finally:
            try:
                os.remove(cube)
            except OSError:
                pass


def apply_input(call):
    return _round_trip(call, "input")


def apply_look(call):
    return _round_trip(call, "look")


def _swap_cube(folder, name="Nimbus Smoke Swap.cube", size=2):
    """Red and blue swapped: any real frame changes, an identity LUT would not."""
    os.makedirs(folder, exist_ok=True)
    p = os.path.join(folder, name)
    lines = ['TITLE "Nimbus smoke swap"', f"LUT_3D_SIZE {size}", "DOMAIN_MIN 0.0 0.0 0.0", "DOMAIN_MAX 1.0 1.0 1.0"]
    for b in range(size):
        for g in range(size):
            for r in range(size):
                lines.append(f"{b / (size - 1):.6f} {g / (size - 1):.6f} {r / (size - 1):.6f}")
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    return p


def renders_on_frame(call):
    """Readback is NOT proof (Adobe-CEP/CEP-Resources#501: values read back right but the LUT had no effect on 24.0 win and 25.1.0
    mac). Export the playhead frame before and after, require the pixels to change, then clear and require them to come back."""
    import hashlib
    ref = _need_clip(call)
    if not ref:
        return ("skip", "no video clip on the sequence")
    folder = os.path.join(tempfile.gettempdir(), "Nimbus Smoke LUTs")
    os.makedirs(folder, exist_ok=True)
    cube = _swap_cube(folder)

    def frame(tag):
        out = os.path.join(folder, "frame_%s.png" % tag)
        r = call("nimbusExportFrame", {"specJson": json.dumps({"outputPath": out, "format": "png", "seconds": float(ref["start"])})})
        with open(r.get("outputPath", out), "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    try:
        base = frame("before")
        r = call("lumetriApplyLUT", {"trackIndex": ref["t"], "clipIndex": ref["c"], "lutPath": cube})
        if not r.get("verified"):
            raise AssertionError("not verified: " + json.dumps(r))
        graded = frame("graded")
        if graded == base:
            raise AssertionError("readback says the LUT is set but the exported frame did not change (lookup %s)" % r.get("lookup"))
        call("nimbusLutClearSlot", {"trackIndex": ref["t"], "clipIndex": ref["c"], "slot": "input"})
        if frame("cleared") != base:
            raise AssertionError("frame did not return to the ungraded pixels after clearing the slot")
        return "frame changed with the LUT on and came back after clearing (lookup %s)" % r.get("lookup")
    finally:
        try:
            call("nimbusLutClearSlot", {"trackIndex": ref["t"], "clipIndex": ref["c"], "slot": "input"})
        finally:
            for n in ("frame_before.png", "frame_graded.png", "frame_cleared.png", os.path.basename(cube)):
                try:
                    os.remove(os.path.join(folder, n))
                except OSError:
                    pass


def rejects_bad_files(call):
    ref = _need_clip(call)
    if not ref:
        return ("skip", "no video clip on the sequence")
    missing = os.path.join(tempfile.gettempdir(), "Nimbus Smoke LUTs", "does not exist.cube")
    for path, want in ((missing, "not found"), (os.path.join(tempfile.gettempdir(), "x.png"), "not a LUT file")):
        try:
            call("lumetriApplyLUT", {"trackIndex": ref["t"], "clipIndex": ref["c"], "lutPath": path})
        except Exception as e:  # noqa: BLE001
            if want not in str(e):
                raise AssertionError("wrong refusal for %s: %s" % (path, e))
            continue
        raise AssertionError("accepted %s" % path)
    return "missing file and non-LUT extension refused before any write"


CHECKS = [
    ("lut slot layout (read only)", probe_slots, {"mutates": False, "needs": ["open_sequence"]}),
    ("lut input slot apply, read back, clear", apply_input, {"mutates": True, "needs": ["open_sequence"]}),
    ("lut look slot apply, read back, clear", apply_look, {"mutates": True, "needs": ["open_sequence"]}),
    ("lut renders on an exported frame", renders_on_frame, {"mutates": True, "needs": ["open_sequence"]}),
    ("lut bad files refused", rejects_bad_files, {"mutates": False, "needs": ["open_sequence"]}),
]
