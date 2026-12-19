"""OBS control for Nimbus over obs-websocket v5 (OBS 28+ has it built in: Tools > WebSocket Server Settings).

Instant commands, no AI: switch scene (fuzzy name), go live / stop stream, start / stop recording, mute / unmute a
source, toggle the webcam source, save the replay buffer, screenshot the scene, status card.

  match(text) -> args dict or None      the words (quick.match calls this after its own rules)
  run(args, emit) -> {say, card}        doing it (quick.run calls this for every "obs_*" action)

Pure standard library: a small RFC 6455 websocket client lives in this file, so nothing needs installing and it
behaves the same on Linux, Windows and macOS. One connection is kept open (a background thread reads events and
keeps scene / source lists and stream / record state fresh), so a command is one round trip on localhost.

Setup (all optional, defaults are OBS's own): ~/.config/nimbus/config.json  {"obs": {"host": "127.0.0.1", "port": 4455,
"password_file": "~/.config/nimbus/obs-password", "confirm_seconds": 5}}. The password is never kept in config.json:
put it in the password file (chmod 600) with `python3 obs.py set-password`, or in $NIMBUS_OBS_PASSWORD.
Going live and ending a stream are public, so they wait confirm_seconds (default 5) and say stop / Esc twice cancels.
"""
from __future__ import annotations

import base64
import difflib
import hashlib
import json
import os
import re
import socket
import struct
import sys
import threading
import time
import uuid

import quick

DEFAULT_PORT = 4455
# obs-websocket event groups: General 1, Config 2, Scenes 4, Inputs 8, Outputs 64 (what the caches need)
EVENTS = 1 | 2 | 4 | 8 | 64
WEBCAM_KINDS = ("v4l2_input", "dshow_input", "av_capture_input", "av_capture_input_v2", "pipewire-camera-source",
                "macos-avcapture", "macos-avcapture-fast")


class ObsError(Exception):
    """Anything that goes wrong talking to OBS; the message is fit to say to the user."""


class ObsDown(ObsError):
    pass


class ObsAuth(ObsError):
    pass


# ================================================================ websocket client (RFC 6455, just enough)

