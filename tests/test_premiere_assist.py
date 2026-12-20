import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
from pathlib import Path
import shutil
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
import wave

import numpy as np

import media_jobs
import premiere
import premiere_sync as sync
import video


class Discovery(unittest.TestCase):
    def test_ranking(self):
        for query,fn in (("proxy playback","toggleProxies"),("jump to next cut","goToNextEditPoint"),
                         ("slow motion","setClipSpeed"),("white balance","lumetriAutoWhiteBalance"),
                         ("export media encoder","queueInMediaEncoder"),("getClipSpeed","getClipSpeed")):
            self.assertTrue(premiere.find(query,1)[0].startswith(fn+"("))
        self.assertEqual(premiere.find(""),[])
        self.assertLessEqual(len(premiere.find("clip",100)),25)

    def test_busy_and_ready(self):
        import nimbusd
        with patch.object(nimbusd,"media_window",return_value={}):
            action = nimbusd.fast_path("Is Premiere connected?",Mock(up=False))[1][0]
        self.assertEqual(action["what"],"health")
        with premiere._lock:
            self.assertEqual(premiere.readiness()["status"],"busy")
        with patch.object(premiere,"_request",return_value=dict(status="ready",sequence="Interview",project="Demo",
                  version="26",playhead_seconds=2,readOnly=True)) as request:
            self.assertIn("read-only",premiere.quick("health"))
            request.assert_called_once()
        with patch.object(premiere,"_request",side_effect=premiere.PremiereError("offline")):
            self.assertEqual(premiere.context()["panel"],"unavailable")

    def test_no_replay_on_lost_acknowledgment(self):
        for fn in ("nimbusSyncCopy","moveClip","undo","addSequenceMarker"):
            ws = Mock()
            ws.disconnected.is_set.return_value=False
            ws.response.side_effect=premiere.Closed()
            with patch.dict(premiere._conn,ws=ws), patch.object(premiere,"_WS") as connect:
                with self.assertRaises(premiere.PremiereError):
                    premiere.call(fn)
                ws.send_text.assert_called_once()
                connect.assert_not_called()


class Waveform(unittest.TestCase):
    def test_cross_block_and_ambiguous(self):
        rng = np.random.default_rng(52)
        reference = rng.normal(size=160000)
        probe = -reference[92210:97710]*.4+rng.normal(scale=.04,size=5500)
        offset,score = sync.alignment(reference,probe)
        self.assertEqual(offset,92210/4000)
        self.assertGreater(score,.8)
        for bad in (np.zeros(6000),rng.normal(size=6000),reference[:5000]):
            with self.assertRaises(video.VideoError):
                sync.alignment(np.tile(reference,2),bad)

    @unittest.skipUnless(shutil.which("ffmpeg"),"needs FFmpeg")
    def test_review_and_commit(self):
        import nimbusd
        self.assertEqual(nimbusd.video_quick("sync audio to the video",True)["op"],"premiere_sync")
        self.assertIsNone(nimbusd.video_quick("sync audio"))
        def wait(job,state):
            deadline = time.monotonic()+10
            while job.data["state"] in ("queued","running") and time.monotonic()<deadline:
                time.sleep(.01)
            self.assertEqual(job.data["state"],state,job.data)
        with tempfile.TemporaryDirectory() as tmp:
            audio = np.random.default_rng(13).integers(-20000,20000,40000,dtype=np.int16)
            camera = dict(start=10,duration=8,inPoint=1,path=tmp+"/video.wav",track=0)
            mic = dict(start=11,duration=3,inPoint=.25,path=tmp+"/mic.wav",track=1)
            for row,samples in ((camera,audio),(mic,audio[12000:28000])):
                with wave.open(row["path"],"wb") as file:
                    file.setparams((1,2,4000,0,"NONE",""))
                    file.writeframes(samples.tobytes())
            snap = dict(camera=camera,audio=mic,timebase=str(254016000000//24))
            jobs = media_jobs.Jobs(lambda *_:None)
            with patch.object(premiere,"call",side_effect=[snap,dict(name="Copy",verified=True)]) as rpc:
                job = jobs.submit("premiere_sync",{})
                wait(job,"preview")
                self.assertFalse(jobs.approve_only())
                self.assertEqual(rpc.call_count,1)
                self.assertEqual(job.plan["target"],12.25)
                job.action("render")
                wait(job,"done")
                self.assertEqual(rpc.call_args.args[0],"nimbusSyncCopy")
                job.action("dismiss")
