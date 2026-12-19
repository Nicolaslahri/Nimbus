"""Pairing: one-time secret window, QR payload, and PC-side approval.

Flow
 1. PC: `start()` opens a 5-minute window with a fresh 256-bit secret and
    `qr_payload()` builds the URL the bar renders as a QR code. The secret rides
    in the URL *fragment*, so it never reaches server logs or a proxy.
 2. Phone: generates a P-256 key, then `submit()`s secret + public key + name +
    a signature (proof it holds the private key) over those values.
 3. The secret is burned on the first valid submit. The request now waits for the
    PC user: the bar card shows the device name and a short fingerprint, and only
    `approve()` (called from the PC UI, never from a phone request) registers it.
 4. Phone polls `status()` with its private poll token until approved/denied.

Wrong secrets are counted per source address. A source that sends `MAX_BAD_ATTEMPTS` wrong ones is ignored for the
rest of the window, but the window stays open: a stranger on the tailnet must not be able to close the owner's QR by
guessing five times. The 256-bit secret cannot be brute-forced; the window only closes for good after
`MAX_BAD_TOTAL` wrong guesses from many sources together (the gateway also locks each address out).
"""
import hmac
import secrets
import threading
import time
from urllib.parse import urlencode

from . import auth
from .devices import RegistryError, clean_name

WINDOW_S = 300
PENDING_S = 120
MAX_BAD_ATTEMPTS = 5      # wrong guesses one source may make in a window
MAX_BAD_TOTAL = 60        # wrong guesses from all sources together that close the window


class PairingError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def canonical_pair(secret, name, pub):
    return "|".join(("PAIR", secret, name, pub)).encode("utf-8")


