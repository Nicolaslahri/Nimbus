"""editing/bridge.py: CEP/UXP bridges, selection by environment, latency statistics, remote path translation,
and the "premiere connection" command. No Premiere needed: premiere.call is replaced by recorded responses."""
import json
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402
import premiere  # noqa: E402
from editing import bridge  # noqa: E402
from editing.core import SkillError  # noqa: E402

# Shapes recorded from the documented host functions (nimbusBatch / nimbusTimeline in host/nimbus/00_core.jsx).
BATCH_OK = {"results": [{"ok": True, "data": {"cut": True}}, {"ok": True, "data": 7}]}
BATCH_FAIL = {"results": [{"ok": True, "data": 1}, {"ok": False, "error": "no such clip"}]}
TIMELINE = {"name": "Seq", "fps": 25.0, "seconds": 12.0, "playhead": 1.0, "tracks": {"video": [], "audio": []}}


class Recorder:
    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def __call__(self, fn, args=None, timeout=30.0, **_):
        self.calls.append((fn, args, timeout))
        out = self.answers[fn]
        if isinstance(out, Exception):
            raise out
        return out


class Selection(unittest.TestCase):
    def test_default_is_cep_and_env_selects_uxp(self):
        with patch.dict(os.environ, {"NIMBUS_PREMIERE_BRIDGE": ""}):
            self.assertIsInstance(bridge.get(), bridge.CepBridge)
        with patch.dict(os.environ, {"NIMBUS_PREMIERE_BRIDGE": "UXP"}):
            self.assertIsInstance(bridge.get(), bridge.UxpBridge)
        with patch.dict(os.environ, {"NIMBUS_PREMIERE_BRIDGE": "cep"}):
            self.assertIs(bridge.get(), bridge.get("cep"))

    def test_unknown_bridge_is_a_plain_error(self):
        with patch.dict(os.environ, {"NIMBUS_PREMIERE_BRIDGE": "carrier-pigeon"}):
            with self.assertRaisesRegex(SkillError, "unknown Premiere bridge 'carrier-pigeon'"):
                bridge.get()

    def test_uxp_placeholder_refuses_everything(self):
        b = bridge.UxpBridge()
        for call in (lambda: b.evaluate("x"), lambda: b.batch([("x", {})]), b.timeline):
            with self.assertRaisesRegex(SkillError, "the UXP bridge is not built yet"):
                call()


class Cep(unittest.TestCase):
    def setUp(self):
        self.b = bridge.CepBridge()
        p = patch.object(premiere, "HOST", "127.0.0.1")
        p.start()
        self.addCleanup(p.stop)

    def test_evaluate_forwards_and_wraps_errors(self):
        rec = Recorder({"nimbusTimeline": TIMELINE, "boom": premiere.PremiereError("Premiere is busy")})
        with patch.object(premiere, "call", rec):
            self.assertEqual(self.b.evaluate("nimbusTimeline", None, timeout=5), TIMELINE)
            self.assertEqual(rec.calls[0], ("nimbusTimeline", {}, 5))
            with self.assertRaisesRegex(SkillError, "Premiere is busy"):
                self.b.evaluate("boom")

    def test_timeline_is_one_nimbusTimeline_call(self):
        rec = Recorder({"nimbusTimeline": TIMELINE})
        with patch.object(premiere, "call", rec):
            self.assertEqual(self.b.timeline()["name"], "Seq")
        self.assertEqual([c[0] for c in rec.calls], ["nimbusTimeline"])

    def test_batch_is_one_round_trip_with_steps_json(self):
        rec = Recorder({"nimbusBatch": BATCH_OK})
        with patch.object(premiere, "call", rec):
            out = self.b.batch([("razorAllTracks", {"time": 2.0}), ("addSequenceMarker", {})])
        self.assertEqual(out, [{"cut": True}, 7])
        self.assertEqual(len(rec.calls), 1)
        sent = rec.calls[0][1]
        self.assertEqual(json.loads(sent["stepsJson"])[0], {"fn": "razorAllTracks", "args": {"time": 2.0}})
        self.assertIs(sent["stopOnError"], True)

    def test_batch_failure_raises_or_returns_the_row(self):
        rec = Recorder({"nimbusBatch": BATCH_FAIL})
        with patch.object(premiere, "call", rec):
            with self.assertRaisesRegex(SkillError, r"step 2 \(b\) failed: no such clip"):
                self.b.batch([("a", {}), ("b", {})])
            out = self.b.batch([("a", {}), ("b", {})], stop_on_error=False)
        self.assertEqual(out[0], 1)
        self.assertFalse(out[1]["ok"])

    def test_matches_context_batch(self):
        """Context.batch (editing/core.py) and Bridge.batch send the same request and read the same answer."""
        rec = Recorder({"nimbusBatch": BATCH_OK})
        steps = [("a", {"x": 1}), ("b", {})]
        with patch.object(premiere, "call", rec):
            via_bridge = self.b.batch(steps)
            via_ctx = editing.Context(call=rec).batch(steps)
        self.assertEqual(via_bridge, via_ctx)
        self.assertEqual(rec.calls[0][1], rec.calls[1][1])


