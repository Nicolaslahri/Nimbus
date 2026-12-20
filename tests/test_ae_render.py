import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
import datetime
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from collections import namedtuple
from pathlib import Path
from unittest import mock

from ae import core, render
from ae.core import Context, SkillError, match, run_command, run_tool

FIX = Path(__file__).parent / "fixtures" / "aerender"
FAKE = [sys.executable, str(FIX / "fake_aerender.py")]
PREP = json.loads((FIX / "prepare.json").read_text(encoding="utf-8"))
AVAIL = PREP["templates"]
BASIC = set(render._BASIC_FLAGS)
MFR = BASIC | {"-mfr"}


def fix(name):
    return (FIX / name).read_text(encoding="utf-8")


class Call:
    """The wire: aeRenderPrepare returns the recorded-style fixture, anything else is noted."""

    def __init__(self, prep=None):
        self.prep, self.calls = prep or PREP, []

    def __call__(self, fn, args=None, timeout=30.0):
        self.calls.append((fn, args))
        if fn == "aeRenderPrepare":
            if isinstance(self.prep, Exception):
                raise self.prep
            if (args or {}).get("comp") in ("all",):
                return self.prep
            return dict(self.prep, comps=self.prep["comps"][:1])
        if fn == "aeQueueInAME":
            return {"queued": 1, "alreadyQueued": 0, "message": "Sent 1 comp to Media Encoder."}
        raise AssertionError(fn)


def ctx(prep=None):
    c = Call(prep)
    return Context(call=c), c


class Base(unittest.TestCase):
    def setUp(self):
        render.reset()
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self._poll = mock.patch.object(render, "POLL_SECONDS", 0.05)
        self._poll.start()
        self.env = mock.patch.dict(os.environ, {"FAKE_AERENDER": "ok", "FAKE_AERENDER_LOG": str(self.dir / "argv.log")})
        self.env.start()

    def tearDown(self):
        render.cancel_jobs(None)
        for j in render.jobs():
            render.wait_for(j["id"], 10)
        self.env.stop()
        self._poll.stop()
        self.tmp.cleanup()

    def go(self, template="prores422", comp=None, **kw):
        c, call = ctx()
        kw.setdefault("aerender", FAKE)
        kw.setdefault("flags", MFR)
        kw.setdefault("folder", self.dir)
        return render.render(c, comp, template, **kw), call

    def argv_log(self):
        p = self.dir / "argv.log"
        return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []


class Templates(unittest.TestCase):
    def test_contract_names(self):
        self.assertEqual(render.TEMPLATES, {"prores422": "Nimbus ProRes 422", "prores4444": "Nimbus ProRes 4444 Alpha",
                                            "png_seq": "Nimbus PNG Sequence", "h264": "Nimbus H264"})

    def test_aliases(self):
        for word, key in [("prores", "prores422"), ("ProRes 4444", "prores4444"), ("alpha", "prores4444"), ("mp4", "h264"),
                          ("H.264", "h264"), ("png sequence", "png_seq"), ("png_seq", "png_seq"), ("Nimbus H264", "h264")]:
            self.assertEqual(render.resolve_key(word), key, word)
        self.assertIsNone(render.resolve_key("Lossless"))

    def test_exact_wins(self):
        t = render.choose_template("prores422", AVAIL)
        self.assertEqual((t["name"], t["exact"], t["note"], t["ext"]), ("Nimbus ProRes 422", True, "", "mov"))

    def test_fallback_to_stock(self):
        t = render.choose_template("prores4444", ["Lossless with Alpha", "High Quality with Alpha"])
        self.assertEqual(t["name"], "High Quality with Alpha")
        self.assertFalse(t["exact"])
        self.assertIn("stock", t["note"])
        t = render.choose_template("h264", ["H.264 - Match Render Settings - 15 Mbps"])
        self.assertEqual((t["name"], t["ext"]), ("H.264 - Match Render Settings - 15 Mbps", "mp4"))

    def test_case_insensitive(self):
        self.assertEqual(render.choose_template("png_seq", ["nimbus png sequence"])["name"], "nimbus png sequence")

    def test_missing_says_how_to_make_it_once(self):
        with self.assertRaises(SkillError) as e:
            render.choose_template("prores422", ["Lossless"])
        m = str(e.exception)
        self.assertIn("Edit > Templates > Output Module", m)
        self.assertIn("'Nimbus ProRes 422'", m)
        self.assertIn("media encoder", m.lower())
        with self.assertRaises(SkillError) as e:
            render.choose_template("prores4444", [])
        self.assertIn("Straight", str(e.exception))

    def test_raw_template_name(self):
        t = render.choose_template("lossless with alpha", AVAIL)
        self.assertEqual((t["name"], t["key"]), ("Lossless with Alpha", None))
        with self.assertRaises(SkillError):
            render.choose_template("nonsense", AVAIL)


