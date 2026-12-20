"""Analysis cache: pure logic, cache keys, background job, commands (FakePremiere), and real ffmpeg when present."""
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402
from editing import analysis as A  # noqa: E402
from editing.core import NeedsApproval, SkillError, match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._old = os.environ.get("NIMBUS_ANALYSIS_DIR")
        os.environ["NIMBUS_ANALYSIS_DIR"] = os.path.join(self.tmp, "cache")
        self.orig = dict(A.COMPUTE)
        self.calls = []
        A._job = None

    def tearDown(self):
        A.cancel()
        A.wait(5)
        A.COMPUTE.clear()
        A.COMPUTE.update(self.orig)
        if self._old is None:
            os.environ.pop("NIMBUS_ANALYSIS_DIR", None)
        else:
            os.environ["NIMBUS_ANALYSIS_DIR"] = self._old
        shutil.rmtree(self.tmp, ignore_errors=True)

    def media(self, name="a.mp4", data=b"x" * 10):
        p = os.path.join(self.tmp, name)
        with open(p, "wb") as f:
            f.write(data)
        return p

    def fake_compute(self, delay=0.0, fail=()):
        """Replace every compute step with a recorder."""
        def mk(kind):
            def run(path, params, progress, stopped):
                self.calls.append((os.path.basename(path), kind))
                if delay:
                    t = time.time() + delay
                    while time.time() < t:
                        if stopped and stopped():
                            raise SkillError("stopped")
                        time.sleep(0.01)
                if (os.path.basename(path), kind) in fail:
                    raise SkillError("boom")
                if kind == "probe":
                    return {"duration": 10.0, "has_video": not path.endswith(".wav"), "has_audio": not path.endswith(".silent.mp4"),
                            "width": 0, "height": 0, "fps": 30.0, "audio_codec": ""}
                if kind == "levels":
                    return {"step": 0.05, "db": [-20.0] * 40 + [-60.0] * 40 + [-20.0] * 120}
                if kind == "scenes":
                    return {"threshold": params["threshold"], "cuts": [2.0, 5.5]}
                if kind == "loudness":
                    return {"input_i": "-20.1", "input_tp": "-3.0", "input_lra": "5", "input_thresh": "-30", "target_offset": "0"}
                return {"language": "", "words": [{"w": "hi", "s": 0.1, "e": 0.3}]}
            return run
        for k in list(A.COMPUTE):
            A.COMPUTE[k] = mk(k)


