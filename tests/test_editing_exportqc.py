"""Post-export QC: real ffmpeg-made clips (one fault each), parsing of real ffmpeg output, commands, markers, paths."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402
from editing import exportqc as Q  # noqa: E402
from editing.core import SkillError, match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere  # noqa: E402

FF, FP = shutil.which("ffmpeg"), shutil.which("ffprobe")
HAVE = bool(FF and FP)
EXPECT = {"width": 320, "height": 180, "fps": 25, "duration": 5, "lufs": -14}
VID = "testsrc2=s=320x180:r=25:d=5"
AUD = "sine=f=440:r=48000:d=5"
ENC = ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-ac", "2", "-ar", "48000"]


def make(path, vf="", af="volume=2.4", video=VID, audio=AUD, extra=(), faststart=False):
    cmd = [FF, "-v", "error", "-y", "-f", "lavfi", "-i", video, "-f", "lavfi", "-i", audio]
    if vf:
        cmd += ["-vf", vf]
    if af:
        cmd += ["-af", af]
    cmd += ENC + list(extra)
    if faststart:
        cmd += ["-movflags", "+faststart"]
    cmd.append(path)
    r = subprocess.run(cmd, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return path


def bad_names(res):
    return {c["name"] for c in res["checks"] if c["status"] != "pass"}


REAL_LOG = """\
[blackdetect @ 0x1] black_start:2 black_end:4 black_duration:2
[freezedetect @ 0x2] lavfi.freezedetect.freeze_start: 1.04
[freezedetect @ 0x2] lavfi.freezedetect.freeze_duration: 3.96
[freezedetect @ 0x2] lavfi.freezedetect.freeze_end: 5
[silencedetect @ 0x3] silence_start: 1
[silencedetect @ 0x3] silence_end: 4 | silence_duration: 3
[silencedetect @ 0x3] silence_start: 4.5
[Parsed_ebur128_0 @ 0x4] Summary:

  Integrated loudness:
    I:         -13.9 LUFS
    Threshold: -23.9 LUFS

  Loudness range:
    LRA:         0.0 LU

  True peak:
    Peak:       -0.5 dBFS
