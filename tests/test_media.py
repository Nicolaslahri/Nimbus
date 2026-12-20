import contextlib
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import hashlib
import io
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock
from xml.etree import ElementTree

import color_grade
import media_jobs
import media_tools
import premiere
import video


def _fake_winsys(top):
    return mock.patch.dict(sys.modules, {"winsys": types.SimpleNamespace(top_window=lambda: top)})


def _no_top_window(nimbusd):
    """On Windows media_window() asks winsys.top_window() first; answer "none" so a test never reads the real desktop."""
    return _fake_winsys(0) if nimbusd.WIN else contextlib.nullcontext()


class MediaWindow(unittest.TestCase):
    """nimbusd.media_window: on Windows the always-on-top bar can own focus, so the editor is found via winsys."""

    def test_windows_prefers_top_window_over_active(self):
        import nimbusd
        premiere_win = {"address": "77", "app": "Adobe Premiere Pro"}
        with mock.patch.object(nimbusd, "WIN", True), _fake_winsys(77), \
                mock.patch.object(nimbusd.desktop, "list_windows", return_value=[{"address": "5"}, premiere_win]), \
                mock.patch.object(nimbusd.desktop, "active_window", return_value={"app": "Nimbus bar"}):
            self.assertEqual(nimbusd.media_window(), premiere_win)

    def test_falls_back_to_active_window_when_no_top_window(self):
        import nimbusd
        with mock.patch.object(nimbusd, "WIN", True), _fake_winsys(0), \
                mock.patch.object(nimbusd.desktop, "active_window", return_value={"app": "x"}):
            self.assertEqual(nimbusd.media_window(), {"app": "x"})


