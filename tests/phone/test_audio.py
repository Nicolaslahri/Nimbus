"""Phone push-to-talk audio intake: chunks in, text out, task started, nothing kept (no daemon, socket or model)."""
import base64
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
from phone import audio  # noqa: E402
from phone.audio import AudioError, AudioIngest  # noqa: E402

CLIP = b"x" * 4000  # long enough to pass MIN_BYTES


class Rig:
    def __init__(self, text="open my downloads", **kw):
        self.sent, self.tasks, self.seen_paths, self.states = [], [], [], []
        self.done = threading.Event()
        self.root = tempfile.mkdtemp(prefix="ptt-test-")
        self.text = text

        def transcriber(path, language):
            self.seen_paths.append(path)
            self.size = os.path.getsize(path)
            if isinstance(self.text, Exception):
                raise self.text
            return self.text

        def send(dev, frame):
            self.sent.append((dev, frame))
            if frame["t"] in ("audio_error",) or frame.get("state") in ("done", "cancelled"):
                self.done.set()

        self.ing = AudioIngest(lambda text, **k: self.tasks.append((text, k)), send, transcriber, root=self.root,
                               on_state=lambda d, s: self.states.append((d, s)), **kw)

    def frames(self, dev="d1"):
        return [f for d, f in self.sent if d == dev]

    def talk(self, dev="d1", sid="a1", mime="audio/webm;codecs=opus", chunks=(CLIP,)):
        self.ing.handle(dev, {"t": "audio_start", "id": sid, "mime": mime})
        for i, c in enumerate(chunks):
            self.ing.handle(dev, {"t": "audio_chunk", "id": sid, "n": i, "b64": base64.b64encode(c).decode()})
        self.ing.handle(dev, {"t": "audio_end", "id": sid})
        self.done.wait(5)
        time.sleep(0.05)

    def leftovers(self):
        return os.listdir(self.root)

    def close(self):
        self.ing.close()
        shutil.rmtree(self.root, ignore_errors=True)


class Flow(unittest.TestCase):
    def setUp(self):
        self.r = Rig()

    def tearDown(self):
        self.r.close()

    def test_clip_becomes_a_phone_task(self):
        self.r.talk(chunks=(CLIP, CLIP, CLIP))
        self.assertEqual(self.r.tasks, [("open my downloads", {"source": "phone", "device": "d1"})])
        self.assertEqual(self.r.size, len(CLIP) * 3)
        states = [f.get("state") for f in self.r.frames() if f["t"] == "audio_state"]
        self.assertEqual(states, ["recording", "transcribing", "done"])
        self.assertEqual(self.r.frames()[-1]["text"], "open my downloads")

    def test_no_audio_kept(self):
        self.r.talk()
        self.assertEqual(self.r.leftovers(), [])
        self.assertFalse(os.path.exists(self.r.seen_paths[0]))

    def test_no_audio_kept_when_transcription_crashes(self):
        r = Rig(text=RuntimeError("cuda exploded"))
        try:
            r.talk()
            self.assertEqual(r.tasks, [])
            self.assertEqual(r.frames()[-1]["t"], "audio_error")
            self.assertEqual(r.leftovers(), [])
            self.assertNotIn("cuda", r.frames()[-1]["message"])
        finally:
            r.close()

    def test_bar_mirrors_listening(self):
        self.r.talk()
        self.assertEqual(self.r.states, [("d1", "listening"), ("d1", "idle")])

    def test_whitespace_is_tidied(self):
        r = Rig(text="  turn   it\n down ")
        try:
            r.talk()
            self.assertEqual(r.tasks[0][0], "turn it down")
        finally:
            r.close()

    def test_silence_is_an_error_not_a_task(self):
        r = Rig(text="")
        try:
            r.talk()
            self.assertEqual(r.tasks, [])
            self.assertEqual(r.frames()[-1]["t"], "audio_error")
            self.assertEqual(r.leftovers(), [])
        finally:
            r.close()

    def test_tiny_clip_is_a_tap(self):
        self.r.talk(chunks=(b"x" * 100,))
        self.assertEqual(self.r.tasks, [])
        self.assertIn("too short", self.r.frames()[-1]["message"])
        self.assertEqual(self.r.seen_paths, [])  # model never ran

    def test_cancel_discards(self):
        self.r.ing.handle("d1", {"t": "audio_start", "id": "a", "mime": "audio/mp4"})
        self.r.ing.handle("d1", {"t": "audio_chunk", "id": "a", "n": 0, "b64": base64.b64encode(CLIP).decode()})
        self.assertEqual(len(self.r.leftovers()), 1)
        self.r.ing.handle("d1", {"t": "audio_cancel", "id": "a"})
        self.assertEqual(self.r.leftovers(), [])
        self.assertEqual(self.r.tasks, [])
        self.assertEqual(self.r.frames()[-1]["state"], "cancelled")

    def test_mp4_and_webm_get_right_extension(self):
        self.r.talk(mime="audio/mp4")
        self.r.done.clear()
        self.r.talk(sid="a2", mime="audio/webm;codecs=opus")
        self.assertTrue(self.r.seen_paths[0].endswith(".mp4"))
        self.assertTrue(self.r.seen_paths[1].endswith(".webm"))

    def test_raw_bytes_chunks_work_too(self):
        self.r.ing.handle("d1", {"t": "audio_start", "id": "a", "mime": "audio/webm"})
        self.r.ing.handle("d1", {"t": "audio_chunk", "id": "a", "data": CLIP})
        self.r.ing.handle("d1", {"t": "audio_end", "id": "a"})
        self.r.done.wait(5)
        self.assertEqual(self.r.size, len(CLIP))


