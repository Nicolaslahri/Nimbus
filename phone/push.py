"""Opt-in Web Push for the Nimbus phone gateway.

Everything here is off until the user enables push in Settings. Pieces:

* VAPID key pair, generated locally and kept in ``<state>/push_vapid.json`` (mode 600).
* A subscription registry, one subscription per paired device, in
  ``<state>/push_subs.json`` (mode 600).
* RFC 8291 (aes128gcm) payload encryption and RFC 8292 (VAPID) signing, built on
  ``cryptography`` only, so there is no extra dependency.
* A sender that talks to whatever push service the phone's browser picked
  (Google, Apple or Mozilla). The payload is minimal and never carries task
  content: a kind, a short generic title, and an opaque id. The phone fetches
  the real details over the tailnet after the tap.
* ``Notifier``: turns daemon events (confirm, review, task finished, error) into
  pushes, off the hot path (a bounded queue and one worker thread).

Nothing in this module opens a socket in tests: the transport is injectable.
"""
from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import os
import queue
import struct
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

# --------------------------------------------------------------------------
# helpers

KINDS = ("confirm", "review", "done", "error")

# Generic copy only. Never put the task text, a URL, a file name or a person's
# name in here: it travels through a third-party push service.
COPY = {
    "confirm": ("Nimbus needs you", "Tap to review and approve."),
    "review": ("Nimbus is about to act", "Tap to review before it runs."),
    "done": ("Task finished", "Tap to see the result."),
    "error": ("Nimbus hit a problem", "Tap to see what happened."),
}

# Hosts of the real push services. Anything else is refused unless the caller
# explicitly allows it (tests), so a forged subscription cannot turn the PC into
# a request relay for arbitrary hosts.
PUSH_HOST_SUFFIXES = (
    "fcm.googleapis.com",
    "push.services.mozilla.com",
    "push.apple.com",
    "notify.windows.com",
    "push.microsoft.com",
)

MAX_PAYLOAD = 3993  # RFC 8291 record limit for 4096 byte records


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64u_decode(text: str) -> bytes:
    text = text.strip()
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _atomic_write_600(path: str, data: str) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(data)
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def default_state_dir() -> str:
    base = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    return os.path.join(base, "nimbus", "phone")


# --------------------------------------------------------------------------
# VAPID (RFC 8292)

class Vapid:
    """Local VAPID identity. Generated once, never leaves this machine."""

    def __init__(self, path: str, subject: str = "mailto:nimbus@localhost"):
        self.path = path
        self.subject = subject
        self._key = self._load_or_create()

    def _load_or_create(self) -> ec.EllipticCurvePrivateKey:
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
            return ec.derive_private_key(int.from_bytes(b64u_decode(raw["d"]), "big"), ec.SECP256R1())
        except (OSError, ValueError, KeyError, TypeError):
            pass
        key = ec.generate_private_key(ec.SECP256R1())
        d = key.private_numbers().private_value.to_bytes(32, "big")
        _atomic_write_600(self.path, json.dumps({"d": b64u(d), "created": int(time.time())}))
        return key

    @property
    def public_key(self) -> str:
        """Uncompressed P-256 point, base64url: the browser's applicationServerKey."""
        pt = self._key.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
        )
        return b64u(pt)

    def authorization(self, endpoint: str, ttl: int = 12 * 3600, now: float | None = None) -> str:
        """``vapid t=<jwt>, k=<public key>`` header value for one endpoint."""
        parts = urlsplit(endpoint)
        aud = f"{parts.scheme}://{parts.netloc}"
        exp = int((now if now is not None else time.time()) + ttl)
        head = b64u(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
        body = b64u(json.dumps({"aud": aud, "exp": exp, "sub": self.subject}, separators=(",", ":")).encode())
        signing = f"{head}.{body}".encode("ascii")
        r, s = decode_dss_signature(self._key.sign(signing, ec.ECDSA(hashes.SHA256())))
        sig = r.to_bytes(32, "big") + s.to_bytes(32, "big")
        return f"vapid t={head}.{body}.{b64u(sig)}, k={self.public_key}"


# --------------------------------------------------------------------------
# Payload encryption (RFC 8291, aes128gcm)

def encrypt_payload(
    plaintext: bytes,
    ua_public: bytes,
    auth_secret: bytes,
    *,
    salt: bytes | None = None,
    as_private: ec.EllipticCurvePrivateKey | None = None,
) -> bytes:
    """Encrypt ``plaintext`` for a browser subscription. Returns the request body."""
    if len(plaintext) > MAX_PAYLOAD:
        raise ValueError("payload too large")
    if len(ua_public) != 65 or ua_public[0] != 4 or len(auth_secret) != 16:
        raise ValueError("bad subscription keys")
    salt = salt if salt is not None else os.urandom(16)
    as_key = as_private or ec.generate_private_key(ec.SECP256R1())
    as_public = as_key.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    ua_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_public)
    ecdh = as_key.exchange(ec.ECDH(), ua_key)
    ikm = HKDF(
        algorithm=hashes.SHA256(), length=32, salt=auth_secret,
        info=b"WebPush: info\x00" + ua_public + as_public,
    ).derive(ecdh)
    cek = HKDF(algorithm=hashes.SHA256(), length=16, salt=salt, info=b"Content-Encoding: aes128gcm\x00").derive(ikm)
    nonce = HKDF(algorithm=hashes.SHA256(), length=12, salt=salt, info=b"Content-Encoding: nonce\x00").derive(ikm)
    record = AESGCM(cek).encrypt(nonce, plaintext + b"\x02", None)  # 0x02 = last record delimiter
    header = salt + struct.pack(">IB", 4096, len(as_public)) + as_public
    return header + record


