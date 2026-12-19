"""editing/loudness.py: parsing, planning maths, sequence estimate, and every handler against FakePremiere."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from editing import NeedsApproval, SkillError, loudness, match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402

EBUR = """[Parsed_ebur128_3 @ 0x7f] Summary:

  Integrated loudness:
    I:         -22.0 LUFS
    Threshold: -37.5 LUFS

  Loudness range:
    LRA:        15.4 LU
    Threshold: -48.9 LUFS

  True peak:
    Peak:      -17.6 dBFS
"""
WINDOWS = """[Parsed_ametadata_2 @ 0x1] frame:0    pts:0       pts_time:0
[Parsed_ametadata_2 @ 0x1] lavfi.astats.Overall.Peak_level=-12.5
[Parsed_ametadata_2 @ 0x1] frame:1    pts:4800    pts_time:0.1
[Parsed_ametadata_2 @ 0x1] lavfi.astats.Overall.Peak_level=-0.4
[Parsed_ametadata_2 @ 0x1] frame:2    pts:9600    pts_time:0.2
[Parsed_ametadata_2 @ 0x1] lavfi.astats.Overall.Peak_level=-0.05
[Parsed_ametadata_2 @ 0x1] frame:3    pts:14400   pts_time:0.3
[Parsed_ametadata_2 @ 0x1] lavfi.astats.Overall.Peak_level=-inf
[Parsed_ametadata_2 @ 0x1] frame:4    pts:19200   pts_time:2.0
[Parsed_ametadata_2 @ 0x1] lavfi.astats.Overall.Peak_level=-0.9
"""


def item(name="A", track=0, lufs=-22.0, tp=-6.0, level=0.0, dur=5.0, keyframes=0, error=None):
    return {"name": name, "track": track, "lufs": lufs, "tp": tp, "level": level, "dur": dur, "keyframes": keyframes, "error": error}


class Parsing(unittest.TestCase):
    def test_parse_lufs(self):
        for raw, want in [("-16", -16), ("minus 14", -14), ("16", -16), ("-14 lufs", -14), ("sixteen", -16),
                          ("youtube", -14), ("podcast", -16), ("broadcast", -23), ("twenty three", -23), ("-23.5", -23.5)]:
            self.assertEqual(loudness.parse_lufs(raw), want, raw)
        self.assertIsNone(loudness.parse_lufs("loud"))
        self.assertEqual(loudness.parse_lufs(None, -16), -16)

    def test_ebur128(self):
        r = loudness.parse_ebur128(EBUR)
        self.assertEqual((r["lufs"], r["lra"], r["true_peak"]), (-22.0, 15.4, -17.6))

    def test_ebur128_silent_and_empty(self):
        silent = EBUR.replace("-22.0 LUFS", "-70.0 LUFS").replace("-17.6 dBFS", "-inf dBFS")
        r = loudness.parse_ebur128(silent)
        self.assertIsNone(r["lufs"])
        self.assertIsNone(r["true_peak"])
        self.assertEqual(loudness.parse_ebur128("nothing"), {"lufs": None, "lra": None, "true_peak": None})

    def test_windows_and_regions(self):
        w = loudness.parse_windows(WINDOWS)
        self.assertEqual(w, [(0.0, -12.5), (0.1, -0.4), (0.2, -0.05), (0.3, -120.0), (2.0, -0.9)])
        regs = loudness.clip_regions(w, -1.0)
        self.assertEqual(len(regs), 2)                      # the burst, and the lone -0.9 dB window at 2.0 s
        self.assertEqual((regs[0]["start"], regs[0]["peak"]), (0.1, -0.05))
        self.assertAlmostEqual(regs[0]["end"], 0.3)
        self.assertEqual(len(loudness.clip_regions(w, -0.5, merge=0.05)), 1)
        self.assertEqual(len(loudness.clip_regions(w, -0.5, merge=5)), 1)
        self.assertEqual(len(loudness.clip_regions(w + [(1.0, -0.2)], -1.0)), 2)
        self.assertEqual(loudness.clip_regions([(0, -5)], -1.0), [])

    def test_energy_mean(self):
        self.assertAlmostEqual(loudness.energy_mean([(1, -20), (1, -20)]), -20)
        self.assertAlmostEqual(loudness.energy_mean([(1, -10), (1, -16)]), -12.0, delta=0.5)
        self.assertIsNone(loudness.energy_mean([]))

    def test_tc(self):
        self.assertEqual(loudness.tc(75.25), "1:15.2")


class Planning(unittest.TestCase):
    def test_clip_mode_hits_target(self):
        plans, tgt = loudness.plan_gains([item("A", lufs=-22), item("B", lufs=-12)], -16)
        self.assertEqual(tgt, -16)
        self.assertEqual([p["level"] for p in plans], [6.0, -4.0])
        self.assertAlmostEqual(plans[0]["lufs_after"], -16.0)
        self.assertEqual(plans[0]["status"], "ok")

    def test_existing_level_counts(self):
        plans, _ = loudness.plan_gains([item(lufs=-22, level=3.0)], -16)     # already -19 LUFS at +3 dB
        self.assertEqual(plans[0]["level"], 6.0)
        self.assertEqual(plans[0]["delta"], 3.0)

    def test_nochange_within_tolerance(self):
        plans, _ = loudness.plan_gains([item(lufs=-16.1)], -16)
        self.assertEqual(plans[0]["status"], "nochange")

    def test_premiere_range(self):
        plans, _ = loudness.plan_gains([item(lufs=-45, tp=-30)], -16)
        self.assertEqual((plans[0]["status"], plans[0]["level"]), ("limited", 15.0))
        self.assertIn("+15", plans[0]["reason"])

    def test_peak_warning_and_limit(self):
        plans, _ = loudness.plan_gains([item(lufs=-22, tp=-4.0)], -16)     # +6 dB puts the peak at +2 dBTP
        self.assertTrue(plans[0]["over"])
        self.assertEqual(plans[0]["status"], "ok")
        plans, _ = loudness.plan_gains([item(lufs=-22, tp=-4.0)], -16, limit_peaks=True)
        self.assertEqual((plans[0]["status"], plans[0]["level"]), ("limited", 3.0))
        self.assertFalse(plans[0]["over"])
        self.assertLessEqual(plans[0]["tp_after"], -1.0 + 1e-9)

    def test_skips(self):
        plans, _ = loudness.plan_gains([item(keyframes=2), item(lufs=None), item(lufs=None, dur=0.2), item(error="no media")], -16)
        self.assertEqual([p["status"] for p in plans], ["skipped"] * 4)
        self.assertIn("keyframes", plans[0]["reason"])
        self.assertIn("silent", plans[1]["reason"])
        self.assertIn("too short", plans[2]["reason"])
        self.assertEqual(plans[3]["reason"], "no media")

    def test_track_mode_keeps_dynamics(self):
        a = [item("a1", 0, lufs=-24, dur=5), item("a2", 0, lufs=-20, dur=5)]       # mic one averages about -21.8
        b = [item("b1", 1, lufs=-14, dur=5), item("b2", 1, lufs=-18, dur=5)]       # mic two is hotter
        plans, tgt = loudness.plan_gains(a + b, -16, "track")
        d_a = {plans[0]["delta"], plans[1]["delta"]}
        self.assertEqual(len(d_a), 1)                       # one shift for the whole track
        self.assertEqual(plans[2]["delta"], plans[3]["delta"])
        self.assertGreater(plans[0]["delta"], 0)
        self.assertLess(plans[2]["delta"], 0)
        # the clip-to-clip difference inside a track survives
        self.assertAlmostEqual(plans[1]["lufs_after"] - plans[0]["lufs_after"], 4.0, places=1)
        mean_a = loudness.energy_mean([(5, p["lufs_after"]) for p in plans[:2]])
        mean_b = loudness.energy_mean([(5, p["lufs_after"]) for p in plans[2:]])
        self.assertAlmostEqual(mean_a, -16, delta=0.2)
        self.assertAlmostEqual(mean_b, -16, delta=0.2)

    def test_track_mode_default_target_is_average(self):
        plans, tgt = loudness.plan_gains([item("a", 0, lufs=-20), item("b", 1, lufs=-14)], None, "track")
        self.assertAlmostEqual(tgt, -16.0, delta=0.1)       # power average of -20 and -14
        self.assertAlmostEqual(plans[0]["lufs_after"], tgt, delta=0.2)
        self.assertAlmostEqual(plans[1]["lufs_after"], tgt, delta=0.2)

    def test_estimate_single_and_overlap(self):
        e = loudness.estimate_sequence([(0, 10, -20.0, -6.0)])
        self.assertAlmostEqual(e["lufs"], -20.0)
        e = loudness.estimate_sequence([(0, 10, -20.0, -6.0), (0, 10, -20.0, -6.0)])
        self.assertAlmostEqual(e["lufs"], -17.0, delta=0.05)           # two equal clips add 3 dB
        self.assertAlmostEqual(e["peak_worst"], 0.0, delta=0.05)       # two -6 dB peaks can line up to 0 dB
        self.assertEqual(e["peak_clip"], -6.0)

    def test_estimate_gates_gaps_and_quiet_parts(self):
        e = loudness.estimate_sequence([(0, 10, -18.0, None), (20, 30, -18.0, None)])     # a gap does not count
        self.assertAlmostEqual(e["lufs"], -18.0)
        e = loudness.estimate_sequence([(0, 10, -18.0, None), (10, 12, -50.0, None)])     # far below the -10 LU gate
        self.assertAlmostEqual(e["lufs"], -18.0, delta=0.05)
        self.assertIsNone(loudness.estimate_sequence([])["lufs"])


class Fixture:
    """A fake Premiere with a Volume store per clip and a fake measurement per file name."""

    def __init__(self, tracks=None, selected=(), meas=None, levels=None, keyframes=(), names=None):
        tracks = tracks or [[("Voice", 0, 5), ("Voice2", 5, 9)]]
        self.fake = FakePremiere(make_timeline(video=[], audio=tracks, selected=selected))
        for i, t in enumerate(self.fake.timeline["tracks"]["audio"]):
            t["name"] = (names or {}).get(i, f"A{i + 1}")
        self.levels, self.keyframes = dict(levels or {}), set(keyframes)
        self.meas = meas or {}
        self.set_calls = []
        self.fake.on("nimbusLoudnessRead", self.read).on("nimbusLoudnessSet", self.set).on("nimbusLoudnessMarkers", self.markers)
        self.patch = mock.patch.object(loudness, "measure_media", self.measure)
        self.patch.start()

    def close(self):
        self.patch.stop()

    def read(self, a):
        rows = []
        for op in json.loads(a["clipsJson"]):
            n = op["name"]
            rows.append({"t": op["t"], "c": op["c"], "ok": True, "name": n, "levelDb": self.levels.get(n, 0.0),
                         "keyframes": 3 if n in self.keyframes else 0})
        return {"results": rows}

    def set(self, a):
        rows = []
        for op in json.loads(a["opsJson"]):
            self.set_calls.append(op)
            self.levels[op["name"]] = op["levelDb"]
            rows.append({"t": op["t"], "c": op["c"], "ok": True, "levelDb": op["levelDb"], "verified": True})
        return {"results": rows}

    def markers(self, a):
        n = len(json.loads(a["marksJson"]))
        return {"requested": n, "made": n, "failed": 0, "before": 0, "after": n, "verified": True}

    def measure(self, path, start, dur, stopped=None):
        name = os.path.basename(path)[:-4]
        m = self.meas.get(name, {"lufs": -22.0, "true_peak": -8.0, "windows": []})
        if isinstance(m, Exception):
            raise m
        return dict(m, lra=5.0, dur=dur)


class Handlers(unittest.TestCase):
    fx = None

    def tearDown(self):
        if self.fx:
            self.fx.close()

    def run_cmd(self, text, fx=None, **kw):
        ctx = (fx or self.fx).fake.context(**kw)
        m = match(text)
        self.assertIsNotNone(m, text)
        return run_command(*m, ctx=ctx)

    def test_match_all_dialogue_clips(self):
        self.fx = Fixture(meas={"Voice": {"lufs": -22.0, "true_peak": -9.0, "windows": []},
                                "Voice2": {"lufs": -12.0, "true_peak": -3.0, "windows": []}})
        out = self.run_cmd("match the dialogue to -16 lufs")
        self.assertEqual(self.fx.levels, {"Voice": 6.0, "Voice2": -4.0})
        self.assertIn("Matched 2 clips to -16.0 LUFS", out)
        self.assertIn("confirmed in Premiere", out)
        self.assertNotIn("peak above", out)

    def test_match_one_selected_clip_and_wording(self):
        self.fx = Fixture(selected=("Voice",), levels={"Voice": 2.0})
        out = self.run_cmd("normalize dialogue to -14 lufs")
        self.assertEqual(self.fx.levels["Voice"], 8.0)            # -22 + 2 = -20 now, wants -14
        self.assertEqual([c["name"] for c in self.fx.set_calls], ["Voice"])
        self.assertIn("was -20.0 LUFS, now -14.0 LUFS", out)

    def test_preset_names(self):
        self.fx = Fixture(selected=("Voice",))
        self.run_cmd("set dialogue loudness to youtube")
        self.assertEqual(self.fx.levels["Voice"], 8.0)

    def test_warns_about_peaks(self):
        self.fx = Fixture(selected=("Voice",), meas={"Voice": {"lufs": -22.0, "true_peak": -4.0, "windows": []}})
        out = self.run_cmd("match the dialogue to -16 lufs")
        self.assertIn("peak above -1.0 dBTP", out)
        self.assertIn("up to 2.0", out)

    def test_limit_peaks_tool(self):
        self.fx = Fixture(selected=("Voice",), meas={"Voice": {"lufs": -22.0, "true_peak": -4.0, "windows": []}})
        out = run_tool("loudness_match", {"target_lufs": -16, "limit_peaks": True}, ctx=self.fx.fake.context())
        self.assertEqual(self.fx.levels["Voice"], 3.0)
        self.assertIn("limited", out)

    def test_already_there(self):
        self.fx = Fixture(meas={"Voice": {"lufs": -16.0, "true_peak": -8.0, "windows": []}, "Voice2": {"lufs": -16.1, "true_peak": -8.0, "windows": []}})
        out = self.run_cmd("level the dialogue")
        self.assertIn("Nothing to change", out)
        self.assertEqual(self.fx.set_calls, [])

    def test_keyframed_clip_skipped_and_reported(self):
        self.fx = Fixture(keyframes=("Voice2",))
        out = self.run_cmd("match the dialogue to -16 lufs")
        self.assertEqual(list(self.fx.levels), ["Voice"])
        self.assertIn("Voice2 not changed: it has volume keyframes", out)

    def test_all_skipped_raises(self):
        self.fx = Fixture(meas={"Voice": SkillError("the media file is missing: Voice.mp4"), "Voice2": {"lufs": None, "true_peak": None, "windows": []}})
        with self.assertRaises(SkillError) as cm:
            self.run_cmd("match the dialogue to -16 lufs")
        self.assertIn("media file is missing", str(cm.exception))

    def test_music_tracks_left_out(self):
        self.fx = Fixture(tracks=[[("Voice", 0, 5)], [("Song", 0, 9)]], names={0: "Dialogue", 1: "Music"})
        out = self.run_cmd("match the dialogue to -16 lufs")
        self.assertEqual(list(self.fx.levels), ["Voice"])
        self.assertIn("Left out Music (not dialogue)", out)
        run_tool("loudness_match", {"include_music": True}, ctx=self.fx.fake.context())
        self.assertIn("Song", self.fx.levels)

    def test_locked_and_disabled(self):
        self.fx = Fixture(tracks=[[("Voice", 0, 5)], [("Other", 0, 5)]])
        self.fx.fake.timeline["tracks"]["audio"][1]["locked"] = True
        out = self.run_cmd("match the dialogue to -16 lufs")
        self.assertEqual(list(self.fx.levels), ["Voice"])
        self.assertIn("A2 is locked", out)

    def test_bad_target(self):
        self.fx = Fixture()
        with self.assertRaises(SkillError):
            run_tool("loudness_match", {"target_lufs": "banana"}, ctx=self.fx.fake.context())
        with self.assertRaises(SkillError):
            run_tool("loudness_match", {"target_lufs": -80}, ctx=self.fx.fake.context())

    def test_bulk_needs_approval_then_runs(self):
        clips = [(f"C{i}", i, i + 1) for i in range(10)]
        self.fx = Fixture(tracks=[clips])
        with self.assertRaises(NeedsApproval) as cm:
            self.run_cmd("match the dialogue to -16 lufs")
        self.assertIn("10 clips", cm.exception.summary)
        self.assertEqual(self.fx.set_calls, [])
        self.run_cmd("match the dialogue to -16 lufs", approved=True)
        self.assertEqual(len(self.fx.set_calls), 10)

    def test_undo_group_counts_steps(self):
        from editing import HISTORY
        self.fx = Fixture()
        before = len(HISTORY.items)
        self.run_cmd("match the dialogue to -16 lufs")
        label, steps, _ = HISTORY.items[-1]
        self.assertEqual((len(HISTORY.items), steps), (before + 1, 2))
        self.assertIn("Matched dialogue", label)

    def test_unverified_write_is_not_claimed(self):
        self.fx = Fixture(selected=("Voice",))
        self.fx.fake.on("nimbusLoudnessSet", lambda a: {"results": [{"t": 0, "c": 0, "ok": True, "levelDb": 1.0, "verified": False}]})
        with self.assertRaises(SkillError) as cm:
            self.run_cmd("match the dialogue to -16 lufs")
        self.assertIn("Premiere reports 1.0 dB", str(cm.exception))

    def test_balance_mics(self):
        self.fx = Fixture(tracks=[[("HostA", 0, 5), ("HostA2", 5, 10)], [("GuestA", 0, 5), ("GuestA2", 5, 10)]],
                          meas={"HostA": {"lufs": -26.0, "true_peak": -12.0, "windows": []}, "HostA2": {"lufs": -22.0, "true_peak": -10.0, "windows": []},
                                "GuestA": {"lufs": -16.0, "true_peak": -5.0, "windows": []}, "GuestA2": {"lufs": -12.0, "true_peak": -3.0, "windows": []}})
        out = self.run_cmd("balance the mics")
        lv = self.fx.levels
        self.assertEqual(lv["HostA2"] - lv["HostA"], 0.0)          # the track moved as a whole
        self.assertGreater(lv["HostA"], 0)
        self.assertLess(lv["GuestA"], 0)
        host = loudness.energy_mean([(5, -26 + lv["HostA"]), (5, -22 + lv["HostA2"])])
        guest = loudness.energy_mean([(5, -16 + lv["GuestA"]), (5, -12 + lv["GuestA2"])])
        self.assertAlmostEqual(host, guest, delta=0.2)
        self.assertIn("Balanced 4 clips", out)
        self.assertIn("A1 +", out)

    def test_measure_report(self):
        self.fx = Fixture(levels={"Voice": 3.0}, meas={"Voice": {"lufs": -20.0, "true_peak": -3.0, "windows": []},
                                                        "Voice2": {"lufs": None, "true_peak": None, "windows": []}})
        out = self.run_cmd("how loud is the dialogue")
        self.assertIn("Voice: -17.0 LUFS, true peak 0.0 dBTP (over), volume +3.0 dB", out)
        self.assertIn("Voice2: silent or too short", out)
        self.assertEqual(self.fx.set_calls, [])

    def test_clipping_found_with_timecodes(self):
        win = [(0.0, -12.0), (0.1, -0.3), (0.2, -0.05), (3.0, -0.5)]
        self.fx = Fixture(tracks=[[("Voice", 10, 15)]], meas={"Voice": {"lufs": -20.0, "true_peak": -0.04, "windows": win}})
        out = self.run_cmd("check for clipping")
        self.assertIn("Found 2 spots over -1.0 dB, 1 hard-clipped", out)
        self.assertIn("Voice at 0:10.1 (-0.1 dB)", out)
        self.assertIn("Voice at 0:13.0 (-0.5 dB)", out)
        self.assertEqual(self.fx.fake.called("nimbusLoudnessMarkers"), [])

    def test_clipping_uses_clip_level_and_speed(self):
        win = [(0.0, -6.0), (1.0, -5.0)]
        self.fx = Fixture(tracks=[[{"name": "Voice", "start": 10.0, "end": 12.0, "inPoint": 0.0, "outPoint": 4.0, "speed": 2.0}]],
                          levels={"Voice": 5.5}, meas={"Voice": {"lufs": -20.0, "true_peak": -4.0, "windows": win}})
        out = self.run_cmd("find clipping")
        self.assertIn("Voice at 0:10.0 (-0.5 dB)", out)            # -6 + 5.5 = -0.5
        self.assertIn("Voice at 0:10.5 (0.5 dB)", out)             # source 1.0 s at 2x speed = 0.5 s later on the timeline

    def test_clipping_none(self):
        self.fx = Fixture()
        out = self.run_cmd("is there any clipping")
        self.assertIn("No clipping", out)

    def test_clipping_true_peak_only(self):
        self.fx = Fixture(selected=("Voice",), meas={"Voice": {"lufs": -20.0, "true_peak": -0.5, "windows": [(0.0, -2.0)]}})
        out = self.run_cmd("check for clipping")
        self.assertIn("Between samples (true peak) over the limit: Voice (-0.5 dBTP)", out)

    def test_mark_clipping(self):
        self.fx = Fixture(selected=("Voice",), meas={"Voice": {"lufs": -20.0, "true_peak": 0.0, "windows": [(1.0, -0.2), (4.0, -0.1)]}})
        out = self.run_cmd("mark the clipping")
        marks = json.loads(self.fx.fake.called("nimbusLoudnessMarkers")[0]["marksJson"])
        self.assertEqual([m["time"] for m in marks], [1.0, 4.0])
        self.assertIn("Added 2 markers", out)

    def test_sequence_estimate(self):
        self.fx = Fixture(tracks=[[("Voice", 0, 10)], [("Song", 0, 10)]],
                          meas={"Voice": {"lufs": -20.0, "true_peak": -6.0, "windows": []}, "Song": {"lufs": -20.0, "true_peak": -6.0, "windows": []}})
        out = run_tool("loudness_sequence", {"target_lufs": "youtube"}, ctx=self.fx.fake.context())
        self.assertIn("about -17.0 LUFS", out)
        self.assertIn("up to 0.0 if overlapping peaks line up", out)
        self.assertIn("3.0 dB louder would reach -14.0 LUFS", out)
        self.assertIn("track effects and the master are not counted", out)

    def test_sequence_ignores_muted_tracks(self):
        self.fx = Fixture(tracks=[[("Voice", 0, 10)], [("Song", 0, 10)]])
        self.fx.fake.timeline["tracks"]["audio"][1]["muted"] = True
        out = self.run_cmd("how loud is the whole sequence")
        self.assertIn("estimated from 1 clips", out)

    def test_command_examples(self):
        for text in ["match the dialogue to -16 lufs", "balance the mics", "check for clipping", "mark the clipping",
                     "how loud is the dialogue", "how loud is the mix"]:
            self.assertTrue(match(text), text)
        self.assertEqual(match("match the dialogue to -14 lufs")[1], {"lufs": "-14"})


class RealFfmpeg(unittest.TestCase):
    """measure_media against a real ffmpeg when one exists: a -20 dBFS sine then a hot burst."""

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not installed")
    def test_real_measurement(self):
        d = tempfile.mkdtemp()
        path = os.path.join(d, "t.wav")
        subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "sine=f=440:d=3,volume=-20dB",
                        "-f", "lavfi", "-i", "sine=f=440:d=1,volume=17.5dB", "-filter_complex", "[0][1]concat=n=2:v=0:a=1", "-ar", "48000", path], check=True)
        try:
            video = __import__("video")
            with mock.patch.object(video, "ffmpeg_path", lambda: shutil.which("ffmpeg")):
                m = loudness.measure_media(path, 0.0, 4.0)
                self.assertIsNotNone(m["lufs"])
                self.assertGreater(m["true_peak"], -19.0)
                self.assertGreater(len(m["windows"]), 30)
                regs = loudness.clip_regions(m["windows"], -10.0)
                self.assertEqual(len(regs), 1)
                self.assertAlmostEqual(regs[0]["start"], 3.0, delta=0.15)
                part = loudness.measure_media(path, 0.0, 2.0)          # only the quiet part
                self.assertLess(part["lufs"], m["lufs"] - 3)
        finally:
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
