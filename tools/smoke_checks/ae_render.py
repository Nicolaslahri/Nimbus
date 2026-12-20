"""Real-app smoke for background rendering (ae/render.py, host/nimbus/render.jsx). Run on the Windows laptop with After
Effects open, a SAVED project, the Nimbus panel loaded, and a comp open. Everything about aerender is UNVERIFIED until run:
  - `aerender -help` text and which flags exist (-mfr, -mp, -reuse, -continueOnMissingFootage, -sound)
  - the PROGRESS line format and the 1-based frame counter in parentheses
  - output-module template names on AE 2026 (stock and the four Nimbus ones), outputModule(1).templates as strings
  - whether a 1-second render with -s/-e works and what extension aerender really writes
  - licence seat / concurrent renders (the last check runs two at once and reports how it went)
  - renderQueue.canQueueInAME
Checks write only to a temp folder; the render check works on the scratch comp 'Nimbus Smoke' the runner makes."""
import os
import subprocess
import tempfile
import time
from pathlib import Path

APP = "ae"


def _render_mod():
    try:
        from ae import render
        return render
    except Exception as e:  # noqa: BLE001
        return ("skip", f"ae.render could not be imported here ({type(e).__name__}: {e}); run from the Nimbus folder")


def _aerender(call):
    p = (call("aeSetupProbe", {}, 30) or {}).get("aerender") or ""
    return p if p and os.path.isfile(p) else None


def _ctx(call):
    from ae.core import Context
    return Context(call=lambda fn, args=None, timeout=30.0: call(fn, args, timeout))