class Abuse(unittest.TestCase):
    def setUp(self):
        self.r = Rig()

    def tearDown(self):
        self.r.close()

    def err(self, dev="d1"):
        return [f for f in self.r.frames(dev) if f["t"] == "audio_error"]

    def test_bad_mime_refused(self):
        for bad in ("video/mp4", "application/x-sh", "", None, "audio/../../x"):
            self.r.ing.handle("d1", {"t": "audio_start", "id": "a", "mime": bad})
        self.assertEqual(len(self.err()), 5)
        self.assertEqual(self.r.leftovers(), [])

    def test_chunk_without_start(self):
        self.r.ing.handle("d1", {"t": "audio_chunk", "id": "zz", "n": 0, "b64": "AAAA"})
        self.assertEqual(len(self.err()), 1)

    def test_wrong_session_id(self):
        self.r.ing.handle("d1", {"t": "audio_start", "id": "a", "mime": "audio/webm"})
        self.r.ing.handle("d1", {"t": "audio_chunk", "id": "other", "n": 0, "b64": "AAAA"})
        self.assertEqual(len(self.err()), 1)
        self.assertEqual(len(self.r.leftovers()), 1)  # a stray frame does not kill the real recording

    def test_devices_do_not_share_sessions(self):
        self.r.ing.handle("d1", {"t": "audio_start", "id": "a", "mime": "audio/webm"})
        self.r.ing.handle("d2", {"t": "audio_chunk", "id": "a", "n": 0, "b64": "AAAA"})
        self.assertEqual(len(self.err("d2")), 1)
        self.assertEqual(len(self.r.leftovers()), 1)  # d1 still recording

    def test_bad_base64(self):
        self.r.ing.handle("d1", {"t": "audio_start", "id": "a", "mime": "audio/webm"})
        self.r.ing.handle("d1", {"t": "audio_chunk", "id": "a", "n": 0, "b64": "not base64!!"})
        self.assertEqual(self.err()[0]["message"], "Bad audio data")

    def test_gap_in_chunks(self):
        self.r.ing.handle("d1", {"t": "audio_start", "id": "a", "mime": "audio/webm"})
        self.r.ing.handle("d1", {"t": "audio_chunk", "id": "a", "n": 1, "b64": "AAAA"})
        self.assertEqual(len(self.err()), 1)

    def test_size_cap(self):
        r = Rig(max_bytes=5000)
        try:
            r.talk(chunks=(CLIP, CLIP))
            self.assertEqual(r.tasks, [])
            self.assertIn("too long", [f for f in r.frames() if f["t"] == "audio_error"][0]["message"])
            self.assertEqual(r.leftovers(), [])
        finally:
            r.close()

    def test_oversized_single_chunk(self):
        self.r.ing.handle("d1", {"t": "audio_start", "id": "a", "mime": "audio/webm"})
        self.r.ing.handle("d1", {"t": "audio_chunk", "id": "a", "n": 0, "b64": "A" * (audio.MAX_CHUNK * 2)})
        self.assertEqual(self.err()[0]["message"], "Audio chunk too large")

    def test_duration_cap(self):
        r = Rig(max_seconds=-10)
        try:
            r.ing.handle("d1", {"t": "audio_start", "id": "a", "mime": "audio/webm"})
            r.ing.handle("d1", {"t": "audio_chunk", "id": "a", "n": 0, "b64": "AAAA"})
            self.assertIn("too long", r.frames()[-1]["message"])
        finally:
            r.close()

    def test_session_limit(self):
        for i in range(audio.MAX_SESSIONS):
            self.r.ing.handle(f"d{i}", {"t": "audio_start", "id": "a", "mime": "audio/webm"})
        self.r.ing.handle("dx", {"t": "audio_start", "id": "a", "mime": "audio/webm"})
        self.assertEqual(len(self.err("dx")), 1)

    def test_idle_session_reaped(self):
        r = Rig(idle_seconds=0.05)
        try:
            r.ing.handle("d1", {"t": "audio_start", "id": "a", "mime": "audio/webm"})
            time.sleep(0.12)
            r.ing.reap()
            self.assertEqual(r.leftovers(), [])
            self.assertEqual(r.states[-1], ("d1", "idle"))
        finally:
            r.close()

    def test_restart_replaces_stuck_recording(self):
        self.r.ing.handle("d1", {"t": "audio_start", "id": "a", "mime": "audio/webm"})
        self.r.ing.handle("d1", {"t": "audio_start", "id": "b", "mime": "audio/webm"})
        self.assertEqual(len(self.r.leftovers()), 1)

    def test_one_transcription_at_a_time_per_device(self):
        gate = threading.Event()
        r = Rig()
        r.ing.transcriber = lambda p, l: (gate.wait(5), "hello")[1]
        try:
            r.ing.handle("d1", {"t": "audio_start", "id": "a", "mime": "audio/webm"})
            r.ing.handle("d1", {"t": "audio_chunk", "id": "a", "n": 0, "b64": base64.b64encode(CLIP).decode()})
            r.ing.handle("d1", {"t": "audio_end", "id": "a"})
            r.ing.handle("d1", {"t": "audio_start", "id": "b", "mime": "audio/webm"})
            self.assertEqual(r.frames()[-1]["t"], "audio_error")
            gate.set()
            r.done.wait(5)
            time.sleep(0.05)
            self.assertEqual(len(r.tasks), 1)
        finally:
            gate.set()
            r.close()

    def test_drop_device_forgets_recording(self):
        self.r.ing.handle("d1", {"t": "audio_start", "id": "a", "mime": "audio/webm"})
        self.r.ing.drop_device("d1")
        self.assertEqual(self.r.leftovers(), [])

    def test_unknown_frames_ignored(self):
        self.r.ing.handle("d1", {"t": "audio_wat"})
        self.r.ing.handle("d1", {})
        self.assertEqual(self.r.sent, [])


