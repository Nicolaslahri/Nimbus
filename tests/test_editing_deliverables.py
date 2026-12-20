"""Batch deliverables: plan builder (jobs, names, collision suffix), .epr rewrite on a fixture, queue-all-start-once,
sequence copies, direct fallback, commands. Handlers run against FakePremiere with recorded-shape answers."""
import datetime
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402
from editing import deliverables as dl  # noqa: E402
from editing import export as ex  # noqa: E402
from editing import platforms as pf  # noqa: E402
from editing.core import SkillError, match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402

TODAY = datetime.date(2026, 12, 20)
PRESETS = [
    {"name": "YouTube 1080p Full HD", "path": "/p/yt1080.epr", "dir": "H.264"},
    {"name": "Match Source - High bitrate", "path": "/p/ms_high.epr", "dir": "H.264"},
    {"name": "Match Source - Adaptive High Bitrate", "path": "/p/ms_adapt.epr", "dir": "H.264"},
    {"name": "Waveform Audio 48kHz 24-bit", "path": "/p/wav48.epr", "dir": "Waveform Audio"},
    {"name": "Waveform Audio 44.1kHz 16-bit", "path": "/p/wav44.epr", "dir": "Waveform Audio"},
]
EPR_A = ('<PremiereData><ExporterParam><ParamIdentifier>ADBEVideoWidth</ParamIdentifier><ParamValue>1920</ParamValue></ExporterParam>'
         '<ExporterParam><ParamIdentifier>ADBEVideoHeight</ParamIdentifier><ParamValue>1080</ParamValue></ExporterParam>'
         '<ExporterParam><ParamIdentifier>ADBEVideoTargetBitrate</ParamIdentifier><ParamValue>16000000</ParamValue></ExporterParam>'
         '<ExporterParam><ParamIdentifier>ADBEVideoMaxBitrate</ParamIdentifier><ParamValue>20000000</ParamValue></ExporterParam>'
         '<ExporterParam><ParamIdentifier>Other</ParamIdentifier><ParamValue>1920</ParamValue></ExporterParam></PremiereData>')
EPR_B = "<P><ADBEVideoWidth>1920</ADBEVideoWidth><ADBEVideoHeight>1080</ADBEVideoHeight></P>"


def prep(**kw):
    d = {"sequence": {"name": "Edit", "id": "S1"}, "project": "Shoot", "sequenceNames": ["Edit"], "version": "26.1", "os": "win",
         "direct": True, "ame": True, "presets": PRESETS, "offline": []}
    d.update(kw)
    return d


def tl_ok(**kw):
    base = dict(video=[[("A", 0, 10), ("B", 10, 20)]], audio=[[("A", 0, 20)]], fps=25.0, name="Edit")
    base.update(kw)
    tl = make_timeline(**base)
    tl["id"] = "S1"
    return tl


CFG = dict(dl.DEFAULT_CONFIG)


class Epr(unittest.TestCase):
    def test_rewrite_param_form(self):
        out, done = dl.rewrite_epr(EPR_A, 1080, 1920, 1.0)
        self.assertEqual(done, ["width", "height", "ADBEVideoTargetBitrate", "ADBEVideoMaxBitrate"])
        self.assertIn("<ParamIdentifier>ADBEVideoWidth</ParamIdentifier><ParamValue>1080</ParamValue>", out)
        self.assertIn("<ParamIdentifier>ADBEVideoHeight</ParamIdentifier><ParamValue>1920</ParamValue>", out)
        # the unrelated "Other" parameter that also said 1920 is untouched
        self.assertIn("<ParamIdentifier>Other</ParamIdentifier><ParamValue>1920</ParamValue>", out)

    def test_rewrite_element_form(self):
        out, done = dl.rewrite_epr(EPR_B, 1080, 1350)
        self.assertEqual(out, "<P><ADBEVideoWidth>1080</ADBEVideoWidth><ADBEVideoHeight>1350</ADBEVideoHeight></P>")
        self.assertEqual(done, ["width", "height"])

    def test_bitrate_scales_with_pixels(self):
        k = dl.bitrate_scale_for(EPR_A, 1080, 1080)
        self.assertAlmostEqual(k, 0.5625)
        out, _ = dl.rewrite_epr(EPR_A, 1080, 1080, k)
        self.assertIn("<ParamValue>9000000</ParamValue>", out)
        self.assertIn("<ParamValue>11250000</ParamValue>", out)
        # a Match Source template keeps no size: 1920x1080 is assumed
        self.assertAlmostEqual(dl.bitrate_scale_for("<x/>", 1920, 1080), 1.0)
        self.assertEqual(dl.bitrate_scale_for("<x/>", 100, 100), 0.5)           # clamped

    def test_epr_size(self):
        self.assertEqual(dl.epr_size(EPR_A), (1920, 1080))
        self.assertIsNone(dl.epr_size("<x/>"))

    def test_no_width_field_raises(self):
        with self.assertRaises(SkillError):
            dl.rewrite_epr("<P><Other>1</Other></P>", 1080, 1920)
        with self.assertRaises(SkillError):
            dl.rewrite_epr("<P><ADBEVideoWidth>1</ADBEVideoWidth></P>", 1080, 1920)


