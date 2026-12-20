"""Real-app smoke checks for editing/capabilities.py (P01). Run on the Windows laptop with Premiere open:
python tools/editing_smoke.py (loads every tools/smoke_checks/*.py). Nothing here has ever run on a real Premiere, so each
row of the table nimbusProbe prints is UNVERIFIED until this has run once; the recorded raw answers land in
tests/fixtures/real/premiere/ and should replace the mock fixtures in tests/fixtures/premiere_caps/.

A probe that fails is information (the capability table is built from it), not a failed check. These checks FAIL only when the
probe itself is broken: the call errors, rows are missing, the scratch sequence is left behind or the sequence you had open
is not active again."""
import json

APP = "premiere"

EXPECTED_IDS = ["qe_enable", "qe_sequence", "razor_timecode", "razor_ticks", "clip_start_write", "set_value", "speed_set",
                "ripple_remove", "move", "time_varying_first", "interp_0", "interp_4", "interp_5", "interp_6", "import_mgt",
                "caption_track", "encoder_batch", "encoder_encode", "lut_recipe"]


def _word(ok):
    return "works" if ok is True else ("FAILS" if ok is False else "untested")


def table(data):
    """Plain table: probe, result, ms, form or reason."""
    lines = [f"Premiere {data.get('version')} build {data.get('build')}  total {data.get('totalMs')} ms"]
    for r in data["rows"]:
        mark = "?" if r.get("doc") == "unverified" else " "
        lines.append(f"{r['id']:<20}{mark} {_word(r.get('ok')):<9}{r.get('ms', 0):>6} ms  {r.get('form') or r.get('error') or ''}")
    sc = data.get("scratch") or {}
    lines.append(f"scratch: media={sc.get('media')} created={sc.get('created')} deleted={sc.get('deleted')} restored={sc.get('restored')}"
                 + (f" error={sc['error']}" if sc.get("error") else "") + (f" left={sc['leftover']}" if sc.get("leftover") else ""))
    return "\n".join(lines)


def check_probe(call):
    d = call("nimbusProbe", {"optionsJson": json.dumps({"force": True})}, 180)
    assert not d.get("skipped"), "a forced probe must not be skipped"
    ids = [r["id"] for r in d["rows"]]
    assert ids == EXPECTED_IDS, f"probe rows differ: {ids}"
    sc = d.get("scratch") or {}
    if sc.get("media") == "none" and sc.get("error"):
        return ("skip", sc["error"])
    assert sc.get("created"), f"scratch sequence was not created: {sc.get('error')}"
    assert sc.get("deleted"), f"scratch sequence 'Nimbus Probe' was left in the project: {sc.get('leftover') or sc.get('deleteError')}"
    assert sc.get("restored"), "the sequence that was open before the probe is not active again"
    for r in d["rows"]:
        assert r.get("ok") in (True, False, None), r
        if r["ok"] is not True:
            assert r.get("error"), f"{r['id']} is not ok and gives no reason"
    return table(d)


def check_cache_round_trip(call):
    caps = {"razor_form": "timecode", "qe": True}
    call("nimbusCapsSet", {"capsJson": json.dumps(caps)})
    got = call("nimbusCapsGet", {})["caps"]
    assert got == caps, f"host kept {got}"
    return "nimbusCapsSet then nimbusCapsGet returned the same table (_nimbusCap reads it)"


def check_timecode(call):
    try:
        a = call("nimbusCapsTimecode", {"seconds": 2, "sep": ";"})
        b = call("nimbusCapsTimecode", {"seconds": 3661.5, "sep": ":"})
    except Exception as e:  # noqa: BLE001
        if "No active sequence" in str(e):
            return ("skip", "open a sequence first")
        raise
    assert a["timecode"].startswith("00;00;02;"), a
    assert b["timecode"].startswith("01:01:01:"), b
    return (f"{a['fps']} fps, display format {a['displayFormat']}, drop-frame {a['drop']}: 2 s = {a['timecode']}, 3661.5 s = {b['timecode']}. "
            "Compare with the timecode Premiere shows; on 29.97 check the drop-frame number (100) is right.")


CHECKS = [
    ("capability probe (every call form, ms per probe)", check_probe, {"mutates": False, "needs": []}),
    ("capability cache reaches the host (_nimbusCap)", check_cache_round_trip, {"mutates": False, "needs": []}),
    ("razor timecode string for the open sequence", check_timecode, {"mutates": False, "needs": ["open_sequence"]}),
]
