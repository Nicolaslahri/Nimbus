"""Shared test doubles for the phone gateway tests (stdlib + cryptography only).

Nothing here opens a real window or listens beyond 127.0.0.1 on a random port.

  DeviceKey     a phone: P-256 key, signs requests exactly like the PWA (ECDSA SHA-256, raw r||s, base64url)
  FakeDaemon    stands in for nimbusd.Daemon: records commands, lets a test emit events
  WSClient      small RFC 6455 client (text/binary frames, ping/pong, close), no third-party deps
  http_call     one HTTP request, optionally signed with the Authorization: Nimbus-Sig scheme
  Cdp           headless Chrome over --remote-debugging-pipe (no network port at all)
"""
import base64
import hashlib
import http.client
import json
import os
import secrets
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time

os.environ["QT_QPA_PLATFORM"] = "offscreen"

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature  # noqa: E402


def b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def b64u_dec(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def until(fn, secs=5.0, step=0.02):
    """Poll until fn() is truthy; return its value or raise AssertionError."""
    end = time.monotonic() + secs
    last = None
    while time.monotonic() < end:
        last = fn()
        if last:
            return last
        time.sleep(step)
    raise AssertionError(f"timed out waiting for {getattr(fn, '__name__', fn)} (last={last!r})")


class Clock:
    """Injectable clock (seconds) for skew, replay-expiry and rate-limit window tests."""

    def __init__(self, t=1_700_000_000.0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, s):
        self.t += s

    @property
    def ms(self):
        return int(self.t * 1000)


class DeviceKey:
    """A paired phone as the PWA models it: a P-256 keypair and an id."""

    def __init__(self, name="Test phone"):
        self.name = name
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.device_id = None

    @property
    def public_raw(self) -> bytes:
        """Uncompressed X9.62 point (what WebCrypto exportKey('raw') returns)."""
        return self.key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)

    @property
    def public_b64u(self) -> str:
        return b64u(self.public_raw)

    @property
    def public_spki_b64u(self) -> str:
        return b64u(self.key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo))

    def sign(self, message: bytes) -> str:
        """WebCrypto ECDSA output: fixed-width r||s, base64url."""
        der = self.key.sign(message, ec.ECDSA(hashes.SHA256()))
        r, s = decode_dss_signature(der)
        return b64u(r.to_bytes(32, "big") + s.to_bytes(32, "big"))

    def sign_der(self, message: bytes) -> str:
        return b64u(self.key.sign(message, ec.ECDSA(hashes.SHA256())))

    def auth_header(self, method, path, body: bytes = b"", ts_ms=None, nonce=None, device_id=None) -> str:
        """`Authorization: Nimbus-Sig d=, ts=, n=, s=` over METHOD|path|ts_ms|nonce|sha256hex(body)."""
        ts_ms = int(time.time() * 1000) if ts_ms is None else ts_ms
        nonce = nonce or secrets.token_urlsafe(16)
        msg = "|".join((method.upper(), path, str(ts_ms), nonce, hashlib.sha256(body or b"").hexdigest())).encode()
        d = device_id or self.device_id or ""
        return f"Nimbus-Sig d={d}, ts={ts_ms}, n={nonce}, s={self.sign(msg)}"

    def confirm_sig(self, confirm_id, ok, ts_ms=None, nonce=None):
        """(ts, nonce, sig) fresh signature for an extreme confirm."""
        ts_ms = int(time.time() * 1000) if ts_ms is None else ts_ms
        nonce = nonce or secrets.token_urlsafe(16)
        msg = "|".join(("CONFIRM", self.device_id, str(confirm_id), "1" if ok else "0", str(ts_ms), nonce)).encode()
        return ts_ms, nonce, self.sign(msg)

    def challenge_sig(self, challenge):
        return self.sign(f"WS|{self.device_id}|{challenge}".encode())


def http_call(port, method, path, body=None, headers=None, key: DeviceKey = None, host="127.0.0.1", json_body=None,
              tls=False, ts_ms=None, nonce=None, timeout=5.0):
    """One request. Returns (status, headers_dict, body_bytes). Signs when `key` is given."""
    if json_body is not None:
        body = json.dumps(json_body).encode()
    body = body or b""
    hdrs = dict(headers or {})
    if json_body is not None:
        hdrs.setdefault("Content-Type", "application/json")
    if key is not None:
        hdrs["Authorization"] = key.auth_header(method, path, body, ts_ms=ts_ms, nonce=nonce)
    cls = http.client.HTTPSConnection if tls else http.client.HTTPConnection
    kw = {"context": ssl._create_unverified_context()} if tls else {}
    c = cls(host, port, timeout=timeout, **kw)
    try:
        c.request(method, path, body=body or None, headers=hdrs)
        r = c.getresponse()
        return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
    finally:
        c.close()