class Latency(unittest.TestCase):
    def setUp(self):
        bridge.STATS.reset()
        self.addCleanup(bridge.STATS.reset)

    def test_percentiles_nearest_rank(self):
        s = bridge.Stats()
        for i in range(1, 101):
            s.record("f", i / 1000.0)
        row = s.snapshot()["f"]
        self.assertEqual((row["count"], row["p50"], row["p95"], row["max"], row["last"]), (100, 50.0, 95.0, 100.0, 100.0))

    def test_single_sample_and_failures(self):
        s = bridge.Stats()
        s.record("g", 0.01, ok=False)
        row = s.snapshot()["g"]
        self.assertEqual((row["count"], row["p50"], row["p95"], row["failed"]), (1, 10.0, 10.0, 1))

    def test_window_is_bounded(self):
        s = bridge.Stats(keep=5)
        for i in range(20):
            s.record("f", i)
        self.assertEqual(s.snapshot()["f"]["count"], 5)

    def test_every_premiere_call_is_counted_by_function(self):
        class WS:  # one kept connection answering instantly
            disconnected = type("E", (), {"is_set": lambda self: False})()
            def send_text(self, t): self.rid = json.loads(t)["requestId"]
            def response(self, rid, timeout, stopped=None): return {"requestId": rid, "success": True, "result": {"ok": 1}}
        with patch.dict(premiere._conn, ws=WS()):
            for _ in range(3):
                premiere.call("nimbusTimeline")
            premiere.call("saveProject")
            premiere.ping()
        snap = bridge.get("cep").stats()
        self.assertEqual((snap["nimbusTimeline"]["count"], snap["saveProject"]["count"], snap["ping"]["count"]), (3, 1, 1))

    def test_failed_call_is_recorded_as_failed(self):
        with patch.object(premiere, "_request", side_effect=premiere.PremiereError("down")):
            with self.assertRaises(premiere.PremiereError):
                premiere.call("nimbusTimeline")
        self.assertEqual(bridge.STATS.snapshot()["nimbusTimeline"]["failed"], 1)


