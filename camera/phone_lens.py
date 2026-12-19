"""Phone lens: use the phone as a one-shot camera for any snapshot feature.

Pull only. Nothing is ever pushed from the phone to the PC on its own: the PC asks (the user said "look at this on my
phone"), the daemon makes a single-use capture token that is good for 60 s and bound to one paired phone, and the phone
page shows a "Take photo" button. The tap opens the phone's own camera app (its own indicator, no background video).
The photo comes back as one POST /camera/photo. It is checked, stripped of all metadata, decoded in memory, handed to
the camera broker as a one-shot source and dropped. It is never written to disk.

dispatch.py mounts this with three small edits, see docs/phone-lens-integration.md. This module has no web framework
in it: handle_upload(handler, dev) works with dispatch's http.server handler, and PhoneLens.precheck/accept are plain
functions of bytes that any other server (aiohttp, say) can call.
"""
from __future__ import annotations

import collections
import hashlib
import hmac
import io
import re
import secrets
import ssl
import threading
import time

from . import consent, kill
from . import features as feat
from .errors import CameraError

FEATURE_ID = "phone-lens"
PURPOSE = "phone photo"
TOKEN_TTL_S = 60.0
MAX_BYTES = 6 * 1024 * 1024
MAX_PIXELS = 40_000_000
MAX_EDGE = 2048            # the longest side is scaled down to this before any model sees it
RATE_LIMIT = 6             # photos
RATE_WINDOW_S = 60.0       # per phone, per minute
UPLOAD_PATH = "/camera/photo"
TOKEN_HEADER = "X-Capture-Token"

JPEG_MAGIC = b"\xff\xd8\xff"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


# ---------------------------------------------------------------- the image: check, strip, decode
def sniff(data: bytes) -> str | None:
    """'jpeg' or 'png' by the first bytes, never by the name or the Content-Type the phone claims."""
    if data[:3] == JPEG_MAGIC:
        return "jpeg"
    if data[:8] == PNG_MAGIC:
        return "png"
    return None


def _pil():
    try:
        from PIL import Image, ImageOps  # noqa: PLC0415
        return Image, ImageOps
    except ImportError as e:
        raise CameraError("Install Pillow to use the phone camera: pip install pillow") from e


def _fresh(data: bytes):
    """A new RGB image made only from the pixels: orientation applied, and no EXIF, GPS, ICC, XMP, comments or any
    other metadata carried over (a new image object has none)."""
    Image, ImageOps = _pil()
    try:
        with Image.open(io.BytesIO(data), formats=["JPEG", "PNG"]) as im:
            if im.width * im.height > MAX_PIXELS:
                raise CameraError("bad image")
            im.load()
            im = ImageOps.exif_transpose(im)   # turn it upright first: the tag is about to be thrown away
            im = im.convert("RGB")
            if max(im.size) > MAX_EDGE:
                im.thumbnail((MAX_EDGE, MAX_EDGE))
            clean = Image.frombytes("RGB", im.size, im.tobytes())
    except CameraError:
        raise
    except Exception as e:  # noqa: BLE001  (truncated, corrupt, a bomb, a format Pillow will not open)
        raise CameraError("bad image") from e
    return clean


def strip_metadata(data: bytes) -> bytes:
    """The same picture re-encoded from its pixels as JPEG, with nothing else in it. For anything that needs bytes."""
    out = io.BytesIO()
    _fresh(data).save(out, "JPEG", quality=92, exif=b"")
    return out.getvalue()


def to_bgr(data: bytes):
    """Pixels only, as a BGR uint8 array (what the camera core's Frame carries)."""
    import numpy as np  # noqa: PLC0415
    return np.ascontiguousarray(np.asarray(_fresh(data))[:, :, ::-1])