class Names(unittest.TestCase):
    def test_template(self):
        f = {"project": "Shoot", "sequence": "Edit v2", "ratio": "9x16", "date": "2026-12-20"}
        self.assertEqual(dl.build_stem("{project}_{sequence}_{ratio}_{date}", f), "Shoot_Edit v2_9x16_2026-12-20")
        self.assertEqual(dl.build_stem("{sequence}-{nonsense}-{ratio}", f), "Edit v2--9x16")
        self.assertEqual(dl.build_stem("{project}_{sequence}", {"project": "", "sequence": "Edit"}), "Edit")
        self.assertEqual(dl.build_stem("{project}", {"project": 'a:b/c?'}), "abc")

    def test_collision_suffix(self):
        taken = set()
        exists = {os.path.join("/o", "a.mp4").lower()}
        self.assertEqual(dl.unique_stem("/o", "a", "mp4", taken, lambda p: p.lower() in exists)[0], "a_v2")
        self.assertEqual(dl.unique_stem("/o", "a", "mp4", taken, lambda p: p.lower() in exists)[0], "a_v3")   # taken in this batch
        self.assertEqual(dl.unique_stem("/o", "b", "mp4", taken, lambda p: False)[0], "b")
        self.assertEqual(dl.unique_stem("/o", "a", "wav", taken, lambda p: False)[0], "a")                      # other extension is free


class Targets(unittest.TestCase):
    def test_merge_same_size(self):
        t = dl.make_targets(["youtube", "reels", "shorts", "tiktok", "square"])
        self.assertEqual([x["keys"] for x in t], [["youtube"], ["reels", "shorts", "tiktok"], ["square"]])
        self.assertEqual(t[1]["label"], "Instagram Reels + YouTube Shorts + TikTok")
        self.assertEqual(t[1]["tag"], "reels-shorts-tiktok")

    def test_audio_target(self):
        t = dl.make_targets(["audio", "youtube", "audio"])
        self.assertEqual([x["kind"] for x in t], ["audio", "video"])
        self.assertEqual(t[0]["ext"], "wav")

    def test_unknown(self):
        with self.assertRaises(SkillError):
            dl.make_targets(["myspace"])


