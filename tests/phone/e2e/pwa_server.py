"""A loopback server for the browser tests: the real phone gateway, auth, pairing, bridge, approvals, audio, share, screen.

Everything the phone talks to is the production code from phone/ on 127.0.0.1 with a random port and tls off:
  phone.gateway.Gateway (transport, limits, static files, WebSocket), phone.auth + devices + pairing (QR secret, per-device
  keys, signed requests), phone.bridge + approvals (ring replay, first-answer-wins confirms, signed extreme confirms),
  phone.audio.AudioIngest, phone.share.ShareService, phone.screen.ScreenManager + consent.
Faked: the daemon (fakes.FakeDaemon), speech-to-text (a canned transcript), the screen grabber (a tiny JPEG), the PC bar
(events are recorded in `pc_events`). The glue that nimbusd will own is `E2eApi` below.
"""
import base64
import os
import shutil
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import fakes  # noqa: E402,F401  (sets QT_QPA_PLATFORM, puts the repo root on sys.path)
from fakes import PyApi, Stack  # noqa: E402

from phone import audio, consent, gateway as G, screen, share  # noqa: E402

WEB = os.path.abspath(os.path.join(HERE, "..", "..", "..", "phone", "web"))
SYSTEM_FILES = ("system.html", "system.js", "e2e.css")


class FakeCapturer:
    """Always available; each grab is a different tiny JPEG (so the session keeps sending)."""

    def __init__(self):
        self.n = 0
        self.base = base64.b64decode("/9j/4AAQSkZJRgABAQEASABIAAD/2wBDAAMCAgICAgMCAgIDAwMDBAYEBAQEBAgGBgUGCQgKCgkICQkKDA8MCgsOCwkJDRENDg8QEBEQCgwSExIQEw8QEBD/yQALCAABAAEBAREA/8wABgAQEAX/2gAIAQEAAD8A0s8g/9k=")

    def available(self):
        return True

    def grab(self):
        self.n += 1
        return self.base[:-2] + self.n.to_bytes(2, "big") + b"\xff\xd9", 2, 2


class E2eApi(PyApi):
    """fakes.PyApi plus the audio, share and screen routes."""

    def __init__(self, stack):
        super().__init__(stack.bridge, stack.approvals, stack.registry, stack.daemon)
        self.stack = stack
        self.transcript = "play some jazz"
        self.pc_events = []
        self.capturer = FakeCapturer()
        os.makedirs(os.path.join(stack.tmp, "audio"), exist_ok=True)
        self.audio = audio.AudioIngest(self._start_task, lambda d, f: self.gateway.send_to(d, f),
                                       lambda path, lang: self.transcript, root=os.path.join(stack.tmp, "audio"))
        self.share = share.ShareService(share.bridge_submit(stack.bridge), folder=os.path.join(stack.tmp, "share"))
        stack.bridge.attach_roots = [self.share.qdir]
        self.screen = screen.ScreenManager(lambda d, m: self.gateway.send_to(d, m) > 0,
                                           lambda ev, d: self.pc_events.append((ev, d)), capturer=self.capturer,
                                           locked=lambda: False, max_s=120, idle_s=30)

    def _start_task(self, text, source="phone", device=None):
        return self.bridge.handle({"t": "task", "text": text}, device=self.registry.get(device)["name"] if device else "phone")

    def on_frame(self, device_id, frame, reply):
        t = frame.get("t", "")
        dev = self.registry.get(device_id)
        if dev and t.startswith("audio_"):
            self.frames.append((device_id, frame))
            self.audio.handle(device_id, frame)
        elif dev and t.startswith("screen_"):
            self.frames.append((device_id, frame))
            self.screen.handle(device_id, dev["name"], frame)
        else:
            super().on_frame(device_id, frame, reply)

    def on_disconnect(self, device_id):
        super().on_disconnect(device_id)
        self.audio.drop_device(device_id)
        self.screen.on_disconnect(device_id)

    def handle_api(self, device_id, req):
        self.api_calls.append((device_id, req.method, req.path))
        if req.path.startswith("/api/share"):
            return self.share.handle_request(device_id, req)
        if req.path == "/api/audio" and req.method == "POST":
            try:
                return 200, {"ok": True, "text": self.audio.transcribe_clip(device_id, req.header("content-type"), req.body)}
            except audio.AudioError as e:
                return 400, {"ok": False, "error": str(e)}
        return super().handle_api(device_id, req)


class PwaServer:
    def __init__(self):
        self.stack = Stack(web_dir=self._web_copy_dir())
        self.stack.api = None  # replaced below
        self.stack.gateway.stop()
        self.stack.api = E2eApi(self.stack)
        self.port = None
        self._start_gateway(0)
        self.origin = f"http://127.0.0.1:{self.port}"

    def _web_copy_dir(self):
        import tempfile
        d = tempfile.mkdtemp(prefix="nimbus-web-")
        self._webdir = d
        shutil.copytree(WEB, d, dirs_exist_ok=True)
        for f in SYSTEM_FILES:
            shutil.copy(os.path.join(HERE, f), d)
        return d

    def _start_gateway(self, port):
        st = self.stack
        os.environ["NIMBUS_PHONE_CONSENT"] = os.path.join(st.tmp, "consent.json")
        consent.reset_cache()
        cfg = {"enabled": True, "port": port, "tls": "off", "ws_ping_s": 5}
        gw = G.Gateway(st.api, st.pyauth, cfg, state_dir=st.tmp, web_dir=self._webdir, binds=[("127.0.0.1", "local")])
        st.api.gateway = gw
        st.gateway = gw
        st.registry.on_revoke(lambda d: gw.close_device(d, "revoked"))
        gw.start()
        self.port = gw.port()

    # ---- the PC side
    @property
    def app(self):
        return self

    @property
    def daemon(self):
        return self.stack.daemon

    @property
    def registry(self):
        return self.stack.registry

    @property
    def screen(self):
        return self.stack.api.screen

    @property
    def capturer(self):
        return self.stack.api.capturer

    @property
    def pc_events(self):
        return self.stack.api.pc_events

    @property
    def tmp(self):
        return self.stack.tmp

    @property
    def share_service(self):
        return self.stack.api.share

    def set_transcript(self, text):
        self.stack.api.transcript = text

    def open_pairing(self):
        return self.stack.pairing.start()["secret"]

    def pair_link(self, secret=None, fp=""):
        secret = secret or self.stack.pairing._window["secret"]
        return self.stack.pairing.qr_payload(self.origin, secret, fp)

    def pending_cards(self):
        return self.stack.pairing.pending()

    def approve(self, rid):
        return self.stack.pairing.approve(rid)

    def deny(self, rid):
        return self.stack.pairing.deny(rid)

    def pc_answer_screen(self, ok=True):
        rid = self.screen.approvals.pending()[0]["id"]
        return self.screen.answer(rid, ok, by="pc")

    paused = False

    def pause(self):
        """The PC goes unreachable (listener closed, sockets dropped)."""
        if not self.paused:
            self.stack.gateway.stop()
            self.paused = True

    def resume(self):
        if self.paused:
            self._start_gateway(self.port)
            self.paused = False

    def close(self):
        try:
            self.screen.shutdown()
            self.stack.api.audio.close()
        except Exception:  # noqa: BLE001
            pass
        self.stack.close()
        shutil.rmtree(self._webdir, ignore_errors=True)
        os.environ.pop("NIMBUS_PHONE_CONSENT", None)
        consent.reset_cache()