def jbody(raw: bytes):
    try:
        return json.loads(raw.decode() or "null")
    except ValueError:
        return None


# --------------------------------------------------------------------------- WebSocket client

class WSClient:
    """Minimal RFC 6455 client over a plain socket (the gateway on loopback speaks plain HTTP)."""

    def __init__(self, port, path="/ws", headers=None, host="127.0.0.1", tls=False, timeout=5.0):
        raw = socket.create_connection((host, port), timeout=timeout)
        if tls:
            raw = ssl._create_unverified_context().wrap_socket(raw, server_hostname=host)
        self.sock = raw
        self.sock.settimeout(timeout)
        self.buf = b""
        self.closed = False
        self.close_code = None
        self.seen = []
        key = base64.b64encode(os.urandom(16)).decode()
        lines = [f"GET {path} HTTP/1.1", f"Host: {host}:{port}", "Upgrade: websocket", "Connection: Upgrade",
                 f"Sec-WebSocket-Key: {key}", "Sec-WebSocket-Version: 13"]
        for k, v in (headers or {}).items():
            lines.append(f"{k}: {v}")
        self.sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
        head = self._read_until(b"\r\n\r\n")
        self.status = int(head.split(b" ", 2)[1])
        self.response_headers = head.decode("latin1")
        if self.status != 101:
            self.closed = True
            return
        accept = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
        assert accept in self.response_headers, "bad Sec-WebSocket-Accept"

    def _read_until(self, marker):
        while marker not in self.buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                break
            self.buf += chunk
        head, _, self.buf = self.buf.partition(marker)
        return head

    def _need(self, n):
        while len(self.buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("socket closed")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def _frame(self, opcode, payload: bytes):
        mask = os.urandom(4)
        n = len(payload)
        head = bytes([0x80 | opcode])
        if n < 126:
            head += bytes([0x80 | n])
        elif n < 65536:
            head += bytes([0x80 | 126]) + struct.pack(">H", n)
        else:
            head += bytes([0x80 | 127]) + struct.pack(">Q", n)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(head + mask + masked)

    def send_json(self, obj):
        self._frame(1, json.dumps(obj).encode())

    def send_bytes(self, data: bytes):
        self._frame(2, data)

    def recv(self):
        """Return (opcode, payload) of the next data frame; answers pings and records close."""
        while True:
            b0, b1 = self._need(2)
            op, n = b0 & 0x0F, b1 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._need(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._need(8))[0]
            if b1 & 0x80:
                mask = self._need(4)
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(self._need(n)))
            else:
                data = self._need(n)
            if op == 9:
                self._frame(10, data)
                continue
            if op == 10:
                continue
            if op == 8:
                self.closed = True
                self.close_code = struct.unpack(">H", data[:2])[0] if len(data) >= 2 else 1005
            return op, data

    def recv_json(self, timeout=None):
        if timeout is not None:
            self.sock.settimeout(timeout)
        op, data = self.recv()
        if op == 8:
            raise ConnectionError(f"closed {self.close_code}")
        return json.loads(data.decode())

    def drain(self, secs=0.4):
        """Every JSON frame arriving within `secs`."""
        out, end = [], time.monotonic() + secs
        while time.monotonic() < end:
            try:
                out.append(self.recv_json(timeout=max(0.05, end - time.monotonic())))
            except (socket.timeout, TimeoutError, ConnectionError, OSError):
                break
        return out

    def wait_for(self, pred, secs=5.0):
        """Read frames until pred(frame) is truthy; return it. Skipped frames land in `.seen`."""
        self.seen = []
        end = time.monotonic() + secs
        while time.monotonic() < end:
            try:
                f = self.recv_json(timeout=max(0.05, end - time.monotonic()))
            except (socket.timeout, TimeoutError):
                break
            self.seen.append(f)
            if pred(f):
                return f
        raise AssertionError(f"frame not seen; got {[f.get('t') for f in self.seen]}")

    def close(self):
        if not self.closed:
            try:
                self._frame(8, struct.pack(">H", 1000))
            except OSError:
                pass
        try:
            self.sock.close()
        except OSError:
            pass