class WebSocket:
    def __init__(self, host: str, port: int, timeout: float = 2.0, subprotocol: str = "obswebsocket.json") -> None:
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.send_lock = threading.Lock()
        self.close_code = 0
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall((f"GET / HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                           f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n"
                           f"Sec-WebSocket-Protocol: {subprotocol}\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.sock.recv(1024)
            if not chunk:
                raise ObsError("OBS closed the connection while connecting")
            head += chunk
            if len(head) > 16384:
                raise ObsError("not an obs-websocket server")
        head, _, self._buf = head.partition(b"\r\n\r\n")
        lines = head.decode("latin-1").split("\r\n")
        if " 101 " not in lines[0] + " ":
            raise ObsError(f"not a websocket server ({lines[0][:60]})")
        want = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
        got = {k.strip().lower(): v.strip() for k, _, v in (ln.partition(":") for ln in lines[1:])}
        if got.get("sec-websocket-accept") != want:
            raise ObsError("bad websocket handshake")

    def _read(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self.sock.recv(max(65536, n - len(self._buf)))
            if not chunk:
                raise ConnectionError("closed")
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def send(self, text: str, opcode: int = 0x1) -> None:
        data = text.encode() if isinstance(text, str) else text
        n = len(data)
        head = bytes([0x80 | opcode])
        head += (bytes([0x80 | n]) if n < 126 else b"\xfe" + struct.pack(">H", n) if n < 65536
                 else b"\xff" + struct.pack(">Q", n))
        mask = os.urandom(4)
        masked = (int.from_bytes(data, "big") ^ int.from_bytes((mask * (n // 4 + 1))[:n], "big")).to_bytes(n, "big") if n else b""
        with self.send_lock:
            self.sock.sendall(head + mask + masked)

    def recv(self) -> str:
        """The next text message (answers pings, joins fragments); raises ConnectionError when the socket closes."""
        parts: list[bytes] = []
        while True:
            b0, b1 = self._read(2)
            fin, op, n = b0 & 0x80, b0 & 0x0F, b1 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._read(8))[0]
            if n > 128 * 1024 * 1024:
                raise ConnectionError("frame too large")
            mask = self._read(4) if b1 & 0x80 else b""
            data = self._read(n)
            if mask:
                data = (int.from_bytes(data, "big") ^ int.from_bytes((mask * (n // 4 + 1))[:n], "big")).to_bytes(n, "big")
            if op == 0x8:
                self.close_code = struct.unpack(">H", data[:2])[0] if len(data) >= 2 else 1005
                raise ConnectionError(f"closed {self.close_code}")
            if op == 0x9:
                self.send(data, 0xA)
                continue
            if op == 0xA:
                continue
            parts.append(data)
            if fin:
                return b"".join(parts).decode("utf-8", "replace")

    def close(self) -> None:
        try:
            self.send(struct.pack(">H", 1000), 0x8)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


# ================================================================ names

def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", " ", s.lower()).strip()


def _toks(s: str) -> list[str]:
    return _norm(s).split()


ALIASES = {"microphone": "mic", "mike": "mic", "webcam": "cam", "camera": "cam", "desktop": "desktop", "game": "game"}


def best_match(query: str, names: list[str]) -> str | None:
    """The name a person meant: exact, then starts-with, all words inside, substring, then close spelling."""
    q = _norm(query)
    q = re.sub(r"^(?:the|my)\s+", "", q)
    q = re.sub(r"\s+(?:scene|source|input)$", "", q)
    if not q or not names:
        return None
    qa = " ".join(ALIASES.get(t, t) for t in q.split())
    norm = {n: _norm(n) for n in names}
    alias = {n: " ".join(ALIASES.get(t, t) for t in v.split()) for n, v in norm.items()}
    for test in (lambda n: norm[n] == q or alias[n] == qa,
                 lambda n: norm[n].startswith(q) or alias[n].startswith(qa),
                 lambda n: all(t in alias[n].split() or any(w.startswith(t) for w in alias[n].split()) for t in qa.split()),
                 lambda n: q in norm[n] or qa in alias[n]):
        hits = [n for n in names if test(n)]
        if hits:
            return min(hits, key=lambda n: (len(norm[n]), n))
    scored = [(difflib.SequenceMatcher(None, q, norm[n]).ratio(), n) for n in names]
    score, name = max(scored)
    return name if score >= 0.6 else None


# ================================================================ the connection

class Obs:
    def __init__(self, cfg: dict | None = None) -> None:
        self.cfg = cfg
        self.ws: WebSocket | None = None
        self.lock = threading.RLock()          # connect / disconnect
        self.pending: dict[str, list] = {}
        self.scenes: list[str] = []
        self.inputs: list[dict] = []
        self.scene = ""
        self.streaming = False
        self.recording = False
        self.muted: dict[str, bool] = {}
        self.inputs_stale = True
        self.version = ""
        self.wanted = False
        self.watchdog: threading.Thread | None = None

    # ---- config
    def conf(self) -> dict:
        c = self.cfg if self.cfg is not None else quick._config().get("obs") or {}
        return c if isinstance(c, dict) else {}

    def password(self) -> str:
        c = self.conf()
        if os.environ.get("NIMBUS_OBS_PASSWORD"):
            return os.environ["NIMBUS_OBS_PASSWORD"]
        path = key_path(c.get("password_file") or os.path.join(quick.CONFIG_DIR, "obs-password"))
        try:
            with open(path, encoding="utf-8") as f:
                return f.read().strip()
        except OSError:
            return ""

    # ---- connect
    @property
    def up(self) -> bool:
        return self.ws is not None

    def connect(self) -> None:
        with self.lock:
            if self.ws:
                return
            c = self.conf()
            host, port = c.get("host") or "127.0.0.1", int(c.get("port") or DEFAULT_PORT)
            try:
                ws = WebSocket(host, port, timeout=float(c.get("connect_timeout") or 2.0))
            except (OSError, ObsError) as e:
                raise ObsDown("OBS isn't reachable. Open OBS and turn on Tools > WebSocket Server Settings > "
                              f"Enable WebSocket server ({host}:{port})") from e
            try:
                hello = json.loads(ws.recv())
                ident: dict = {"rpcVersion": 1, "eventSubscriptions": EVENTS}
                auth = (hello.get("d") or {}).get("authentication")
                if auth:
                    pw = self.password()
                    if not pw:
                        raise ObsAuth("OBS wants a password. Put it in " + os.path.join(quick.CONFIG_DIR, "obs-password")
                                      + " (run: python3 obs.py set-password)")
                    secret = base64.b64encode(hashlib.sha256((pw + auth["salt"]).encode()).digest()).decode()
                    ident["authentication"] = base64.b64encode(hashlib.sha256((secret + auth["challenge"]).encode()).digest()).decode()
                ws.send(json.dumps({"op": 1, "d": ident}))
                msg = json.loads(ws.recv())
                if msg.get("op") != 2:
                    raise ObsError("OBS did not accept the connection")
                self.version = (hello.get("d") or {}).get("obsWebSocketVersion", "")
            except ConnectionError as e:
                ws.close()
                if getattr(ws, "close_code", 0) == 4009:
                    raise ObsAuth("OBS says the WebSocket password is wrong") from e
                raise ObsDown("OBS closed the connection") from e
            except (ObsError, ValueError, OSError):
                ws.close()
                raise
            ws.sock.settimeout(None)
            self.ws = ws
            threading.Thread(target=self._reader, args=(ws,), daemon=True, name="obs-reader").start()
        self._prime()

    def _prime(self) -> None:
        r = self.call("GetSceneList")
        self.scenes = [s["sceneName"] for s in reversed(r.get("scenes", []))]
        self.scene = r.get("currentProgramSceneName", "")
        self.streaming = bool(self.call("GetStreamStatus").get("outputActive"))
        self.recording = bool(self.call("GetRecordStatus").get("outputActive"))
        self.inputs_stale = True

    def disconnect(self) -> None:
        with self.lock:
            ws, self.ws = self.ws, None
        if ws:
            ws.close()
        self._fail_pending("OBS disconnected")

    def _fail_pending(self, why: str) -> None:
        for slot in list(self.pending.values()):
            slot[1] = ObsDown(why)
            slot[0].set()

    def _reader(self, ws: WebSocket) -> None:
        try:
            while True:
                msg = json.loads(ws.recv())
                op, d = msg.get("op"), msg.get("d") or {}
                if op == 7:
                    slot = self.pending.get(d.get("requestId"))
                    if slot:
                        slot[1] = d
                        slot[0].set()
                elif op == 5:
                    self._event(d.get("eventType", ""), d.get("eventData") or {})
        except (ConnectionError, OSError, ValueError):
            pass
        finally:
            with self.lock:
                if self.ws is ws:
                    self.ws = None
            ws.close()
            self._fail_pending("OBS disconnected")
            self._start_watchdog()

    def _event(self, kind: str, d: dict) -> None:
        if kind == "CurrentProgramSceneChanged":
            self.scene = d.get("sceneName", self.scene)
        elif kind == "SceneListChanged":
            self.scenes = [s["sceneName"] for s in reversed(d.get("scenes", []))]
        elif kind == "StreamStateChanged":
            self.streaming = bool(d.get("outputActive"))
        elif kind == "RecordStateChanged":
            self.recording = bool(d.get("outputActive"))
        elif kind == "InputMuteStateChanged":
            self.muted[d.get("inputName", "")] = bool(d.get("inputMuted"))
        elif kind in ("InputCreated", "InputRemoved", "InputNameChanged"):
            self.inputs_stale = True
        elif kind == "ExitStarted":
            self.disconnect()

    # ---- auto reconnect: after the first successful connection, keep trying (1 s, doubling to 30 s)
    def _start_watchdog(self) -> None:
        if not self.wanted or (self.watchdog and self.watchdog.is_alive()):
            return
        self.watchdog = threading.Thread(target=self._watch, daemon=True, name="obs-reconnect")
        self.watchdog.start()

    def _watch(self) -> None:
        delay = 1.0
        while self.wanted and not self.up:
            time.sleep(delay)
            try:
                self.connect()
                return
            except ObsAuth:
                return
            except Exception:  # noqa: BLE001
                delay = min(delay * 2, 30.0)

    # ---- requests
    def call(self, kind: str, data: dict | None = None, timeout: float = 5.0) -> dict:
        """One request; returns responseData. Reconnects once if the connection had dropped."""
        for attempt in (0, 1):
            if not self.ws:
                self.connect()
            ws = self.ws
            if ws is None:
                raise ObsDown("OBS is not connected")
            rid = uuid.uuid4().hex[:12]
            slot: list = [threading.Event(), None]
            self.pending[rid] = slot
            try:
                try:
                    ws.send(json.dumps({"op": 6, "d": {"requestType": kind, "requestId": rid, **({"requestData": data} if data else {})}}))
                except OSError:
                    raise ObsDown("OBS disconnected") from None
                if not slot[0].wait(timeout):
                    raise ObsError(f"OBS did not answer {kind}")
                res = slot[1]
                if isinstance(res, ObsDown):
                    raise res
            except ObsDown:
                self.disconnect()
                if attempt:
                    raise
                continue
            finally:
                self.pending.pop(rid, None)
            if isinstance(res, ObsError):
                raise res
            st = res.get("requestStatus") or {}
            if not st.get("result"):
                raise ObsError(st.get("comment") or f"OBS refused {kind} (code {st.get('code')})", )
            self.wanted = True
            return res.get("responseData") or {}
        raise ObsDown("OBS is not connected")

    # ---- lookups (cached; one refresh on a miss so a scene made a second ago is found)
    def scene_named(self, query: str) -> str:
        if not self.ws:
            self.connect()
        name = best_match(query, self.scenes)
        if not name:
            self.scenes = [s["sceneName"] for s in reversed(self.call("GetSceneList").get("scenes", []))]
            name = best_match(query, self.scenes)
        if not name:
            raise ObsError(f"No scene called {query} in OBS" + (f" (you have {', '.join(self.scenes[:6])})" if self.scenes else ""))
        return name

    def input_list(self, refresh: bool = False) -> list[dict]:
        if refresh or self.inputs_stale or not self.inputs:
            self.inputs = self.call("GetInputList").get("inputs", [])
            self.inputs_stale = False
        return self.inputs

    def input_named(self, query: str, kinds: tuple[str, ...] = ()) -> str:
        pool = lambda: [i["inputName"] for i in self.input_list() if not kinds or i.get("inputKind") in kinds]  # noqa: E731
        name = best_match(query, pool())
        if not name:
            self.inputs_stale = True
            name = best_match(query, pool())
        if not name:
            raise ObsError(f"No source called {query} in OBS")
        return name


def key_path(path: str) -> str:
    path = os.path.expanduser(path)
    m = re.match(r"^.*[\\/]\.config[\\/]nimbus[\\/](.+)$", path)
    return os.path.join(quick.CONFIG_DIR, m.group(1)) if m else path


_client = Obs()


def client() -> Obs:
    return _client


# ================================================================ the commands

def _dur(tc: str) -> str:
    return (tc or "").split(".")[0] or "00:00:00"


def _card(icon: str, title: str, text: str = "") -> dict:
    return {"type": "info", "icon": icon, "title": title, "text": text}


def set_scene(c: Obs, name: str) -> dict:
    scene = c.scene_named(name)
    if scene == c.scene:
        return {"say": f"Already on {scene}", "card": _card("movie", scene, "Current scene in OBS")}
    c.call("SetCurrentProgramScene", {"sceneName": scene})
    c.scene = scene
    return {"say": f"Switched to {scene}", "card": _card("movie", scene, "Current scene in OBS")}


def _after(c: Obs, seconds: float, label: str, then, emit) -> dict:
    """Public actions wait a few seconds so a mistake can be cancelled (say stop, or press Esc twice)."""
    if seconds <= 0:
        return then()
    cancel = threading.Event()
    quick._pending_power["cancel"] = cancel

    def go():
        if not cancel.wait(seconds):
            try:
                r = then()
                emit("card", r["card"])
                emit("say", r["say"])
            except ObsError as e:
                emit("say", str(e))
        quick._pending_power.pop("cancel", None)
    threading.Thread(target=go, daemon=True).start()
    return {"say": f"{label} in {int(seconds)} seconds",
            "card": {"type": "info", "icon": "sensors", "title": f"{label} in {int(seconds)} s",
                     "text": "Say stop or press Esc twice to cancel", "countdown": int(seconds)}}


def stream(c: Obs, on: bool, emit) -> dict:
    if on == c.streaming:
        return {"say": "Already live" if on else "Not streaming", "card": _card("sensors", "Live" if on else "Offline")}

    def do():
        c.call("StartStream" if on else "StopStream")
        c.streaming = on
        return {"say": "You're live" if on else "Stream ended", "card": _card("sensors", "Live" if on else "Stream ended", "OBS")}
    return _after(c, float(c.conf().get("confirm_seconds", 5)), "Going live" if on else "Ending the stream", do, emit)


def record(c: Obs, on: bool) -> dict:
    if on == c.recording:
        return {"say": "Already recording" if on else "Not recording", "card": _card("fiber_manual_record", "Recording" if on else "Not recording")}
    if on:
        c.call("StartRecord")
        c.recording = True
        return {"say": "Recording", "card": _card("fiber_manual_record", "Recording", "OBS")}
    path = c.call("StopRecord").get("outputPath", "")
    c.recording = False
    return {"say": "Recording stopped", "card": _card("stop_circle", "Recording saved", os.path.basename(path) or "OBS")}


def mute(c: Obs, source: str, state: str) -> dict:
    name = c.input_named(source)
    if state == "toggle":
        muted = bool(c.call("ToggleInputMute", {"inputName": name}).get("inputMuted"))
    else:
        muted = state == "mute"
        c.call("SetInputMute", {"inputName": name, "inputMuted": muted})
    c.muted[name] = muted
    return {"say": f"{name} {'muted' if muted else 'unmuted'}", "card": _card("mic_off" if muted else "mic", name, "Muted" if muted else "Live")}


def webcam(c: Obs, state: str) -> dict:
    """Show / hide the webcam in the current scene (not unplug it: the source stays, so it comes back at once)."""
    cams = [i["inputName"] for i in c.input_list() if i.get("inputKind") in WEBCAM_KINDS]
    name = best_match("cam", cams) or (cams[0] if cams else None)
    if not name:
        name = c.input_named("webcam")  # a source the user simply called Webcam / Camera
    scene = c.scene or c.call("GetCurrentProgramScene").get("currentProgramSceneName", "")
    items = c.call("GetSceneItemList", {"sceneName": scene}).get("sceneItems", [])
    item = next((i for i in items if i.get("sourceName") == name), None)
    if not item:
        raise ObsError(f"{name} isn't in the {scene} scene")
    on = (not item.get("sceneItemEnabled")) if state == "toggle" else state == "on"
    c.call("SetSceneItemEnabled", {"sceneName": scene, "sceneItemId": item["sceneItemId"], "sceneItemEnabled": on})
    return {"say": f"Webcam {'on' if on else 'off'}", "card": _card("videocam" if on else "videocam_off", "Webcam " + ("on" if on else "off"), f"{name} in {scene}")}


def save_replay(c: Obs) -> dict:
    try:
        c.call("SaveReplayBuffer")
    except ObsError as e:
        if "not active" in str(e).lower() or "not running" in str(e).lower() or "604" in str(e) or "503" in str(e):
            raise ObsError("The replay buffer isn't running. Start it in OBS (Controls > Start Replay Buffer)") from None
        raise
    path = ""
    try:
        path = c.call("GetLastReplayBufferReplay").get("savedReplayPath", "")
    except ObsError:
        pass
    return {"say": "Replay saved", "card": _card("replay", "Replay saved", os.path.basename(path) or "OBS replay buffer")}


def scene_shot(c: Obs) -> dict:
    scene = c.scene or c.call("GetCurrentProgramScene").get("currentProgramSceneName", "")
    img = c.call("GetSourceScreenshot", {"sourceName": scene, "imageFormat": "png", "imageWidth": 1920}, timeout=10).get("imageData", "")
    if "," not in img:
        raise ObsError("OBS sent no picture")
    folder = os.path.join(quick.HOME, "Pictures", "Screenshots")
    os.makedirs(folder, exist_ok=True)
    path, n = os.path.join(folder, time.strftime("OBS %Y-%m-%d %H-%M-%S.png")), 2
    while os.path.exists(path):
        path = os.path.join(folder, time.strftime(f"OBS %Y-%m-%d %H-%M-%S ({n}).png"))
        n += 1
    with open(path, "wb") as f:
        f.write(base64.b64decode(img.split(",", 1)[1]))
    return {"say": f"Saved a picture of {scene}", "card": {"type": "shot", "path": path}}


def status(c: Obs) -> dict:
    s = c.call("GetStreamStatus")
    r = c.call("GetRecordStatus")
    c.streaming, c.recording = bool(s.get("outputActive")), bool(r.get("outputActive"))
    bits = []
    if c.streaming:
        bits.append("Live " + _dur(s.get("outputTimecode", "")))
    if c.recording:
        bits.append(("Paused " if r.get("outputPaused") else "Recording ") + _dur(r.get("outputTimecode", "")))
    head = " · ".join(bits) or "Idle"
    text = f"Scene: {c.scene}"
    if c.streaming and s.get("outputSkippedFrames"):
        text += f" · {s['outputSkippedFrames']} dropped frames"
    return {"say": f"OBS: {head.lower()}, scene {c.scene}", "card": _card("videocam", "OBS " + head, text)}


def run(a: dict, emit) -> dict:
    do, c = a["do"], client()
    try:
        if do == "obs_scene":
            return set_scene(c, a["name"])
        if do == "obs_stream":
            return stream(c, a["on"], emit)
        if do == "obs_record":
            return record(c, a["on"])
        if do == "obs_mute":
            return mute(c, a["source"], a["state"])
        if do == "obs_webcam":
            return webcam(c, a["state"])
        if do == "obs_replay":
            return save_replay(c)
        if do == "obs_shot":
            return scene_shot(c)
        if do == "obs_status":
            return status(c)
    except ObsAuth as e:
        return {"say": str(e), "card": _card("lock", "OBS password", str(e))}
    except ObsError as e:
        return {"say": str(e), "card": _card("videocam_off", "OBS", str(e))}
    raise ValueError(do)


# ================================================================ the words

LABELS = {"obs_scene": "OBS scene", "obs_stream": "OBS stream", "obs_record": "OBS recording", "obs_mute": "OBS audio",
          "obs_webcam": "OBS webcam", "obs_replay": "OBS replay", "obs_shot": "OBS screenshot", "obs_status": "OBS status"}
OBS = r"(?:\s+(?:in|on|from|with)\s+obs)?"
RULES: list[tuple[re.Pattern, callable]] = []


def rule(pattern: str):
    def deco(fn):
        RULES.append((re.compile(pattern, re.I), fn))
        return fn
    return deco


@rule(r"^(?:obs\s+)?(?:switch|change|go|cut|jump|flip)\s+(?:over\s+)?(?:back\s+)?to\s+(?:the\s+)?(?:obs\s+)?scene\s+(.+?)" + OBS + r"$"
      r"|^(?:obs\s+)?(?:switch|change|go|cut|jump|flip)\s+(?:over\s+)?(?:back\s+)?to\s+(?:the\s+)?(.+?)\s+scene" + OBS + r"$"
      r"|^obs\s+(?:scene|switch to|go to)\s+(.+)$")
def _scene(m):
    return {"do": "obs_scene", "name": next(x for x in m.groups() if x).strip()}


@rule(r"^(?:go live|start (?:the |my )?(?:live ?)?stream(?:ing)?|begin (?:the |my )?stream(?:ing)?|start streaming|stream start)" + OBS + r"$")
def _golive(m):
    return {"do": "obs_stream", "on": True}


@rule(r"^(?:go offline|(?:stop|end|kill|finish) (?:the |my )?(?:live ?)?stream(?:ing)?|stop streaming)" + OBS + r"$")
def _golive_off(m):
    return {"do": "obs_stream", "on": False}


@rule(r"^(?:start|begin|hit)\s+(?:the\s+|my\s+)?record(?:ing)?" + OBS + r"$|^record\s+(?:in\s+)?obs$")
def _rec_on(m):
    return {"do": "obs_record", "on": True}


@rule(r"^(?:stop|end|finish)\s+(?:the\s+|my\s+)?record(?:ing)?" + OBS + r"$")
def _rec_off(m):
    return {"do": "obs_record", "on": False}


@rule(r"^(?:obs\s+)?(mute|unmute|toggle mute(?: on| for)?)\s+(?:the\s+|my\s+)?(.+?)\s+(?:in|on)\s+obs$"
      r"|^obs\s+(mute|unmute)\s+(?:the\s+|my\s+)?(.+)$")
def _mute(m):
    g = [x for x in m.groups() if x]
    return {"do": "obs_mute", "state": "toggle" if g[0].lower().startswith("toggle") else g[0].lower(), "source": g[1].strip()}


@rule(r"^(?:toggle|flip)\s+(?:the\s+|my\s+)?(?:web ?cam|camera|cam)(?:\s+source)?" + OBS + r"$")
def _cam_toggle(m):
    return {"do": "obs_webcam", "state": "toggle"}


@rule(r"^(?:(?:turn|switch)\s+(on|off)|(show|hide|enable|disable))\s+(?:the\s+|my\s+)?(?:web ?cam|camera|cam)(?:\s+source)?" + OBS + r"$"
      r"|^(?:turn|switch)\s+(?:the\s+|my\s+)?(?:web ?cam|camera|cam)\s+(on|off)" + OBS + r"$")
def _cam(m):
    w = next(x for x in m.groups() if x).lower()
    return {"do": "obs_webcam", "state": "on" if w in ("on", "show", "enable") else "off"}


@rule(r"^save\s+(?:the\s+|that\s+|a\s+|my\s+)?(?:instant\s+)?replay(?:\s+buffer)?" + OBS + r"$")
def _replay(m):
    return {"do": "obs_replay"}


@rule(r"^(?:(?:take|grab|capture|make)\s+(?:a\s+)?)?(?:screen ?shot|snapshot|picture|capture)\s+(?:of\s+)?(?:the\s+|my\s+)?(?:obs\s+|stream\s+|current\s+)?scene" + OBS + r"$"
      r"|^(?:take|grab)\s+(?:a\s+)?(?:screen ?shot|snapshot|picture)\s+(?:of\s+)?(?:the\s+)?scene" + OBS + r"$|^obs\s+screen ?shot$")
def _shot(m):
    return {"do": "obs_shot"}


@rule(r"^(?:obs|stream|streaming|recording)\s+status$|^(?:am i|are we|are you)\s+(?:live|streaming|recording)(?:\s+now)?\??$"
      r"|^how(?:'s| is)\s+(?:the |my )?stream(?:\s+doing)?\??$|^(?:what(?:'s| is)\s+)?(?:the\s+)?status\s+of\s+obs\??$|^is obs\s+(?:live|streaming|recording)\??$")
def _status(m):
    return {"do": "obs_status"}


def match(text: str) -> dict | None:
    """text is already trimmed and has the "Nimbus, please" lead removed (quick.match does that)."""
    for rx, fn in RULES:
        m = rx.match(text)
        if m:
            args = fn(m)
            if args:
                return args
    return None


# ================================================================ command line: python3 obs.py set-password | status

def set_password(pw: str) -> str:
    path = key_path(client().conf().get("password_file") or os.path.join(quick.CONFIG_DIR, "obs-password"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(pw)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path


if __name__ == "__main__":
    import getpass
    if sys.argv[1:] == ["set-password"]:
        print("saved to", set_password(getpass.getpass("OBS WebSocket password: ")))
    else:
        print(run({"do": "obs_status"}, lambda *a: None)["say"])