def decrypt_payload(body: bytes, ua_private: ec.EllipticCurvePrivateKey, auth_secret: bytes) -> bytes:
    """Receiver side, used by tests (and handy for debugging a subscription)."""
    salt, rs, idlen = body[:16], struct.unpack(">I", body[16:20])[0], body[20]
    as_public = body[21:21 + idlen]
    record = body[21 + idlen:]
    ua_public = ua_private.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    ecdh = ua_private.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_public))
    ikm = HKDF(
        algorithm=hashes.SHA256(), length=32, salt=auth_secret,
        info=b"WebPush: info\x00" + ua_public + as_public,
    ).derive(ecdh)
    cek = HKDF(algorithm=hashes.SHA256(), length=16, salt=salt, info=b"Content-Encoding: aes128gcm\x00").derive(ikm)
    nonce = HKDF(algorithm=hashes.SHA256(), length=12, salt=salt, info=b"Content-Encoding: nonce\x00").derive(ikm)
    plain = AESGCM(cek).decrypt(nonce, record, None)
    return plain.rstrip(b"\x00")[:-1]  # drop padding, then the 0x02 delimiter


# --------------------------------------------------------------------------
# Subscription registry

class SubscriptionError(ValueError):
    pass


def endpoint_allowed(endpoint: str, allow_any_host: bool = False) -> bool:
    try:
        parts = urlsplit(endpoint)
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    if not host or len(endpoint) > 1024 or parts.username or parts.password:
        return False
    if allow_any_host:
        return parts.scheme in ("http", "https")
    if parts.scheme != "https":
        return False
    try:
        ipaddress.ip_address(host)
        return False  # raw IPs are never a public push service
    except ValueError:
        pass
    return any(host == s or host.endswith("." + s) for s in PUSH_HOST_SUFFIXES)


def validate_subscription(sub: dict, allow_any_host: bool = False) -> dict:
    """Return a cleaned copy of a PushSubscription JSON or raise SubscriptionError."""
    if not isinstance(sub, dict):
        raise SubscriptionError("subscription must be an object")
    endpoint = sub.get("endpoint")
    keys = sub.get("keys")
    if not isinstance(endpoint, str) or not endpoint_allowed(endpoint, allow_any_host):
        raise SubscriptionError("endpoint is not an accepted push service")
    if not isinstance(keys, dict):
        raise SubscriptionError("missing keys")
    try:
        p256dh = b64u_decode(str(keys.get("p256dh", "")))
        auth = b64u_decode(str(keys.get("auth", "")))
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), p256dh)
    except Exception as exc:  # noqa: BLE001
        raise SubscriptionError("bad p256dh") from exc
    if len(auth) != 16:
        raise SubscriptionError("bad auth secret")
    return {"endpoint": endpoint, "keys": {"p256dh": b64u(p256dh), "auth": b64u(auth)}}


