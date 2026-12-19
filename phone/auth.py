"""Request authentication for the phone gateway.

Every request is signed by the device's P-256 key (WebCrypto ECDSA, SHA-256):

    signed string = METHOD|path?query|timestamp_ms|nonce|sha256hex(body)
    header        = Authorization: Nimbus-Sig d=<device id>, ts=<ms>, n=<nonce>, s=<base64url sig>

The server checks, in this order: header shape, rate limit / lockout, device
known and not revoked, clock skew (60 s), nonce never seen, signature. A bad
signature counts toward a lockout. WebSocket connects use a short-lived,
single-use ticket (HMAC with a server-only secret) obtained over an
authenticated request, followed by a signed challenge on the socket.

Extreme confirms need a *fresh* signature (under 30 s old) over the confirm
itself, see `verify_confirm`.

Everything here is pure (injectable clock) and uses no network or Qt.
"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import tempfile
import threading
import time
from collections import deque

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from .nonce import NonceCache

SKEW_S = 60
FRESH_S = 30
TICKET_TTL_S = 30
CHALLENGE_TTL_S = 30
NONCE_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
AUTH_SCHEME = "Nimbus-Sig"
_HDR_RE = re.compile(r"^Nimbus-Sig\s+(.+)$")


class AuthError(Exception):
    """Authentication failed. `code` is stable for clients; `status` is the HTTP status."""

    def __init__(self, code, status=401, retry_after=None):
        super().__init__(code)
        self.code = code
        self.status = status
        self.retry_after = retry_after


# ---------------------------------------------------------------- encoding

def b64u_encode(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def b64u_decode(text):
    if not isinstance(text, str) or len(text) > 4096:
        raise ValueError("bad base64url")
    if not re.fullmatch(r"[A-Za-z0-9_-]*", text):
        raise ValueError("bad base64url")
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def sha256_hex(data):
    return hashlib.sha256(data or b"").hexdigest()


# -------------------------------------------------------------------- keys

def normalize_public_key(text):
    """Accept a P-256 public key as base64url raw point (65 B, 0x04...) or SPKI DER.

    Returns the canonical raw uncompressed point (65 bytes). Raises ValueError.
    """
    raw = b64u_decode(text)
    try:
        if len(raw) == 65 and raw[0] == 4:
            key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), raw)
        else:
            key = serialization.load_der_public_key(raw)
            if not isinstance(key, ec.EllipticCurvePublicKey) or not isinstance(key.curve, ec.SECP256R1):
                raise ValueError("not a P-256 key")
    except ValueError:
        raise
    except Exception as e:  # cryptography raises several types
        raise ValueError("invalid public key") from e
    return key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def load_public_key(raw_point):
    return ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), raw_point)


def device_id_for(raw_point):
    """Stable device id derived from the public key (32 hex chars)."""
    return hashlib.sha256(raw_point).hexdigest()[:32]


def short_fingerprint(raw_point):
    """Human-checkable fingerprint shown on both screens, e.g. 'A1B2-C3D4-E5F6'."""
    h = hashlib.sha256(raw_point).hexdigest()[:12].upper()
    return "-".join(h[i:i + 4] for i in range(0, 12, 4))


def verify_ecdsa(raw_point, message, sig_b64u):
    """True iff `sig` is a valid ECDSA/SHA-256 signature of `message`.

    WebCrypto emits IEEE P1363 (r||s, 64 B); DER is accepted too.
    """
    try:
        sig = b64u_decode(sig_b64u)
        if len(sig) == 64:
            sig = encode_dss_signature(int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:], "big"))
        load_public_key(raw_point).verify(sig, message, ec.ECDSA(hashes.SHA256()))
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


# ------------------------------------------------------------- canonical

def canonical_request(method, path, ts, nonce, body=b""):
    return "|".join((method.upper(), path, str(ts), nonce, sha256_hex(body))).encode("utf-8")


def canonical_confirm(device_id, confirm_id, ok, ts, nonce):
    return "|".join(("CONFIRM", device_id, str(confirm_id), "1" if ok else "0", str(ts), nonce)).encode("utf-8")


def canonical_challenge(device_id, challenge):
    return "|".join(("WS", device_id, challenge)).encode("utf-8")


def parse_auth_header(value):
    """'Nimbus-Sig d=..., ts=..., n=..., s=...' -> dict or raise AuthError."""
    m = _HDR_RE.match(value or "")
    if not m or len(value) > 1024:
        raise AuthError("bad_header")
    out = {}
    for part in m.group(1).split(","):
        k, _, v = part.strip().partition("=")
        if k in ("d", "ts", "n", "s") and v and k not in out:
            out[k] = v.strip()
    if set(out) != {"d", "ts", "n", "s"}:
        raise AuthError("bad_header")
    return out


def build_auth_header(device_id, ts, nonce, sig):
    return f"{AUTH_SCHEME} d={device_id}, ts={ts}, n={nonce}, s={sig}"


# --------------------------------------------------------------- throttle

class Throttle:
    """Sliding-window rate limit plus lockout after repeated failures, per key.

    Keys are strings like 'ip:1.2.3.4' or 'dev:<id>'.
    """

    def __init__(self, rate=120, window=60.0, max_failures=5, fail_window=600.0,
                 lockout=900.0, clock=time.time):
        self.rate, self.window = rate, window
        self.max_failures, self.fail_window, self.lockout = max_failures, fail_window, lockout
        self._clock = clock
        self._hits = {}
        self._fails = {}
        self._locked = {}
        self._lock = threading.Lock()

    def _trim(self, dq, horizon, now):
        while dq and dq[0] <= now - horizon:
            dq.popleft()

    def check(self, key):
        """Count a request; raise AuthError(429) when limited or locked out."""
        now = self._clock()
        with self._lock:
            until = self._locked.get(key)
            if until:
                if until > now:
                    raise AuthError("locked_out", 429, retry_after=int(until - now) + 1)
                del self._locked[key]
                self._fails.pop(key, None)
            dq = self._hits.setdefault(key, deque())
            self._trim(dq, self.window, now)
            if len(dq) >= self.rate:
                raise AuthError("rate_limited", 429, retry_after=int(self.window))
            dq.append(now)
            if len(self._hits) > 5000:  # bound memory under address spraying
                for k in [k for k, v in self._hits.items() if not v or v[-1] <= now - self.window]:
                    self._hits.pop(k, None)

    def fail(self, key):
        """Record a failed authentication; lock the key out after too many."""
        now = self._clock()
        with self._lock:
            dq = self._fails.setdefault(key, deque())
            self._trim(dq, self.fail_window, now)
            dq.append(now)
            if len(dq) >= self.max_failures:
                self._locked[key] = now + self.lockout

    def succeed(self, key):
        with self._lock:
            self._fails.pop(key, None)

    def is_locked(self, key):
        with self._lock:
            return self._locked.get(key, 0) > self._clock()


# ------------------------------------------------------------ server keys

class ServerSecret:
    """Server-only random secret (HMAC key for tickets), stored mode 600."""

    def __init__(self, path):
        self.path = path
        self.key = self._load_or_create()

    def _load_or_create(self):
        try:
            with open(self.path, "rb") as f:
                key = f.read()
            if len(key) == 32:
                os.chmod(self.path, 0o600)
                return key
        except FileNotFoundError:
            pass
        key = secrets.token_bytes(32)
        d = os.path.dirname(self.path) or "."
        os.makedirs(d, mode=0o700, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=d, prefix=".secret-")
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(key)
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return key


# --------------------------------------------------------- authenticator

class Authenticator:
    """Ties the device registry, nonce cache, throttle and ticket secret together."""

    def __init__(self, registry, server_key, nonces=None, throttle=None, clock=time.time):
        self.registry = registry
        self._key = server_key
        self._clock = clock
        self.nonces = nonces or NonceCache(clock=clock)
        self.throttle = throttle or Throttle(clock=clock)

    # -- requests ---------------------------------------------------------

    def verify_request(self, method, path, header, body=b"", ip=""):
        """Authenticate one HTTP request. Returns the device dict or raises AuthError."""
        ipkey = f"ip:{ip}"
        self.throttle.check(ipkey)
        try:
            h = parse_auth_header(header)
        except AuthError:
            self.throttle.fail(ipkey)
            raise
        dev = self._verify(h, canonical_request(method, path, h["ts"], h["n"], body), ipkey)
        self.registry.touch(dev["id"])
        return dev

    def _verify(self, h, message, ipkey):
        devkey = f"dev:{h['d']}"
        self.throttle.check(devkey)
        dev = self.registry.get(h["d"])
        if dev is None:
            self.throttle.fail(ipkey)
            raise AuthError("unknown_device")
        if not self._ts_ok(h["ts"], SKEW_S) or not NONCE_RE.match(h["n"]):
            self.throttle.fail(devkey)
            raise AuthError("bad_timestamp_or_nonce")
        if not verify_ecdsa(dev["pub_raw"], message, h["s"]):
            self.throttle.fail(devkey)
            self.throttle.fail(ipkey)
            raise AuthError("bad_signature")
        # nonce is burned only after the signature is good, so an attacker
        # cannot pre-burn a victim's nonces
        if not self.nonces.check_and_add(dev["id"], h["n"]):
            self.throttle.fail(devkey)
            raise AuthError("replay")
        self.throttle.succeed(devkey)
        return dev

    def _ts_ok(self, ts, window):
        try:
            t = int(ts) / 1000.0
        except (TypeError, ValueError):
            return False
        return abs(self._clock() - t) <= window

    # -- websocket ticket + challenge -------------------------------------

    def issue_ticket(self, device_id):
        exp = int((self._clock() + TICKET_TTL_S) * 1000)
        payload = b64u_encode(json.dumps({"d": device_id, "e": exp, "j": secrets.token_hex(8)},
                                         separators=(",", ":")).encode())
        mac = hmac.new(self._key, payload.encode(), hashlib.sha256).digest()
        return f"{payload}.{b64u_encode(mac)}"

    def redeem_ticket(self, ticket, ip=""):
        """Validate a ticket (single use). Returns the device dict or raises AuthError."""
        ipkey = f"ip:{ip}"
        self.throttle.check(ipkey)
        try:
            payload, _, mac = ticket.partition(".")
            want = hmac.new(self._key, payload.encode(), hashlib.sha256).digest()
            if not mac or not hmac.compare_digest(want, b64u_decode(mac)):
                raise ValueError
            data = json.loads(b64u_decode(payload))
            dev_id, exp, jti = data["d"], int(data["e"]), data["j"]
        except Exception:
            self.throttle.fail(ipkey)
            raise AuthError("bad_ticket")
        if exp / 1000.0 < self._clock():
            raise AuthError("ticket_expired")
        dev = self.registry.get(dev_id)
        if dev is None:
            raise AuthError("unknown_device")
        if not self.nonces.check_and_add("ticket", jti):
            self.throttle.fail(ipkey)
            raise AuthError("replay")
        return dev

    def new_challenge(self):
        """Random challenge the server sends on the socket; client signs it."""
        return f"{int(self._clock() * 1000)}.{secrets.token_urlsafe(18)}"

    def verify_challenge(self, device_id, challenge, sig):
        dev = self.registry.get(device_id)
        if dev is None:
            raise AuthError("unknown_device")
        try:
            ms = int(challenge.split(".", 1)[0])
        except (ValueError, AttributeError):
            raise AuthError("bad_challenge")
        if abs(self._clock() - ms / 1000.0) > CHALLENGE_TTL_S:
            raise AuthError("challenge_expired")
        if not verify_ecdsa(dev["pub_raw"], canonical_challenge(device_id, challenge), sig):
            self.throttle.fail(f"dev:{device_id}")
            raise AuthError("bad_signature")
        return dev

    # -- fresh signature for extreme confirms -----------------------------

    def verify_confirm(self, device_id, confirm_id, ok, ts, nonce, sig, max_age=FRESH_S):
        """Check a per-confirm signature made within `max_age` seconds.

        Required for extreme confirms answered from a phone: a live socket alone
        is not enough, the device key must sign this exact confirm just now.
        Raises AuthError; returns the device dict on success.
        """
        dev = self.registry.get(device_id)
        if dev is None:
            raise AuthError("unknown_device")
        if not NONCE_RE.match(str(nonce)):
            raise AuthError("bad_timestamp_or_nonce")
        if not self._ts_ok(ts, max_age):
            raise AuthError("stale_signature")
        if not verify_ecdsa(dev["pub_raw"], canonical_confirm(device_id, confirm_id, ok, ts, nonce), sig):
            self.throttle.fail(f"dev:{device_id}")
            raise AuthError("bad_signature")
        if not self.nonces.check_and_add(dev["id"], nonce):
            raise AuthError("replay")
        return dev