def aerender_help(call):
    ar = _aerender(call)
    if not ar:
        return ("skip", "aerender not found next to After Effects (aeSetupProbe.aerender is empty)")
    t = time.perf_counter()
    r = subprocess.run([ar, "-help"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0)
    ms = (time.perf_counter() - t) * 1000
    text = (r.stdout or "") + (r.stderr or "")
    out = Path(tempfile.gettempdir()) / "nimbus_aerender_help.txt"
    out.write_text(text, encoding="utf-8")
    mod = _render_mod()
    flags = mod.parse_help(text) if not isinstance(mod, tuple) else set()
    assert "-project" in text and "-comp" in text, f"aerender -help does not look like aerender help, see {out}"
    seen = {f: (f in flags) for f in ("-OMtemplate", "-RStemplate", "-output", "-s", "-e", "-mfr", "-mp", "-reuse",
                                      "-continueOnMissingFootage", "-sound")}
    return (f"{ms:.0f} ms, saved to {out} (copy it over tests/fixtures/aerender/help.txt); "
            + ", ".join(f"{k}={'yes' if v else 'NO'}" for k, v in seen.items()))


def template_list(call):
    t = time.perf_counter()
    try:
        d = call("aeRenderPrepare", {"comp": "active"}, 60)
    except Exception as e:  # noqa: BLE001
        if "save the project" in str(e) or "open a composition" in str(e):
            return ("skip", str(e))
        raise
    ms = (time.perf_counter() - t) * 1000
    mod = _render_mod()
    assert d["aep"] and d["comp"]["name"], d
    assert isinstance(d["templates"], list) and all(isinstance(x, str) for x in d["templates"]), d["templates"]
    assert d["comp"]["fps"] > 0 and d["comp"]["frames"] > 0, d["comp"]
    have = set(d["templates"])
    nimbus = {k: (n in have) for k, n in (mod.TEMPLATES.items() if not isinstance(mod, tuple) else [])}
    missing = [k for k, ok in nimbus.items() if not ok]
    picks = []
    if not isinstance(mod, tuple):
        for k in mod.TEMPLATES:
            try:
                c = mod.choose_template(k, d["templates"])
                picks.append(f"{k}->{c['name']}{'' if c['exact'] else ' (stock)'}")
            except Exception:  # noqa: BLE001
                picks.append(f"{k}->NONE")
    return (f"{ms:.0f} ms, {len(d['templates'])} output templates, {len(d['renderSettings'])} render-settings "
            f"({'Best Settings present' if 'Best Settings' in d['renderSettings'] else 'Best Settings MISSING'}), "
            f"canQueueInAME={d['canQueueInAME']}, Nimbus missing: {missing or 'none'}; picks: {', '.join(picks)}; "
            f"all: {d['templates']}")


def _first_template(mod, templates):
    for k in ("prores422", "png_seq", "prores4444", "h264"):
        try:
            return k, mod.choose_template(k, templates)
        except Exception:  # noqa: BLE001
            continue
    return None, None


def render_one_second(call):
    mod = _render_mod()
    if isinstance(mod, tuple):
        return mod
    ar = _aerender(call)
    if not ar:
        return ("skip", "aerender not found")
    ctx = _ctx(call)
    try:
        prep = mod.prepare(ctx, "Nimbus Smoke")
    except Exception as e:  # noqa: BLE001
        return ("skip", f"{e} (save the project once so aerender has a file, and keep the scratch comp 'Nimbus Smoke')")
    key, chosen = _first_template(mod, prep["templates"])
    if not key:
        return ("skip", "no usable output template; make 'Nimbus ProRes 422' once (Edit > Templates > Output Module)")
    with tempfile.TemporaryDirectory(prefix="nimbus_ae_smoke_") as tmp:
        t = time.perf_counter()
        job = mod.render(ctx, "Nimbus Smoke", key, wait=False, start=0, end=1.0, folder=tmp, prepared=prep, aerender=ar)
        saw = 0.0
        while True:
            s = mod.wait_for(job["id"], 1.0)
            saw = max(saw, s["percent"])
            if s["state"] in ("done", "failed") or time.perf_counter() - t > 240:
                break
        took = time.perf_counter() - t
        assert s["state"] == "done", f"render {s['state']}: {s['error']} | tail: {s['tail'][-5:]} | cmd: {s['cmd']}"
        size = mod._out_bytes(s["out"], key == "png_seq")
        assert size > 0, f"aerender reported done but {s['out']} is empty"
        wrote = Path(s["result"]).name if s.get("result") else "?"
        return (f"{took:.1f} s for {s['frames']} frames with {s['template_name']}, {size / 1e6:.2f} MB, wrote {wrote} "
                f"(asked {Path(s['out']).name}), progress seen up to {saw:.0f}%, aerender elapsed {s['elapsed']} s")


def concurrent_renders(call):
    mod = _render_mod()
    if isinstance(mod, tuple):
        return mod
    ar = _aerender(call)
    if not ar:
        return ("skip", "aerender not found")
    ctx = _ctx(call)
    try:
        prep = mod.prepare(ctx, "Nimbus Smoke")
    except Exception as e:  # noqa: BLE001
        return ("skip", str(e))
    key, chosen = _first_template(mod, prep["templates"])
    if not key:
        return ("skip", "no usable output template")
    old = mod.MAX_PARALLEL
    mod.MAX_PARALLEL = 2
    try:
        with tempfile.TemporaryDirectory(prefix="nimbus_ae_smoke_") as tmp:
            t = time.perf_counter()
            a = mod.render(ctx, "Nimbus Smoke", key, start=0, end=1.0, folder=tmp, prepared=prep, aerender=ar)
            b = mod.render(ctx, "Nimbus Smoke", key, start=0, end=1.0, folder=tmp, prepared=prep, aerender=ar)
            ra, rb = mod.wait_for(a["id"], 240), mod.wait_for(b["id"], 240)
            took = time.perf_counter() - t
            states = (ra["state"], rb["state"])
            note = "both ran at once" if states == ("done", "done") else "one failed: " + (ra["error"] or rb["error"])
            return f"{took:.1f} s, states {states}: {note} (VERIFY: licence seat / concurrent aerender behaviour)"
    finally:
        mod.MAX_PARALLEL = old


def queue_in_ame(call):
    """Send the scratch comp to Adobe Media Encoder (aeQueueInAME). It starts a real encode in AME, so it only runs when you
    set NIMBUS_SMOKE_AME=1; otherwise it only checks that After Effects reports canQueueInAME."""
    if os.environ.get("NIMBUS_SMOKE_AME") != "1":
        return ("skip", "set NIMBUS_SMOKE_AME=1 to really queue the scratch comp in Media Encoder (it starts an encode in AME); "
                        "not run by default")
    t = time.perf_counter()
    try:
        r = call("aeQueueInAME", {"comp": "Nimbus Smoke"}, 90)
    except Exception as e:  # noqa: BLE001
        if "Media Encoder is not available" in str(e):
            return ("skip", str(e))
        raise
    r = r.get("data", r) if isinstance(r, dict) else r
    assert r.get("queued") == 1, r
    return f"{(time.perf_counter() - t) * 1000:.0f} ms: {r.get('message')} (VERIFY in AME: the job appears and encodes; cancel it there)"


CHECKS = [
    ("aerender -help (capture + flags)", aerender_help, {"mutates": False, "needs": []}),
    ("output templates and prepare latency", template_list, {"mutates": False, "needs": ["open_project"]}),
    ("1-second scratch render with timing", render_one_second, {"mutates": True, "needs": ["open_project"]}),
    ("two renders at once (licence / concurrency)", concurrent_renders, {"mutates": True, "needs": ["open_project"]}),
    ("queue in Media Encoder (opt in: NIMBUS_SMOKE_AME=1)", queue_in_ame, {"mutates": True, "needs": ["open_project"]}),
]