class SubscriptionStore:
    """One subscription per device id. Thread-safe, persisted at mode 600."""

    def __init__(self, path: str, max_devices: int = 16, allow_any_host: bool = False):
        self.path = path
        self.max_devices = max_devices
        self.allow_any_host = allow_any_host
        self._lock = threading.Lock()
        self._subs: dict[str, dict] = {}
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                self._subs = {k: v for k, v in data.items() if isinstance(v, dict) and "endpoint" in v}
        except (OSError, ValueError):
            pass

    def _save(self) -> None:
        _atomic_write_600(self.path, json.dumps(self._subs, indent=1))

    def put(self, device_id: str, sub: dict, ua: str = "") -> None:
        clean = validate_subscription(sub, self.allow_any_host)
        with self._lock:
            if device_id not in self._subs and len(self._subs) >= self.max_devices:
                raise SubscriptionError("too many subscriptions")
            clean["created"] = int(time.time())
            clean["platform"] = _platform_hint(ua)
            self._subs[device_id] = clean
            self._save()

    def remove(self, device_id: str) -> bool:
        with self._lock:
            if self._subs.pop(device_id, None) is None:
                return False
            self._save()
            return True

    def clear(self) -> None:
        with self._lock:
            self._subs = {}
            self._save()

    def get(self, device_id: str) -> dict | None:
        with self._lock:
            sub = self._subs.get(device_id)
            return dict(sub) if sub else None

    def items(self) -> list[tuple[str, dict]]:
        with self._lock:
            return [(k, dict(v)) for k, v in self._subs.items()]

    def __len__(self) -> int:
        with self._lock:
            return len(self._subs)


def _platform_hint(ua: str) -> str:
    ua = (ua or "").lower()
    if "iphone" in ua or "ipad" in ua:
        return "ios"
    if "android" in ua:
        return "android"
    return "other"


# --------------------------------------------------------------------------
# Sender

Transport = "callable(url, headers, body, timeout) -> (status:int, headers:dict)"


def urllib_transport(url: str, headers: dict, body: bytes, timeout: float = 10.0):
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (host allow-listed)
            return resp.status, dict(resp.headers)
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers or {})


@dataclass
class SendResult:
    device_id: str
    ok: bool
    status: int = 0
    removed: bool = False
    error: str = ""


class WebPushSender:
    def __init__(self, vapid: Vapid, store: SubscriptionStore, transport=None, retries: int = 2,
                 sleep=time.sleep):
        self.vapid = vapid
        self.store = store
        self.transport = transport or urllib_transport
        self.retries = retries
        self._sleep = sleep

    def send(self, device_id: str, payload: dict, ttl: int = 600, urgency: str = "high",
             topic: str | None = None) -> SendResult:
        sub = self.store.get(device_id)
        if not sub:
            return SendResult(device_id, False, error="no subscription")
        try:
            body = encrypt_payload(
                json.dumps(payload, separators=(",", ":")).encode("utf-8"),
                b64u_decode(sub["keys"]["p256dh"]), b64u_decode(sub["keys"]["auth"]),
            )
        except (ValueError, KeyError) as exc:
            return SendResult(device_id, False, error=str(exc))
        headers = {
            "Content-Encoding": "aes128gcm",
            "Content-Type": "application/octet-stream",
            "Content-Length": str(len(body)),
            "TTL": str(int(ttl)),
            "Urgency": urgency,
            "Authorization": self.vapid.authorization(sub["endpoint"]),
        }
        if topic:
            # Topic collapses an older undelivered push of the same topic (base64url, <=32 chars).
            headers["Topic"] = b64u(hashlib.sha256(topic.encode()).digest())[:32]
        status, resp_headers = 0, {}
        for attempt in range(self.retries + 1):
            try:
                status, resp_headers = self.transport(sub["endpoint"], headers, body, 10.0)
            except Exception as exc:  # noqa: BLE001
                status = 0
                last = f"{type(exc).__name__}"
                if attempt == self.retries:
                    return SendResult(device_id, False, 0, error=last)
                self._sleep(0.5 * (2 ** attempt))
                continue
            if status in (429, 500, 502, 503, 504) and attempt < self.retries:
                try:
                    wait = min(float(resp_headers.get("Retry-After", 0)), 5.0)
                except (TypeError, ValueError):
                    wait = 0.0
                self._sleep(wait or 0.5 * (2 ** attempt))
                continue
            break
        if status in (404, 410):  # subscription is gone for good
            self.store.remove(device_id)
            return SendResult(device_id, False, status, removed=True, error="expired")
        return SendResult(device_id, 200 <= status < 300, status, error="" if 200 <= status < 300 else f"http {status}")


# --------------------------------------------------------------------------
# Payload builder