class WholeClip(unittest.TestCase):
    def test_api_audio_fallback(self):
        r = Rig()
        try:
            self.assertEqual(r.ing.transcribe_clip("d1", "audio/mp4", CLIP), "open my downloads")
            self.assertEqual(r.tasks[0][1]["source"], "phone")
            self.assertEqual(r.leftovers(), [])
            with self.assertRaises(AudioError):
                r.ing.transcribe_clip("d1", "text/html", CLIP)
            with self.assertRaises(AudioError):
                r.ing.transcribe_clip("d1", "audio/webm", b"x" * (audio.MAX_BYTES + 1))
        finally:
            r.close()


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not installed")
class RealDecode(unittest.TestCase):
    def test_ffmpeg_decodes_webm_and_mp4(self):
        import array
        with tempfile.TemporaryDirectory() as d:
            for ext, codec in ((".webm", "libopus"), (".mp4", "aac")):
                p = os.path.join(d, "t" + ext)
                subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
                                "-c:a", codec, p], check=True)
                pcm = audio.decode_to_pcm(p)
                samples = array.array("f")
                samples.frombytes(pcm)
                self.assertGreater(len(samples), 14000, ext)    # ~1 s at 16 kHz
                self.assertGreater(max(samples), 0.05, ext)     # a real tone, not silence

    def test_garbage_is_an_audio_error(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.webm")
            open(p, "wb").write(os.urandom(3000))
            with self.assertRaises(AudioError):
                audio.decode_to_pcm(p)


if __name__ == "__main__":
    unittest.main()
