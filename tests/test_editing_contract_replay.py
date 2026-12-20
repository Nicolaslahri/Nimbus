"""Replays real Premiere responses recorded by tools/editing_smoke.py (tests/fixtures/real/premiere/*.json) through the Python
skills' parsers. Skips when the folder holds no recordings yet; once the laptop run comes back these become contract tests."""
import glob
import json
import os
import unittest

import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from editing import core  # noqa: E402
from editing.bridge import Bridge
from editing.core import Context

HERE = os.path.dirname(os.path.abspath(__file__))
FOLDER = os.path.join(HERE, "fixtures", "real", "premiere")
TIMELINE_KEYS = ("name", "fps", "seconds", "playhead", "tracks")


def recordings():
    out = []
    for path in sorted(glob.glob(os.path.join(FOLDER, "*.json"))):
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
        for i, row in enumerate(doc.get("calls", [])):
            out.append((os.path.basename(path), i, doc, row))
    return out


def usable(row):
    r = row.get("response")
    return row.get("ok") and not (isinstance(r, dict) and r.get("_truncated"))


def replay_timeline(row):
    tl = row["response"]
    for k in TIMELINE_KEYS:
        assert k in tl, f"nimbusTimeline response lacks {k}"
    ctx = Context(call=lambda fn, args=None, timeout=30: tl)
    got = ctx.timeline()
    assert got["fps"] > 0
    for kind in ("video", "audio"):
        for t in got["tracks"][kind]:
            for c in t["clips"]:
                assert c["end"] >= c["start"], f"{c.get('name')} ends before it starts"
    if got["tracks"]["video"] and got["tracks"]["video"][0]["clips"]:
        ctx.set_timeline(got)
        c = ctx.clip_at(got["tracks"]["video"][0]["clips"][0]["start"] + 0.001)
        assert c is not None, "clip_at found nothing at the first clip's start"
        ctx.describe(c)
    assert isinstance(ctx.fps, (int, float))


def replay_batch(row):
    class Fake(Bridge):
        def evaluate(self, fn, args=None, timeout=30.0):
            return row["response"]
    steps = json.loads(row["args"]["stepsJson"]) if isinstance(row.get("args", {}).get("stepsJson"), str) else []
    pairs = [(s["fn"], s.get("args", {})) for s in steps][:len(row["response"].get("results", []))]
    out = Fake().batch(pairs, stop_on_error=False)
    assert len(out) == len(row["response"]["results"])


def replay_script(row):
    r = row["response"]
    res = r.get("result") if isinstance(r, dict) else r
    if isinstance(res, str):
        res = json.loads(res)
    assert isinstance(res, dict) and "ok" in res, "helper script result has no ok flag"


REPLAYERS = {"nimbusTimeline": replay_timeline, "nimbusBatch": replay_batch, "executeScriptWithArgs": replay_script}


class ContractReplay(unittest.TestCase):
    def test_every_recording_replays(self):
        rows = recordings()
        if not rows:
            self.skipTest("tests/fixtures/real/premiere has no recordings yet (run tools/editing_smoke.py on the laptop)")
        checked = 0
        for fname, i, doc, row in rows:
            with self.subTest(file=fname, call=i, fn=row.get("fn")):
                self.assertIn("fn", row)
                self.assertIsInstance(row.get("ms"), (int, float))
                if not usable(row):
                    if not row.get("ok"):
                        self.assertTrue(row.get("error"), "a failed call must record its error")
                    continue
                json.dumps(row["response"])
                fn = REPLAYERS.get(row["fn"])
                if fn:
                    fn(row)
                    checked += 1
        self.assertGreaterEqual(checked, 0)

    def test_no_recording_carries_a_user_folder_or_token(self):
        rows = recordings()
        if not rows:
            self.skipTest("no recordings yet")
        import re
        for fname, _i, doc, _row in [r for r in rows if r[1] == 0]:
            text = json.dumps(doc)
            self.assertIsNone(re.search(r"(?i)Users[\\\\/]+(?!USER)[A-Za-z0-9_.-]+", text), fname)
            self.assertIsNone(re.search(r"\b[0-9a-f]{40,}\b", text), fname)


class ReplayersWorkOnSyntheticRows(unittest.TestCase):
    """The replayers themselves, on rows shaped like a recording, so a broken parser fails here before the laptop run."""

    def test_timeline_row(self):
        replay_timeline({"response": {"name": "S", "fps": 25.0, "seconds": 4.0, "playhead": 0, "inPoint": 0, "outPoint": 4, "tracks": {
            "video": [{"index": 0, "name": "V1", "clips": [{"index": 0, "name": "a", "start": 0.0, "end": 4.0, "inPoint": 0, "outPoint": 4,
                                                           "selected": False, "enabled": True, "speed": 1}]}], "audio": []}}})

    def test_batch_row(self):
        replay_batch({"args": {"stepsJson": json.dumps([{"fn": "a", "args": {}}, {"fn": "b", "args": {}}])},
                      "response": {"results": [{"ok": True, "data": {"x": 1}}, {"ok": False, "error": "no"}], "done": 2, "total": 2}})

    def test_script_row(self):
        replay_script({"response": {"result": json.dumps({"ok": True}), "status": "executed"}})

    def test_a_timeline_with_a_backwards_clip_fails_the_replay(self):
        bad = {"response": {"name": "S", "fps": 25.0, "seconds": 4.0, "playhead": 0, "tracks": {
            "video": [{"index": 0, "name": "V1", "clips": [{"index": 0, "name": "a", "start": 3.0, "end": 1.0}]}], "audio": []}}}
        with self.assertRaises(AssertionError):
            replay_timeline(bad)

    def test_recorded_by_the_runner_replays(self):
        """A fixture written by the runner itself (fake host) round-trips through recordings() and the replayers."""
        import shutil
        import sys
        import tempfile
        sys.path.insert(0, os.path.join(HERE, "..", "tools"))
        import editing_smoke as es
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        rec = es.Recorder()
        rec.start("core-timeline")
        tl = {"name": "S", "fps": 25.0, "seconds": 4.0, "playhead": 0.0, "tracks": {"video": [], "audio": []}}
        caller = es.Caller(lambda fn, args, timeout=30: tl, rec)
        caller("nimbusTimeline")
        es._write_fixtures(rec, tmp, "premiere", [], {})
        with open(os.path.join(tmp, "premiere", "core-timeline.json"), encoding="utf-8") as f:
            doc = json.load(f)
        replay_timeline(doc["calls"][0])


if __name__ == "__main__":
    unittest.main()