def build_payload(kind: str, ref_id: str | None = None, extreme: bool = False, now: float | None = None) -> dict:
    """Minimal, content-free payload. ``ref_id`` is the opaque confirm/review id."""
    if kind not in COPY:
        raise ValueError(f"unknown kind {kind!r}")
    title, body = COPY[kind]
    payload = {"v": 1, "k": kind, "title": title, "body": body, "ts": int(now if now is not None else time.time())}
    if ref_id:
        payload["id"] = str(ref_id)[:64]
    if extreme:
        payload["x"] = 1  # the service worker then offers no Approve button
    return payload


# --------------------------------------------------------------------------
# Config + Notifier

@dataclass
class PushConfig:
    enabled: bool = False
    kinds: dict = field(default_factory=lambda: {"confirm": True, "review": True, "done": True, "error": True})
    min_task_s: float = 20.0       # "done" only fires for tasks at least this long
    skip_when_foreground: bool = True
    ntfy: dict = field(default_factory=dict)

    @classmethod
    def from_dict(cls, raw: dict | None) -> "PushConfig":
        raw = raw if isinstance(raw, dict) else {}
        cfg = cls()
        cfg.enabled = bool(raw.get("enabled", False))
        kinds = raw.get("kinds")
        if isinstance(kinds, dict):
            cfg.kinds = {k: bool(kinds.get(k, True)) for k in KINDS}
        try:
            cfg.min_task_s = max(0.0, float(raw.get("min_task_s", cfg.min_task_s)))
        except (TypeError, ValueError):
            pass
        cfg.skip_when_foreground = bool(raw.get("skip_when_foreground", True))
        cfg.ntfy = dict(raw["ntfy"]) if isinstance(raw.get("ntfy"), dict) else {}
        return cfg