# --------------------------------------------------------------------------- fake daemon

class FakeTask:
    """The running Task as the bridge sees it: _running, stop(), answer_confirm(), answer_review()."""

    def __init__(self, daemon):
        self.daemon = daemon
        self._running = True
        self.stopped = False
        self.stop_reasons = []
        self.confirm_open = set()   # ids the "daemon" is waiting on; first answer wins like Task.answer_confirm

    def stop(self, why=""):
        self.stopped = True
        self.stop_reasons.append(why)
        self._running = False

    def answer_confirm(self, cid, ok, by="pc", source="local"):  # source: what the real Task takes (the wallet checks a phone)
        with self.daemon.lock:
            if cid not in self.confirm_open:
                return False
            self.confirm_open.discard(cid)
            self.daemon.confirm_answers.append((cid, bool(ok), by))
        self.daemon.emit("confirm_done", {"id": cid, "by": by})   # like the real Task: others clear their card
        return True

    def answer_review(self, cid, do):
        with self.daemon.lock:
            self.daemon.reviews.append((cid, do))


class FakeDaemon:
    """Just enough of nimbusd.Daemon for the bridge and gateway: records what the phone asked for."""

    def __init__(self):
        self.tasks = []            # (text, source, ask_before)
        self.confirm_answers = []  # (cid, ok, by)
        self.reviews = []          # (id, do)
        self.emitted = []          # (ev, data) as the daemon would print them
        self.hooks = []            # the EMIT_HOOKS list the bridge installs into
        self.lock = threading.RLock()
        self.task = None
        self.refuse = False        # start_task returns False (daemon busy)

    def start_task(self, text, source="bar", ask_before=None, **kw):
        with self.lock:
            if self.refuse:
                return False
            self.tasks.append((text, source, ask_before))
            self.task = FakeTask(self)
            return True

    def emit(self, ev, data=None):
        """Play the daemon: every hook sees the event, like nimbusd.emit does."""
        self.emitted.append((ev, data))
        for h in list(self.hooks):
            h(ev, data)

    def open_confirm(self, cid, summary="Send the email?", **extra):
        """The daemon asks a question: registers it with the task and emits the confirm event."""
        if self.task is None:
            self.task = FakeTask(self)
        self.task.confirm_open.add(cid)
        self.emit("confirm", dict({"id": cid, "summary": summary, "countdown_s": 60}, **extra))


# --------------------------------------------------------------------------- headless Chrome over a pipe

CHROME = next((p for p in ("/usr/bin/google-chrome-stable", "/usr/bin/chromium", "/usr/bin/chromium-browser",
                           "/usr/bin/google-chrome") if os.path.exists(p)), None)