class RemotePaths(unittest.TestCase):
    def setUp(self):
        for name, value in (("HOST", "192.168.0.50"), ("PATHS", [("/mnt/DriveD/", "D:\\")])):
            p = patch.object(premiere, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.rec = Recorder({"lumetriApplyLUT": {"ok": 1}, "nimbusBatch": BATCH_OK, "importFiles": {}, "nimbusShortsQueue": {}, "nimbusExportPrepare": {}, "saveProjectAs": {}})

    def test_path_arguments_are_translated_before_sending(self):
        with patch.object(premiere, "call", self.rec):
            bridge.CepBridge().evaluate("lumetriApplyLUT", {"lutPath": "/mnt/DriveD/luts/a.cube", "trackIndex": 0})
        self.assertEqual(self.rec.calls[0][1], {"lutPath": "D:\\luts\\a.cube", "trackIndex": 0})

    def test_lists_and_batch_steps_are_translated(self):
        with patch.object(premiere, "call", self.rec):
            b = bridge.CepBridge()
            # a Windows path on a non-Windows Nimbus is Premiere's own; on Windows it is Nimbus's, so it needs a pair
            b.evaluate("importFiles", {"filePaths": ["/mnt/DriveD/a.mp4"] + ([] if premiere.WIN else ["D:\\already.mp4"])})
            b.batch([("lumetriApplyLUT", {"lutPath": "/mnt/DriveD/k.cube"})])
        self.assertEqual(self.rec.calls[0][1]["filePaths"], ["D:\\a.mp4"] + ([] if premiere.WIN else ["D:\\already.mp4"]))
        steps = json.loads(self.rec.calls[1][1]["stepsJson"])
        self.assertEqual(steps[0]["args"]["lutPath"], "D:\\k.cube")

    def test_path_key_nested_json_and_output_dirs_are_translated(self):
        import json as _j
        with patch.object(premiere, "call", self.rec):
            b = bridge.CepBridge()
            b.evaluate("nimbusShortsQueue", {"specJson": _j.dumps({"presetPath": "/mnt/DriveD/p.epr", "outputDir": "/mnt/DriveD/out"})})
            b.evaluate("nimbusExportPrepare", {"extraDirsJson": _j.dumps(["/mnt/DriveD/presets"])})
            b.evaluate("saveProjectAs", {"path": "/mnt/DriveD/x.prproj"})
        self.assertEqual(_j.loads(self.rec.calls[0][1]["specJson"]), {"presetPath": "D:\\p.epr", "outputDir": "D:\\out"})
        self.assertEqual(_j.loads(self.rec.calls[1][1]["extraDirsJson"]), ["D:\\presets"])
        self.assertEqual(self.rec.calls[2][1]["path"], "D:\\x.prproj")

    def test_prefix_matches_whole_components_only(self):
        pairs = [("/mnt/Drive", "E:\\")]
        self.assertIsNone(premiere._swap_prefix("/mnt/DriveD/a.mp4", pairs))
        self.assertEqual(premiere._swap_prefix("/mnt/Drive/a/b.mp4", pairs), "E:\\a\\b.mp4")
        self.assertEqual(premiere._swap_prefix("/mnt/Drive", pairs), "E:\\")

    def test_bin_names_and_unlisted_keys_are_not_touched(self):
        with patch.object(premiere, "call", self.rec):
            bridge.CepBridge().evaluate("importFiles", {"binPath": "Nimbus Snapshots/x", "name": "/not/a/path", "filePath": "Rel/x.mp4"})
        self.assertEqual(self.rec.calls[0][1], {"binPath": "Nimbus Snapshots/x", "name": "/not/a/path", "filePath": "Rel/x.mp4"})

    def test_uncovered_path_raises_instead_of_guessing(self):
        with patch.object(premiere, "call", self.rec):
            with self.assertRaisesRegex(SkillError, "cannot see /srv/x.mp4"):
                bridge.CepBridge().evaluate("importFiles", {"filePaths": ["/srv/x.mp4"]})
        self.assertEqual(self.rec.calls, [])

    def test_local_premiere_sends_arguments_unchanged(self):
        with patch.object(premiere, "HOST", "127.0.0.1"), patch.object(premiere, "call", self.rec):
            bridge.CepBridge().evaluate("lumetriApplyLUT", {"lutPath": "/mnt/DriveD/luts/a.cube"})
        self.assertEqual(self.rec.calls[0][1]["lutPath"], "/mnt/DriveD/luts/a.cube")


class ConnectionCommand(unittest.TestCase):
    def setUp(self):
        bridge.STATS.reset()
        self.addCleanup(bridge.STATS.reset)

    def test_phrases_route_to_the_command(self):
        for text in ("premiere connection", "where is premiere", "Which machine is Premiere on?", "premiere host"):
            got = editing.match(text)
            self.assertIsNotNone(got, text)
            self.assertEqual(got[0].name, "premiere_connection")
            self.assertIsNone(premiere.match_quick(text), text)

    def test_local_report(self):
        with patch.object(premiere, "HOST", "127.0.0.1"), patch.object(premiere, "PORT", 9811):
            text = bridge.connection_report(ping=lambda: 12.4, bridge=bridge.CepBridge())
        self.assertEqual(text, "Premiere on this machine (127.0.0.1:9811), bridge cep, last answer 12 ms")

    def test_remote_report_names_host_port_and_spread(self):
        for ms in (10, 20, 30, 40):
            bridge.STATS.record("ping", ms / 1000.0)
        with patch.object(premiere, "HOST", "100.64.0.9"), patch.object(premiere, "PORT", 9811):
            text = bridge.connection_report(ping=lambda: 21.0, bridge=bridge.CepBridge())
        self.assertIn("on 100.64.0.9 (100.64.0.9:9811)", text)
        self.assertIn("p50 20 ms, p95 40 ms over 4", text)

    def test_unreachable_says_where_it_looked(self):
        def down():
            raise premiere.PremiereError("Premiere panel at 100.64.0.9:9811 did not answer (is Premiere open?)")
        with patch.object(premiere, "HOST", "100.64.0.9"):
            self.assertIn("Premiere panel at 100.64.0.9:9811 did not answer", bridge.connection_report(ping=down))

    def test_uxp_report(self):
        self.assertIn("the UXP bridge is not built yet", bridge.connection_report(bridge=bridge.UxpBridge()))

    def test_command_runs_through_the_registry(self):
        cmd, slots = editing.match("where is premiere")
        with patch.object(premiere, "ping_ms", return_value=5.0), patch.object(premiere, "HOST", "127.0.0.1"):
            self.assertIn("bridge cep", editing.run_command(cmd, slots, editing.Context(call=lambda *a, **k: {})))


if __name__ == "__main__":
    unittest.main()