class GradeScope(unittest.TestCase):
    def setUp(self):
        self.clips = [dict(start=i, end=i+1, trackIndex=i%2, index=i//2) for i in range(50)]
        self.timeline = dict(clips=self.clips, selected=["0:1","1:2"], playhead=7.25)

    def targets(self, phrase):
        import nimbusd
        # media_window() asks winsys.top_window() first on Windows: pin it so the test never reads the real desktop
        with mock.patch.object(nimbusd.desktop,"active_window",return_value={"app":"Adobe Premiere Pro"}), \
                _no_top_window(nimbusd):
            action = nimbusd.fast_path(phrase, mock.Mock(up=False))[1][0]
        self.assertEqual(action["op"],"sequence_grade")
        self.assertFalse(action["detect_cuts"])
        return premiere.grade_targets(self.timeline,action)

    def test_plural_intent(self):
        self.assertEqual(self.targets("Color correct all the clips"), self.clips)
        self.assertEqual(self.targets("Grade every clip on V2"), self.clips[1::2])
        self.assertEqual(self.targets("Color correct these clips"), [self.clips[2],self.clips[5]])
        self.assertEqual(self.targets("Grade all selected clips"), [self.clips[2],self.clips[5]])
        self.timeline["selected"] = []
        with self.assertRaises(premiere.PremiereError):
            self.targets("Color correct the selected clips")

    def test_singular_intent(self):
        self.assertEqual(self.targets("Grade clip number 20"), [self.clips[19]])
        self.assertEqual(self.targets("Grade the last clip"), [self.clips[-1]])
        self.assertEqual(self.targets("Grade the clip under the playhead"), [self.clips[7]])
        with self.assertRaises(premiere.PremiereError):
            self.targets("Grade this clip")
        self.timeline["selected"] = ["1:2"]
        self.assertEqual(self.targets("Color correct this clip"), [self.clips[5]])
        self.assertEqual(self.targets("color grade this video"), [self.clips[5]])
        self.timeline["selected"] = []
        self.assertEqual(self.targets("Color correct this one"), [self.clips[7]])
        self.timeline["clips"] = self.clips[:1]
        self.assertEqual(self.targets("Color correct"), self.clips[:1])
        self.timeline["clips"] = self.clips + [dict(start=7,end=9,trackIndex=2,index=0)]
        with self.assertRaises(premiere.PremiereError):
            self.targets("Color correct this clip")

    def test_local_file_command(self):
        import nimbusd
        self.assertEqual(nimbusd.video_quick("Color correct this clip")["op"],"grade")


class Installer(unittest.TestCase):
    def test_unapproved(self):
        with mock.patch.object(media_tools, "metadata") as fetch:
            with self.assertRaises(video.VideoError):
                media_tools.ensure("https://example.com/app", mock.Mock())
            fetch.assert_not_called()

    def test_check_before_activation(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(media_tools,"ROOT",Path(tmp)):
            entry = ("https://github.com/yt-dlp/yt-dlp/releases/download/demo/yt-dlp", "yt-dlp", 4,
                     "sha256:"+hashlib.sha256(b"good").hexdigest())
            with mock.patch.object(media_tools,"release",return_value=[entry]) as release, \
                 mock.patch("urllib.request.urlopen",side_effect=[io.BytesIO(b"oops"),io.BytesIO(b"good")]):
                with self.assertRaisesRegex(video.VideoError,"Checksum"):
                    media_tools.ensure("yt-dlp",mock.Mock())
                self.assertIsNone(media_tools.installed("yt-dlp"))
                self.assertEqual(media_tools.ensure("yt-dlp",mock.Mock()).read_bytes(), b"good")
                media_tools.ensure("yt-dlp",mock.Mock())
                self.assertEqual(release.call_count,2)


@unittest.skipUnless(shutil.which("ffmpeg"),"needs FFmpeg")
class Media(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        patch = mock.patch.object(media_tools,"ROOT",self.folder/"tools")
        patch.start()
        self.addCleanup(patch.stop)
        block = mock.patch.object(media_tools,"metadata",side_effect=AssertionError("unexpected network"))
        block.start()
        self.addCleanup(block.stop)
        self.src = str(self.folder/"a & b.mp4")
        subprocess.run(["ffmpeg","-loglevel","error","-f","lavfi","-i","testsrc2=s=320x180:r=24:d=3",
                        "-f","lavfi","-i","sine=duration=3","-c:v","libx264","-c:a","aac",self.src],check=True)
        self.events = []
        self.changed = threading.Condition()  # signalled by every job event: waits end on the state change, not on a clock
        self.jobs = media_jobs.Jobs(self.on_event)
        self.addCleanup(self.cleanup_jobs)

    def on_event(self, _name, data):
        with self.changed:
            self.events.append(data)
            self.changed.notify_all()

    def cleanup_jobs(self):
        for job in list(self.jobs.items.values()):
            job.action("cancel")
            job.action("dismiss")

    def wait(self, job, expected="done"):
        # Wait for the job to leave queued/running. How long ffmpeg takes (a loaded machine, parallel test runs) must not
        # decide the result, so there is no speed limit here: only a watchdog for a job that never finishes.
        watchdog = time.monotonic()+600
        with self.changed:
            while job.data["state"] in ("queued","running"):
                self.assertLess(time.monotonic(),watchdog,f"job never finished: {job.data}")
                self.changed.wait(.25)  # woken by the next event; the timeout only re-checks state set without one
        self.assertEqual(job.data["state"],expected,job.data)
        return job

    def submit(self, op, **kwargs):
        return self.jobs.submit(op,dict(file=self.src,**kwargs))

    def test_grade_preview_and_undo(self):
        job = self.wait(self.submit("grade",look="teal-orange",strength=40), "preview")
        self.assertFalse(job.out)
        self.assertTrue((job.folder/"scopes.png").is_file())
        self.assertTrue(self.jobs.approve_only())
        self.wait(job)
        self.assertTrue((job.folder/"frame.jpg").exists())
        path = Path(job.out)
        self.assertAlmostEqual(video.probe(job.out)["duration"],3,delta=.1)
        job.action("undo")
        self.assertFalse(path.exists())
        self.assertTrue(Path(self.src).exists())

    def test_review_and_export(self):
        self.jobs.review = mock.Mock(return_value={"exposure": .1})
        job = self.wait(self.submit("grade",export_lut=True), "preview")
        self.jobs.review.assert_not_called()
        job.action("review")
        self.wait(job,"preview")
        self.assertEqual(self.jobs.review.call_count,2)
        self.jobs.approve_only()
        self.wait(job)
        self.assertTrue(Path(job.out).read_text(encoding="utf-8").startswith("LUT_3D_SIZE 33"))
        other = self.wait(self.submit("grade",input="s-log3",input_lut=job.out,lut=job.out,match=self.src),"preview")
        self.assertTrue(other.plan["cube"].exists())

    def test_photo_command_and_offline_review(self):
        import nimbusd
        image = self.folder/"Case Sensitive Photo.png"
        subprocess.run(["ffmpeg","-loglevel","error","-i",self.src,"-frames:v","1",str(image)],check=True)
        data = image.read_bytes()
        self.jobs.review = mock.Mock(side_effect=TimeoutError())
        args = nimbusd.video_quick(f'Please color correct "{image}"')
        self.assertEqual(args["file"],str(image))
        self.assertTrue(nimbusd.video_quick("color correct this image")["photo"])
        job = self.wait(self.jobs.submit(args.pop("op"),args),"preview")
        self.assertEqual(job.data["approve"],"Save PNG")
        job.action("review")
        self.wait(job,"preview")
        self.assertIn("review unavailable",job.data["detail"])
        self.jobs.approve_only()
        self.wait(job)
        self.assertEqual(color_grade.pixels(job.out).shape,(180,320,3))
        self.assertEqual(image.read_bytes(),data)
        self.assertNotEqual(job.out,str(image))

    def test_blue_and_warm_casts(self):
        import numpy as np
        original = np.tile(np.linspace(0,1,256)[None,:,None],(60,1,3))
        original[:20,:,1:] *= .35
        for tint in ([.55,.65,.81],[.94,.81,.64]):
            tinted = original*tint
            output = color_grade.transform(tinted,{},color_grade.measure(tinted))
            self.assertLess(np.mean(abs(output-original)),.03)

    def test_export_preview(self):
        job = self.wait(self.submit("grade",look="warm"), "preview")
        preview = job.plan["cube"].read_bytes()
        self.jobs.approve_only("export")
        self.wait(job)
        self.assertEqual(Path(job.out).read_bytes(),preview)

    def test_hdr(self):
        for profile in ("pq","hlg"):
            job = self.wait(self.submit("grade",input=profile),"preview")
            job.action("render")
            self.wait(job)
            self.assertIn("bt709",color_grade.metadata(job.out))

    def test_ambiguous_go_and_changed_source(self):
        a = self.wait(self.submit("grade"),"preview")
        b = self.wait(self.submit("grade"),"preview")
        self.assertFalse(self.jobs.approve_only())
        b.action("cancel")
        Path(self.src).write_bytes(b"new file")
        a.action("render")
        self.wait(a,"failed")
        self.assertIn("changed",a.data["detail"])

    def test_original_edits(self):
        for op,args in [("trim",dict(start=.1,end=1)),("cut",dict(start=1,end=2)),
                        ("compress",dict(max_mb=2)),("extract_audio",dict(fmt="wav"))]:
            job = self.wait(self.submit(op,**args))
            self.assertTrue(video.probe(job.out)["has_audio"])
            Path(job.out).write_bytes(b"changed")
            with self.assertRaises(video.VideoError):
                job.action("undo")
            self.assertTrue(Path(job.out).exists())

    def test_recipe_and_interchange(self):
        args = dict(start=1,end=2,offset=.25,cut_type="J")
        job = self.wait(self.submit("recipe",**args,hook="Hi",name="Name",end_card="End",zoom="push-in"))
        self.assertAlmostEqual(video.probe(job.out)["duration"],2,delta=.1)
        args["cut_type"] = "L"
        project = self.wait(self.submit("recipe",**args,project=True))
        tree = ElementTree.parse(project.out)
        self.assertEqual(tree.findtext(".//audio/track/clipitem/out"),"30")
        self.assertEqual(tree.findtext(".//video/track/clipitem/out"),"24")
        self.assertEqual(tree.findtext(".//pathurl"),Path(self.src).as_uri())
        with mock.patch.object(video,"transcribe",return_value=[dict(w="test",s=1.2,e=1.4)]):
            check = self.wait(self.submit("recipe",**args,cut_check=True))
            self.assertIn("test",check.data["detail"])

    def test_caption_undo_preserves_existing_subtitles(self):
        existing = self.folder/"a & b (captioned).srt"
        existing.write_text("keep", encoding="utf-8")
        with mock.patch.object(video,"transcribe",return_value=[dict(w="hello",s=.1,e=1)]):
            job = self.wait(self.submit("captions"))
        self.assertNotEqual(Path(job.sidecar),existing)
        job.action("undo")
        self.assertFalse(Path(job.sidecar).exists())
        self.assertEqual(existing.read_text(encoding="utf-8"),"keep")

    def test_cancel_and_dismiss(self):
        with self.jobs.slot:
            job = self.submit("trim",start=0,end=1)
            job.action("cancel")
            job.action("dismiss")
        self.wait(self.submit("trim",start=0,end=1))
        self.assertEqual([d["state"] for d in self.events if d["id"]==job.id],["queued","cancelled","removed"])
        event = threading.Event()
        threading.Timer(.2,event.set).start()
        out = self.folder/"cancel.mp4"
        with self.assertRaises(video.VideoError):
            video.ffmpeg(["-re","-i",self.src,str(out)],3,stopped=event.is_set)
        self.assertFalse(out.exists())

    def test_grade_file_by_scene(self):
        import nimbusd
        path = self.folder/"hard cut.mp4"
        subprocess.run(["ffmpeg","-loglevel","error","-f","lavfi","-i",
                        "color=0x222222:s=320x180:r=24:d=1[a];color=0xeeeeee:s=320x180:r=24:d=1[b];"
                        "[a][b]concat=n=2:v=1:a=0","-c:v","libx264",str(path)],check=True)
        op = nimbusd.video_quick("Color correct this video scene by scene")
        job = self.wait(self.jobs.submit(op.pop("op"),dict(op,file=str(path))),"preview")
        self.assertEqual([s["offset"] for s in job.plan["shots"]],[0,1])
        job.action("previous")
        self.assertEqual(job.data["shot"],1)
        self.assertTrue(self.jobs.approve_only())
        self.wait(job)
        self.assertAlmostEqual(video.probe(job.out)["duration"],2,delta=.06)

    def test_sequence_batch(self):
        import nimbusd
        clips = [dict(start=i*2.,inPoint=.25+i,outPoint=1.25+i,mediaPath=self.src,
                      trackIndex=0,index=i,skip="") for i in range(2)]
        snapshot = dict(id="A",clips=clips+[dict(start=0,trackIndex=1,skip="locked track")])
        with mock.patch.object(premiere,"call",side_effect=[snapshot,dict(name="Copy",applied=2,basic=2)]) as call, \
             mock.patch.object(color_grade,"LIBRARY",self.folder/"LUTs"):
            op = nimbusd.video_quick("Color grade this entire sequence")
            job = self.wait(self.jobs.submit(op.pop("op"),op),"preview")
            self.assertEqual(job.data["count"],2)
            self.assertIn("1 skipped",job.data["detail"])
            self.assertFalse(self.jobs.approve_only())
            self.assertEqual(call.call_count,1)
            job.action("next")
            job.action("render")
            self.wait(job)
            self.assertEqual([c.args[0] for c in call.call_args_list],["nimbusGradeTimeline","nimbusGradeCopy"])
            args = call.call_args.args[1]
            self.assertEqual(args["snapshot"],snapshot)
            self.assertEqual([row["offset"] for row in args["actions"]],[0,2])
            for row in args["actions"]:
                self.assertTrue(Path(row["lut"]).is_file())

    def test_sequence_busy_and_log(self):
        from PIL import Image
        snapshot = dict(id="A",clips=[dict(start=2,end=4,inPoint=0,outPoint=2,mediaPath=self.src,
                                            colorSpace="Sony S-Log3/S-Gamut3.Cine",trackIndex=0,index=0)])
        def dispatch(fn, args=None, **kwargs):
            if fn == "nimbusGradeTimeline":
                return snapshot
            self.assertEqual(fn,"nimbusGradeFrames")
            frame, = args["frames"]
            self.assertEqual(frame["time"],3)
            Image.new("RGB",(320,180),(90,110,170)).save(frame["path"])
            return {"count":1}
        with mock.patch.object(premiere,"call",side_effect=dispatch), \
             mock.patch.object(media_tools,"require_ffmpeg",side_effect=AssertionError("unexpected tool check")), \
             mock.patch("scene_grade.boundaries",side_effect=AssertionError("unexpected scan")), \
             mock.patch("scene_grade.sample",side_effect=AssertionError("raw log sample")):
            with self.jobs.slot:
                job = self.jobs.submit("sequence_grade",{})
                self.assertIs(job,self.jobs.submit("sequence_grade",{}))
            self.wait(job,"preview")
            self.assertIn("Program Monitor",job.data["detail"])
            self.assertTrue(job.plan["shots"][0]["managed"])

    def test_sequence_changed_media(self):
        snapshot = dict(id="A",clips=[dict(start=2,inPoint=0,outPoint=2,mediaPath=self.src,
                                            trackIndex=0,index=0)])
        with mock.patch.object(premiere,"call",return_value=snapshot) as call:
            job = self.wait(self.jobs.submit("sequence_grade",{}),"preview")
            Path(self.src).write_bytes(b"replaced")
            job.action("render")
            self.wait(job,"failed")
            self.assertEqual(call.call_count,1)

    def test_selection_changed(self):
        with mock.patch.object(premiere,"selected_video",return_value={"index":1}), mock.patch.object(premiere,"call") as call:
            with self.assertRaises(premiere.PremiereError):
                premiere.apply_grade({"index":0},"grade.cube")
            call.assert_not_called()
