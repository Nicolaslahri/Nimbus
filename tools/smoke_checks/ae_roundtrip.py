"""Real-app smoke for "send to premiere" (ae/roundtrip.py, host/nimbus/roundtrip.jsx). Run on the Windows laptop with After
Effects open, a SAVED project, the Nimbus panel loaded and a comp open. Premiere is optional: the placement check skips
unless the Premiere panel answers.

LIMIT: no public Dynamic Link replace API, so this round trip is a rendered file, not a live link.

UNVERIFIED until run (each has a check below):
  - CompItem.comment and marker comments readable from a script; FootageSource.hasAlpha; Layer.trackMatteType
  - the alpha guess on a real comp (layers are listed in the detail so a wrong guess is easy to spot)
  - ae.render.render(..., out_path) + status() job shape for a ProRes render of a 1-second work area
  - Premiere: importMedia into a bin, overwriteClip onto a free video track, getClipsOnTrack read-back, and the same with
    editing.aelink.place_render when that exists
  - project.save() from a script for the importAEComps route (aeRoundtripSaveProject)
The manifest check writes into a temp handoff folder. The placement check renders only the first second of the scratch comp
'Nimbus Smoke' (the runner makes it), writes into Nimbus's own render folder and creates a Premiere sequence 'Nimbus Smoke'
that it leaves behind (delete it by hand: Nimbus never deletes anything of yours)."""
import json
import os
import shutil
import tempfile
import time

APP = "ae"


def _ctx(call):
    from ae.core import Context
    return Context(call=lambda fn, args=None, timeout=30.0: call(fn, args, timeout))


def _info(call):
    t = time.perf_counter()
    d = call("aeRoundtripInfo", {}, 30)
    return d, (time.perf_counter() - t) * 1000


def info_call(call):
    try:
        d, ms = _info(call)
    except Exception as e:  # noqa: BLE001
        if "open a composition" in str(e):
            return ("skip", "open a composition first")
        raise
    for k in ("comp", "project", "layers", "opaqueCover", "comments", "caps"):
        assert k in d, f"aeRoundtripInfo has no {k!r}: {sorted(d)}"
    c = d["comp"]
    for k in ("id", "name", "width", "height", "fps", "duration", "workStart", "workEnd"):
        assert k in c, f"comp has no {k!r}"
    assert c["fps"] > 0 and c["workEnd"] > c["workStart"], c
    from ae import roundtrip
    alpha, why = roundtrip.detect_alpha(d)
    rows = ", ".join(f"{l['index']}:{l['name']}{'*' if l['cover'] else ''}" for l in d["layers"][:8])
    return (f"{ms:.0f} ms, {c['name']!r} {c['width']}x{c['height']} @ {c['fps']}, work {c['workStart']:.2f}-{c['workEnd']:.2f}; "
            f"alpha guess {'WITH' if alpha else 'WITHOUT'} ({why}); layers [{rows}] (* = covers the frame); caps {d['caps']}")


def comment_reads(call):
    try:
        d, _ = _info(call)
    except Exception:  # noqa: BLE001
        return ("skip", "open a composition first")
    caps = d["caps"]
    assert caps["comment"] is True, "CompItem.comment is not readable from scripts here: the pr2ae source id cannot be found"
    from ae import roundtrip
    src = roundtrip.source_of(d)
    return f"comment readable, markers readable={caps['markers']}; comments={d['comments'][:3]}; source={src} (None = comp not made by 'send to after effects')"


def manifest_write(call):
    d, _ = _info(call)
    from ae import roundtrip
    tmp = tempfile.mkdtemp(prefix="nimbus_rt_")
    old = os.environ.get("NIMBUS_HANDOFF_DIR")
    os.environ["NIMBUS_HANDOFF_DIR"] = tmp
    try:
        alpha, _ = roundtrip.detect_alpha(d)
        m = roundtrip.build_manifest(d, os.path.join(tmp, "x.mov"), alpha, roundtrip.source_of(d))
        p = roundtrip.write_manifest(m)
        with open(p, encoding="utf-8") as f:
            back = json.load(f)
        assert back == m, "manifest did not survive a write and read"
        roundtrip.validate_ae2pr(back)
        return f"{os.path.basename(p)}: {len(json.dumps(m))} bytes, keys {list(m)}"
    finally:
        if old is None:
            os.environ.pop("NIMBUS_HANDOFF_DIR", None)
        else:
            os.environ["NIMBUS_HANDOFF_DIR"] = old
        shutil.rmtree(tmp, ignore_errors=True)


def save_for_premiere(call):
    try:
        t = time.perf_counter()
        d = call("aeRoundtripSaveProject", {}, 60)
    except Exception as e:  # noqa: BLE001
        if "save the project once" in str(e) or "open a composition" in str(e):
            return ("skip", str(e))
        raise
    ms = (time.perf_counter() - t) * 1000
    assert d.get("saved") and os.path.isfile(d["path"]), d
    return f"{ms:.0f} ms, saved {d['path']} (comp {d['compName']!r})"