class PureLogic(unittest.TestCase):
    def test_silences_from_levels(self):
        lv = {"step": 0.05, "db": [-20.0] * 20 + [-60.0] * 30 + [-20.0] * 10 + [-60.0] * 5 + [-20.0] * 15}
        self.assertEqual(A.silences_from_levels(lv, -35, 1.0), [(1.0, 2.5)])
        self.assertEqual(A.silences_from_levels(lv, -35, 0.2), [(1.0, 2.5), (3.0, 3.25)])
        self.assertEqual(A.silences_from_levels(lv, -70, 0.2), [])

    def test_trailing_silence_closed_at_duration(self):
        lv = {"step": 0.05, "db": [-20.0] * 10 + [-80.0] * 30}
        self.assertEqual(A.silences_from_levels(lv, -35, 0.6, duration=1.9), [(0.5, 1.9)])

    def test_parse_levels_handles_inf(self):
        txt = "frame:0 pts:0 pts_time:0\nlavfi.astats.Overall.RMS_level=-23.456\nframe:1\nlavfi.astats.Overall.RMS_level=-inf\n"
        self.assertEqual(A.parse_levels(txt)["db"], [-23.5, -120.0])

    def test_parse_scenes_merges_flashes(self):
        txt = ("[Parsed_showinfo_2 @ 0x1] n:0 pts:60 pts_time:2.0 x\n[Parsed_showinfo_2 @ 0x1] n:1 pts:61 pts_time:2.1 x\n"
               "[Parsed_showinfo_2 @ 0x1] n:2 pts_time:7.5 x\n")
        self.assertEqual(A.parse_scenes(txt), [2.0, 7.5])

    def test_timeline_sources_unique_and_skip_nested(self):
        tl = make_timeline(video=[[("A", 0, 5), ("A2", 5, 7, ), {"name": "nest", "start": 7, "end": 9, "inPoint": 0, "outPoint": 2, "mediaPath": ""}]],
                           audio=[[("A", 0, 5)]])
        tl["tracks"]["video"][0]["clips"][1]["mediaPath"] = "/media/A.mp4"
        src = A.timeline_sources(tl)
        self.assertEqual([s["path"] for s in src], ["/media/A.mp4"])
        self.assertAlmostEqual(src[0]["used"], 12.0)

    def test_map_to_timeline_with_speed_and_trim(self):
        clip = {"start": 10.0, "end": 15.0, "inPoint": 20.0, "outPoint": 30.0, "speed": 2.0}
        self.assertEqual(A.map_to_timeline(clip, [(22, 24), (28, 40), (0, 5)]), [(11.0, 12.0), (14.0, 15.0)])

    def test_kind_aliases_and_errors(self):
        self.assertEqual(A.kind_name("Pauses"), "silences")
        self.assertEqual(A.kind_name("words"), "transcript")
        with self.assertRaises(SkillError):
            A.kind_name("nonsense")

    def test_applicable(self):
        self.assertFalse(A.applicable("levels", {"has_audio": False, "has_video": True}))
        self.assertFalse(A.applicable("scenes", {"has_audio": True, "has_video": False}))
        self.assertTrue(A.applicable("probe", {"has_audio": False}))
        self.assertTrue(A.applicable("transcript", None))