"""


class Parsing(unittest.TestCase):
    def test_parse_log(self):
        p = Q.parse_log(REAL_LOG, offset=10, vdur=15, adur=15)
        self.assertEqual(p["black"], [(12.0, 14.0)])
        self.assertEqual(p["freeze"], [(11.04, 15.0)])
        self.assertEqual(p["silence"], [(11.0, 14.0), (14.5, 15.0)])      # the open one runs to the end
        self.assertEqual((p["lufs"], p["true_peak"], p["lra"]), (-13.9, -0.5, 0.0))

    def test_parse_progress(self):
        self.assertEqual(Q._progress("frame=10\nout_time_us=400000\nprogress=continue\nframe=125\nout_time_us=5000000\n"), (5.0, 125))

    def test_rates_and_merge(self):
        self.assertAlmostEqual(Q._rate("30000/1001"), 29.97, 2)
        self.assertIsNone(Q._rate("0/0"))
        self.assertEqual(Q._merge([(0, 1), (1.02, 2), (5, 6)], 0.05), [(0, 2), (5, 6)])
        self.assertEqual(Q._covered((2, 4), [(1, 5)]), 1.0)

    def test_atoms_and_expectations(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.mp4")
            with open(p, "wb") as f:
                f.write(b"\0\0\0\x10ftypisom\0\0\0\0" + b"\0\0\0\x08mdat" + b"\0\0\0\x08moov")
            self.assertEqual([a[0] for a in Q.atoms(p)], ["ftyp", "mdat", "moov"])
        with mock.patch.dict("sys.modules", {"editing.platforms": mock.Mock(PLATFORMS={"shorts": {"width": 1080, "height": 1920, "fps": 30, "lufs": -14, "max_seconds": 60}})}):
            e = Q._expectations({"platform": "shorts", "fps": 25})
        self.assertEqual((e["width"], e["fps"], e["lufs"], e["web"]), (1080, 25, -14, True))

    def test_missing_and_empty(self):
        self.assertEqual(Q.check("/nonexistent/x.mp4")["checks"][0]["status"], "fail")
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "e.mp4")
            open(p, "w").close()
            r = Q.check(p)
            self.assertFalse(r["ok"])
            self.assertEqual(bad_names(r), {"size"})

    def test_windows_paths(self):
        """Pure path logic: backslashes, spaces, drive letters survive the command text recovery."""
        win = r"C:\Users\Nick Flix\Videos\Final Cut.mp4"
        ctx = FakePremiere().context(text=f"check {win}")
        self.assertEqual(Q._resolve(ctx, win.lower()), win)
        self.assertEqual(Q._resolve(ctx, '"' + win.lower() + '"'), win)
        m = match(f"check {win}")
        self.assertEqual(m[0].name, "exportqc_file")
        self.assertEqual(m[1]["file"], win.lower())


@unittest.skipUnless(HAVE, "ffmpeg/ffprobe not installed")
class Clips(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = tempfile.mkdtemp()
        j = lambda n: os.path.join(cls.d, n)
        cls.p = {
            "good": make(j("good.mp4")),
            "size": make(j("size.mp4"), vf="scale=160:90"),
            "black": make(j("black.mp4"), vf="drawbox=x=0:y=0:w=iw:h=ih:color=black:t=fill:enable='between(t,2,4)'"),
            "first_black": make(j("fb.mp4"), vf="drawbox=x=0:y=0:w=iw:h=ih:color=black:t=fill:enable='between(t,0,1.5)'"),
            "frozen": make(j("frozen.mp4"), vf="loop=loop=99:size=1:start=25,trim=end_frame=125,setpts=N/25/TB"),
            "silent": make(j("silent.mp4"), af="volume=2.4,volume=0:enable='between(t,1,4)'"),
            "loud": make(j("loud.mp4"), af="volume=11.5"),
            "vfr": make(j("vfr.mp4"), vf="select='mod(n,7)'", extra=["-fps_mode", "vfr"]),
            "mismatch": make(j("mm.mp4"), audio="sine=f=440:r=48000:d=3"),
            "noaudio": os.path.join(cls.d, "na.mp4"),
            "fast": make(j("fast.mp4"), faststart=True),
        }
        subprocess.run([FF, "-v", "error", "-y", "-i", cls.p["good"], "-an", "-c:v", "copy", cls.p["noaudio"]], check=True)
        data = open(cls.p["good"], "rb").read()
        cls.p["trunc_moov"] = j("tm.mp4")
        open(cls.p["trunc_moov"], "wb").write(data[: len(data) // 2])          # moov is at the end: gone
        fdata = open(cls.p["fast"], "rb").read()
        cls.p["trunc_fast"] = j("tf.mp4")
        open(cls.p["trunc_fast"], "wb").write(fdata[: len(fdata) // 2])        # header says 5 s, data stops early

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.d, ignore_errors=True)

    def chk(self, key, **kw):
        return Q.check(self.p[key], kw.pop("expect", EXPECT), **kw)

    def test_good_clip_is_clean(self):
        r = self.chk("good")
        self.assertTrue(r["ok"], r["summary"])
        self.assertEqual(bad_names(r), set(), r["summary"])
        for name in ("moov", "codec", "dimensions", "fps", "vfr", "duration", "frames", "audio", "complete", "black",
                     "frozen", "silence", "loudness", "true_peak", "av_length", "first_frame", "last_frame"):
            self.assertIn(name, {c["name"] for c in r["checks"]})

    def test_wrong_size(self):
        r = self.chk("size")
        self.assertEqual(bad_names(r), {"dimensions"})
        self.assertFalse(r["ok"])

    def test_black_segment(self):
        r = self.chk("black")
        self.assertEqual(bad_names(r), {"black"}, r["summary"])
        at = next(c for c in r["checks"] if c["name"] == "black")["at"]
        self.assertAlmostEqual(at[0], 2.0, delta=0.15)

    def test_first_frame_black(self):
        self.assertEqual(bad_names(self.chk("first_black")), {"first_frame"})

    def test_frozen_segment(self):
        r = self.chk("frozen")
        self.assertEqual(bad_names(r), {"frozen"}, r["summary"])
        self.assertAlmostEqual(next(c for c in r["checks"] if c["name"] == "frozen")["at"][0], 1.0, delta=0.2)

    def test_silent_segment(self):
        r = self.chk("silent")
        self.assertEqual(bad_names(r), {"silence"}, r["summary"])
        self.assertAlmostEqual(next(c for c in r["checks"] if c["name"] == "silence")["at"][0], 1.0, delta=0.2)

    def test_loud_clip(self):
        r = self.chk("loud")
        self.assertEqual(bad_names(r), {"loudness", "true_peak"}, r["summary"])

    def test_vfr(self):
        r = self.chk("vfr", expect={"width": 320, "height": 180, "fps": 25})
        self.assertIn("vfr", bad_names(r))
        self.assertNotIn("fps", bad_names(r))

    def test_truncated_without_moov(self):
        r = self.chk("trunc_moov")
        self.assertEqual(bad_names(r), {"moov"})
        self.assertFalse(r["ok"])

    def test_truncated_with_moov(self):
        r = self.chk("trunc_fast")
        self.assertIn("complete", bad_names(r), r["summary"])
        self.assertFalse(r["ok"])

    def test_av_length_mismatch(self):
        self.assertEqual(bad_names(self.chk("mismatch")), {"av_length"})

    def test_no_audio(self):
        self.assertEqual(bad_names(self.chk("noaudio")), {"audio"})
        self.assertEqual(bad_names(self.chk("noaudio", expect={**EXPECT, "audio": False})), set())

    def test_faststart_for_web(self):
        web = {**EXPECT, "web": True}
        self.assertIn("faststart", bad_names(self.chk("good", expect=web)))
        self.assertNotIn("faststart", bad_names(self.chk("fast", expect=web)))
        self.assertNotIn("faststart", bad_names(self.chk("good")))

    def test_wrong_duration_and_fps(self):
        r = self.chk("good", expect={**EXPECT, "duration": 6, "fps": 30})
        self.assertEqual(bad_names(r), {"duration", "fps", "frames"})

    def test_quick_mode(self):
        r = self.chk("good", quick=True)
        self.assertTrue(r["ok"])
        self.assertNotIn("loudness", {c["name"] for c in r["checks"]})
        self.assertEqual(bad_names(self.chk("black", quick=True)), {"black"})

    def test_quick_long_edges(self):
        d = self.d
        p = make(os.path.join(d, "long.mp4"), video="testsrc2=s=320x180:r=25:d=30", audio="sine=f=440:r=48000:d=30",
                 vf="drawbox=x=0:y=0:w=iw:h=ih:color=black:t=fill:enable='between(t,27,30)'")
        r = Q.check(p, {}, quick=True)
        self.assertIn("last_frame", bad_names(r))
        self.assertAlmostEqual(next(c for c in r["checks"] if c["name"] == "last_frame")["at"][0], 27.0, delta=0.3)

    def test_speed_budget(self):
        r = self.chk("good")
        self.assertLess(r["seconds_taken"], 10)        # a 5 s clip: process start dominates; the 0.3x target is for real exports

    def test_commands_and_tool(self):
        fp = FakePremiere()
        ctx = fp.context(text=f"check {self.p['black']}")
        out = run_command(ctx, *match(f"check {self.p['black']}")) if False else Q.exportqc_file(ctx, self.p["black"].lower())
        self.assertIn("black", out)
        with mock.patch.object(Q, "last_export", return_value=self.p["good"]):
            self.assertIn("looks fine", Q.exportqc_last(fp.context()))
            self.assertIn("looks fine", Q.exportqc_quick(fp.context()))
            res = run_tool(fp.context(), "export_qc", {}) if False else Q.export_qc_tool(fp.context())
            self.assertTrue(res["ok"])

    def test_mark_problems(self):
        fp = FakePremiere()
        fp.on("nimbusMarkersAdd", lambda a: {"created": len(a["markers"]), "verified": True, "results": [{"ok": True}] * len(a["markers"])})
        r = self.chk("black")
        out = Q.mark_problems(fp.context(), r)
        self.assertIn("red marker", out)
        sent = fp.called("nimbusMarkersAdd")
        self.assertEqual(len(sent), 1)                                  # one batch
        self.assertEqual(sent[0]["markers"][0]["color"], 1)
        self.assertEqual(Q.mark_problems(fp.context(), self.chk("good")), "Nothing to mark: the export check found no problem with a time.")


class JobAwareness(unittest.TestCase):
    def test_job_record_gives_duration_and_blocks_midwrite(self):
        from editing import export as ex
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "a.mp4")
            Path(p).write_bytes(b"x")
            real_job = {"path": p, "mode": "ame", "key": "youtube_1080", "label": "YouTube 1080p", "seconds": 12.5, "state": "queued"}
            with mock.patch.object(ex, "JOBS", [real_job]):
                self.assertEqual(Q._expect_for(p), {"duration": 12.5})      # export.py writes "seconds", not "duration"
                with self.assertRaises(SkillError):                           # file touched just now, job not done
                    Q.run_check(FakePremiere().context(), p)
                real_job["state"] = "done"
                self.assertFalse(Q._still_writing(p))

    def test_mark_offsets_by_in_point_and_skips_duplicates(self):
        from editing import export as ex
        from editing.testing import make_timeline
        fp = FakePremiere()
        tl = make_timeline(video=[[("a", 0, 60)]], fps=25.0)
        tl["inPoint"] = 10.0
        fp.on("nimbusTimeline", lambda a: tl)
        fp.on("nimbusMarkersList", lambda a: {"markers": [{"name": "Export: black", "start": 13.0, "index": 0}]})
        fp.on("nimbusMarkersAdd", lambda a: {"created": len(a["markers"]), "verified": True, "results": [{"ok": True}] * len(a["markers"])})
        res = {"file": "/x/out.mp4", "checks": [{"name": "black", "status": "warn", "detail": "d", "at": [3.0, 5.0]}]}
        with mock.patch.object(ex, "JOBS", [{"path": "/x/out.mp4", "label": "YouTube 1080p (in-out)", "state": "done"}]):
            Q.mark_problems(fp.context(), res)
        sent = fp.called("nimbusMarkersAdd")[0]["markers"]
        self.assertEqual([m["time"] for m in sent], [15.0])        # 3.0 s + in point = already marked; 5.0 s + 10 = 15


class LastExport(unittest.TestCase):
    def test_from_job_record_then_folder(self):
        from editing import export as ex
        with tempfile.TemporaryDirectory() as d:
            a, b = os.path.join(d, "a.mp4"), os.path.join(d, "b.mov")
            for i, p in enumerate((a, b)):
                Path(p).write_bytes(b"x")
                os.utime(p, (1000 + i, 1000 + i))
            with mock.patch.object(ex, "JOBS", [{"path": a}]), mock.patch.object(ex, "out_root", return_value=__import__("pathlib").Path(d)):
                self.assertEqual(Q.last_export(), a)
            with mock.patch.object(ex, "JOBS", []), mock.patch.object(ex, "out_root", return_value=__import__("pathlib").Path(d)):
                self.assertEqual(Q.last_export(), b)

    def test_phrases(self):
        for t, name in (("check the export", "exportqc_last"), ("check the last export", "exportqc_last"),
                        ("is the export ok", "exportqc_last"), ("export check ho gaya kya", "exportqc_last"),
                        ("quick check the export", "exportqc_quick"), ("mark export problems", "exportqc_mark"),
                        ("check final cut.mp4", "exportqc_file")):
            m = match(t)
            self.assertTrue(m and m[0].name == name, (t, m and m[0].name))


if __name__ == "__main__":
    unittest.main()