# ---------------------------------------------------------------- bits
def _h(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class _Rate:
    """At most `limit` hits per `window` seconds for each key."""

    def __init__(self, limit: int, window: float, clock) -> None:
        self.limit, self.window, self.clock = limit, window, clock
        self.hits: dict = {}
        self.lock = threading.Lock()

    def allow(self, key: str) -> bool:
        t = self.clock()
        with self.lock:
            hits = [x for x in self.hits.get(key, []) if t - x < self.window]
            if len(hits) >= self.limit:
                self.hits[key] = hits
                return False
            hits.append(t)
            self.hits[key] = hits
            if len(self.hits) > 512:
                for k in [k for k, v in self.hits.items() if not v or t - v[-1] >= self.window]:
                    self.hits.pop(k, None)
            return True


class Pending:
    """One open request for a photo."""

    def __init__(self, token: str, dev: str, exp: float, t0_wall: float) -> None:
        self.token, self.h, self.dev, self.exp, self.t0_wall = token, _h(token), dev, exp, t0_wall
        self.event = threading.Event()
        self.source = None        # the broker's one-shot source, once the photo has arrived
        self.state = "open"       # open | got | expired | cancelled


# ---------------------------------------------------------------- the lens
class PhoneLens:
    def __init__(self, broker=None, clock=time.monotonic, card=None, devices=None, wall=time.time) -> None:
        self._broker = broker
        self.clock, self.wall = clock, wall
        self._card = card                 # card(dict): shows a card on the Island
        self.devices = devices            # devices() -> [{"id", "name", "last_seen", ...}] (dispatch's Auth.devices)
        self._lock = threading.RLock()
        self._pending: Pending | None = None
        self._spent = collections.deque(maxlen=32)   # hashes of tokens that were used, expired or cancelled
        self._rate = _Rate(RATE_LIMIT, RATE_WINDOW_S, clock)
        kill.add_listener(self._on_kill)
        consent.add_listener(self._on_consent)

    # -- wiring
    def configure(self, broker=None, card=None, devices=None) -> None:
        if broker is not None:
            self._broker = broker
        if card is not None:
            self._card = card
        if devices is not None:
            self.devices = devices

    def _get_broker(self):
        if self._broker is None:
            from .broker import get_broker  # noqa: PLC0415
            self._broker = get_broker()
        return self._broker

    def _show(self, card: dict) -> None:
        if self._card:
            try:
                self._card(card)
            except Exception:  # noqa: BLE001
                pass

    def _paired(self) -> list:
        try:
            return list(self.devices()) if self.devices else []
        except Exception:  # noqa: BLE001
            return []

    # -- the PC asks
    def request(self, device_id: str | None = None) -> Pending:
        """Open a request for one photo from a paired phone (the one seen most recently unless one is named). Raises
        CameraError with a plain reason when it cannot."""
        if kill.is_tripped():
            raise CameraError("killed")
        if not consent.is_granted(FEATURE_ID):
            raise CameraError("no consent")
        phones = self._paired()
        if device_id:
            phones = [p for p in phones if p.get("id") == device_id]
        if not phones:
            raise CameraError("no paired phone")
        phone = max(phones, key=lambda p: p.get("last_seen") or 0)
        with self._lock:
            self._end_pending("cancelled", show=False)
            p = Pending(secrets.token_urlsafe(16), str(phone["id"]), self.clock() + TOKEN_TTL_S, self.wall())  # 128 bits
            self._pending = p
        self._show({"type": "info", "icon": "smartphone", "lens": True, "countdown": int(TOKEN_TTL_S), "t0": p.t0_wall,
                    "title": "Waiting for a photo from your phone %d\u00a0s" % int(TOKEN_TTL_S),
                    "text": "Open Nimbus on your phone and tap Take photo."})
        return p

    def wait(self, p: Pending):
        """Block until the photo arrives or the request ends. Returns the broker source, or None."""
        while not p.event.is_set():
            self._tick()
            p.event.wait(0.05)
        return p.source if p.state == "got" else None

    def cancel(self) -> bool:
        with self._lock:
            return self._end_pending("cancelled")

    def pending_for(self, dev_id: str) -> Pending | None:
        with self._lock:
            self._tick()
            p = self._pending
            return p if p and p.dev == dev_id and p.state == "open" else None

    # -- the phone page asks "is there a request for me?" (added to /api/state)
    def state_for(self, dev_id: str) -> dict:
        p = self.pending_for(dev_id)
        if not p or not self._is_paired(dev_id):
            return {}
        return {"lens": {"ask": True, "token": p.token, "expires_in": max(0, int(p.exp - self.clock()))}}

    # -- internals
    def _is_paired(self, dev_id: str) -> bool:
        return any(str(d.get("id")) == dev_id for d in self._paired())

    def _tick(self) -> None:
        with self._lock:
            p = self._pending
            if p is None or p.state != "open":
                return
            if kill.is_tripped():
                self._end_pending("cancelled")
            elif self.clock() >= p.exp:
                self._end_pending("expired")
            elif not self._is_paired(p.dev):      # the phone was revoked in dispatch: the lens goes with it
                self._end_pending("cancelled")

    def _end_pending(self, state: str, show: bool = True) -> bool:
        p = self._pending
        if p is None or p.state != "open":
            return False
        p.state = state
        self._spent.append(p.h)
        p.token = ""            # the raw token is gone as soon as the request ends
        self._pending = None
        p.event.set()
        if show:
            self._show({"type": "info", "icon": "smartphone", "title": "Phone photo",
                        "text": {"expired": "No photo came in 60 seconds, so I stopped waiting.",
                                 "cancelled": "Stopped waiting for a photo from your phone."}.get(state, "")})
        return True

    def _on_kill(self, tripped: bool) -> None:
        if tripped:
            self.cancel()

    def _on_consent(self, feature_id) -> None:
        if feature_id in (None, FEATURE_ID) and not consent.is_granted(FEATURE_ID):
            self.cancel()

    # -- the phone answers
    def precheck(self, dev_id: str, token: str, content_length) -> tuple:
        """Everything that can be decided before the body is read. (status, body) to answer now, or (0, None) to go on."""
        if not self._rate.allow(dev_id or "?"):
            return 429, {"error": "too many photos, wait a minute"}
        with self._lock:
            self._tick()
            h = _h(token or "")
            p = self._pending
            if p is None:
                if any(hmac.compare_digest(h, s) for s in self._spent):
                    return 403, {"error": "this request has ended"}
                return 409, {"error": "Nimbus did not ask for a photo"}
            if not hmac.compare_digest(h, p.h) or p.dev != dev_id:
                return 403, {"error": "wrong or expired request"}
            if not self._is_paired(dev_id):
                return 403, {"error": "this phone is not paired"}
        if not isinstance(content_length, int) or content_length <= 0 or content_length > MAX_BYTES:
            return 400, {"error": "the photo is too big (6 MB at most) or empty"}
        return 0, None

    def accept(self, dev_id: str, token: str, body: bytes) -> tuple:
        """Check, clean and hand over the photo. Returns (status, body). The pixels go to the broker; nothing is saved."""
        if not isinstance(body, (bytes, bytearray)) or not body or len(body) > MAX_BYTES:
            return 400, {"error": "the photo is too big (6 MB at most) or empty"}
        body = bytes(body)
        if sniff(body) is None:
            return 400, {"error": "that is not a JPEG or PNG photo"}
        try:
            bgr = to_bgr(body)
        except CameraError as e:
            if "Pillow" in str(e):
                return 503, {"error": "Nimbus needs Pillow installed on the PC to read photos"}
            return 400, {"error": "that photo could not be read"}
        finally:
            del body
        with self._lock:
            self._tick()
            p = self._pending
            h = _h(token or "")
            if p is None or p.state != "open" or not hmac.compare_digest(h, p.h) or p.dev != dev_id:
                return 403, {"error": "wrong or expired request"}
            try:
                src = self._get_broker().register_external_source(p.h, bgr, purpose=PURPOSE)
            except CameraError:
                self._end_pending("cancelled")
                return 403, {"error": "the camera is switched off"}
            finally:
                del bgr
            p.source, p.state = src, "got"        # single use: the token is spent from here on
            self._spent.append(p.h)
            p.token = ""
            self._pending = None
            p.event.set()
        self._show({"type": "info", "icon": "smartphone", "title": "Photo received", "text": "Got it. Looking now."})
        return 200, {"ok": True}

    def upload(self, dev_id: str, token: str, body: bytes) -> tuple:
        """precheck then accept, for a server that already has the whole body."""
        code, obj = self.precheck(dev_id, token, len(body))
        return (code, obj) if code else self.accept(dev_id, token, body)

    def close(self) -> None:
        self.cancel()
        kill.remove_listener(self._on_kill)
        consent.remove_listener(self._on_consent)


_lens = None
_lens_lock = threading.Lock()


def get_lens() -> PhoneLens:
    global _lens
    with _lens_lock:
        if _lens is None:
            _lens = PhoneLens()
        return _lens


def _reset_lens() -> None:
    global _lens
    with _lens_lock:
        if _lens is not None:
            _lens.close()
        _lens = None


# ---------------------------------------------------------------- the HTTP handler dispatch.py mounts
def _is_tls(handler) -> bool:
    return isinstance(getattr(handler, "connection", None), ssl.SSLSocket)


def handle_upload(handler, dev: dict | None) -> None:
    """POST /camera/photo for dispatch's http.server Handler. `dev` is what dispatch's own bearer check returned (None
    if it failed). Body: the raw JPEG or PNG bytes. Header X-Capture-Token: the token from /api/state."""
    svc = handler.server.svc
    lens = get_lens()
    lens.configure(devices=svc.auth.devices)

    def done(code: int, obj: dict, early: bool = False) -> None:
        if early:
            handler.close_connection = True       # the body was not read: do not reuse this connection
        handler.send_json(code, obj)

    if not dev:
        return done(401, {"error": "not paired"}, early=True)
    if not _is_tls(handler) and not svc.cfg.get("allow_http"):
        return done(403, {"error": "photos only travel over HTTPS"}, early=True)
    token = (handler.headers.get(TOKEN_HEADER) or "").strip()[:100]
    try:
        n = int(handler.headers.get("Content-Length") or -1)
    except ValueError:
        n = -1
    code, obj = lens.precheck(str(dev["id"]), token, n)
    if code:
        return done(code, obj, early=True)
    try:
        body = handler.rfile.read(n)
    except (OSError, ssl.SSLError):
        return done(400, {"error": "the photo did not arrive"}, early=True)
    if len(body) != n:
        return done(400, {"error": "the photo did not arrive"}, early=True)
    code, obj = lens.accept(str(dev["id"]), token, body)
    done(code, obj)


def state_for_service(svc, dev_id: str) -> dict:
    """What dispatch adds to /api/state for this phone: {} or {"lens": {"ask", "token", "expires_in"}}."""
    lens = get_lens()
    lens.configure(devices=svc.auth.devices)
    return lens.state_for(str(dev_id))


# ---------------------------------------------------------------- the feature: "look at this on my phone"
TARGETS = (  # (feature id, words in the request that choose it); the first match wins, look-at-this is the default
    ("lens-translate", re.compile(r"\btranslat", re.I)),
    ("sketch-to-ui", re.compile(r"\b(?:sketch|wireframe|mock-?up)\b", re.I)),
    ("maker-helper", re.compile(r"\b(?:circuit|part|breadboard|wiring|solder|maker|build)\b", re.I)),
    ("doc-scan", re.compile(r"\b(?:scan|document|receipt|page|paper|read)\b", re.I)),
)
DEFAULT_TARGET = "look-at-this"
_PHONE_WORDS = re.compile(r"\b(?:on|with|using|from)?\s*(?:my\s+)?phone(?:'s)?(?:\s+camera)?\b|\buse my phone camera\b", re.I)


def pick_target(text: str) -> str:
    for fid, rx in TARGETS:
        if rx.search(text or ""):
            return fid
    return DEFAULT_TARGET


def _strip_phone_words(text: str) -> str:
    return re.sub(r"\s+", " ", _PHONE_WORDS.sub(" ", text or "")).strip(" ,.")


def run(ctx, text: str) -> feat.Result:
    lens = get_lens()
    lens.configure(broker=ctx.broker, card=ctx.card)
    if lens.devices is None:
        lens.configure(devices=_dispatch_devices)
    try:
        p = lens.request()
    except CameraError as e:
        msg = {"no paired phone": "No phone is paired yet. Pair one with the Nimbus phone page first.",
               "killed": "The camera is switched off.",
               "no consent": "Phone camera is not turned on in Settings."}.get(str(e), f"I cannot ask your phone: {e}.")
        ctx.say(msg)
        return feat.Result(ok=False, text=msg)
    ctx.status("Waiting for a photo from your phone")
    src = lens.wait(p)
    if src is None:
        msg = "No photo came from your phone."
        ctx.say(msg)
        return feat.Result(ok=False, text=msg)
    target_id = pick_target(text)
    spec = feat.registry.get(target_id)
    broker = ctx.broker
    with broker.use_external(src):
        if spec is not None and spec.id != FEATURE_ID:
            if not consent.is_granted(spec.id):
                msg = f"{spec.title} is not turned on in Settings, Camera, so I did not use the photo."
                ctx.say(msg)
                return feat.Result(ok=False, text=msg)
            return spec.run(ctx, _strip_phone_words(text) or text)
        # no snapshot feature is installed for this: describe the photo ourselves
        with broker.lease(FEATURE_ID, PURPOSE) as lease:
            img = lease.frame()
            if img is None:
                return feat.Result(ok=False, text="The photo is gone.")
            answer = ctx.vision.ask(img.data, "Describe what is in this photo in a few short sentences.", feature_id=FEATURE_ID)
    ctx.say(answer)
    return feat.Result(ok=True, text=answer, card={"type": "answer", "q": text, "text": answer})


def _dispatch_devices() -> list:
    """The paired phones, read from dispatch's own store when dispatch is importable. Empty if not."""
    try:
        import dispatch  # noqa: PLC0415
        return dispatch.Auth(dispatch.Store()).devices()
    except Exception:  # noqa: BLE001
        return []


SPEC = feat.FeatureSpec(
    id=FEATURE_ID, title="Phone camera", icon="smartphone", default_fps=0.2,
    phrases=[r"\blook(?:ing)? at (?:this|that|it) (?:on|with|using) my phone\b", r"\buse my phone(?:'s)? camera\b",
             r"\bphone[- ]scan\b"],
    needs_vision=True, cloud_capable=False, run=run,
    description="Ask your paired phone for one photo and use it with the other camera features. Each photo is one tap on the phone.")


def register() -> feat.FeatureSpec:
    """Register, and move to the front: 'look at this on my phone' must not be taken by a plain 'look at this'."""
    feat.register_feature(SPEC)
    rest = [(k, v) for k, v in feat.registry.items() if k != FEATURE_ID]
    feat.registry.clear()
    feat.registry[FEATURE_ID] = SPEC
    feat.registry.update(rest)
    return SPEC

