"""Replays what a real After Effects answered (tests/fixtures/real/ae/*.json, recorded by tools/ae_smoke.py on the Windows laptop)
through the Python parsers. Skips while the folder holds no recordings. The replay logic itself is tested against a synthetic
fixture so it is known to catch a broken shape."""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
import glob
import json
import os
import tempfile
import unittest

from ae import core, setup, state  # noqa: F401
from ae.core import Context

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REAL_DIR = os.path.join(ROOT, "tests", "fixtures", "real", "ae")


def load_fixtures(folder):
    out = []
    for path in sorted(glob.glob(os.path.join(folder, "*.json"))):
        with open(path, encoding="utf-8") as f:
            out.append((os.path.basename(path), json.load(f)))
    return out


def _replay_snapshot(resp):
    """aeSnapshot through ae.state: the whole read path must accept the real shape."""
    ctx = Context(call=lambda fn, args=None, timeout=30: resp)
    out = state.state_tool(ctx, "all", light=False)
    assert isinstance(out, dict) and out.get("summary"), f"state_tool gave {out!r}"
    if resp.get("comp"):
        for layer in resp.get("layers") or []:
            assert isinstance(layer.get("index"), int) and layer["index"] >= 1, f"layer index not 1-based: {layer!r}"
    return out


def _replay_probe(resp):
    ctx = Context(call=lambda fn, args=None, timeout=30: resp)
    lines = setup.checklist(ctx, st={"ae": True, "ae_panel": True, "ae_connected": True, "ae_running": True}, probe=resp)
    assert lines and all(isinstance(l, str) for l in lines), lines
    return lines


def _replay_batch(resp):
    assert isinstance(resp.get("results"), list), f"aeBatch has no results list: {list(resp)}"
    assert resp.get("total") is not None and resp.get("done") == len(resp["results"]), resp
    for r in resp["results"]:
        assert isinstance(r.get("ok"), bool), r
        assert ("data" in r) if r["ok"] else bool(r.get("error")), r


def replay_call(call):
    """Check one recorded call. Raises AssertionError when the Python side could not parse it."""
    assert isinstance(call.get("fn"), str) and call["fn"].startswith(("ae", "nimbus", "ping")), call.get("fn")
    assert isinstance(call.get("ms"), (int, float)) and call["ms"] >= 0, call
    if call.get("ok") is False:
        assert str(call.get("error") or "").strip(), f"a failed call has no error text: {call}"
        return "error"
    resp = call.get("response")
    if isinstance(resp, dict) and resp.get("_truncated"):
        return "truncated"
    if call["fn"] == "aeSnapshot" and isinstance(resp, dict):
        _replay_snapshot(resp)
    elif call["fn"] == "aeSetupProbe" and isinstance(resp, dict):
        _replay_probe(resp)
    elif call["fn"] == "aeBatch" and isinstance(resp, dict):
        _replay_batch(resp)
    elif call["fn"] == "aePing" and isinstance(resp, dict):
        assert resp.get("ae") is True and "version" in resp, resp
    return "ok"


def replay_fixture(doc):
    assert doc.get("app") == "ae" and isinstance(doc.get("calls"), list), "not an ae fixture"
    assert doc.get("callsTotal", 0) >= len(doc["calls"])
    return [replay_call(c) for c in doc["calls"]]


SNAPSHOT = {"project": {"name": "<project>", "path": "<path>", "dirty": False}, "activeKind": "comp", "more": False,
            "comp": {"id": 3, "name": "Nimbus Smoke", "width": 1920, "height": 1080, "pixelAspect": 1, "fps": 30, "frameRate": 30,
                     "duration": 10, "time": 0, "workStart": 0, "workEnd": 10, "numLayers": 2},
            "layers": [{"index": 1, "name": "Smoke text", "type": "text", "selected": False, "inPoint": 0, "outPoint": 10, "enabled": True},
                       {"index": 2, "name": "Smoke solid A", "type": "solid", "selected": False, "inPoint": 0, "outPoint": 10,
                        "enabled": True}],
            "selection": [], "selectedProperties": [], "renderQueue": 0}
PROBE = {"version": 26.0, "build": "26.0 x1", "scriptingFileNetwork": True, "scriptingFileNetworkKnown": True, "expressionEngine": "javascript",
         "aerender": "C:\\Program Files\\Adobe\\aerender.exe", "language": "en_US", "caps": {}, "templates": {"count": 3, "missing": []}}


def fixture(*calls):
    return {"app": "ae", "check": "x", "recorded": "2026-12-21", "runner": 1, "host": {}, "callsTotal": len(calls), "calls": list(calls)}


def c(fn, response=None, ok=True, **kw):
    row = {"fn": fn, "args": {}, "ms": 12.5, "ok": ok}
    row.update({"response": response} if ok else {"error": kw.get("error", "")})
    return row


class ReplayLogic(unittest.TestCase):
    def test_good_recordings_replay(self):
        doc = fixture(c("aePing", {"ae": True, "version": 26.0}), c("aeSnapshot", SNAPSHOT), c("aeSetupProbe", PROBE),
                      c("aeBatch", {"results": [{"ok": True, "data": {}}, {"ok": False, "error": "x"}], "done": 2, "total": 3}),
                      c("aeNoSuchCommand", ok=False, error="AEError: Unsupported After Effects command: aeNoSuchCommand"),
                      c("aeSnapshot", {"_truncated": True, "bytes": 70000, "head": "{"}))
        self.assertEqual(replay_fixture(doc), ["ok", "ok", "ok", "ok", "error", "truncated"])

    def test_zero_based_layers_are_caught(self):
        bad = dict(SNAPSHOT, layers=[dict(SNAPSHOT["layers"][0], index=0)])
        with self.assertRaises(AssertionError):
            replay_fixture(fixture(c("aeSnapshot", bad)))

    def test_broken_shapes_are_caught(self):
        for bad in (fixture(c("aeBatch", {"results": "no"})), fixture(c("aePing", {"ae": False})),
                    fixture(c("aeSolid", ok=False, error="")), {"app": "premiere", "calls": []},
                    fixture(dict(c("aePing", {"ae": True, "version": 1}), ms=-1))):
            with self.assertRaises(AssertionError):
                replay_fixture(bad)

    def test_a_snapshot_without_a_comp_still_parses(self):
        replay_fixture(fixture(c("aeSnapshot", dict(SNAPSHOT, comp=None, layers=[], activeKind="none"))))

    def test_load_fixtures_reads_json_files(self):
        d = tempfile.mkdtemp(prefix="ae_fx_")
        with open(os.path.join(d, "a.json"), "w", encoding="utf-8") as f:
            json.dump(fixture(c("aePing", {"ae": True, "version": 26})), f)
        got = load_fixtures(d)
        self.assertEqual([n for n, _ in got], ["a.json"])
        self.assertEqual(replay_fixture(got[0][1]), ["ok"])


class RealRecordings(unittest.TestCase):
    def test_every_recorded_call_replays(self):
        files = load_fixtures(REAL_DIR)
        if not files:
            self.skipTest("tests/fixtures/real/ae has no recordings yet: run tools/ae_smoke.py on the laptop")
        for name, doc in files:
            with self.subTest(fixture=name):
                replay_fixture(doc)


if __name__ == "__main__":
    unittest.main()
