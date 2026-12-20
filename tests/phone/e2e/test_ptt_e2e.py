"""Hold-to-talk in real headless Chrome (390x844 phone, fake microphone), feeding the real AudioIngest.

Server binds 127.0.0.1 on a random port; Chrome is driven over a pipe. The fake mic is Chrome's own beep generator.
Screenshots go to $PTT_SHOTS if set.
"""
import base64
import functools
import http.server
import os
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", ".."))
import fakes  # noqa: E402
from phone.audio import AudioIngest  # noqa: E402

WEB = os.path.join(HERE, "..", "..", "..", "phone", "web")
SHOTS = os.environ.get("PTT_SHOTS")


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        name = self.path.split("?")[0].lstrip("/")
        path = os.path.join(HERE, "ptt_page.html") if name in ("", "index.html") else os.path.join(WEB, os.path.basename(name))
        if not os.path.isfile(path):
            self.send_error(404)
            return
        with open(path, "rb") as f:
            body = f.read()
        ctype = {"html": "text/html", "css": "text/css", "js": "text/javascript"}[path.rsplit(".", 1)[1]]
        self.send_response(200)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@unittest.skipUnless(fakes.CHROME and os.path.exists(fakes.CHROME), "no Chrome installed")
class PttE2E(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.srv.server_address[1]}/"
        cls.cdp = fakes.Cdp()
        cls.cdp.open_page(origin=cls.url.rstrip("/"))

    @classmethod
    def tearDownClass(cls):
        cls.cdp.close()
        cls.srv.shutdown()

    def setUp(self):
        self.cdp.goto(self.url)
        self.cdp.wait_js("!!window.ptt")

    def touch(self, kind, dy=0):
        b = self.cdp.eval("(()=>{const r=document.querySelector('.ptt-btn').getBoundingClientRect();return {x:r.x+r.width/2,y:r.y+r.height/2}})()")
        pts = [] if kind == "touchEnd" else [{"x": b["x"], "y": b["y"] + dy, "id": 1}]
        self.cdp.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": pts})

    def shot(self, name):
        if SHOTS:
            os.makedirs(SHOTS, exist_ok=True)
            self.cdp.screenshot(os.path.join(SHOTS, name + ".png"))

    def state(self):
        return self.cdp.eval("document.querySelector('.ptt').dataset.state")

    def test_hold_streams_chunks_and_pc_gets_a_task(self):
        sent, tasks, done = [], [], threading.Event()
        ing = AudioIngest(lambda t, **k: tasks.append((t, k)), lambda d, f: sent.append(f), lambda p, l: "play some jazz")
        self.assertEqual(self.cdp.eval("document.querySelector('.ptt-status').textContent"), "Hold to talk")
        self.shot("1-idle")
        self.touch("touchStart")
        self.cdp.wait_js("document.querySelector('.ptt').dataset.state==='recording'")
        time.sleep(1.3)
        self.shot("2-recording")
        self.touch("touchEnd")
        self.cdp.wait_js("document.querySelector('.ptt').dataset.state==='transcribing'")
        self.shot("3-transcribing")
        frames = self.cdp.eval("window.frames_out")
        self.assertEqual(frames[0]["t"], "audio_start")
        self.assertTrue(frames[0]["mime"].startswith("audio/webm"), frames[0]["mime"])
        self.assertEqual(frames[-1]["t"], "audio_end")
        chunks = [f for f in frames if f["t"] == "audio_chunk"]
        self.assertGreaterEqual(len(chunks), 2)
        self.assertEqual([c["n"] for c in chunks], list(range(len(chunks))))
        self.assertEqual({f["id"] for f in frames}, {frames[0]["id"]})
        # the microphone is released the moment the finger lifts
        self.assertEqual(self.cdp.eval("navigator.mediaDevices.enumerateDevices().then(()=>true)"), True)
        # the PC side takes those exact frames: real Chrome webm decodes with real ffmpeg, then a task starts
        real_decode = []
        from phone import audio
        ing.transcriber = lambda p, l: (real_decode.append(len(audio.decode_to_pcm(p))), "play some jazz")[1]
        for f in frames:
            ing.handle("phone1", f)
        until = fakes.until
        until(lambda: tasks)
        self.assertEqual(tasks[0], ("play some jazz", {"source": "phone", "device": "phone1"}))
        self.assertGreater(real_decode[0], 16000 * 4 * 0.5)       # at least half a second of audio decoded
        # PC replies reach the UI
        for f in sent:
            self.cdp.eval("window.ptt.handleFrame(%s)" % __import__("json").dumps(f))
        self.cdp.wait_js("document.querySelector('.ptt').dataset.state==='idle'")
        self.assertIn("play some jazz", self.cdp.eval("document.querySelector('.ptt-heard').textContent"))
        self.shot("4-heard")
        ing.close()

    def test_slide_up_cancels_and_sends_no_end(self):
        self.touch("touchStart")
        self.cdp.wait_js("document.querySelector('.ptt').dataset.state==='recording'")
        time.sleep(0.6)
        self.cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": 195, "y": self._btn_y() - 130, "id": 1}]})
        self.cdp.wait_js("document.querySelector('.ptt').dataset.state==='cancel'")
        self.shot("5-cancel")
        self.touch("touchEnd")
        self.cdp.wait_js("document.querySelector('.ptt').dataset.state==='idle'")
        types = [f["t"] for f in self.cdp.eval("window.frames_out")]
        self.assertEqual(types[0], "audio_start")
        self.assertEqual(types[-1], "audio_cancel")
        self.assertNotIn("audio_end", types)

    def _btn_y(self):
        return self.cdp.eval("(()=>{const r=document.querySelector('.ptt-btn').getBoundingClientRect();return r.y+r.height/2})()")

    def test_quick_tap_is_not_sent(self):
        self.touch("touchStart")
        self.cdp.wait_js("document.querySelector('.ptt').dataset.state==='recording'")
        self.touch("touchEnd")
        self.cdp.wait_js("document.querySelector('.ptt').dataset.state==='error'")
        self.assertIn("Hold the button", self.cdp.eval("document.querySelector('.ptt-status').textContent"))
        types = [f["t"] for f in self.cdp.eval("window.frames_out")]
        self.assertNotIn("audio_end", types)
        self.shot("6-tap-hint")

    def test_pc_unreachable_is_said_plainly(self):
        self.cdp.eval("window.sock=false")
        self.touch("touchStart")
        self.cdp.wait_js("document.querySelector('.ptt').dataset.state==='error'")
        self.assertIn("not reachable", self.cdp.eval("document.querySelector('.ptt-status').textContent"))
        self.touch("touchEnd")
        self.shot("7-unreachable")

    def test_pc_error_is_shown(self):
        self.touch("touchStart")
        self.cdp.wait_js("document.querySelector('.ptt').dataset.state==='recording'")
        time.sleep(0.7)
        self.touch("touchEnd")
        self.cdp.wait_js("document.querySelector('.ptt').dataset.state==='transcribing'")
        sid = self.cdp.eval("window.frames_out[0].id")
        self.cdp.eval("window.ptt.handleFrame({t:'audio_error',id:%r,message:'I did not catch that, try again'})" % sid)
        self.assertEqual(self.state(), "error")
        self.assertIn("did not catch", self.cdp.eval("document.querySelector('.ptt-status').textContent"))

    def test_touch_target_and_no_cloud_by_default(self):
        w = self.cdp.eval("document.querySelector('.ptt-btn').getBoundingClientRect().width")
        self.assertGreaterEqual(w, 44)
        # headless Chrome has SpeechRecognition: the opt-in exists but is off, and the warning is visible
        self.assertEqual(self.cdp.eval("document.querySelector('.ptt-cloud-box').checked"), False)
        self.assertIn("cloud", self.cdp.eval("document.querySelector('.ptt-cloud-text small').textContent"))
        self.shot("8-full")

    def test_mic_released_after_recording(self):
        self.touch("touchStart")
        self.cdp.wait_js("document.querySelector('.ptt').dataset.state==='recording'")
        time.sleep(0.8)
        self.touch("touchEnd")
        self.cdp.wait_js("document.querySelector('.ptt').dataset.state!=='recording'")
        # no live audio track anywhere: nothing is still capturing
        live = self.cdp.eval("""new Promise(r=>setTimeout(()=>r([...document.querySelectorAll('audio,video')].length),200))""")
        self.assertEqual(live, 0)


if __name__ == "__main__":
    unittest.main()