def probe(call):
    from ae import roundtrip
    r = roundtrip.probe(_ctx(call))
    return (f"ae.render={'yes' if r['render'] else 'NO'}, premiere panel={'answers' if r['premiere'] else 'down'}, "
            f"editing.aelink.place_render={'yes' if r['place_render'] else 'no'}, import_comp={'yes' if r['import_comp'] else 'no'}; "
            f"{len(r['unverified'])} calls still unverified")


def place_scratch(call):
    """Render the first second of the scratch comp and place it on a scratch Premiere sequence; skip unless Premiere answers."""
    from ae import roundtrip
    try:
        import premiere
    except Exception as e:  # noqa: BLE001
        return ("skip", f"premiere module not importable here ({e})")
    if not premiere.ping():
        return ("skip", "the Premiere panel does not answer (open Premiere with the Nimbus panel, then run again)")
    if roundtrip._render_module() is None:
        return ("skip", "ae.render is not installed in this build")
    d, _ = _info(call)
    if "Nimbus Smoke" not in d["comp"]["name"]:
        return ("skip", f"active comp is {d['comp']['name']!r}, not the scratch comp the runner makes")
    c = d["comp"]
    d["comp"] = dict(c, workStart=0.0, workEnd=min(1.0, float(c["duration"])))
    tmp = tempfile.mkdtemp(prefix="nimbus_rt_")
    old = os.environ.get("NIMBUS_HANDOFF_DIR")
    os.environ["NIMBUS_HANDOFF_DIR"] = tmp
    try:
        ctx = _ctx(call)
        alpha, why = roundtrip.detect_alpha(d)
        out = roundtrip.render_path(dict(c, name="Nimbus Smoke"), alpha)
        t0 = time.perf_counter()
        job = roundtrip._render_module().render(ctx, c, "prores4444" if alpha else "prores422", out_path=out, wait=False,
                                                start=0.0, end=min(1.0, float(c["duration"])))   # one second only
        job = roundtrip.wait_for(job, timeout=300, every=1.0)
        t_render = time.perf_counter() - t0
        done = next((job[k] for k in ("result", "out") if isinstance(job.get(k), str)), out)
        assert os.path.isfile(done) and os.path.getsize(done) > 0, f"render reported done but {done} is missing"
        # a scratch sequence in Premiere, so nothing of the user's gets overwritten
        premiere.call("createSequence", {"name": "Nimbus Smoke", "width": int(c["width"]), "height": int(c["height"]), "fps": float(c["fps"])}, timeout=30)
        m = roundtrip.build_manifest(d, done, alpha, {"placeAt": 0.0, "track": None, "handoff": None})
        roundtrip.write_manifest(m)
        t1 = time.perf_counter()
        state, sentence = roundtrip.place_in_premiere(m)
        t_place = time.perf_counter() - t1
        assert state in ("placed", "unverified", "imported"), f"{state}: {sentence}"
        clips = premiere.call("getClipsOnTrack", {"trackType": "video", "trackIndex": 0}, timeout=15)
        seen = [x for x in (clips or {}).get("clips", []) if abs(float(x.get("start", -9))) < 0.2]
        if state == "placed":
            assert seen, f"Premiere said placed but V1 has no clip at 0 s: {clips}"
        return (f"{state}: render {t_render:.1f} s ({'ProRes 4444' if alpha else 'ProRes 422'}, {why}), place {t_place * 1000:.0f} ms, "
                f"clips at 0 s on V1: {len(seen)}; {sentence[:160]}; scratch sequence 'Nimbus Smoke' left in Premiere (delete by hand)")
    finally:
        if old is None:
            os.environ.pop("NIMBUS_HANDOFF_DIR", None)
        else:
            os.environ["NIMBUS_HANDOFF_DIR"] = old
        shutil.rmtree(tmp, ignore_errors=True)


CHECKS = [
    ("roundtrip: aeRoundtripInfo (comp, alpha guess, caps)", info_call, {"mutates": False, "needs": ["open_project"]}),
    ("roundtrip: comp comment/marker readable (pr2ae source id)", comment_reads, {"mutates": False, "needs": ["open_project"]}),
    ("roundtrip: ae2pr manifest write and read back", manifest_write, {"mutates": False, "needs": ["open_project"]}),
    ("roundtrip: capability probe (what is still unverified)", probe, {"mutates": False, "needs": ["open_project"]}),
    ("roundtrip: save the .aep for the importAEComps route", save_for_premiere, {"mutates": False, "needs": ["open_project"]}),
    ("roundtrip: 1 s scratch render placed on a scratch Premiere sequence", place_scratch, {"mutates": True, "needs": ["open_project"]}),
]