class Naming(unittest.TestCase):
    D = datetime.date(2026, 12, 20)

    def test_name_shape_and_default_folder(self):
        p = render.pick_output("Promo Reel.aep", "Main", "prores422", Path("/x"), self.D)
        self.assertEqual(p, Path("/x/Promo Reel_Main_2026-12-20.mov"))
        self.assertEqual(render.render_dir().parts[-3:], ("Videos", "Nimbus", "AE Renders"))
        self.assertEqual(render.pick_output("P", "c", "h264", Path("/x"), self.D).suffix, ".mp4")

    def test_never_overwrites(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "P_Main_2026-12-20.mov").write_bytes(b"1")
            self.assertEqual(render.pick_output("P", "Main", "prores422", d, self.D).name, "P_Main_2026-12-20_v2.mov")
            (d / "P_Main_2026-12-20_v2.mov").write_bytes(b"1")
            self.assertEqual(render.pick_output("P", "Main", "prores422", d, self.D).name, "P_Main_2026-12-20_v3.mov")
            # same name, other container counts as taken (aerender may swap the extension)
            (d / "P_X_2026-12-20.avi").write_bytes(b"1")
            self.assertEqual(render.pick_output("P", "X", "prores422", d, self.D).name, "P_X_2026-12-20_v2.mov")

    def test_png_sequence_gets_a_folder(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            p = render.pick_output("P", "Main", "png_seq", d, self.D)
            self.assertEqual(p, d / "P_Main_2026-12-20" / "P_Main_2026-12-20_[#####].png")
            (d / "P_Main_2026-12-20").mkdir()
            self.assertEqual(render.pick_output("P", "Main", "png_seq", d, self.D).parent.name, "P_Main_2026-12-20_v2")

    def test_odd_names(self):
        p = render.pick_output("a:b.aep", 'Comp 1/2 *final*?', "prores422", Path("/x"), self.D)
        self.assertNotRegex(p.name, r'[:*?/"<>|]')
        self.assertEqual(render.pick_output(None, "Café ünï 日本", "prores422", Path("/x"), self.D).name,
                         "Untitled_Café ünï 日本_2026-12-20.mov")

    def test_unique_explicit_path(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "out.mov"
            self.assertEqual(render.unique_path(p), p)
            p.write_bytes(b"1")
            self.assertEqual(render.unique_path(p).name, "out_v2.mov")
            s = Path(d) / "seq" / "seq_[#####].png"
            s.parent.mkdir()
            (s.parent / "seq_00001.png").write_bytes(b"1")
            u = render.unique_path(s, True)
            self.assertEqual((u.parent.name, u.name), ("seq_v2", "seq_v2_[#####].png"))

    def test_disk_check(self):
        U = namedtuple("U", "total used free")
        render.check_disk(Path(tempfile.gettempdir()), 1000, usage=lambda p: U(10, 0, 10_000))
        with self.assertRaises(SkillError) as e:
            render.check_disk(Path(tempfile.gettempdir()) / "not" / "there", 5_000_000_000, usage=lambda p: U(10, 0, 1_000_000_000))
        self.assertIn("disk space", str(e.exception))
        self.assertGreater(render.estimate_bytes("png_seq", 10), render.estimate_bytes("h264", 10))
        self.assertGreater(render.estimate_bytes("prores422", 10, 3840, 2160), render.estimate_bytes("prores422", 10))


class CommandLine(unittest.TestCase):
    def test_full_command(self):
        c = render.build_command("aerender", "C:\\p\\a.aep", "Main", "Nimbus ProRes 422", "C:\\o\\a.mov", 25, 99, flags=MFR)
        self.assertEqual(c, ["aerender", "-project", "C:\\p\\a.aep", "-comp", "Main", "-OMtemplate", "Nimbus ProRes 422",
                             "-RStemplate", "Best Settings", "-output", "C:\\o\\a.mov", "-s", "25", "-e", "99", "-mfr", "ON", "100",
                             "-continueOnMissingFootage", "-sound", "OFF"])

    def test_mfr_is_capability_gated(self):
        c = render.build_command("aerender", "a.aep", "M", "T", "o.mov", flags=BASIC)
        self.assertNotIn("-mfr", c)
        self.assertNotIn("-mp", c)
        self.assertNotIn("-reuse", c)
        self.assertNotIn("-s", c)
        c = render.build_command("aerender", "a.aep", "M", "T", "o.mov", flags=MFR, mfr=False)
        self.assertNotIn("-mfr", c)
        self.assertEqual(render.build_command("a", "p", "c", "t", "o", flags=set())[-1], "o")

    def test_help_fixture_flags(self):
        self.assertIn("-mfr", render.parse_help(fix("help.txt")))
        self.assertNotIn("-mfr", render.parse_help(fix("help_basic.txt")))
        self.assertIn("-OMtemplate", render.parse_help(fix("help.txt")))

    def test_flags_read_from_the_real_help_call(self):
        render._HELP_CACHE.clear()
        self.assertIn("-mfr", render.aerender_flags(FAKE, refresh=True))
        with mock.patch.dict(os.environ, {"FAKE_HELP": "help_basic.txt"}):
            self.assertNotIn("-mfr", render.aerender_flags(FAKE, refresh=True))
        render._HELP_CACHE.clear()
        self.assertEqual(render.aerender_flags(["/definitely/not/here"], refresh=True), BASIC)   # unreadable help: basics only
        render._HELP_CACHE.clear()

    def test_quoting_for_windows(self):
        c = render.build_command("C:\\Program Files\\Adobe\\Support Files\\aerender.exe", "C:\\Users\\Nicolás\\My Docs\\Promo Reel.aep",
                                 'Comp "A"', "Nimbus ProRes 422", "C:\\Vidéos\\日本語 out\\a.mov", flags=BASIC)
        s = render.cmdline(c)
        self.assertIn('"C:\\Program Files\\Adobe\\Support Files\\aerender.exe"', s)
        self.assertIn('"C:\\Users\\Nicolás\\My Docs\\Promo Reel.aep"', s)
        self.assertIn('"Comp \\"A\\""', s)
        self.assertIn('"Nimbus ProRes 422"', s)
        self.assertIn('"C:\\Vidéos\\日本語 out\\a.mov"', s)
        self.assertNotIn(" Best Settings ", s)

    def test_odd_arguments_reach_the_child_intact(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "a.log"
            odd = ["C:\\Users\\Nicolás\\My Docs\\Promo Reel.aep", 'Comp "A" & B', "Nimbus ProRes 422", str(Path(d) / "日本語 out" / "ö.mov")]
            with mock.patch.dict(os.environ, {"FAKE_AERENDER_LOG": str(log), "FAKE_AERENDER": "ok"}):
                cmd = render.build_command(FAKE, odd[0], odd[1], odd[2], odd[3], flags=BASIC)
                subprocess.run(cmd, capture_output=True, timeout=60, creationflags=render._no_window())
            got = json.loads(log.read_text(encoding="utf-8").splitlines()[0])
            self.assertEqual(got[got.index("-project") + 1], odd[0])
            self.assertEqual(got[got.index("-comp") + 1], odd[1])
            self.assertEqual(got[got.index("-OMtemplate") + 1], odd[2])
            self.assertEqual(got[got.index("-output") + 1], odd[3])

    def test_no_console_window_flag(self):
        with mock.patch.object(render.os, "name", "nt"):
            self.assertEqual(render._no_window(), getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
        with mock.patch.object(render.os, "name", "posix"):
            self.assertEqual(render._no_window(), 0)


class Parser(unittest.TestCase):
    def parse(self, name, fps=25):
        return [e for e in (render.parse_line(l, fps) for l in fix(name).splitlines() if not l.startswith("#")) if e]

    def test_frame_line(self):
        e = render.parse_line("PROGRESS: 0:00:01:05 (36): 0 Seconds", 25)
        self.assertEqual((e["kind"], e["frame"], e["timecode"], e["tc_frames"]), ("frame", 36, "0:00:01:05", 30))
        self.assertEqual(render.parse_line("PROGRESS:  1:02:03;04 (99999): 5 Seconds", 30)["tc_frames"], (3723 * 30) + 4)

    def test_ok_fixture(self):
        ev = self.parse("progress_ok.txt")
        frames = [e["frame"] for e in ev if e["kind"] == "frame"]
        self.assertEqual(frames, [1, 2, 3, 4, 5])
        self.assertEqual([e for e in ev if e["kind"] == "total"][0]["seconds"], 2)
        self.assertTrue(any(e["kind"] == "output" and e["path"].endswith("Main_2026-12-20.mov") for e in ev))
        self.assertEqual([e["what"] for e in ev if e["kind"] == "range"], ["start", "end", "duration"])
        self.assertFalse(any(e["kind"] == "error" for e in ev))

    def test_error_fixture(self):
        errs = [e["text"] for e in self.parse("progress_error.txt") if e["kind"] == "error"]
        self.assertEqual(errs[0], "No comp was found with the given name.")
        self.assertEqual(len(errs), 2)

    def test_missing_footage_fixture(self):
        ev = self.parse("progress_missing_footage.txt")
        self.assertEqual([e["frame"] for e in ev if e["kind"] == "frame"], [36, 37])
        self.assertEqual([e for e in ev if e["kind"] == "total"][0]["seconds"], 65)
        self.assertTrue(any(e["kind"] == "warning" and "missing file" in e["text"] for e in ev))
        self.assertFalse(any(e["kind"] == "error" for e in ev))

    def test_elapsed_forms(self):
        for t, s in [("5 Seconds", 5), ("0:01:05", 65), ("1 Hour, 2 Minutes, 3 Seconds", 3723), ("2 Minutes 7 Seconds", 127)]:
            self.assertEqual(render.parse_elapsed(t), s, t)
        self.assertIsNone(render.parse_elapsed("soon"))

    def test_blank_and_noise(self):
        self.assertIsNone(render.parse_line(""))
        self.assertIsNone(render.parse_line("some chatter"))
        self.assertEqual(render.parse_line("PROGRESS: Launching")["kind"], "info")

    def test_percent(self):
        self.assertEqual(render.percent(1, 1, 5), 20.0)
        self.assertEqual(render.percent(5, 1, 5), 99.0)       # 100 only when the job is really done
        self.assertEqual(render.percent(36, 26, 100), 11.0)   # a work-area job starts at frame 26
        self.assertEqual(render.percent(1, 1, 0), 0.0)


class Jobs(Base):
    def test_render_to_done(self):
        j, call = self.go("prores422", wait=True)
        self.assertEqual(j["state"], "done", j["error"])
        self.assertEqual(j["percent"], 100.0)
        self.assertEqual(j["frame"], 5)
        self.assertTrue(Path(j["result"]).exists())
        self.assertEqual(j["template_name"], "Nimbus ProRes 422")
        self.assertEqual(Path(j["out"]).name, f"Promo Reel_Main_{datetime.date.today().isoformat()}.mov")
        self.assertEqual(j["route"], "aerender")
        self.assertEqual(call.calls[0][0], "aeRenderPrepare")
        self.assertGreater(j["bytes"], 0)
        self.assertEqual(render.status(j["id"])["state"], "done")
        self.assertEqual(render.jobs()[0]["id"], j["id"])
        argv = self.argv_log()[0]
        self.assertEqual(argv[argv.index("-project") + 1], PREP["aep"])
        self.assertIn("-mfr", argv)

    def test_progress_drives_percent(self):
        with mock.patch.dict(os.environ, {"FAKE_AERENDER": "slow"}):
            j, _ = self.go()
            self.assertIn(j["state"], ("queued", "rendering"))
            deadline = time.time() + 20
            seen = 0
            while time.time() < deadline:
                s = render.status(j["id"])
                seen = max(seen, s["percent"])
                if seen > 5 and s["frame"] > 0:
                    break
                time.sleep(0.05)
            self.assertGreater(seen, 0)
            self.assertLess(seen, 100)
            self.assertIn("rendering", render.status_text())

    def test_aerender_error_line_fails(self):
        with mock.patch.dict(os.environ, {"FAKE_AERENDER": "error"}):
            j, _ = self.go(wait=True)
        self.assertEqual(j["state"], "failed")
        self.assertIn("No comp was found", j["error"])
        self.assertTrue(any("aerender ERROR" in l for l in j["tail"]))
        self.assertIn("failed", render.describe(j))

    def test_nonzero_exit_without_error_line(self):
        with mock.patch.dict(os.environ, {"FAKE_AERENDER": "exit1"}):
            j, _ = self.go(wait=True)
        self.assertEqual(j["state"], "failed")
        self.assertIn("code 1", j["error"])

    def test_clean_exit_but_no_output_is_a_failure(self):
        with mock.patch.dict(os.environ, {"FAKE_AERENDER": "nofile"}):
            j, _ = self.go(wait=True)
        self.assertEqual(j["state"], "failed")
        self.assertIn("no output", j["error"])

    def test_extension_swapped_by_aerender_is_found(self):
        # aerender wrote .mov although we asked .mp4 (VERIFY ON LAPTOP): the job is done and points at what exists
        with mock.patch.dict(os.environ, {"FAKE_AERENDER": "nofile"}):
            j, _ = self.go("h264", prepared=dict(PREP, templates=AVAIL + ["Nimbus H264"]))
            render.wait_for(j["id"], 20)
        self.assertEqual(render.status(j["id"])["state"], "failed")
        out = Path(j["out"])
        out.with_suffix(".mov").write_bytes(b"x")
        self.assertEqual(render._find_result(str(out), False), str(out.with_suffix(".mov")))

    def test_png_sequence(self):
        j, _ = self.go("png_seq", wait=True, work_area=True)
        self.assertEqual(j["state"], "done", j["error"])
        self.assertIn("_[#####].png", j["out"])
        self.assertEqual(Path(j["result"]), Path(j["out"]).parent)
        files = sorted(p.name for p in Path(j["out"]).parent.iterdir())
        self.assertEqual(len(files), 100)                       # work area 1..5 s at 25 fps
        self.assertTrue(files[0].endswith("_00025.png"))
        self.assertEqual(j["frames"], 100)

    def test_work_area_frames(self):
        j, _ = self.go(work_area=True, wait=True)
        argv = self.argv_log()[0]
        self.assertEqual((argv[argv.index("-s") + 1], argv[argv.index("-e") + 1]), ("25", "124"))
        self.assertEqual(j["frames"], 100)
        self.assertEqual(j["state"], "done")

    def test_start_end_seconds(self):
        self.go(start=2, end=4, wait=True)
        argv = self.argv_log()[0]
        self.assertEqual((argv[argv.index("-s") + 1], argv[argv.index("-e") + 1]), ("50", "99"))

    def test_one_at_a_time_and_queue(self):
        with mock.patch.dict(os.environ, {"FAKE_AERENDER": "slow"}), mock.patch.object(render, "MAX_PARALLEL", 1):
            a, _ = self.go()
            b, _ = self.go()
            self.assertEqual(render.status(b["id"])["state"], "queued")
            self.assertIn("waiting", render.describe(render.status(b["id"])))
            time.sleep(0.2)
            self.assertEqual(render.status(a["id"])["state"], "rendering")
            self.assertEqual(render.status(b["id"])["state"], "queued")
            render.cancel_jobs(a["id"])
            render.wait_for(a["id"], 20)
            deadline = time.time() + 20
            while time.time() < deadline and render.status(b["id"])["state"] == "queued":
                time.sleep(0.05)
            self.assertEqual(render.status(b["id"])["state"], "rendering")      # the queue moved on
            render.cancel_jobs(None)

    def test_parallel_when_allowed(self):
        with mock.patch.dict(os.environ, {"FAKE_AERENDER": "slow"}), mock.patch.object(render, "MAX_PARALLEL", 2):
            a, _ = self.go()
            b, _ = self.go()
            time.sleep(0.3)
            self.assertEqual({render.status(a["id"])["state"], render.status(b["id"])["state"]}, {"rendering"})

    def test_cancel_kills_the_child(self):
        with mock.patch.dict(os.environ, {"FAKE_AERENDER": "slow"}):
            j, _ = self.go()
            deadline = time.time() + 20
            while time.time() < deadline and render.status(j["id"])["state"] != "rendering":
                time.sleep(0.02)
            time.sleep(0.4)
            t0 = time.time()
            done = render.cancel_jobs(j["id"])
            self.assertEqual(done[0]["id"], j["id"])
            s = render.wait_for(j["id"], 20)
        self.assertEqual(s["state"], "failed")
        self.assertEqual(s["error"], "cancelled")
        self.assertTrue(s["cancelled"])
        self.assertLess(time.time() - t0, 15)                   # not the full 400 frames (20 s)
        self.assertIn("cancelled", render.describe(s))

    def test_cancel_a_queued_job_and_unknown(self):
        with mock.patch.dict(os.environ, {"FAKE_AERENDER": "slow"}), mock.patch.object(render, "MAX_PARALLEL", 1):
            a, _ = self.go()
            b, _ = self.go()
            render.cancel_jobs(b["id"])
            self.assertEqual(render.status(b["id"])["state"], "failed")
            self.assertEqual(render.cancel_jobs("nope"), [])
            render.cancel_jobs(None)

    def test_many_comps_make_many_jobs(self):
        c, _ = ctx()
        j = render.render(c, "all", "prores422", aerender=FAKE, flags=MFR, folder=self.dir)
        self.assertEqual(len(j["jobs"]), 2)
        names = [x["comp"] for x in j["jobs"]]
        self.assertEqual(names, ["Main", "Lower Third"])
        for x in j["jobs"]:
            render.wait_for(x["id"], 30)
        self.assertEqual({render.status(x["id"])["state"] for x in j["jobs"]}, {"done"})
        self.assertEqual(len({x["out"] for x in j["jobs"]}), 2)

    def test_second_render_of_same_comp_does_not_overwrite(self):
        a, _ = self.go(wait=True)
        b, _ = self.go(wait=True)
        self.assertNotEqual(a["out"], b["out"])
        self.assertIn("_v2", b["out"])
        self.assertTrue(Path(a["result"]).exists() and Path(b["result"]).exists())

    def test_explicit_out_never_overwrites(self):
        p = self.dir / "mine.mov"
        p.write_bytes(b"precious")
        j, _ = self.go(out_path=str(p), wait=True)
        self.assertEqual(p.read_bytes(), b"precious")
        self.assertTrue(j["out"].endswith("mine_v2.mov"))

    def test_done_hook(self):
        got = []
        render.DONE_HOOKS.append(got.append)
        try:
            self.go(wait=True)
        finally:
            render.DONE_HOOKS.remove(render.DONE_HOOKS[-1])
        self.assertEqual(got[0]["state"], "done")
        self.assertNotIn("_argv", got[0])

    def test_public_record_hides_internals(self):
        j, _ = self.go(wait=True)
        self.assertFalse([k for k in j if k.startswith("_")])
        self.assertIn("-OMtemplate", j["cmd"])


class Errors(Base):
    def test_untitled_project_message_passes_through(self):
        c, _ = ctx(prep=SkillError("save the project first (File > Save), After Effects can only render a saved project"))
        with self.assertRaises(SkillError) as e:
            render.render(c, None, "prores422", aerender=FAKE, folder=self.dir)
        self.assertIn("save the project first", str(e.exception))

    def test_ae_error_becomes_skill_error(self):
        class AEError(Exception):
            pass
        c, _ = ctx(prep=AEError("panel did not answer"))
        with self.assertRaises(SkillError):
            render.render(c, None, "prores422", aerender=FAKE, folder=self.dir)

    def test_missing_template_names_the_one_time_setup(self):
        c, _ = ctx(prep=dict(PREP, templates=["Lossless"]))
        with self.assertRaises(SkillError) as e:
            render.render(c, None, "h264", aerender=FAKE, folder=self.dir)
        self.assertIn("Edit > Templates > Output Module", str(e.exception))
        self.assertEqual(render.jobs(), [])

    def test_no_aerender(self):
        c, _ = ctx()
        with mock.patch.dict(sys.modules, {"aftereffects": mock.Mock(aerender_path=lambda: "")}):
            with self.assertRaises(SkillError) as e:
                render.render(c, None, "prores422", folder=self.dir)
        self.assertIn("aerender was not found", str(e.exception))

    def test_no_comps(self):
        c, _ = ctx(prep=dict(PREP, comps=[], comp=None))
        c._call = lambda fn, args=None, timeout=30: dict(PREP, comps=[], comp=None)
        with self.assertRaises(SkillError):
            render.render(c, None, "prores422", aerender=FAKE, folder=self.dir)

    def test_full_disk_refuses_before_starting(self):
        U = namedtuple("U", "total used free")
        c, _ = ctx()
        real = render.check_disk
        with mock.patch.object(render, "estimate_bytes", lambda *a, **k: 10**15), \
                mock.patch.object(render, "check_disk", lambda f, n: real(f, n, usage=lambda p: U(10, 0, 10))):
            with self.assertRaises(SkillError) as e:
                render.render(c, None, "prores422", aerender=FAKE, flags=MFR, folder=self.dir)
        self.assertIn("disk space", str(e.exception))
        self.assertEqual(render.jobs(), [])

    def test_aerender_that_cannot_start(self):
        j, _ = self.go(aerender=[str(self.dir / "no-such-aerender")], wait=True)
        self.assertEqual(j["state"], "failed")
        self.assertIn("could not start aerender", j["error"])


class Words(Base):
    def reply(self, phrase, prep=None):
        c, call = ctx(prep)
        m = match(phrase)
        self.assertIsNotNone(m, phrase)
        return m[0].name, m[1], c, call

    def test_examples_route(self):
        mine = {c.name for c in core.COMMANDS if c.module == "ae.render"}
        self.assertTrue({"ae_render", "ae_render_all", "ae_render_selected", "ae_render_work_area", "ae_send_ame", "ae_render_status",
                         "ae_render_cancel", "ae_render_folder"} <= mine)
        for c in core.COMMANDS:
            if c.module == "ae.render":
                for ex in c.examples:
                    m = match(ex)
                    self.assertTrue(m and m[0].name == c.name, (ex, m and m[0].name))

    def test_phrase_to_template(self):
        seen = {}

        def fake(ctx, comp=None, template="prores422", *a, **k):
            seen["a"] = (comp, template, k)
            return {"comp": "Main", "template": "prores422", "template_name": "T", "out": "/o/x.mov", "state": "rendering", "note": ""}
        with mock.patch.object(render, "render", fake):
            for phrase, want in [("render this comp", (None, "prores422")), ("render this comp as prores", (None, "prores422")),
                                 ("render with alpha", (None, "prores4444")), ("render this comp with alpha", (None, "prores4444")),
                                 ("render as png sequence", (None, "png_seq")), ("render as mp4", (None, "h264")),
                                 ("render this comp as h.264", (None, "h264")), ("ye comp render kar do", (None, "prores422")),
                                 ("render all comps", ("all", "prores422")), ("render the selected comps", ("selected", "prores422")),
                                 ("render all comps as mp4", ("all", "h264"))]:
                name, slots, c, _ = self.reply(phrase)
                out = run_command(core.COMMANDS[[x.name for x in core.COMMANDS].index(name)], slots, c)
                self.assertEqual(seen["a"][:2], want, phrase)
                self.assertTrue(out.startswith("Rendering"), out)
            self.reply("render the work area")
            name, slots, c, _ = self.reply("render the work area")
            run_command([x for x in core.COMMANDS if x.name == name][0], slots, c)
            self.assertTrue(seen["a"][2]["work_area"])

    def test_render_phrase_end_to_end(self):
        with mock.patch.object(render, "_aerender", lambda o=None: FAKE), mock.patch.object(render, "aerender_flags", lambda a: MFR), \
                mock.patch.object(render, "render_dir", lambda: self.dir):
            name, slots, c, _ = self.reply("render this comp as prores")
            text = run_command([x for x in core.COMMANDS if x.name == name][0], slots, c)
            self.assertIn("Rendering Main as ProRes 422", text)
            render.wait_for(render.jobs()[-1]["id"], 30)
            self.assertEqual(render.jobs()[-1]["state"], "done")
            self.assertIn("rendered", render.status_text())
            m = match("render status")
            self.assertEqual(m[0].name, "ae_render_status")
            self.assertIn("rendered", run_command(m[0], m[1], c))

    def test_status_when_idle_and_cancel_when_idle(self):
        c, _ = ctx()
        self.assertEqual(run_command(match("render status")[0], {}, c), "No renders yet.")
        self.assertEqual(run_command(match("cancel the render")[0], {}, c), "Nothing is rendering.")

    def test_open_the_render_folder(self):
        opened = []
        with mock.patch.object(render, "open_folder", lambda p=None, opener=None: opened.append(p) or str(p)):
            c, _ = ctx()
            self.assertIn("Opened", run_command(match("open the render folder")[0], {}, c))
        self.assertEqual(len(opened), 1)
        d = render.open_folder(self.dir / "AE Renders", opener=lambda p: opened.append(("opener", p)))
        self.assertTrue(Path(d).is_dir())
        self.assertEqual(opened[-1], ("opener", d))

    def test_media_encoder_route(self):
        c, call = ctx()
        text = run_command(match("send to media encoder")[0], {}, c)
        self.assertIn("Media Encoder", text)
        self.assertEqual(call.calls[0][0], "aeQueueInAME")
        r = run_tool("ae_render", {"comp": "Main", "template": "h264", "route": "ame"}, c)
        self.assertEqual(call.calls[1], ("aeQueueInAME", {"comp": "Main", "template": "Nimbus H264"}))
        self.assertEqual(r["queued"], 1)


class Tools(Base):
    def test_ae_render_tool_and_status(self):
        c, call = ctx()
        with mock.patch.object(render, "_aerender", lambda o=None: FAKE), mock.patch.object(render, "aerender_flags", lambda a: MFR), \
                mock.patch.object(render, "render_dir", lambda: self.dir):
            j = run_tool("ae_render", {"comp": "Main", "template": "png_seq", "wait": True}, c)
            self.assertEqual(j["state"], "done", j["error"])
            self.assertIn("rendered", j["summary"])
            self.assertEqual(call.calls[0], ("aeRenderPrepare", {"comp": "Main"}))
            s = run_tool("ae_render_status", {"job": j["id"]}, c)
            self.assertEqual(s["state"], "done")
            allr = run_tool("ae_render_status", {}, c)
            self.assertEqual(allr["jobs"][0]["id"], j["id"])
            with self.assertRaises(SkillError):
                run_tool("ae_render_status", {"job": "zzz"}, c)
            self.assertEqual(run_tool("ae_render_status", {"cancel": True}, c)["summary"], "Nothing to cancel")

    def test_registered_and_found(self):
        self.assertIn("ae_render", core.TOOLS)
        self.assertIn("ae_render_status", core.TOOLS)
        self.assertIn("ae_render", [t["name"] for t in core.find_tools("render this comp as prores with alpha")[:3]])
        self.assertIn("ae_render_status", [t["name"] for t in core.find_tools("cancel the render status")[:3]])


class Smoke(Base):
    """The laptop smoke checks, run here against the fake wire and the fake aerender."""

    def setUp(self):
        super().setUp()
        import importlib.util
        spec = importlib.util.spec_from_file_location("ae_render_smoke", Path(__file__).parent.parent / "tools" / "smoke_checks" / "ae_render.py")
        self.sm = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.sm)
        self.sm._aerender = lambda call: FAKE
        self.prep = dict(PREP, comps=[dict(PREP["comps"][0], name="Nimbus Smoke")])
        self.prep["comp"] = self.prep["comps"][0]

    def call(self, fn, args=None, timeout=30):
        if fn == "aeRenderPrepare":
            return self.prep
        raise AssertionError(fn)

    def test_shape(self):
        self.assertEqual(self.sm.APP, "ae")
        self.assertEqual(len(self.sm.CHECKS), 5)
        for name, fn, meta in self.sm.CHECKS:
            self.assertTrue(callable(fn) and "mutates" in meta and "needs" in meta, name)

    def test_templates_check(self):
        r = self.sm.template_list(self.call)
        self.assertIn("Best Settings present", r)
        self.assertIn("prores422->Nimbus ProRes 422", r)

    def test_render_check(self):
        with mock.patch.object(render, "aerender_flags", lambda a: MFR):
            r = self.sm.render_one_second(self.call)
        self.assertIsInstance(r, str, r)
        self.assertIn("wrote", r)

    def test_concurrent_check_restores_the_limit(self):
        before = render.MAX_PARALLEL
        with mock.patch.object(render, "aerender_flags", lambda a: MFR):
            r = self.sm.concurrent_renders(self.call)
        self.assertIn("('done', 'done')", r)
        self.assertEqual(render.MAX_PARALLEL, before)

    def test_skips_without_a_saved_project(self):
        def call(fn, args=None, timeout=30):
            raise RuntimeError("save the project first (File > Save)")
        self.assertEqual(self.sm.template_list(call)[0], "skip")
        self.assertEqual(self.sm.render_one_second(call)[0], "skip")


class NoDeleteNoDryRun(unittest.TestCase):
    def test_source_has_no_media_deletion_and_no_dry_run(self):
        src = Path(render.__file__).read_text(encoding="utf-8")
        for bad in ("os.remove", "unlink(", "rmtree", "dry_run", "dry-run", "NeedsApproval"):
            self.assertNotIn(bad, src)


if __name__ == "__main__":
    unittest.main()