class Plan(unittest.TestCase):
    def plan(self, keys, tl=None, pre=None, exists=None, make_epr=None, folder="/o", cfg=None, start=0.0, end=None):
        tl = tl or tl_ok()
        return dl.plan_jobs(tl, pre or prep(), dl.make_targets(keys), cfg or CFG, folder, start, tl["seconds"] if end is None else end, "all",
                            today=TODAY, exists=exists or (lambda p: False), make_epr=make_epr)

    def test_jobs_names_and_copies(self):
        jobs = self.plan(["youtube", "reels", "shorts", "square", "portrait45", "audio"])
        self.assertEqual(len(jobs), 5)                           # reels + shorts merged
        names = [os.path.basename(j["path"]) for j in jobs]
        self.assertEqual(names, ["Shoot_Edit_16x9_2026-12-20.mp4", "Shoot_Edit_9x16_2026-12-20.mp4", "Shoot_Edit_1x1_2026-12-20.mp4",
                                 "Shoot_Edit_4x5_2026-12-20.mp4", "Shoot_Edit_audio_2026-12-20.wav"])
        self.assertEqual([j["need_copy"] for j in jobs], [False, True, True, True, False])
        self.assertEqual([j["newSequence"] for j in jobs], [None, "Edit 9x16", "Edit 1x1", "Edit 4x5", None])
        self.assertEqual((jobs[1]["width"], jobs[1]["height"], jobs[1]["ratio"]), (1080, 1920, "9:16"))
        self.assertEqual(jobs[4]["preset"]["name"], "Waveform Audio 48kHz 24-bit")

    def test_vertical_sequence_needs_copy_only_for_horizontal(self):
        jobs = self.plan(["shorts", "youtube"], tl=tl_ok(width=1080, height=1920))
        self.assertEqual([j["need_copy"] for j in jobs], [False, True])
        self.assertEqual(jobs[1]["newSequence"], "Edit 16x9")

    def test_4k_sequence_same_shape_is_no_copy(self):
        jobs = self.plan(["youtube"], tl=tl_ok(width=3840, height=2160))
        self.assertFalse(jobs[0]["need_copy"])

    def test_copy_names_do_not_clash_with_existing_sequences(self):
        jobs = self.plan(["shorts"], pre=prep(sequenceNames=["Edit", "Edit 9x16"]))
        self.assertEqual(jobs[0]["newSequence"], "Edit 9x16 2")

    def test_collision_suffix_on_disk_and_in_batch(self):
        taken_on_disk = {os.path.join("/o", "Shoot_Edit_9x16_2026-12-20.mp4")}
        jobs = self.plan(["shorts", "youtube"], exists=lambda p: p in taken_on_disk)
        self.assertEqual(os.path.basename(jobs[0]["path"]), "Shoot_Edit_9x16_2026-12-20_v2.mp4")
        self.assertEqual(os.path.basename(jobs[1]["path"]), "Shoot_Edit_16x9_2026-12-20.mp4")

    def test_custom_template(self):
        jobs = self.plan(["shorts"], cfg=dict(CFG, template="{platform}-{width}x{height}"))
        self.assertEqual(os.path.basename(jobs[0]["path"]), "shorts-1080x1920.mp4")

    def test_user_override_wins_then_generated_then_installed(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(ex, "user_presets_dir", lambda: Path(d)):
            mine = {"name": "shorts_hq", "path": os.path.join(d, "shorts_hq.epr"), "dir": "Presets"}
            gen = {"name": "nimbus_shorts_1080x1920", "path": os.path.join(d, "nimbus_shorts_1080x1920.epr"), "dir": "Presets"}
            jobs = self.plan(["shorts"], pre=prep(presets=PRESETS + [mine, gen]), make_epr=lambda *a: "/never")
            self.assertEqual(jobs[0]["preset"]["path"], mine["path"])
            self.assertEqual(jobs[0]["preset"]["source"], "yours")
            # a file Nimbus generated is not "yours"
            jobs = self.plan(["shorts"], pre=prep(presets=PRESETS + [gen]), make_epr=lambda t, w, h, k: f"/gen/{k}_{w}x{h}.epr")
            self.assertEqual(jobs[0]["preset"]["source"], "generated")
            self.assertEqual(jobs[0]["preset"]["path"], "/gen/shorts_1080x1920.epr")

    def test_generation_failure_falls_back_with_a_note(self):
        def boom(*a):
            raise SkillError("no fields")
        jobs = self.plan(["square"], make_epr=boom)
        self.assertEqual(jobs[0]["preset"]["source"], "installed")
        self.assertTrue(any("could not make a 1080x1080 preset" in w for w in jobs[0]["warnings"]))
        self.assertTrue(any("unverified" in w for w in jobs[0]["warnings"]))

    def test_installed_preset_at_other_size_is_flagged(self):
        jobs = self.plan(["youtube"], tl=tl_ok(width=3840, height=2160), make_epr=None)
        self.assertTrue(any("3840x2160" in w for w in jobs[0]["warnings"]))

    def test_no_preset_at_all(self):
        with self.assertRaises(SkillError):
            self.plan(["shorts"], pre=prep(presets=[]))

    def test_length_preflight(self):
        tl = tl_ok()
        jobs = self.plan(["shorts", "youtube"], tl=tl, end=400.0)
        self.assertTrue(any("allows 3m 00s" in w for w in jobs[0]["warnings"]), jobs[0]["warnings"])
        self.assertFalse(any("allows" in w for w in jobs[1]["warnings"]))
        jobs = self.plan(["reels", "tiktok", "story"], end=400.0)
        self.assertEqual(len([w for w in jobs[0]["warnings"] if "allows" in w]), 2)    # reels and story, not tiktok (10 min)

    def test_estimates(self):
        jobs = self.plan(["youtube", "audio"], end=60.0)
        self.assertEqual(jobs[0]["est"], 16_000_000 // 8 * 60)
        self.assertEqual(jobs[1]["est"], ex.estimate_bytes("wav", 60.0))


def fake(tl=None, pre=None, **kw):
    f = FakePremiere(tl or tl_ok())
    f.on("nimbusExportPrepare", pre or prep())
    n = {"i": 0}

    def copy(a):
        n["i"] += 1
        if kw.get("copy_fail"):
            raise SkillError("Could not set the copy to 1080x1920")
        w, h = (a["width"], a["height"]) if not kw.get("copy_wrong") else (1920, 1080)
        return {"id": f"S-copy{n['i']}", "name": a["name"], "width": w, "height": h, "method": "fill" if a["mode"] != "auto" else "auto",
                "scaled": 2, "failed": kw.get("clip_failed", []), "problems": kw.get("problems", []), "verified": True}
    f.on("nimbusDeliverableSequence", copy)
    f.on("nimbusDeliverableEpr", lambda a: {"outputPath": a["outputPath"], "rewritten": ["width", "height"], "verified": True})

    def batch(a):
        spec = json.loads(a["specJson"])
        queued = [{"index": i, "jobID": f"J{i + 1}", "outputPath": j["outputPath"]} for i, j in enumerate(spec["jobs"]) if i not in kw.get("reject", ())]
        failed = [{"index": i, "error": "Media Encoder did not accept the job"} for i in kw.get("reject", ())]
        return {"queued": queued, "failed": failed, "started": kw.get("started", True), "startStatus": 0}
    f.on("nimbusExportBatch", batch)
    f.on("nimbusExportRun", kw.get("run") or (lambda a: {"status": "export_complete", "outputPath": json.loads(a["specJson"])["outputPath"],
                                                          "bytes": 50_000_000, "seconds": 1.0, "verified": True}))
    return f


class Run(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.root = root
        self.patches = [mock.patch.object(ex, "out_root", lambda: root / "Exports"),
                        mock.patch.object(ex, "user_presets_dir", lambda: root / "Presets"),
                        mock.patch.object(ex, "POLL_SECONDS", 0.01),
                        mock.patch.object(ex, "_exists", lambda p: os.path.exists(p) or p.startswith("/media/")),
                        mock.patch.object(ex, "_free_bytes", lambda f: 10**12),
                        mock.patch.object(dl, "config_path", lambda: root / "deliverables.json")]
        for p in self.patches:
            p.start()
        ex.JOBS.clear()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def run_text(self, text, f):
        cmd, slots = match(text)
        return run_command(cmd, slots, f.context())

    def test_one_batch_call_queues_everything_start_once(self):
        f = fake()
        msg = dl.run_deliverables(f.context(), ["youtube", "reels", "shorts"], today=TODAY)
        self.assertEqual(len(f.called("nimbusExportBatch")), 1)                    # one call: the host starts the batch once
        spec = json.loads(f.called("nimbusExportBatch")[0]["specJson"])
        self.assertTrue(spec["startBatch"])
        self.assertEqual(len(spec["jobs"]), 2)                                      # reels + shorts share a file
        self.assertEqual(f.called("nimbusExportRun"), [])
        self.assertEqual([j["sequenceID"] for j in spec["jobs"]], ["S1", "S-copy1"])
        self.assertTrue(spec["jobs"][0]["outputPath"].endswith("Shoot_Edit_16x9_2026-12-20.mp4"))
        self.assertTrue(spec["jobs"][1]["outputPath"].endswith("Shoot_Edit_9x16_2026-12-20.mp4"))
        self.assertTrue(spec["jobs"][1]["presetPath"].endswith("nimbus_reels_shorts_1080x1920.epr"))
        self.assertIn("Queued 2 files", msg)
        self.assertIn("Edit 9x16", msg)
        self.assertEqual([j["state"] for j in ex.JOBS], ["queued", "queued"])
        self.assertIn("queued", ex.run_status())

    def test_copy_made_inside_one_group_with_right_arguments(self):
        f = fake()
        dl.run_deliverables(f.context(), ["youtube", "shorts", "square"], reframe="fill", today=TODAY)
        copies = f.called("nimbusDeliverableSequence")
        self.assertEqual(len(copies), 2)
        self.assertEqual((copies[0]["ratio"], copies[0]["mode"], copies[0]["name"], copies[0]["width"], copies[0]["height"]),
                         ("9:16", "fill", "Edit 9x16", 1080, 1920))
        self.assertEqual((copies[1]["ratio"], copies[1]["name"], copies[1]["width"], copies[1]["height"]), ("1:1", "Edit 1x1", 1080, 1080))
        self.assertEqual(copies[0]["sequenceID"], "S1")
        # undo history: one entry "Export deliverables" with the 2 changes
        label, steps, _ = editing.HISTORY.items[-1]
        self.assertEqual((label, steps), ("Export deliverables", 2))

    def test_inout_range_is_copied_onto_the_copy(self):
        tl = tl_ok()
        tl["inPoint"], tl["outPoint"] = 4.0, 9.0
        f = fake(tl)
        dl.run_deliverables(f.context(), ["shorts"], today=TODAY)
        c = f.called("nimbusDeliverableSequence")[0]
        self.assertEqual((c["inSeconds"], c["outSeconds"]), (4.0, 9.0))
        r = f.called("nimbusExportRun") or f.called("nimbusExportBatch")
        self.assertIn('"inout"', r[0]["specJson"])

    def test_generated_epr_is_written_from_a_readable_template(self):
        tpl = self.root / "ms_high.epr"
        tpl.write_text(EPR_A, encoding="utf-8")
        pre = prep(presets=[{"name": "Match Source - High bitrate", "path": str(tpl), "dir": "H.264"}] + PRESETS[3:])
        f = fake(pre=pre)
        dl.run_deliverables(f.context(), ["square", "youtube"], today=TODAY)
        out = self.root / "Presets" / "nimbus_square_1080x1080.epr"
        self.assertTrue(out.exists())
        text = out.read_text(encoding="utf-8")
        self.assertIn("<ParamValue>1080</ParamValue>", text)
        self.assertIn("<ParamValue>9000000</ParamValue>", text)
        self.assertEqual(f.called("nimbusDeliverableEpr"), [])                      # Python could read it: no host round trip
        spec = json.loads(f.called("nimbusExportBatch")[0]["specJson"])
        self.assertEqual(spec["jobs"][0]["presetPath"], str(out))
        self.assertTrue((self.root / "Presets" / "nimbus_youtube_1920x1080.epr").exists())

    def test_unreadable_template_goes_through_the_host(self):
        f = fake()
        dl.run_deliverables(f.context(), ["square"], today=TODAY)
        r = f.called("nimbusDeliverableEpr")[0]
        self.assertEqual(r["templatePath"], "/p/ms_high.epr")
        self.assertTrue(r["outputPath"].endswith("nimbus_square_1080x1080.epr"))
        self.assertEqual(json.loads(r["specJson"])["width"], 1080)

    def test_direct_fallback_when_no_media_encoder(self):
        f = fake(pre=prep(ame=False))
        msg = dl.run_deliverables(f.context(), ["youtube", "shorts"], today=TODAY)
        runs = f.called("nimbusExportRun")
        self.assertEqual(len(runs), 2)
        self.assertEqual(f.called("nimbusExportBatch"), [])
        specs = [json.loads(r["specJson"]) for r in runs]
        self.assertEqual([s["mode"] for s in specs], ["direct", "direct"])
        self.assertEqual([s["sequenceID"] for s in specs], ["S1", "S-copy1"])
        self.assertIn("Exported 2 files", msg)
        self.assertEqual([j["state"] for j in ex.JOBS], ["done", "done"])

    def test_one_job_prefers_direct_like_export_py(self):
        f = fake()
        dl.run_deliverables(f.context(), ["square"], today=TODAY)
        self.assertEqual(len(f.called("nimbusExportRun")), 1)
        self.assertEqual(f.called("nimbusExportBatch"), [])
        f = fake()
        dl.run_deliverables(f.context(), ["square"], mode="ame", today=TODAY)
        self.assertEqual(len(f.called("nimbusExportBatch")), 1)

    def test_neither_mode_available(self):
        with self.assertRaises(SkillError):
            dl.run_deliverables(fake(pre=prep(ame=False, direct=False)).context(), ["youtube"])
        with self.assertRaises(SkillError):
            dl.run_deliverables(fake(pre=prep(ame=False)).context(), ["youtube", "shorts"], mode="ame")

    def test_failed_copy_skips_that_job_and_says_so(self):
        f = fake(copy_fail=True)
        msg = dl.run_deliverables(f.context(), ["youtube", "shorts"], today=TODAY)
        jobs = json.loads(f.called("nimbusExportBatch")[0]["specJson"])["jobs"] if f.called("nimbusExportBatch") else \
            [json.loads(c["specJson"]) for c in f.called("nimbusExportRun")]
        self.assertEqual([j["sequenceID"] for j in jobs], ["S1"])
        self.assertIn("Not done: YouTube Shorts", msg)
        with self.assertRaises(SkillError):
            dl.run_deliverables(fake(copy_fail=True).context(), ["shorts"])

    def test_wrong_size_copy_is_not_exported(self):
        f = fake(copy_wrong=True)
        with self.assertRaises(SkillError) as e:
            dl.run_deliverables(f.context(), ["shorts"])
        self.assertIn("1920x1080", str(e.exception))
        self.assertEqual(f.called("nimbusExportRun") + f.called("nimbusExportBatch"), [])

    def test_rejected_job_is_reported(self):
        f = fake(reject=(1,))
        msg = dl.run_deliverables(f.context(), ["youtube", "shorts", "square"], today=TODAY)
        self.assertIn("Queued 2 files", msg)
        self.assertIn("Not done: YouTube Shorts: Media Encoder did not accept the job", msg)

    def test_queue_that_did_not_start_is_flagged(self):
        msg = dl.run_deliverables(fake(started=False).context(), ["youtube", "shorts"], today=TODAY)
        self.assertIn("press Start in Media Encoder", msg)

    def test_blockers_stop_everything_before_any_copy(self):
        f = fake(pre=prep(offline=[{"name": "Cam A.mov", "path": "E:/x.mov"}]))
        with self.assertRaises(SkillError) as e:
            dl.run_deliverables(f.context(), ["youtube", "shorts"])
        self.assertIn("Cam A.mov", str(e.exception))
        self.assertEqual(f.called("nimbusDeliverableSequence"), [])
        msg = dl.run_deliverables(fake(pre=prep(offline=[{"name": "Cam A.mov"}])).context(), ["youtube"], force=True, today=TODAY)
        self.assertIn("forced past", msg)

    def test_disk_space_counts_the_whole_batch(self):
        with mock.patch.object(ex, "_free_bytes", lambda f: 5_000_000):
            with self.assertRaises(SkillError) as e:
                dl.run_deliverables(fake().context(), ["youtube", "shorts", "square"])
        self.assertIn("disk space", str(e.exception))

    def test_audio_only_and_loudness_and_length_notes(self):
        f = fake()
        msg = dl.run_deliverables(f.context(), ["audio"], today=TODAY)
        self.assertIn(".wav", msg)
        self.assertNotIn("loudness", msg)
        tl = tl_ok()
        tl["tracks"]["video"][0]["clips"][1]["end"] = 400.0
        tl["tracks"]["audio"][0]["clips"][0]["end"] = 400.0
        tl["seconds"] = tl["outPoint"] = 400.0
        msg = dl.run_deliverables(fake(tl).context(), ["shorts", "youtube"], today=TODAY)
        self.assertIn("-14 LUFS", msg)
        self.assertIn("allows 3m 00s", msg)

    def test_no_audio_blocks_the_audio_deliverable(self):
        tl = make_timeline(video=[[("A", 0, 5)]], audio=[[]], name="Edit")
        tl["id"] = "S1"
        with self.assertRaises(SkillError) as e:
            dl.run_deliverables(fake(tl).context(), ["audio"])
        self.assertIn("no audio", str(e.exception))

    def test_config_file_sets_template_folder_and_defaults(self):
        (self.root / "deliverables.json").write_text(json.dumps({"template": "{sequence}-{platform}", "default_targets": ["square"],
                                                                 "folder": str(self.root / "Out")}), encoding="utf-8")
        f = fake()
        msg = dl.run_deliverables(f.context(), [], today=TODAY)
        self.assertIn("Edit-square.mp4", msg)
        self.assertIn(str(self.root / "Out"), msg)
        self.assertEqual(dl.load_config()["reframe"], "auto")
        (self.root / "deliverables.json").write_text("not json", encoding="utf-8")
        self.assertEqual(dl.load_config()["template"], dl.DEFAULT_CONFIG["template"])

    def test_never_overwrites_existing_output(self):
        out = self.root / "Exports"
        out.mkdir(parents=True)
        name = f"Shoot_Edit_1x1_{datetime.date.today():%Y-%m-%d}.mp4"
        (out / name).write_bytes(b"x")
        f = fake()
        msg = self.run_text("export square", f)
        self.assertIn(name.replace(".mp4", "_v2.mp4"), msg)

    def test_qc_runs_after_a_finished_file_when_available(self):
        import types
        calls = []
        mod = types.ModuleType("editing.exportqc")
        mod.check = lambda path: calls.append(path) or "2 notes"
        with mock.patch.dict(sys.modules, {"editing.exportqc": mod}), mock.patch.object(editing, "exportqc", mod, create=True):
            msg = dl.run_deliverables(fake(pre=prep(ame=False)).context(), ["youtube", "square"], today=TODAY)
        self.assertEqual(len(calls), 2)
        self.assertIn("QC Shoot_Edit_16x9_2026-12-20.mp4: 2 notes", msg)

    def test_reframe_option_validated(self):
        with self.assertRaises(SkillError):
            dl.run_deliverables(fake().context(), ["shorts"], reframe="stretch")


class Commands(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.patches = [mock.patch.object(ex, "out_root", lambda: root / "Exports"),
                        mock.patch.object(ex, "user_presets_dir", lambda: root / "Presets"),
                        mock.patch.object(ex, "_free_bytes", lambda f: 10**12),
                        mock.patch.object(ex, "_exists", lambda p: os.path.exists(p) or p.startswith("/media/")),
                        mock.patch.object(dl, "config_path", lambda: root / "deliverables.json")]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_phrases_route(self):
        want = {"export for youtube, reels and shorts": "deliverables_list", "export all formats": "deliverables_all",
                "export 16:9, 9:16, 1:1 and 4:5": "deliverables_list", "export deliverables": "deliverables_default",
                "export youtube and also an audio only version": "deliverables_list", "export square": "deliverables_square",
                "export for youtube and reels": "deliverables_list", "render the deliverables": "deliverables_default",
                "export as 4:5": "deliverables_square", "export for instagram portrait": "deliverables_square",
                # single platforms stay with export.py
                "export for youtube": "export_youtube", "export for shorts": "export_vertical", "export audio only": "export_audio",
                "export": "export_default"}
        for text, name in want.items():
            got = match(text)
            self.assertIsNotNone(got, text)
            self.assertEqual(got[0].name, name, text)

    def test_slots(self):
        _, s = match("export for youtube, reels and shorts")
        self.assertEqual(pf.parse_list(s["what"]), ["youtube", "reels", "shorts"])
        _, s = match("export 16:9, 9:16, 1:1 and 4:5")
        self.assertEqual(pf.parse_list(s["what"]), ["youtube", "shorts", "square", "portrait45"])
        _, s = match("export youtube and also an audio only version")
        self.assertEqual(pf.parse_list(s["what"]), ["youtube", "audio"])

    def test_all_formats_and_square_end_to_end(self):
        f = fake()
        cmd, slots = match("export all formats")
        msg = run_command(cmd, slots, f.context())
        self.assertIn("Queued 4 files", msg)
        self.assertEqual(len(f.called("nimbusExportBatch")), 1)
        f = fake()
        cmd, slots = match("export square")
        self.assertIn("1x1", run_command(cmd, slots, f.context()))

    def test_does_not_steal_other_phrases(self):
        for text in ("export captions", "export the markers", "export as xml", "cut here", "export prores master", "export frame as jpg"):
            got = match(text)
            self.assertTrue(got is None or not got[0].name.startswith("deliverables_"), text)

    def test_tool(self):
        self.assertIn("export_deliverables", editing.TOOLS)
        f = fake()
        msg = run_tool("export_deliverables", {"platforms": "youtube, tiktok and an audio only version", "scope": "all", "bogus": 1}, f.context())
        self.assertIn("Queued 3 files", msg)
        with self.assertRaises(SkillError):
            run_tool("export_deliverables", {"platforms": "myspace"}, fake().context())


class Export(unittest.TestCase):
    """export.py's single vertical export no longer blocks a horizontal sequence."""

    def test_check_text_for_vertical_on_horizontal(self):
        tl = tl_ok()
        pr = ex.pick_preset("vertical", PRESETS)
        b, w = ex.check(tl, prep(), pr, 0.0, 20.0, "/o", exists=lambda p: True)
        self.assertEqual(b, [])
        self.assertTrue(any("9x16 copy" in x for x in w))


if __name__ == "__main__":
    unittest.main()
