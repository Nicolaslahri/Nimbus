"""obs.py against a fake obs-websocket v5 server (no OBS needed)."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import base64
import hashlib
import json
import os
import socket
import struct
import tempfile
import threading
import time
import unittest

import obs
import quick
from tests.winpaths import assert_mode  # noqa: E402

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


class FakeObs:
    """Speaks just enough obs-websocket v5: handshake, optional auth, requests, events."""

    def __init__(self, password=""):
        self.password = password
        self.state = {"scene": "Starting", "scenes": ["Starting", "Gaming", "Just Chatting"], "stream": False, "record": False,
                      "inputs": [{"inputName": "Mic/Aux", "inputKind": "pulse_input_capture"},
                                 {"inputName": "Desktop Audio", "inputKind": "pulse_output_capture"},
                                 {"inputName": "Logitech C920", "inputKind": "v4l2_input"}],
                      "muted": {}, "cam_on": True, "replay": True}
        self.requests = []
        self.conns = []
        self.srv = socket.socket()
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(5)
        self.port = self.srv.getsockname()[1]
        self.alive = True
        threading.Thread(target=self.accept, daemon=True).start()

    def accept(self):
        while self.alive:
            try:
                s, _ = self.srv.accept()
            except OSError:
                return
            self.conns.append(s)
            threading.Thread(target=self.serve, args=(s,), daemon=True).start()

    def send(self, s, obj, op=1):
        data = json.dumps(obj).encode()
        n = len(data)
        head = bytes([0x80 | op]) + (bytes([n]) if n < 126 else b"\x7e" + struct.pack(">H", n) if n < 65536 else b"\x7f" + struct.pack(">Q", n))
        s.sendall(head + data)

    def read(self, s, buf):
        def need(n):
            while len(buf) < n:
                c = s.recv(65536)
                if not c:
                    raise ConnectionError
                buf.extend(c)
            out = bytes(buf[:n])
            del buf[:n]
            return out
        b0, b1 = need(2)
        n = b1 & 0x7F
        if n == 126:
            n = struct.unpack(">H", need(2))[0]
        elif n == 127:
            n = struct.unpack(">Q", need(8))[0]
        mask = need(4)
        data = bytearray(need(n))
        for i in range(n):
            data[i] ^= mask[i % 4]
        return b0 & 0x0F, bytes(data)

    def serve(self, s):
        buf = bytearray()
        try:
            while b"\r\n\r\n" not in buf:
                buf.extend(s.recv(4096))
            head = bytes(buf).split(b"\r\n\r\n")[0].decode()
            del buf[:len(head) + 4]
            key = [ln.split(":")[1].strip() for ln in head.split("\r\n") if ln.lower().startswith("sec-websocket-key")][0]
            acc = base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()
            s.sendall(f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: {acc}\r\n"
                      "Sec-WebSocket-Protocol: obswebsocket.json\r\n\r\n".encode())
            hello = {"obsWebSocketVersion": "5.5.0", "rpcVersion": 1}
            if self.password:
                salt, chal = "salty", "challenge"
                hello["authentication"] = {"challenge": chal, "salt": salt}
                secret = base64.b64encode(hashlib.sha256((self.password + salt).encode()).digest()).decode()
                want = base64.b64encode(hashlib.sha256((secret + chal).encode()).digest()).decode()
            self.send(s, {"op": 0, "d": hello})
            op, data = self.read(s, buf)
            if op != 1:  # the client gave up before identifying (no password)
                return
            ident = json.loads(data)["d"]
            if self.password and ident.get("authentication") != want:
                s.sendall(bytes([0x88, 2]) + struct.pack(">H", 4009))
                return
            self.send(s, {"op": 2, "d": {"negotiatedRpcVersion": 1}})
            while True:
                op, data = self.read(s, buf)
                if op == 8:
                    return
                if op != 1:
                    continue
                d = json.loads(data)["d"]
                self.requests.append(d["requestType"])
                ok, code, res = self.handle(s, d["requestType"], d.get("requestData") or {})
                st = {"result": ok, "code": 100 if ok else code[0]}
                if not ok:
                    st["comment"] = code[1]
                self.send(s, {"op": 7, "d": {"requestType": d["requestType"], "requestId": d["requestId"], "requestStatus": st, "responseData": res}})
        except (ConnectionError, OSError):
            return

    def event(self, kind, data):
        for s in list(self.conns):
            try:
                self.send(s, {"op": 5, "d": {"eventType": kind, "eventIntent": 1, "eventData": data}})
            except OSError:
                pass

    def handle(self, s, kind, d):
        st = self.state
        if kind == "GetSceneList":
            return True, 0, {"currentProgramSceneName": st["scene"], "scenes": [{"sceneName": n, "sceneIndex": i} for i, n in reversed(list(enumerate(st["scenes"])))]}
        if kind == "GetStreamStatus":
            return True, 0, {"outputActive": st["stream"], "outputTimecode": "00:12:03.123", "outputSkippedFrames": 4}
        if kind == "GetRecordStatus":
            return True, 0, {"outputActive": st["record"], "outputPaused": False, "outputTimecode": "00:03:11.000"}
        if kind == "SetCurrentProgramScene":
            if d["sceneName"] not in st["scenes"]:
                return False, (600, "No scene was found"), {}
            st["scene"] = d["sceneName"]
            return True, 0, {}
        if kind == "GetCurrentProgramScene":
            return True, 0, {"currentProgramSceneName": st["scene"]}
        if kind in ("StartStream", "StopStream"):
            st["stream"] = kind == "StartStream"
            return True, 0, {}
        if kind in ("StartRecord", "StopRecord"):
            st["record"] = kind == "StartRecord"
            return True, 0, {"outputPath": "/videos/2026-12-19 10-00-00.mkv"} if kind == "StopRecord" else {}
        if kind == "GetInputList":
            return True, 0, {"inputs": st["inputs"]}
        if kind == "SetInputMute":
            st["muted"][d["inputName"]] = d["inputMuted"]
            return True, 0, {}
        if kind == "ToggleInputMute":
            st["muted"][d["inputName"]] = not st["muted"].get(d["inputName"], False)
            return True, 0, {"inputMuted": st["muted"][d["inputName"]]}
        if kind == "GetSceneItemList":
            return True, 0, {"sceneItems": [{"sceneItemId": 7, "sourceName": "Logitech C920", "sceneItemEnabled": st["cam_on"]},
                                             {"sceneItemId": 8, "sourceName": "Desktop Audio", "sceneItemEnabled": True}]}
        if kind == "SetSceneItemEnabled":
            st["cam_on"] = d["sceneItemEnabled"]
            return True, 0, {}
        if kind == "SaveReplayBuffer":
            return (True, 0, {}) if st["replay"] else (False, (604, "The replay buffer is not active"), {})
        if kind == "GetLastReplayBufferReplay":
            return True, 0, {"savedReplayPath": "/videos/Replay 10-00.mkv"}
        if kind == "GetSourceScreenshot":
            return True, 0, {"imageData": "data:image/png;base64," + base64.b64encode(b"\x89PNGfake").decode()}
        return False, (204, "Unknown request type"), {}

    def stop(self):
        self.alive = False
        self.srv.close()
        for s in self.conns:
            try:
                s.close()
            except OSError:
                pass


def say(r):
    return r["say"]


class Base(unittest.TestCase):
    password = ""

    def setUp(self):
        self.srv = FakeObs(self.password)
        self.tmp = tempfile.mkdtemp()
        self.c = obs.Obs({"host": "127.0.0.1", "port": self.srv.port, "confirm_seconds": 0, "password_file": os.path.join(self.tmp, "pw")})
        obs._client = self.c
        self.addCleanup(self.srv.stop)
        self.addCleanup(self.c.disconnect)
        self.emitted = []

    def do(self, text):
        m = quick.match(text)
        self.assertIsNotNone(m, text)
        return obs.run(m[1], lambda *a: self.emitted.append(a))


class Words(unittest.TestCase):
    def test_phrases(self):
        cases = {"switch to scene Gaming": ("obs_scene", "name", "Gaming"), "go to the just chatting scene": ("obs_scene", "name", "just chatting"),
                 "Nimbus, please go live": ("obs_stream", "on", True), "end the stream": ("obs_stream", "on", False),
                 "start recording": ("obs_record", "on", True), "stop recording in OBS": ("obs_record", "on", False),
                 "mute desktop audio in obs": ("obs_mute", "source", "desktop audio"), "unmute mic in obs": ("obs_mute", "state", "unmute"),
                 "toggle webcam": ("obs_webcam", "state", "toggle"), "hide my camera": ("obs_webcam", "state", "off"),
                 "turn the webcam on": ("obs_webcam", "state", "on"), "save the replay": ("obs_replay", None, None),
                 "screenshot the scene": ("obs_shot", None, None), "are we live": ("obs_status", None, None)}
        for text, (do, k, v) in cases.items():
            m = quick.match(text)
            self.assertIsNotNone(m, text)
            self.assertEqual(m[1]["do"], do, text)
            if k:
                self.assertEqual(m[1][k], v, text)

    def test_other_rules_win(self):
        self.assertEqual(quick.match("mute the mic")[1]["do"], "mic")
        self.assertEqual(quick.match("take a screenshot")[1]["do"], "screenshot")
        self.assertIsNone(quick.match("switch to chrome"))

    def test_fuzzy(self):
        names = ["Starting Soon", "Gaming", "Just Chatting", "BRB"]
        self.assertEqual(obs.best_match("gaming", names), "Gaming")
        self.assertEqual(obs.best_match("chat", names), "Just Chatting")
        self.assertEqual(obs.best_match("just chating", names), "Just Chatting")
        self.assertEqual(obs.best_match("the starting scene", names), "Starting Soon")
        self.assertEqual(obs.best_match("be right back", names) or "none", "none")
        self.assertEqual(obs.best_match("microphone", ["Desktop Audio", "Mic/Aux"]), "Mic/Aux")


class Commands(Base):
    def test_scene(self):
        self.assertEqual(say(self.do("switch to scene gaming")), "Switched to Gaming")
        self.assertEqual(self.srv.state["scene"], "Gaming")
        self.assertEqual(say(self.do("switch to scene gaming")), "Already on Gaming")
        self.assertIn("No scene called", say(self.do("go to the zebra scene")))

    def test_scene_made_after_connect(self):
        self.do("go live" if False else "switch to scene gaming")
        self.srv.state["scenes"].append("Interview")
        self.assertEqual(say(self.do("switch to the interview scene")), "Switched to Interview")

    def test_stream_and_record(self):
        self.assertEqual(say(self.do("go live")), "You're live")
        self.assertTrue(self.srv.state["stream"])
        self.assertEqual(say(self.do("go live")), "Already live")
        self.assertEqual(say(self.do("stop the stream")), "Stream ended")
        self.assertFalse(self.srv.state["stream"])
        self.assertEqual(say(self.do("start recording")), "Recording")
        self.assertEqual(self.do("stop recording")["card"]["text"], "2026-12-19 10-00-00.mkv")
        self.assertEqual(say(self.do("stop recording")), "Not recording")

    def test_going_live_waits_then_can_be_cancelled(self):
        self.c.cfg["confirm_seconds"] = 5
        r = self.do("go live")
        self.assertEqual(r["card"]["countdown"], 5)
        self.assertFalse(self.srv.state["stream"])
        self.assertTrue(quick.cancel_power())  # "stop" / Esc twice
        time.sleep(0.1)
        self.assertFalse(self.srv.state["stream"])

    def test_going_live_after_wait(self):
        self.c.cfg["confirm_seconds"] = 0.2
        self.do("go live")
        time.sleep(0.6)
        self.assertTrue(self.srv.state["stream"])
        self.assertTrue(any(e[0] == "say" and e[1] == "You're live" for e in self.emitted))

    def test_mute(self):
        self.assertEqual(say(self.do("mute the mic in obs")), "Mic/Aux muted")
        self.assertTrue(self.srv.state["muted"]["Mic/Aux"])
        self.assertEqual(say(self.do("unmute microphone in obs")), "Mic/Aux unmuted")
        self.assertEqual(say(self.do("mute desktop audio in obs")), "Desktop Audio muted")
        self.assertIn("No source called", say(self.do("mute the banana in obs")))

    def test_webcam(self):
        self.assertEqual(say(self.do("toggle webcam")), "Webcam off")
        self.assertFalse(self.srv.state["cam_on"])
        self.assertEqual(say(self.do("show my webcam")), "Webcam on")
        self.assertEqual(say(self.do("turn the camera off")), "Webcam off")

    def test_replay(self):
        self.assertEqual(say(self.do("save the replay")), "Replay saved")
        self.srv.state["replay"] = False
        self.assertIn("replay buffer isn't running", say(self.do("save replay")))

    def test_screenshot(self):
        old = quick.HOME
        quick.HOME = self.tmp
        self.addCleanup(setattr, quick, "HOME", old)
        r = self.do("screenshot the scene")
        with open(r["card"]["path"], "rb") as f:
            self.assertEqual(f.read(), b"\x89PNGfake")

    def test_status(self):
        r = self.do("obs status")
        self.assertEqual(r["card"]["title"], "OBS Idle")
        self.srv.state.update(stream=True, record=True)
        self.c.disconnect()
        r = self.do("are we live")
        self.assertEqual(r["card"]["title"], "OBS Live 00:12:03 · Recording 00:03:11")
        self.assertIn("4 dropped frames", r["card"]["text"])

    def test_events_update_cache(self):
        self.do("obs status")
        self.srv.event("CurrentProgramSceneChanged", {"sceneName": "Gaming"})
        self.srv.event("StreamStateChanged", {"outputActive": True, "outputState": "OBS_WEBSOCKET_OUTPUT_STARTED"})
        for _ in range(50):
            if self.c.streaming:
                break
            time.sleep(0.01)
        self.assertEqual((self.c.scene, self.c.streaming), ("Gaming", True))
        before = len(self.srv.requests)
        self.assertEqual(say(self.do("go live")), "Already live")  # answered from the cache: no request
        self.assertEqual(len(self.srv.requests), before)


class Connection(Base):
    def test_reconnects_after_drop(self):
        self.do("obs status")
        for s in self.srv.conns:
            s.close()
        time.sleep(0.05)
        self.assertEqual(say(self.do("switch to scene gaming")), "Switched to Gaming")

    def test_background_reconnect(self):
        self.do("obs status")
        self.c.disconnect()
        orig = obs.Obs._watch
        self.assertTrue(self.c.wanted)
        # the watchdog retries without any command: shorten its first sleep
        real_sleep = time.sleep
        obs.time.sleep = lambda s: real_sleep(0.02)
        self.addCleanup(setattr, obs.time, "sleep", real_sleep)
        self.c._start_watchdog()
        for _ in range(100):
            if self.c.up:
                break
            real_sleep(0.02)
        self.assertTrue(self.c.up)

    def test_obs_not_running(self):
        c = obs.Obs({"host": "127.0.0.1", "port": 1})
        obs._client = c
        self.assertIn("OBS isn't reachable", say(obs.run({"do": "obs_status"}, None)))


class Auth(Base):
    password = "hunter2"

    def test_password_file(self):
        obs.set_password.__doc__
        with open(os.path.join(self.tmp, "pw"), "w") as f:
            f.write("hunter2\n")
        self.assertEqual(say(self.do("obs status")).split(",")[0], "OBS: idle")

    def test_missing_password(self):
        os.environ.pop("NIMBUS_OBS_PASSWORD", None)
        self.assertIn("wants a password", say(self.do("obs status")))

    def test_wrong_password(self):
        with open(os.path.join(self.tmp, "pw"), "w") as f:
            f.write("nope")
        self.assertIn("password is wrong", say(self.do("obs status")))

    def test_env_password(self):
        os.environ["NIMBUS_OBS_PASSWORD"] = "hunter2"
        self.addCleanup(os.environ.pop, "NIMBUS_OBS_PASSWORD", None)
        self.assertEqual(say(self.do("obs status")).split(",")[0], "OBS: idle")

    def test_set_password_is_private(self):
        c = obs.Obs({"password_file": os.path.join(self.tmp, "sub", "p")})
        obs._client = c
        path = obs.set_password("x")
        if os.name == "posix":
            assert_mode(self, path, 0o600)


class Speed(Base):
    def test_ten_commands_under_100ms_each(self):
        self.do("obs status")  # connection already open, as it is after the first command
        phrases = ["switch to scene gaming", "switch to scene starting", "mute the mic in obs", "unmute the mic in obs",
                   "toggle webcam", "toggle webcam", "start recording", "stop recording", "save the replay", "obs status"]
        t_all = time.perf_counter()
        for p in phrases:
            t = time.perf_counter()
            self.do(p)
            self.assertLess(time.perf_counter() - t, 0.1, p)
        print(f"\nten OBS commands: {(time.perf_counter() - t_all) * 1000:.1f} ms total")

    def test_first_command_includes_connect(self):
        t = time.perf_counter()
        self.do("switch to scene gaming")
        self.assertLess(time.perf_counter() - t, 0.1)


class Framing(unittest.TestCase):
    def test_large_message(self):
        srv = FakeObs()
        self.addCleanup(srv.stop)
        c = obs.Obs({"host": "127.0.0.1", "port": srv.port})
        self.addCleanup(c.disconnect)
        srv.state["scenes"] = ["Scene %d " % i + "x" * 40 for i in range(3000)]  # > 64 KB response
        self.assertEqual(len(c.call("GetSceneList")["scenes"]), 3000)


if __name__ == "__main__":
    unittest.main()