class CacheTests(Base):
    def test_roundtrip_and_hit(self):
        self.fake_compute()
        p = self.media()
        self.assertIsNone(A.peek(p, "scenes"))
        self.assertEqual(A.scenes(p), [2.0, 5.5])
        self.assertEqual(A.scenes(p), [2.0, 5.5])
        self.assertEqual(self.calls, [("a.mp4", "scenes")])
        self.assertEqual(A.peek(p, "scenes"), [2.0, 5.5])

    def test_changed_file_is_recomputed(self):
        self.fake_compute()
        p = self.media()
        A.scenes(p)
        with open(p, "ab") as f:
            f.write(b"more")
        self.assertIsNone(A.peek(p, "scenes"))
        A.scenes(p)
        self.assertEqual(len(self.calls), 2)

    def test_mtime_change_invalidates(self):
        self.fake_compute()
        p = self.media()
        A.scenes(p)
        os.utime(p, (1000000, 1000000))
        self.assertIsNone(A.peek(p, "scenes"))

    def test_settings_are_part_of_the_key(self):
        self.fake_compute()
        p = self.media()
        A.scenes(p, threshold=0.3)
        self.assertIsNone(A.peek(p, "scenes", threshold=0.5))
        A.scenes(p, threshold=0.5)
        self.assertEqual(len(self.calls), 2)

    def test_silences_derived_from_levels_with_one_compute(self):
        self.fake_compute()
        p = self.media()
        self.assertEqual(A.silences(p, -35, 1.0), [(2.0, 4.0)])
        self.assertEqual(A.silences(p, -35, 3.0), [])
        self.assertEqual(A.silences(p, -10, 0.1), [(0.0, 10.0)])
        self.assertEqual([c for c in self.calls if c[1] == "levels"], [("a.mp4", "levels")])

    def test_peek_never_computes(self):
        self.fake_compute()
        p = self.media()
        self.assertIsNone(A.silences(p, compute=False))
        self.assertEqual(self.calls, [])

    def test_missing_file_is_a_skill_error(self):
        with self.assertRaises(SkillError):
            A.get(os.path.join(self.tmp, "nope.mp4"), "probe")

    def test_concurrent_callers_compute_once(self):
        self.fake_compute(delay=0.15)
        p = self.media()
        out = []
        ts = [threading.Thread(target=lambda: out.append(A.loudness(p))) for _ in range(5)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(len(out), 5)
        self.assertEqual(self.calls.count(("a.mp4", "loudness")), 1)

    def test_corrupt_entry_is_ignored(self):
        self.fake_compute()
        p = self.media()
        A.scenes(p)
        for f in A._entries():
            pathlib.Path(f).write_text("{not json", encoding="utf-8")
        self.assertIsNone(A.peek(p, "scenes"))
        self.assertEqual(A.scenes(p), [2.0, 5.5])

    def test_prune_removes_stale_and_orphans(self):
        self.fake_compute()
        a, b = self.media("a.mp4"), self.media("b.mp4")
        A.scenes(a)
        A.scenes(b)
        os.remove(b)
        with open(a, "ab") as f:
            f.write(b"y")
        self.assertEqual(A.prune(), 2)
        self.assertEqual(A.cache_stats()["files"], 0)

    def test_clear(self):
        self.fake_compute()
        A.scenes(self.media())
        n, size = A.clear()
        self.assertEqual(n, 1)
        self.assertGreater(size, 0)

    def test_stopped_before_compute(self):
        self.fake_compute()
        with self.assertRaises(SkillError):
            A.scenes(self.media(), stopped=lambda: True)
        self.assertEqual(self.calls, [])


class BackgroundTests(Base):
    def test_prepare_runs_in_background_cheap_first(self):
        self.fake_compute(delay=0.05)
        a, b = self.media("a.mp4"), self.media("b.mp4")
        t0 = time.time()
        job = A.prepare([a, b])
        self.assertLess(time.time() - t0, 0.2)            # returned before the work finished
        self.assertEqual(A.status()["state"], "running")
        self.assertTrue(A.wait(10))
        kinds = [k for _, k in self.calls]
        self.assertEqual(kinds, ["probe"] * 2 + ["levels"] * 2 + ["scenes"] * 2 + ["loudness"] * 2 + ["transcript"] * 2)
        st = A.status()
        self.assertEqual((st["state"], st["done"], st["total"]), ("done", 10, 10))
        self.assertEqual(job.failed, [])

    def test_second_prepare_skips_cached(self):
        self.fake_compute()
        a = self.media()
        A.prepare([a])
        A.wait(10)
        n = len(self.calls)
        j = A.prepare([a])
        self.assertEqual(j.state, "done")
        self.assertEqual(len(self.calls), n)

    def test_failure_is_recorded_and_job_continues(self):
        self.fake_compute(fail={("a.mp4", "scenes")})
        a, b = self.media("a.mp4"), self.media("b.mp4")
        A.prepare([a, b])
        A.wait(10)
        st = A.status()
        self.assertEqual([f[:2] for f in st["failed"]], [[a, "scenes"]])
        self.assertTrue(A.has(b, "scenes"))
        self.assertTrue(A.has(a, "transcript"))
        self.assertIn("boom", A.describe(st))

    def test_no_audio_file_skips_audio_steps(self):
        self.fake_compute()
        a = self.media("c.silent.mp4")
        A.prepare([a])
        A.wait(10)
        kinds = [k for _, k in self.calls]
        self.assertEqual(kinds, ["probe", "scenes"])
        self.assertEqual(A.status()["failed"], [])

    def test_cancel_stops_work_and_keeps_finished(self):
        self.fake_compute(delay=0.2)
        files = [self.media(f"f{i}.mp4") for i in range(4)]
        A.prepare(files)
        time.sleep(0.3)
        self.assertTrue(A.cancel())
        self.assertTrue(A.wait(5))
        st = A.status()
        self.assertEqual(st["state"], "cancelled")
        self.assertLess(st["done"], st["total"])
        self.assertEqual(st["failed"], [])                 # "stopped" is not a failure

    def test_prepare_while_running_extends_the_job(self):
        self.fake_compute(delay=0.1)
        a, b = self.media("a.mp4"), self.media("b.mp4")
        j1 = A.prepare([a], ["probe", "scenes"])
        j2 = A.prepare([b], ["probe", "scenes"])
        self.assertIs(j1, j2)
        A.wait(10)
        self.assertEqual(sorted(self.calls), sorted([("a.mp4", "probe"), ("a.mp4", "scenes"), ("b.mp4", "probe"), ("b.mp4", "scenes")]))

    def test_listener_gets_events(self):
        self.fake_compute()
        ev = []
        A.subscribe(ev.append)
        try:
            A.prepare([self.media()], ["probe"])
            A.wait(5)
            time.sleep(0.1)
        finally:
            A.unsubscribe(ev.append)
        self.assertEqual([e["type"] for e in ev], ["task", "finished"])

    def test_coverage(self):
        self.fake_compute()
        a = self.media("a.mp4")
        A.prepare([a], ["probe", "levels"])
        A.wait(5)
        cov = A.coverage([{"path": a}, {"path": os.path.join(self.tmp, "gone.mp4")}], ["probe", "levels", "scenes"])
        self.assertEqual((cov["ready"], cov["sources"], cov["cached"], len(cov["missing"])), (0, 2, 2, 1))
        self.assertEqual(len(cov["offline"]), 1)


class CommandTests(Base):
    def fake(self, paths):
        tl = make_timeline(video=[[{"name": os.path.basename(p), "start": i * 5.0, "end": i * 5.0 + 5, "inPoint": 0.0,
                                    "outPoint": 5.0, "mediaPath": p} for i, p in enumerate(paths)]])
        return FakePremiere(tl)

    def test_routing(self):
        for t, name in [("prepare this timeline", "analysis_prepare_timeline"), ("analyze the timeline", "analysis_prepare_timeline"),
                        ("analysis status", "analysis_check"), ("cancel the analysis", "analysis_cancel"),
                        ("clear the analysis cache", "analysis_clear_cache"), ("please get the timeline ready", "analysis_prepare_timeline")]:
            m = match(t)
            self.assertIsNotNone(m, t)
            self.assertEqual(m[0].name, name)
        self.assertTrue(match("prepare the sequence without transcripts")[1]["quick"])

    def test_prepare_command_returns_at_once_and_runs(self):
        self.fake_compute(delay=0.05)
        a, b = self.media("a.mp4"), self.media("b.mp4")
        f = self.fake([a, b])
        msgs = []
        ctx = f.context(progress=msgs.append)
        c, slots = match("prepare this timeline")
        t0 = time.time()
        text = run_command(c, slots, ctx)
        self.assertLess(time.time() - t0, 0.3)
        self.assertIn("2 source files", text)
        self.assertIn("10 steps", text)
        self.assertEqual([c[0] for c in f.calls], ["nimbusTimeline"])          # one bridge round trip
        self.assertTrue(A.wait(10))
        again = run_command(c, slots, f.context())
        self.assertIn("Already prepared", again)

    def test_quick_skips_transcripts(self):
        self.fake_compute()
        a = self.media("a.mp4")
        f = self.fake([a])
        c, slots = match("prepare the sequence without transcripts")
        run_command(c, slots, f.context())
        A.wait(5)
        self.assertNotIn(("a.mp4", "transcript"), self.calls)

    def test_empty_timeline_and_offline(self):
        f = FakePremiere(make_timeline())
        c, slots = match("prepare this timeline")
        with self.assertRaises(SkillError):
            run_command(c, slots, f.context())
        f2 = self.fake([os.path.join(self.tmp, "gone.mp4")])
        with self.assertRaises(SkillError):
            run_command(c, slots, f2.context())

    def test_status_and_cancel(self):
        c, slots = match("analysis status")
        f = self.fake([self.media()])
        self.assertIn("Nothing is being analysed", run_command(c, slots, f.context()))
        self.fake_compute(delay=0.2)
        run_command(*match("prepare this timeline"), ctx=f.context())
        self.assertIn("Analysing in the background", run_command(c, slots, f.context()))
        out = run_command(*match("cancel the analysis"), ctx=f.context())
        self.assertIn("Stopped the analysis", out)
        self.assertEqual(A.status()["state"], "cancelled")

    def test_clear_needs_approval(self):
        self.fake_compute()
        A.scenes(self.media())
        c, slots = match("clear the analysis cache")
        with self.assertRaises(NeedsApproval):
            run_command(c, slots, FakePremiere().context())
        out = run_command(c, slots, FakePremiere().context(approved=True))
        self.assertIn("Deleted the analysis cache: 1 entries", out)
        self.assertEqual(A.cache_stats()["files"], 0)
        self.assertIn("already empty", run_command(c, slots, FakePremiere().context()))

    def test_tools(self):
        self.fake_compute()
        a = self.media()
        f = self.fake([a])
        r = run_tool("analysis_get", {"path": a, "kind": "silences"}, f.context())
        self.assertFalse(r["ready"])
        r = run_tool("analysis_prepare", {"kinds": "levels,scenes", "wait_seconds": 5}, f.context())
        self.assertIn("Finished", r)
        r = run_tool("analysis_get", {"path": a, "kind": "pauses", "min_len": 1.0}, f.context())
        self.assertEqual((r["ready"], r["count"], r["silences"]), (True, 1, [[2.0, 4.0]]))
        r = run_tool("analysis_get", {"path": a, "kind": "scenes"}, f.context())
        self.assertEqual(r["cuts"], [2.0, 5.5])
        r = run_tool("analysis_get", {"path": a, "kind": "transcript", "compute": True, "start": 0, "end": 1}, f.context())
        self.assertEqual(r["text"], "hi")
        self.assertIn("Already analysed", run_tool("analysis_prepare", {"kinds": "levels"}, f.context()))
        self.assertIn("steps done", run_tool("analysis_status", {}, f.context()))
        with self.assertRaises(SkillError):
            run_tool("analysis_get", {"path": a, "kind": "bogus"}, f.context())


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not installed")
class RealFfmpeg(Base):
    def ff(self, *args):
        subprocess.run(["ffmpeg", "-y", "-v", "error", *args], check=True)

    def test_levels_silences_loudness_scenes_probe(self):
        # 2 s tone, 2 s silence, 2 s tone; picture: red 3 s then blue 3 s
        p = os.path.join(self.tmp, "t.mp4")
        self.ff("-f", "lavfi", "-i", "color=c=red:s=320x240:r=25:d=3", "-f", "lavfi", "-i", "color=c=blue:s=320x240:r=25:d=3",
                "-f", "lavfi", "-i", "sine=f=440:d=2", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo:d=2",
                "-f", "lavfi", "-i", "sine=f=440:d=2", "-filter_complex",
                "[0][1]concat=n=2:v=1:a=0[v];[2][3][4]concat=n=3:v=0:a=1[a]", "-map", "[v]", "-map", "[a]",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", p)
        pr = A.info(p)
        self.assertTrue(pr["has_audio"] and pr["has_video"])
        sil = A.silences(p, -40, 1.0)
        self.assertEqual(len(sil), 1)
        self.assertAlmostEqual(sil[0][0], 2.0, delta=0.2)
        self.assertAlmostEqual(sil[0][1], 4.0, delta=0.2)
        lv = A.get(p, "levels")
        self.assertAlmostEqual(len(lv["db"]) * lv["step"], 6.0, delta=0.2)
        cuts = A.scenes(p)
        self.assertEqual(len(cuts), 1)
        self.assertAlmostEqual(cuts[0], 3.0, delta=0.1)
        ld = A.loudness(p)
        self.assertLess(float(ld["input_i"]), 0)


if __name__ == "__main__":
    unittest.main()