class Cdp:
    """Drive headless Chrome through --remote-debugging-pipe: no TCP debugging port exists.

    Chrome reads CDP commands from fd 3 and writes replies to fd 4 (NUL-delimited JSON).
    """

    def __init__(self, width=390, height=844, dpr=3, user_agent=None):
        self.profile = tempfile.mkdtemp(prefix="nimbus-e2e-chrome-")
        to_r, to_w = os.pipe()
        from_r, from_w = os.pipe()
        args = [CHROME, "--headless=new", "--remote-debugging-pipe", f"--user-data-dir={self.profile}", "--no-first-run",
                "--no-default-browser-check", "--disable-gpu", "--disable-extensions", "--no-sandbox",
                "--disable-background-networking", "--disable-sync", "--mute-audio",
                "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
                "--unsafely-treat-insecure-origin-as-secure=http://127.0.0.1",
                f"--window-size={width},{height}", "about:blank"]

        def child():
            os.dup2(to_r, 3)
            os.dup2(from_w, 4)

        self.proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     preexec_fn=child, pass_fds=(3, 4))
        os.close(to_r)
        os.close(from_w)
        self.w = os.fdopen(to_w, "wb", buffering=0)
        self.r = os.fdopen(from_r, "rb", buffering=0)
        self._id = 0
        self._buf = b""
        self._events = []
        self._results = {}
        self._cv = threading.Condition()
        self._idlock = threading.Lock()
        self._alive = True
        self.console = []
        self.width, self.height, self.dpr, self.user_agent = width, height, dpr, user_agent
        self.session = None
        threading.Thread(target=self._read_loop, daemon=True).start()

    def _read_loop(self):
        while self._alive:
            try:
                chunk = self.r.read(65536)
            except (OSError, ValueError):
                break
            if not chunk:
                break
            self._buf += chunk
            while b"\0" in self._buf:
                raw, _, self._buf = self._buf.partition(b"\0")
                if not raw:
                    continue
                msg = json.loads(raw)
                with self._cv:
                    if "id" in msg:
                        self._results[msg["id"]] = msg
                    else:
                        self._events.append(msg)
                        m = msg.get("method")
                        if m == "Runtime.consoleAPICalled":
                            self.console.append(" ".join(str(a.get("value", a.get("description", ""))) for a in msg["params"]["args"]))
                        elif m == "Runtime.exceptionThrown":
                            d = msg["params"]["exceptionDetails"]
                            self.console.append("EXC " + d.get("text", "") + " " + str(d.get("exception", {}).get("description", "")))
                    self._cv.notify_all()

    def send(self, method, params=None, timeout=15.0, browser=False):
        with self._idlock:
            self._id += 1
            mid = self._id
        msg = {"id": mid, "method": method, "params": params or {}}
        if self.session and not browser:
            msg["sessionId"] = self.session
        self.w.write(json.dumps(msg).encode() + b"\0")
        end = time.monotonic() + timeout
        with self._cv:
            while mid not in self._results:
                left = end - time.monotonic()
                if left <= 0:
                    raise TimeoutError(method)
                self._cv.wait(left)
            res = self._results.pop(mid)
        if "error" in res:
            raise RuntimeError(f"{method}: {res['error']}")
        return res.get("result", {})

    def open_page(self, url=None, origin=None):
        tid = self.send("Target.createTarget", {"url": "about:blank"}, browser=True)["targetId"]
        self.session = self.send("Target.attachToTarget", {"targetId": tid, "flatten": True}, browser=True)["sessionId"]
        for d in ("Page", "Runtime", "Network"):
            self.send(f"{d}.enable")
        self.send("Emulation.setDeviceMetricsOverride", {"width": self.width, "height": self.height,
                                                         "deviceScaleFactor": self.dpr, "mobile": True})
        self.send("Emulation.setTouchEmulationEnabled", {"enabled": True, "maxTouchPoints": 5})
        ua = self.user_agent or ("Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) "
                                 "Chrome/157.0.0.0 Mobile Safari/537.36")
        self.send("Emulation.setUserAgentOverride", {"userAgent": ua})
        if origin:
            for p in ("audioCapture", "notifications"):
                try:
                    self.send("Browser.grantPermissions", {"origin": origin, "permissions": [p]}, browser=True)
                except RuntimeError:
                    pass
        if url:
            self.goto(url)

    def goto(self, url, timeout=15):
        self.send("Page.navigate", {"url": url})
        self.wait_event("Page.loadEventFired", timeout=timeout)

    def wait_event(self, method, timeout=10.0):
        end = time.monotonic() + timeout
        with self._cv:
            while True:
                for i, e in enumerate(self._events):
                    if e.get("method") == method:
                        del self._events[i]
                        return e
                left = end - time.monotonic()
                if left <= 0:
                    raise TimeoutError(method)
                self._cv.wait(left)

    def eval(self, expr, await_promise=True):
        r = self.send("Runtime.evaluate", {"expression": expr, "awaitPromise": await_promise, "returnByValue": True})
        if "exceptionDetails" in r:
            d = r["exceptionDetails"]
            raise RuntimeError("JS error: " + str(d.get("exception", {}).get("description") or d.get("text")))
        return r["result"].get("value")

    def wait_js(self, expr, secs=8.0):
        end = time.monotonic() + secs
        last = None
        while time.monotonic() < end:
            try:
                last = self.eval(expr)
            except RuntimeError as e:
                last = None
                err = str(e)
            if last:
                return last
            time.sleep(0.05)
        raise AssertionError(f"JS condition not met: {expr} (last={last!r}); console={self.console[-6:]}")

    def click(self, selector):
        """Tap the centre of an element (real input events, so handlers see a user gesture)."""
        box = self.eval("""(s=>{const e=document.querySelector(s);if(!e)return null;
            e.scrollIntoView({block:'center'});const r=e.getBoundingClientRect();
            return {x:r.x+r.width/2,y:r.y+r.height/2,w:r.width,h:r.height}})(%s)""" % json.dumps(selector))
        if not box:
            raise AssertionError(f"no element {selector}")
        for typ in ("mousePressed", "mouseReleased"):
            self.send("Input.dispatchMouseEvent", {"type": typ, "x": box["x"], "y": box["y"], "button": "left", "clickCount": 1})
        return box

    def type_text(self, selector, text):
        self.eval("document.querySelector(%s).focus()" % json.dumps(selector))
        self.send("Input.insertText", {"text": text})

    def screenshot(self, path):
        data = self.send("Page.captureScreenshot", {"format": "png"})["data"]
        with open(path, "wb") as f:
            f.write(base64.b64decode(data))
        return path

    def close(self):
        self._alive = False
        try:
            self.send("Browser.close", timeout=3, browser=True)
        except Exception:  # noqa: BLE001
            pass
        try:
            self.proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            self.proc.kill()
        for f in (self.w, self.r):
            try:
                f.close()
            except OSError:
                pass
        shutil.rmtree(self.profile, ignore_errors=True)