class Notifier:
    """Maps daemon events to pushes. ``handle_event`` is safe to call from the task thread.

    ``foreground`` is a callable returning the set of device ids whose app is open and
    visible right now (the gateway knows from its sockets); those are skipped, since the
    live card is already in front of them.
    """

    def __init__(self, state_dir: str | None = None, config: PushConfig | dict | None = None,
                 transport=None, ntfy_publisher=None, foreground=None, clock=time.time,
                 allow_any_host: bool = False, start_worker: bool = True, subject: str | None = None):
        self.state_dir = state_dir or default_state_dir()
        self.config = config if isinstance(config, PushConfig) else PushConfig.from_dict(config)
        self.clock = clock
        self.foreground = foreground or (lambda: set())
        self.vapid = Vapid(os.path.join(self.state_dir, "push_vapid.json"), subject or "mailto:nimbus@localhost")
        self.store = SubscriptionStore(os.path.join(self.state_dir, "push_subs.json"), allow_any_host=allow_any_host)
        self.sender = WebPushSender(self.vapid, self.store, transport)
        self.ntfy = ntfy_publisher
        self._q: queue.Queue = queue.Queue(maxsize=64)
        self._task_started: float | None = None
        self._last_sent: dict[tuple, float] = {}
        self._state_lock = threading.Lock()
        self.stats = {"sent": 0, "failed": 0, "dropped": 0, "skipped": 0}
        self._worker = None
        if start_worker:
            self._worker = threading.Thread(target=self._run, name="phone-push", daemon=True)
            self._worker.start()

    # ---- settings surface (called by the gateway API) -------------------

    def set_config(self, raw: dict) -> None:
        self.config = PushConfig.from_dict(raw)

    def status(self, device_id: str | None = None) -> dict:
        return {
            "enabled": self.config.enabled,
            "public_key": self.vapid.public_key,
            "subscribed": bool(device_id and self.store.get(device_id)),
            "devices": len(self.store),
            "kinds": dict(self.config.kinds),
            "ntfy": bool(self.ntfy),
            "disclosure": DISCLOSURE,
        }

    def subscribe(self, device_id: str, sub: dict, ua: str = "") -> None:
        if not self.config.enabled:
            raise SubscriptionError("push is off")
        self.store.put(device_id, sub, ua)

    def unsubscribe(self, device_id: str) -> bool:
        return self.store.remove(device_id)

    def forget_device(self, device_id: str) -> None:
        """Call when a device is revoked: its push subscription goes too."""
        self.store.remove(device_id)

    def handle_api(self, method: str, path: str, device_id: str, body: dict | None = None, ua: str = ""):
        """Tiny router for the gateway: returns (status, json-able dict). Auth is the gateway's job."""
        body = body if isinstance(body, dict) else {}
        try:
            if method == "GET" and path == "/api/push/status":
                return 200, self.status(device_id)
            if method == "POST" and path == "/api/push/subscribe":
                self.subscribe(device_id, body.get("subscription"), ua)
                return 200, {"ok": True}
            if method == "POST" and path == "/api/push/unsubscribe":
                return 200, {"ok": True, "removed": self.unsubscribe(device_id)}
            if method == "POST" and path == "/api/push/test":
                if not self.config.enabled:
                    return 409, {"ok": False, "error": "push is off"}
                res = self.sender.send(device_id, build_payload("done"), ttl=60, topic="test")
                return 200, {"ok": res.ok, "status": res.status, "error": res.error}
        except SubscriptionError as exc:
            return 400, {"ok": False, "error": str(exc)}
        return 404, {"ok": False, "error": "not found"}

    # ---- event intake ----------------------------------------------------

    def handle_event(self, ev: dict) -> None:
        """Feed every daemon event here. Cheap and non-blocking."""
        if not self.config.enabled or not isinstance(ev, dict):
            return
        t = ev.get("t") or ev.get("type")
        now = self.clock()
        if t == "state":
            st = ev.get("state")
            fire = None
            with self._state_lock:
                if st in ("thinking", "acting") and self._task_started is None:
                    self._task_started = now
                elif st in ("done", "idle", "error"):
                    started, self._task_started = self._task_started, None
                    if st == "done" and started is not None and now - started >= self.config.min_task_s:
                        fire = "done"
                    elif st == "error" and started is not None:
                        fire = "error"
            if fire:  # outside the lock: _enqueue takes it too
                self._enqueue(fire, ev.get("id"))
        elif t == "confirm":
            self._enqueue("confirm", ev.get("id"), extreme=bool(ev.get("extreme")))
        elif t == "review":
            self._enqueue("review", ev.get("id"))
        elif t == "error":
            self._enqueue("error", ev.get("id"))

    def notify(self, kind: str, ref_id: str | None = None, extreme: bool = False) -> None:
        if self.config.enabled:
            self._enqueue(kind, ref_id, extreme)

    def _enqueue(self, kind: str, ref_id=None, extreme: bool = False) -> None:
        if not self.config.kinds.get(kind, False):
            return
        key = (kind, ref_id)
        now = self.clock()
        with self._state_lock:
            if now - self._last_sent.get(key, -1e9) < 3.0:  # same event twice in a row
                self.stats["skipped"] += 1
                return
            self._last_sent[key] = now
            if len(self._last_sent) > 256:
                self._last_sent = {k: v for k, v in self._last_sent.items() if now - v < 60}
        try:
            self._q.put_nowait((kind, ref_id, extreme))
        except queue.Full:
            self.stats["dropped"] += 1

    # ---- delivery --------------------------------------------------------

    def _run(self) -> None:
        while True:
            item = self._q.get()
            if item is None:
                return
            try:
                self.deliver(*item)
            except Exception:  # noqa: BLE001  (never let the worker die)
                self.stats["failed"] += 1

    def deliver(self, kind: str, ref_id=None, extreme: bool = False) -> list[SendResult]:
        """Synchronous delivery. The worker calls this; tests call it directly."""
        payload = build_payload(kind, ref_id, extreme, self.clock())
        results: list[SendResult] = []
        skip = set(self.foreground()) if self.config.skip_when_foreground else set()
        urgency = "high" if kind in ("confirm", "review", "error") else "normal"
        ttl = 120 if kind in ("confirm", "review") else 3600
        for device_id, _sub in self.store.items():
            if device_id in skip:
                self.stats["skipped"] += 1
                continue
            res = self.sender.send(device_id, payload, ttl=ttl, urgency=urgency,
                                   topic=f"{kind}:{ref_id}" if ref_id else kind)
            self.stats["sent" if res.ok else "failed"] += 1
            results.append(res)
        if self.ntfy is not None:
            try:
                self.ntfy.publish(kind, payload)
            except Exception:  # noqa: BLE001
                self.stats["failed"] += 1
        return results

    def close(self) -> None:
        if self._worker:
            self._q.put(None)
            self._worker.join(timeout=2)


DISCLOSURE = (
    "Phone push goes through your phone's push service: Google on Android, Apple on iPhone, "
    "Mozilla on Firefox. The message is encrypted and says only that Nimbus needs you, "
    "never what the task is. Turn it off and nothing is sent."
)