class PairingManager:
    def __init__(self, registry, clock=time.time, window_s=WINDOW_S, pending_s=PENDING_S):
        self.registry = registry
        self._clock = clock
        self.window_s, self.pending_s = window_s, pending_s
        self._lock = threading.RLock()
        self._window = None     # {"secret","expires","bad"}
        self._pending = {}      # request_id -> dict
        self._listeners = []

    # -- PC side ----------------------------------------------------------

    def on_event(self, callback):
        """callback(event, payload): 'window_open'|'window_closed'|'pending'|'approved'|'denied'|'expired'.

        The bar turns these into `phone_pair_card` events. Payloads never contain
        the secret or poll token, except `window_open`, which carries `secret` for the QR.
        """
        self._listeners.append(callback)

    def _emit(self, event, payload):
        for cb in list(self._listeners):
            try:
                cb(event, payload)
            except Exception:
                pass

    def start(self):
        """Open (or replace) the pairing window. Returns {'secret','expires'}."""
        with self._lock:
            self._expire()
            if not self.registry.has_capacity():
                raise PairingError("too_many_devices")
            self._window = {"secret": secrets.token_urlsafe(32), "expires": self._clock() + self.window_s, "bad": 0,
                            "bad_by": {}}
            w = {"secret": self._window["secret"], "expires": self._window["expires"]}
        self._emit("window_open", dict(w))
        return w

    def cancel(self):
        with self._lock:
            had = self._window is not None
            self._window = None
            self._pending.clear()
        if had:
            self._emit("window_closed", {})

    def is_open(self):
        with self._lock:
            self._expire()
            return self._window is not None

    def seconds_left(self):
        with self._lock:
            self._expire()
            return max(0, int(self._window["expires"] - self._clock())) if self._window else 0

    @staticmethod
    def qr_payload(base_url, secret, server_fingerprint=""):
        """URL for the QR code. Secret and server fingerprint live in the fragment."""
        frag = {"s": secret}
        if server_fingerprint:
            frag["f"] = server_fingerprint
        return base_url.rstrip("/") + "/pair#" + urlencode(frag)

    def pending(self):
        """Pending approval cards for the PC UI (safe to show)."""
        with self._lock:
            self._expire()
            return [self._card(r) for r in self._pending.values() if r["state"] == "pending"]

    @staticmethod
    def _card(r):
        return {"request_id": r["id"], "name": r["name"], "fingerprint": r["fingerprint"],
                "expires": r["expires"]}

    def approve(self, request_id):
        """PC user tapped Approve. Registers the device and returns its public record."""
        with self._lock:
            self._expire()
            r = self._pending.get(request_id)
            if not r or r["state"] != "pending":
                raise PairingError("no_such_request")
            try:
                rec = self.registry.add(r["name"], r["pub"])
            except RegistryError as e:
                r["state"] = "denied"
                raise PairingError(e.code)
            r["state"], r["device_id"] = "approved", rec["id"]
        self._emit("approved", {"request_id": request_id, "device": rec})
        return rec

    def deny(self, request_id):
        with self._lock:
            r = self._pending.get(request_id)
            if not r or r["state"] != "pending":
                return False
            r["state"] = "denied"
        self._emit("denied", {"request_id": request_id})
        return True

    # -- phone side -------------------------------------------------------

    def submit(self, secret, pub, name, proof, source=""):
        """Phone presents the QR secret and its public key. `source` is the caller's address (limits only, never trusted).

        Returns {'request_id','poll_token','fingerprint'}. Raises PairingError with a
        deliberately vague code for any secret problem.
        """
        with self._lock:
            self._expire()
            w = self._window
            if w is None:
                raise PairingError("pairing_failed")
            source = str(source or "")[:64]
            if w["bad_by"].get(source, 0) >= MAX_BAD_ATTEMPTS:
                raise PairingError("pairing_failed")   # this source guessed too often: ignored, the window stays open
            if not isinstance(secret, str) or not hmac.compare_digest(secret.encode(), w["secret"].encode()):
                self._bad(w, source)
                raise PairingError("pairing_failed")
            try:
                raw = auth.normalize_public_key(pub)
            except ValueError:
                raise PairingError("bad_key")
            if not isinstance(name, str) or not isinstance(pub, str):
                raise PairingError("bad_key")
            # the phone signs the name exactly as typed; clean it only after the proof checks out
            if not auth.verify_ecdsa(raw, canonical_pair(secret, name, pub), proof):
                self._bad(w, source)
                raise PairingError("bad_proof")
            name = clean_name(name)
            if not self.registry.has_capacity():
                raise PairingError("too_many_devices")
            if self.registry.get(auth.device_id_for(raw)):
                raise PairingError("already_paired")
            self._window = None  # single use: secret burned
            rid, token = secrets.token_urlsafe(9), secrets.token_urlsafe(24)
            req = {"id": rid, "poll": token, "name": name, "pub": pub, "state": "pending",
                   "fingerprint": auth.short_fingerprint(raw), "expires": self._clock() + self.pending_s,
                   "device_id": None}
            self._pending[rid] = req
            card = self._card(req)
        self._emit("pending", card)
        return {"request_id": rid, "poll_token": token, "fingerprint": req["fingerprint"]}

    def _bad(self, w, source):
        """Count a wrong guess against its source and the window (called under the lock)."""
        w["bad_by"][source] = w["bad_by"].get(source, 0) + 1
        w["bad"] += 1
        if w["bad"] >= MAX_BAD_TOTAL:
            self._window = None
            self._emit_later("window_closed", {"reason": "too_many_attempts"})

    def status(self, request_id, poll_token):
        """Phone polls: {'state': 'pending'|'approved'|'denied'|'expired', 'device_id'?}."""
        with self._lock:
            self._expire()
            r = self._pending.get(request_id)
            if not r or not hmac.compare_digest(r["poll"].encode(), str(poll_token).encode()):
                raise PairingError("no_such_request")
            out = {"state": r["state"]}
            if r["state"] == "approved":
                out["device_id"] = r["device_id"]
            return out

    # -- internals --------------------------------------------------------

    def _emit_later(self, event, payload):
        # called under the lock; listeners must not re-enter, so hand off to a thread
        threading.Thread(target=self._emit, args=(event, payload), daemon=True).start()

    def _expire(self):
        now = self._clock()
        if self._window and self._window["expires"] <= now:
            self._window = None
            self._emit_later("window_closed", {"reason": "expired"})
        for rid, r in list(self._pending.items()):
            if r["state"] == "pending" and r["expires"] <= now:
                r["state"] = "expired"
                self._emit_later("expired", {"request_id": rid})
            if r["expires"] + 600 <= now:
                del self._pending[rid]