# --------------------------------------------------------------------------- the real gateway on loopback

class PyAuth:
    """Adapts phone.auth.Authenticator (+ registry, pairing) to the duck-typed `auth` the Gateway expects.

    This is the glue nimbusd will own; here it is the smallest faithful version, so the Gateway, transport and the real
    auth code all run for real in tests. Challenge verification checks the device key directly because the gateway's
    challenge nonce is opaque (Authenticator.new_challenge has its own timestamped form).
    """

    def __init__(self, registry, authenticator, pairing=None):
        from phone import auth as A
        self.A, self.registry, self.au, self.pairing = A, registry, authenticator, pairing
        self.pair_calls = []

    def verify_request(self, method, target, headers, body, ip):
        try:
            return self.au.verify_request(method, target, headers.get("authorization", ""), body, ip=ip)["id"]
        except self.A.AuthError:
            return None

    def issue_ticket(self, device_id):
        return self.au.issue_ticket(device_id)

    def redeem_ticket(self, ticket, ip):
        try:
            return self.au.redeem_ticket(ticket, ip=ip)["id"]
        except self.A.AuthError:
            return None

    def verify_challenge(self, device_id, nonce, sig):
        dev = self.registry.get(device_id)
        return bool(dev and self.A.verify_ecdsa(dev["pub_raw"], self.A.canonical_challenge(device_id, nonce), sig))

    def is_active(self, device_id):
        return self.registry.get(device_id) is not None

    def devices(self):
        return self.registry.list()

    def handle_pair(self, method, path, body, ip):
        self.pair_calls.append((method, path, ip))
        if self.pairing is None:
            return 404, {"error": "not_found"}
        from phone import pairing as P
        try:
            if method == "POST" and path.rstrip("/") == "/pair":
                r = self.pairing.submit(body.get("secret"), body.get("pub"), body.get("name"), body.get("proof"))
                return 200, r
            if method == "POST" and path.rstrip("/") == "/pair/status":
                return 200, self.pairing.status(body.get("request_id"), body.get("poll_token"))
        except P.PairingError as e:
            return 403, {"error": e.code}
        return 404, {"error": "not_found"}


class PyApi:
    """The `daemon_api` side: frames from phones go to the bridge (and approvals); live frames fan back out."""

    def __init__(self, bridge, approvals_, registry, daemon):
        self.bridge, self.approvals, self.registry, self.daemon = bridge, approvals_, registry, daemon
        self.gateway = None
        self.frames = []          # (device_id, frame) every inbound frame, for assertions
        self.connected, self.disconnected = [], []
        self._pumps = {}
        self.api_calls = []

    def on_frame(self, device_id, frame, reply):
        self.frames.append((device_id, frame))
        t = frame.get("t")
        dev = self.registry.get(device_id)
        if dev is None:
            return
        if t == "confirm_answer":
            r = self.approvals.answer_confirm(dev, frame)
            reply(r.frame())
        elif t == "review_answer":
            reply(self.approvals.answer_review(dev, frame).frame())
        elif t in ("task", "cancel", "quick"):
            reply(self.bridge.handle(frame, device=dev["name"]))
        else:
            reply({"t": "ack", "re": t, "ok": True})

    def replay(self, last_seq):
        got = self.bridge.ring.since(last_seq)
        return got

    def snapshot(self):
        return [self.bridge.snapshot(), self.approvals.snapshot()]

    def on_connect(self, device_id):
        self.connected.append(device_id)
        q, _ = self.bridge.connect(device_id)   # live frames from now on
        gw = self.gateway

        def pump():
            while not q.closed:
                for f in q.get_batch(0.2):
                    gw.send_to(device_id, f)
        t = threading.Thread(target=pump, daemon=True)
        self._pumps[device_id] = (q, t)
        t.start()

    def on_disconnect(self, device_id):
        self.disconnected.append(device_id)
        self.bridge.disconnect(device_id)

    def handle_api(self, device_id, req):
        self.api_calls.append((device_id, req.method, req.path))
        if req.path == "/api/echo":
            return 200, {"ok": True, "len": len(req.body)}
        return 404, {"error": "not_found"}


