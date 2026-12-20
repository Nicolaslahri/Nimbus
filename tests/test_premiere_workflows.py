import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch, Mock

import media_jobs
import premiere
import premiere_proxies
import video


class Navigation(unittest.TestCase):
    def test_local_routing(self):
        import nimbusd
        with patch.object(nimbusd,"media_window",return_value={"app":"Adobe Premiere Pro"}):
            def intent(phrase):
                return nimbusd.fast_path(phrase,Mock(up=False))[1][0]
            for phrase,kind,delta in [("next cut","cut",1),("go to the previous marker","marker",-1),
                                      ("next offline clip","offline",1),("previous missing proxy","missing",-1),
                                      ("go back five frames","frame",-5),("jump 2 seconds forward","seconds",2)]:
                action = intent(phrase)
                self.assertEqual(action["do"],"premiere_quick")
                with patch.object(premiere,"call",return_value=dict(seconds=4,frame=100)) as call:
                    premiere.quick(action["what"],action["arg"])
                    call.assert_called_once()
                    self.assertEqual(call.call_args.args[0],"nimbusNavigate")
                    args = call.call_args.args[1]
                    self.assertEqual((args["kind"],args["delta"]),(kind,delta))
            self.assertEqual(intent("turn proxies on")["arg"],"on")
            self.assertEqual(intent("switch back to originals")["arg"],"off")
            self.assertEqual(intent("which clips need proxies?")["what"],"proxy_status")
            self.assertEqual(intent("create proxies")["scope"],"selected")
            self.assertEqual(intent("create proxies for all clips")["scope"],"all")
            self.assertEqual(intent("make a proxy for this clip")["scope"],"one")
        self.assertIsNone(nimbusd.video_quick("create proxies"))
        self.assertIsNone(premiere.match_quick("I was talking about the next cut"))
        self.assertEqual(json.loads(premiere.match_quick("next cut on A2")[1])["track"],2)
        self.assertEqual(premiere.match_quick("go to 1:30"),("goto","1:30"))


@unittest.skipUnless(shutil.which("ffmpeg"),"needs FFmpeg")
class Proxies(unittest.TestCase):
    def wait(self,job,state):
        limit = time.monotonic()+15
        while job.data["state"] in ("queued","running") and time.monotonic()<limit:
            time.sleep(.02)
        self.assertEqual(job.data["state"],state,job.data)

    def test_encoding(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(premiere_proxies,"ROOT",Path(tmp)/"Nimbus Proxies"):
            src = str(Path(tmp)/"original.mov")
            subprocess.run(["ffmpeg","-v","error","-f","lavfi","-i","testsrc2=s=1920x1080:r=30000/1001:d=1",
                            "-f","lavfi","-i","sine=d=1","-map","0:v","-map","1:a","-map","1:a",
                            "-c:a","pcm_s16le","-c:v","libx264","-preset","ultrafast",src],check=True)
            rows = [dict(path=src,id=str(i),name="edit",status="missing",offline=False) for i in range(2)]
            snapshot = dict(project="test",id="S",items=rows+[dict(rows[0],id="3",status="ready")],enabled=False)
            jobs = media_jobs.Jobs(lambda *_:None)
            with patch.object(premiere,"call",side_effect=[snapshot,snapshot,dict(attached=2)]) as call:
                job = jobs.submit("premiere_proxies",{"scope":"selected"})
                self.wait(job,"preview")
                self.assertFalse(jobs.approve_only())
                self.assertFalse(premiere_proxies.ROOT.exists())
                job.action("render")
                self.wait(job,"done")
                self.assertEqual(call.call_args.args[0],"nimbusAttachGenerated")
                links = call.call_args.args[1]["links"]
                self.assertEqual(len(links),2)
                self.assertEqual(links[0]["proxy"],links[1]["proxy"])
                info = video.probe(links[0]["proxy"],stream_details=True)
                self.assertEqual((info["width"],info["height"],info["video_codec"]),(1280,720,"prores"))
                self.assertEqual(len(info["audio_layouts"]),2)
                job.action("dismiss")
            with patch.object(premiere,"call",side_effect=[snapshot,dict(snapshot,items=[])]) as call:
                job = jobs.submit("premiere_proxies",{"scope":"selected"})
                self.wait(job,"preview")
                job.action("render")
                self.wait(job,"failed")
                self.assertIn("changed",job.data["detail"])
                self.assertEqual(call.call_count,2)
                job.action("dismiss")
