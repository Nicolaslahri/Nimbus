"""Export skill: preset picking, range and pre-export checks without Premiere, then handlers against FakePremiere."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402
from editing import export as ex  # noqa: E402
from editing.core import SkillError, match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402

PRESETS = [
    {"name": "YouTube 1080p Full HD", "path": "/p/yt1080.epr", "dir": "H.264"},
    {"name": "YouTube 2160p 4K Ultra HD", "path": "/p/yt4k.epr", "dir": "H.264"},
    {"name": "Match Source - High bitrate", "path": "/p/ms_high.epr", "dir": "H.264"},
    {"name": "Match Source - Medium bitrate", "path": "/p/ms_med.epr", "dir": "H.264"},
    {"name": "Match Source - Adaptive High Bitrate", "path": "/p/ms_adapt.epr", "dir": "H.264"},
    {"name": "Apple ProRes 422", "path": "/p/pr422.epr", "dir": "QuickTime"},
    {"name": "Apple ProRes 422 HQ", "path": "/p/pr422hq.epr", "dir": "QuickTime"},
    {"name": "Apple ProRes 422 LT", "path": "/p/pr422lt.epr", "dir": "QuickTime"},
    {"name": "Apple ProRes 422 Proxy", "path": "/p/pr422px.epr", "dir": "QuickTime"},
    {"name": "Apple ProRes 4444", "path": "/p/pr4444.epr", "dir": "QuickTime"},
    {"name": "Waveform Audio 44.1kHz 16-bit", "path": "/p/wav44.epr", "dir": "Waveform Audio"},
    {"name": "Waveform Audio 48kHz 24-bit", "path": "/p/wav48.epr", "dir": "Waveform Audio"},
    {"name": "MP3 128 kbps", "path": "/p/mp3_128.epr", "dir": "MP3"},
    {"name": "MP3 256 kbps High Quality", "path": "/p/mp3_256.epr", "dir": "MP3"},
]


def prep(**kw):
    d = {"sequence": {"name": "Edit", "id": "s1"}, "version": "25.0", "os": "win", "direct": True, "ame": True,
        "presets": PRESETS, "offline": []}
    d.update(kw)
    return d


def tl_ok(**kw):
    base = dict(video=[[("A", 0, 10), ("B", 10, 20)]], audio=[[("A", 0, 20)]], fps=25.0, playhead=3.0, name="Edit")
    base.update(kw)
    return make_timeline(**base)


class Pure(unittest.TestCase):
    def test_canon_preset(self):
        c = ex.canon_preset
        self.assertEqual(c("YouTube 4K"), "youtube_4k")
        self.assertEqual(c("youtube"), "youtube_1080")
        self.assertEqual(c("shorts"), "vertical")
        self.assertEqual(c("tiktok"), "vertical")
        self.assertEqual(c("prores master"), "prores_hq")
        self.assertEqual(c("prores 4444"), "prores_4444")
        self.assertEqual(c("prores 422"), "prores_422")
        self.assertEqual(c("wav"), "wav")
        self.assertEqual(c("audio only"), "wav")
        self.assertEqual(c("youtube_4k"), "youtube_4k")
        self.assertIsNone(c("my cool preset"))

    def test_pick_preset(self):
        self.assertEqual(ex.pick_preset("youtube_1080", PRESETS)["name"], "YouTube 1080p Full HD")
        self.assertEqual(ex.pick_preset("youtube_4k", PRESETS)["name"], "YouTube 2160p 4K Ultra HD")
        self.assertEqual(ex.pick_preset("vertical", PRESETS)["name"], "Match Source - High bitrate")
        self.assertEqual(ex.pick_preset("prores_hq", PRESETS)["name"], "Apple ProRes 422 HQ")
        self.assertEqual(ex.pick_preset("prores_422", PRESETS)["name"], "Apple ProRes 422")
        self.assertEqual(ex.pick_preset("prores_lt", PRESETS)["name"], "Apple ProRes 422 LT")
        self.assertEqual(ex.pick_preset("prores_4444", PRESETS)["name"], "Apple ProRes 4444")
        self.assertEqual(ex.pick_preset("wav", PRESETS)["name"], "Waveform Audio 48kHz 24-bit")
        self.assertEqual(ex.pick_preset("mp3", PRESETS)["name"], "MP3 256 kbps High Quality")
        self.assertEqual(ex.pick_preset("wav", PRESETS)["ext"], "wav")

    def test_fallback_to_match_source(self):
        only = [p for p in PRESETS if p["name"].startswith("Match Source")]
        got = ex.pick_preset("youtube_1080", only)
        self.assertEqual(got["name"], "Match Source - High bitrate")
        self.assertEqual(got["fallback_from"], "Match Source - High bitrate")
        self.assertIsNone(ex.pick_preset("prores_hq", only))

    def test_user_preset_wins(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(ex, "user_presets_dir", lambda: Path(d)):
            mine = {"name": "my_youtube_1080", "path": os.path.join(d, "my_youtube_1080.epr"), "dir": "Presets"}
            self.assertEqual(ex.pick_preset("youtube_1080", PRESETS + [mine])["path"], mine["path"])

    def test_resolve_preset(self):
        self.assertEqual(ex.resolve_preset("shorts", PRESETS)["key"], "vertical")
        self.assertEqual(ex.resolve_preset("prores master", PRESETS, flavor="4444")["key"], "prores_4444")
        self.assertEqual(ex.resolve_preset("proxy", PRESETS)["name"], "Apple ProRes 422 Proxy")
        self.assertEqual(ex.resolve_preset("proxy", PRESETS)["ext"], "mov")
        with self.assertRaises(SkillError):
            ex.resolve_preset("nonexistent thing", PRESETS)
        with self.assertRaises(SkillError):
            ex.resolve_preset("youtube_4k", [])

    def test_names(self):
        self.assertEqual(ex.safe_name('My: "cut"/v2?'), "My cutv2")
        self.assertEqual(ex.safe_name("  .. "), "Sequence")
        taken = {"/o/a.mp4", "/o/a (2).mp4"}
        self.assertEqual(ex.unique_path("/o", "a", "mp4", lambda p: p.replace("\\", "/") in taken), os.path.join("/o", "a (3).mp4"))

    def test_formatting(self):
        self.assertEqual(ex.fmt_dur(12), "12 s")
        self.assertEqual(ex.fmt_dur(72), "1m 12s")
        self.assertEqual(ex.fmt_dur(3725), "1h 02m")
        self.assertEqual(ex.fmt_size(142_000_000), "142.0 MB")
        self.assertEqual(ex.fmt_size(1_500_000_000), "1.5 GB")
        self.assertEqual(ex.frame_tag(83.2, 25.0), "00-01-23-05")

    def test_estimate_scales_with_frame_size(self):
        small = ex.estimate_bytes("prores_hq", 60, 1920, 1080)
        big = ex.estimate_bytes("prores_hq", 60, 3840, 2160)
        self.assertGreater(big, 3 * small)
        self.assertEqual(ex.estimate_bytes("youtube_1080", 8, 3840, 2160), 16_000_000)

    def test_range(self):
        tl = tl_ok()
        self.assertFalse(ex.marked(tl))
        self.assertEqual(ex.pick_range(tl), ("all", 0.0, 20.0))
        with self.assertRaises(SkillError):
            ex.pick_range(tl, "inout")
        tl["inPoint"], tl["outPoint"] = 4.0, 9.0
        self.assertTrue(ex.marked(tl))
        self.assertEqual(ex.pick_range(tl), ("inout", 4.0, 9.0))
        self.assertEqual(ex.pick_range(tl, "all"), ("all", 0.0, 20.0))
        tl["inPoint"], tl["outPoint"] = 0.0, 20.0
        self.assertFalse(ex.marked(tl))

    def test_video_gaps(self):
        tl = make_timeline(video=[[("A", 0, 5), ("B", 7, 10)], [("C", 9, 12)]], audio=[[("A", 0, 12)]], fps=25.0)
        self.assertEqual(ex.video_gaps(tl, 0, 12), [(5.0, 7.0)])
        self.assertEqual(ex.video_gaps(tl, 0, 14), [(5.0, 7.0), (12.0, 14.0)])
        self.assertEqual(ex.video_gaps(tl, 7, 10), [])
        tl["tracks"]["video"][1]["muted"] = True
        self.assertEqual(ex.video_gaps(tl, 0, 12), [(5.0, 7.0), (10.0, 12.0)])

    def _check(self, tl, key="youtube_1080", p=None, start=0.0, end=None, **kw):
        pr = ex.pick_preset(key, PRESETS)
        return ex.check(tl, p or prep(), pr, start, tl["seconds"] if end is None else end, "/o",
                        exists=kw.pop("exists", lambda path: True), **kw)

    def test_check_clean(self):
        self.assertEqual(self._check(tl_ok()), ([], []))

    def test_check_empty(self):
        b, _ = self._check(make_timeline(video=[[]], audio=[[]]), end=0)
        self.assertIn("empty", b[0])
        b, _ = self._check(tl_ok(), start=30, end=40)
        self.assertTrue(b)

    def test_check_disabled_clips_count_as_empty(self):
        tl = make_timeline(video=[[{"name": "A", "start": 0, "end": 5, "enabled": False}]], audio=[[]])
        b, _ = self._check(tl)
        self.assertIn("empty", b[0])

    def test_check_offline(self):
        b, _ = self._check(tl_ok(), p=prep(offline=[{"name": "Interview.mov", "path": "D:/gone.mov"}]))
        self.assertIn("Interview.mov", b[0])
        # a file that vanished from disk is caught too
        b, _ = self._check(tl_ok(), exists=lambda path: not path.endswith("B.mp4"))
        self.assertIn("B", b[0])

    def test_check_gaps_and_silence(self):
        tl = make_timeline(video=[[("A", 0, 5), ("B", 7, 10)]], audio=[[]], fps=25.0)
        b, w = self._check(tl)
        self.assertEqual(b, [])
        self.assertTrue(any("gap" in x for x in w))
        self.assertTrue(any("silent" in x for x in w))

    def test_check_vertical_on_horizontal_sequence_warns_not_blocks(self):
        b, w = self._check(tl_ok(), key="vertical")
        self.assertEqual(b, [])
        self.assertTrue(any("9x16 copy" in x for x in w), w)
        b, w = self._check(tl_ok(width=1080, height=1920), key="vertical")
        self.assertEqual((b, w), ([], []))

    def test_check_shorts_length_and_horizontal_youtube(self):
        tl = tl_ok(width=1080, height=1920)
        tl["tracks"]["video"][0]["clips"][1]["end"] = 400.0
        _, w = self._check(tl, key="vertical", end=400.0)
        self.assertTrue(any("3 minutes" in x for x in w))
        _, w = self._check(tl_ok(width=1080, height=1920))
        self.assertTrue(any("letterbox" in x for x in w))

    def test_check_audio_only(self):
        tl = make_timeline(video=[[]], audio=[[("M", 0, 10)]], fps=25.0)
        self.assertEqual(self._check(tl, key="wav"), ([], []))
        b, _ = self._check(make_timeline(video=[[("A", 0, 5)]], audio=[[]]), key="wav")
        self.assertIn("no audio", b[0])

    def test_check_disk_space(self):
        b, _ = self._check(tl_ok(), free=1_000_000, est=500_000_000)
        self.assertIn("disk space", b[0])
        b, _ = self._check(tl_ok(), free=10_000_000_000, est=500_000_000)
        self.assertEqual(b, [])

    def test_classify(self):
        job = {"mode": "ame"}
        self.assertEqual(ex.classify(job, None), "queued")
        self.assertEqual(ex.classify(job, (100, 1.0)), "rendering")
        self.assertEqual(ex.classify(job, (100, 60.0)), "done")
        job2 = {"mode": "ame", "last_size": 50}
        self.assertEqual(ex.classify(job2, (100, 60.0)), "rendering")     # still growing
        self.assertEqual(ex.classify({"mode": "direct", "state": "running"}, (5, 1)), "rendering")
        self.assertEqual(ex.classify({"mode": "direct", "state": "done"}, (5, 1)), "done")


def fake(tl=None, pre=None, **kw):
    f = FakePremiere(tl or tl_ok())
    f.on("nimbusExportPrepare", pre or prep())
    f.on("nimbusExportRun", kw.get("run") or (lambda a: {"status": "export_complete", "outputPath": json.loads(a["specJson"])["outputPath"],
                                                          "bytes": 142_000_000, "seconds": 1.0, "verified": True}))
    f.on("nimbusExportFrame", kw.get("frame") or (lambda a: {"outputPath": json.loads(a["specJson"])["outputPath"], "bytes": 90_000,
                                                              "verified": True, "format": json.loads(a["specJson"])["format"]}))
    f.on("nimbusDeliverableSequence", kw.get("copy") or (lambda a: {"id": "S-9x16", "name": a["name"], "width": a["width"], "height": a["height"],
                                                                      "method": "fill", "scaled": 2, "failed": [], "problems": [], "verified": True}))
    f.on("nimbusDeliverableEpr", lambda a: {"outputPath": a["outputPath"], "rewritten": ["width", "height"], "verified": True})
    return f


class Handlers(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.patches = [mock.patch.object(ex, "out_root", lambda: root / "Exports"),
                        mock.patch.object(ex, "frames_root", lambda: root / "Frames"),
                        mock.patch.object(ex, "user_presets_dir", lambda: root / "Presets"),
                        mock.patch.object(ex, "POLL_SECONDS", 0.01),
                        mock.patch.object(ex, "_exists", lambda p: os.path.exists(p) or p.startswith("/media/")),
                        mock.patch.object(ex, "_free_bytes", lambda f: 10**12)]
        for p in self.patches:
            p.start()
        ex.JOBS.clear()
        self.root = root

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def run_text(self, text, f, **kw):
        cmd, slots = match(text)
        return run_command(cmd, slots, f.context(**kw))

    def test_youtube_1080_two_round_trips(self):
        f = fake()
        msg = self.run_text("export for youtube", f)
        self.assertIn("Exported Edit - YouTube 1080p.mp4", msg)
        self.assertIn("142.0 MB", msg)
        self.assertIn("20 s", msg)
        spec = json.loads(f.called("nimbusExportRun")[0]["specJson"])
        self.assertEqual(spec["mode"], "direct")
        self.assertEqual(spec["presetPath"], "/p/yt1080.epr")
        self.assertEqual(spec["range"], "all")
        self.assertTrue(spec["outputPath"].startswith(str(self.root / "Exports")))
        # one batch (timeline + prepare) and one export call: two bridge round trips
        self.assertEqual(len([c for c in f.calls if c[0] in ("nimbusBatch", "nimbusExportRun")]), 2)

    def test_4k_and_prores_and_audio(self):
        for text, preset_path, ext in (("export youtube 4k", "/p/yt4k.epr", ".mp4"), ("export prores master", "/p/pr422hq.epr", ".mov"),
                                      ("export as prores 4444", "/p/pr4444.epr", ".mov"), ("export as wav", "/p/wav48.epr", ".wav"),
                                      ("export mp3", "/p/mp3_256.epr", ".mp3")):
            f = fake()
            self.run_text(text, f)
            spec = json.loads(f.called("nimbusExportRun")[0]["specJson"])
            self.assertEqual(spec["presetPath"], preset_path, text)
            self.assertTrue(spec["outputPath"].endswith(ext), text)

    def test_vertical_on_horizontal_sequence_makes_a_copy_not_a_block(self):
        f = fake()
        msg = self.run_text("export for shorts", f)
        self.assertIn("Edit 9x16", msg)
        copy = f.called("nimbusDeliverableSequence")[0]
        self.assertEqual((copy["width"], copy["height"], copy["ratio"], copy["name"]), (1080, 1920, "9:16", "Edit 9x16"))
        spec = json.loads(f.called("nimbusExportRun")[0]["specJson"])
        self.assertEqual(spec["sequenceID"], "S-9x16")
        self.assertTrue(spec["presetPath"].endswith("nimbus_shorts_1080x1920.epr"))
        f = fake(tl_ok(width=1080, height=1920))
        msg = self.run_text("export for reels", f)
        self.assertIn("Vertical 9x16", msg)
        self.assertEqual(json.loads(f.called("nimbusExportRun")[0]["specJson"])["presetPath"], "/p/ms_high.epr")

    def test_force_overrides_blocker_and_says_so(self):
        f = fake(pre=prep(offline=[{"name": "Cam A.mov", "path": "E:/x.mov"}]))
        msg = ex.run_export(f.context(), "youtube_1080", force=True)
        self.assertIn("forced past", msg)
        self.assertTrue(f.called("nimbusExportRun"))

    def test_offline_media_blocks(self):
        f = fake(pre=prep(offline=[{"name": "Cam A.mov", "path": "E:/x.mov"}]))
        with self.assertRaises(SkillError) as e:
            self.run_text("export for youtube", f)
        self.assertIn("Cam A.mov", str(e.exception))
        self.assertEqual(f.called("nimbusExportRun"), [])

    def test_empty_sequence_blocks(self):
        f = fake(make_timeline(video=[[]], audio=[[]]))
        with self.assertRaises(SkillError) as e:
            self.run_text("export", f)
        self.assertIn("empty", str(e.exception))

    def test_in_out_range(self):
        tl = tl_ok()
        tl["inPoint"], tl["outPoint"] = 4.0, 9.0
        f = fake(tl)
        msg = self.run_text("export youtube 4k in to out", f)
        self.assertIn("(in-out)", msg)
        self.assertIn("5 s", msg)
        self.assertEqual(json.loads(f.called("nimbusExportRun")[0]["specJson"])["range"], "inout")
        # unmarked range with an explicit in-to-out request is refused, not silently widened
        with self.assertRaises(SkillError):
            self.run_text("export in to out", fake())
        # marked range is used by default
        f = fake(tl)
        self.run_text("export", f)
        self.assertEqual(json.loads(f.called("nimbusExportRun")[0]["specJson"])["range"], "inout")

    def test_never_overwrites(self):
        f = fake()
        out = self.root / "Exports"
        out.mkdir(parents=True)
        (out / "Edit - YouTube 1080p.mp4").write_bytes(b"x")
        msg = self.run_text("export for youtube", f)
        self.assertIn("Edit - YouTube 1080p (2).mp4", msg)

    def test_media_encoder_queue(self):
        f = fake(run=lambda a: {"status": "queued_in_ame", "jobID": "J42", "outputPath": json.loads(a["specJson"])["outputPath"]})
        msg = self.run_text("export for youtube via media encoder", f)
        self.assertIn("Queued", msg)
        self.assertIn("J42", msg)
        self.assertEqual(json.loads(f.called("nimbusExportRun")[0]["specJson"])["mode"], "ame")
        self.assertEqual(ex.JOBS[-1]["state"], "queued")
        f = fake(run=lambda a: {"status": "queued_in_ame", "jobID": "J1"})
        self.assertIn("Queued", self.run_text("queue this in media encoder", f))

    def test_ame_status_flow(self):
        f = fake(run=lambda a: {"status": "queued_in_ame", "jobID": "J1"})
        self.run_text("export for youtube via media encoder", f)
        with mock.patch.object(ex, "_stat", lambda p: None):
            self.assertIn("queued", ex.run_status())
        with mock.patch.object(ex, "_stat", lambda p: (40_000_000, 1.0)):
            self.assertIn("rendering", ex.run_status())
        with mock.patch.object(ex, "_stat", lambda p: (160_000_000, 60.0)):
            self.assertIn("rendering", ex.run_status())      # still growing since the last look
            self.assertIn("is done", ex.run_status())        # same size, untouched for a minute

    def test_ame_wait_for_finish(self):
        f = fake(run=lambda a: {"status": "queued_in_ame", "jobID": "J1"})
        seq = iter([None, (10_000_000, 1.0), (50_000_000, 30.0), (50_000_000, 31.0), (50_000_000, 32.0)])
        last = [None]

        def stat(p):
            try:
                last[0] = next(seq)
            except StopIteration:
                pass
            return last[0]
        with mock.patch.object(ex, "_stat", stat), mock.patch.object(ex.time, "sleep", lambda s: None):
            msg = ex.run_export(f.context(), "youtube_1080", mode="ame", wait=True)
        self.assertIn("finished", msg)
        self.assertIn("50.0 MB", msg)

    def test_direct_export_reports_progress(self):
        import threading
        gate = threading.Event()

        def slow(a):
            gate.wait(2)
            return {"status": "export_complete", "outputPath": json.loads(a["specJson"])["outputPath"], "bytes": 9_000_000, "verified": True}
        notes = []
        f = fake(run=slow)
        timer = threading.Timer(0.15, gate.set)
        timer.start()
        with mock.patch.object(ex, "_stat", lambda p: (4_000_000, 1.0)):
            msg = ex.run_export(f.context(progress=notes.append), "youtube_1080")
        self.assertIn("Exported", msg)
        self.assertTrue(any("4.0 MB written" in n for n in notes), notes)

    def test_direct_failure_is_reported(self):
        def boom(a):
            raise SkillError("Premiere refused the export: codec missing")
        f = fake(run=boom)
        with self.assertRaises(SkillError) as e:
            self.run_text("export for youtube", f)
        self.assertIn("codec missing", str(e.exception))
        self.assertEqual(ex.JOBS[-1]["state"], "failed")
        self.assertIn("failed", ex.run_status())

    def test_unverified_export_is_not_claimed(self):
        f = fake(run=lambda a: {"status": "export_complete", "bytes": 0, "verified": False})
        with self.assertRaises(SkillError):
            self.run_text("export for youtube", f)

    def test_no_scripted_export(self):
        f = fake(pre=prep(direct=False, ame=False))
        with self.assertRaises(SkillError):
            self.run_text("export for youtube", f)

    def test_ame_unavailable(self):
        f = fake(pre=prep(ame=False))
        with self.assertRaises(SkillError):
            ex.run_export(f.context(), "youtube_1080", mode="ame")

    def test_frame_grab(self):
        f = fake()
        msg = self.run_text("grab a frame", f)
        self.assertIn("Saved frame at 3.00 s", msg)
        self.assertIn("frame 00-00-03-00.png", msg)
        spec = json.loads(f.called("nimbusExportFrame")[0]["specJson"])
        self.assertEqual(spec["format"], "png")
        self.assertIsNone(spec["seconds"])
        f = fake()
        msg = self.run_text("export frame as jpg", f)
        self.assertTrue(json.loads(f.called("nimbusExportFrame")[0]["specJson"])["outputPath"].endswith(".jpg"))
        f = fake()
        msg = self.run_text("grab a still frame at 12 seconds", f)
        self.assertEqual(json.loads(f.called("nimbusExportFrame")[0]["specJson"])["seconds"], 12.0)

    def test_frame_out_of_range_and_black(self):
        f = fake()
        with self.assertRaises(SkillError):
            ex.run_frame(f.context(), seconds=99)
        f = fake(make_timeline(video=[[("A", 0, 5), ("B", 8, 10)]], audio=[[]], fps=25.0, playhead=6.0))
        self.assertIn("black frame", ex.run_frame(f.context()))

    def test_frame_unverified(self):
        f = fake(frame=lambda a: {"verified": False})
        with self.assertRaises(SkillError):
            ex.run_frame(f.context())

    def test_check_command_does_not_export(self):
        f = fake()
        msg = self.run_text("run the export check", f)
        self.assertIn("ready to export", msg)
        self.assertEqual(f.called("nimbusExportRun"), [])
        f = fake(pre=prep(offline=[{"name": "X.mov"}]))
        self.assertIn("NOT ready", self.run_text("run the export check", f))

    def test_presets_listing(self):
        f = fake()
        msg = self.run_text("list export presets", f)
        self.assertIn("YouTube 1080p: YouTube 1080p Full HD", msg)
        self.assertIn("WAV audio: Waveform Audio 48kHz 24-bit", msg)
        self.assertIn("MP3 128 kbps", run_tool("export_presets", {"query": "mp3"}, f.context()))

    def test_status_without_jobs(self):
        self.assertIn("No exports", ex.run_status())

    def test_tools_registered_and_run(self):
        for n in ("export_sequence", "export_check", "export_frame", "export_status", "export_presets"):
            self.assertIn(n, editing.TOOLS)
        f = fake()
        msg = run_tool("export_sequence", {"preset": "youtube 4k", "scope": "all", "filename": "Final cut", "folder": str(self.root / "x"),
                                           "force": "false", "bogus": 1}, f.context())
        self.assertIn("Final cut.mp4", msg)
        spec = json.loads(f.called("nimbusExportRun")[0]["specJson"])
        self.assertEqual(spec["presetPath"], "/p/yt4k.epr")
        self.assertTrue(spec["outputPath"].startswith(str(self.root / "x")))
        self.assertIn("Saved frame", run_tool("export_frame", {"format": "jpg", "seconds": 5}, fake().context()))


class Routing(unittest.TestCase):
    def test_phrases_route(self):
        want = {"export for youtube": "export_youtube", "export youtube 4k": "export_youtube", "export this in 4k": "export_youtube",
                "export for shorts": "export_vertical", "export for tiktok": "export_vertical", "export vertical": "export_vertical",
                "export prores master": "export_prores", "export a master": "export_prores", "export as wav": "export_audio",
                "export audio only": "export_audio", "grab a frame": "export_frame", "save a still": "export_frame",
                "queue this in media encoder": "export_queue", "export status": "export_status", "is the export done": "export_status",
                "export": "export_default", "please export this": "export_default", "run the export check": "export_check",
                "export youtube 4k in to out": "export_youtube", "export for reels via media encoder": "export_vertical"}
        for text, name in want.items():
            got = match(text)
            self.assertIsNotNone(got, text)
            self.assertEqual(got[0].name, name, text)

    def test_slots(self):
        _, s = match("export youtube 4k in to out via media encoder")
        self.assertTrue(s["inout"] and s["ame"] and s["res"] == "4k")
        _, s = match("render prores 4444")
        self.assertIn("4444", s["flavor"])
        _, s = match("export as mp3")
        self.assertEqual(s["fmt"], "mp3")

    def test_does_not_steal_other_phrases(self):
        for text in ("export captions", "export the markers", "export as xml", "cut here"):
            got = match(text)
            self.assertTrue(got is None or not got[0].name.startswith("export_"), text)


if __name__ == "__main__":
    unittest.main()