class Stack:
    """A real Gateway on 127.0.0.1:<random>, real auth/registry/pairing/approvals/bridge, a fake daemon behind them."""

    def __init__(self, cfg=None, web_dir=None, max_devices=5, throttle=None):
        from phone import approvals as AP, auth as A, bridge as B, devices as D, gateway as G, pairing as P
        self.tmp = tempfile.mkdtemp(prefix="nimbus-stack-")
        self.daemon = FakeDaemon()
        self.registry = D.DeviceRegistry(os.path.join(self.tmp, "devices.json"), max_devices=max_devices)
        self.secret = A.ServerSecret(os.path.join(self.tmp, "secret"))
        self.authn = A.Authenticator(self.registry, self.secret.key, throttle=throttle or A.Throttle(rate=10_000))
        self.pairing = P.PairingManager(self.registry)
        self.pyauth = PyAuth(self.registry, self.authn, self.pairing)
        self.bridge = B.PhoneBridge(self.daemon, quick_actions=[{"id": "q1", "prompt": "Summarise my unread mail"}])

        def confirm_sink(cid, ok, by):
            self.daemon.task.answer_confirm(cid, ok, by=by)

        def review_sink(rid, do, by):
            self.daemon.task.answer_review(rid, do)
            self.daemon.emit("review_end", {"id": rid, "outcome": do, "source": by})
        self.approvals = AP.Approvals(self.authn, confirm_sink, review_sink)
        self.daemon.hooks.append(self.bridge.hook)
        self.daemon.hooks.append(self.approvals.observe)
        self.api = PyApi(self.bridge, self.approvals, self.registry, self.daemon)
        c = {"enabled": True, "port": 0, "tls": "off", "ws_ping_s": 5}
        c.update(cfg or {})
        wd = web_dir or os.path.join(self.tmp, "web")
        if web_dir is None:
            os.makedirs(wd)
            with open(os.path.join(wd, "index.html"), "w") as f:
                f.write("<!doctype html><title>Nimbus</title><p>shell</p>")
            with open(os.path.join(wd, "app.js"), "w") as f:
                f.write("console.log(1)")
        self.gateway = G.Gateway(self.api, self.pyauth, c, state_dir=self.tmp, web_dir=wd, binds=[("127.0.0.1", "local")])
        self.api.gateway = self.gateway
        self.registry.on_revoke(lambda d: self.gateway.close_device(d, "revoked"))
        self.gateway.start()
        self.port = self.gateway.port()

    def pair_device(self, name="Test phone") -> DeviceKey:
        k = DeviceKey(name)
        k.device_id = self.registry.add(name, k.public_b64u)["id"]
        return k

    def call(self, key, method, path, **kw):
        return http_call(self.port, method, path, key=key, **kw)

    def open_ws(self, key, last_seq=0, sign=True, **kw):
        """Ticket -> /ws -> challenge -> auth frame. Returns (WSClient, first frames list)."""
        st, _, body = self.call(key, "POST", "/api/ws-ticket", body=b"{}")
        assert st == 200, (st, body)
        ticket = jbody(body)["ticket"]
        ws = WSClient(self.port, f"/ws?ticket={ticket}", **kw)
        assert ws.status == 101, ws.status
        ch = ws.recv_json()
        assert ch["t"] == "challenge", ch
        if sign:
            ws.send_json({"t": "auth", "sig": key.sign(f"WS|{key.device_id}|{ch['nonce']}".encode()), "last_seq": last_seq})
        return ws, ch

    def hello(self, key, last_seq=0):
        ws, _ = self.open_ws(key, last_seq)
        h = ws.wait_for(lambda f: f["t"] == "hello")
        return ws, h

    def close(self):
        try:
            self.gateway.stop()
        except Exception:  # noqa: BLE001
            pass
        for q, _ in list(self.api._pumps.values()):
            q.close()
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)
