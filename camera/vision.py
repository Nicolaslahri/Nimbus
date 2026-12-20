"""Looking at a camera frame with a model.

Frames are JPEG-encoded in memory (long edge <= 1024 px, quality 85) and never written anywhere. The request goes to
the local vision model by default. A cloud model is used only when the user turned on "send frames to cloud" for that
feature; then the feature's lease flips to cloud (the indicator turns amber) and a status line names the model and
host on every call.

Model config is not duplicated here: the endpoints come from nimbusd's own provider list (the same one the
screenshot path uses), found through sys.modules so nothing is imported twice.
"""
import json
import re
import shutil
import sys
import urllib.parse
import urllib.request
from dataclasses import dataclass

from . import consent
from .errors import CameraError

MAX_EDGE = 1024
JPEG_Q = 85
OCR_PROMPT = "Read all the text in this image exactly as written. Reply with the text only, no commentary."
DEFAULT_SYSTEM = ("You look at a single camera frame for the user, who asked you to. Answer briefly and plainly. "
                  "Describe objects, text and scenes. Never identify people by name or guess who someone is, and do "
                  "not infer anyone's emotions.")


def _tesseract_exe() -> str:
    try:
        import optional_parts  # noqa: PLC0415
        return optional_parts.find_tesseract()
    except Exception:  # noqa: BLE001
        return ""


@dataclass(frozen=True)
class Endpoint:
    model: str
    url: str
    key: str = ""
    cloud: bool = False

    @property
    def host(self) -> str:
        return urllib.parse.urlparse(self.url).hostname or self.url


def _is_local_host(host: str) -> bool:
    """True only for a machine on this computer or its own network. A hostname that merely starts with digits
    ("10.example.com", "192.168.evil.net") is a public name and counts as cloud."""
    import ipaddress  # noqa: PLC0415
    h = (host or "").strip().strip("[]").lower().rstrip(".")
    if not h:
        return False
    try:
        ip = ipaddress.ip_address(h.split("%", 1)[0])
    except ValueError:
        return h == "localhost" or h.endswith((".local", ".home", ".lan", ".localhost")) or "." not in h
    return ip.is_loopback or ip.is_private or ip.is_link_local


def encode_jpeg(image_bgr) -> bytes:
    """BGR ndarray -> JPEG bytes, in memory only."""
    try:
        import cv2  # noqa: PLC0415
        h, w = image_bgr.shape[:2]
        k = MAX_EDGE / max(h, w)
        if k < 1:
            image_bgr = cv2.resize(image_bgr, (max(1, round(w * k)), max(1, round(h * k))), interpolation=cv2.INTER_AREA)
        ok, buf = cv2.imencode(".jpg", image_bgr, [cv2.IMWRITE_JPEG_QUALITY, JPEG_Q])
        if ok:
            return buf.tobytes()
    except ImportError:
        pass
    import io  # noqa: PLC0415
    from PIL import Image  # noqa: PLC0415
    im = Image.fromarray(image_bgr[:, :, ::-1])
    im.thumbnail((MAX_EDGE, MAX_EDGE))
    out = io.BytesIO()
    im.save(out, "JPEG", quality=JPEG_Q)
    return out.getvalue()


def _daemon():
    for name in ("nimbusd", "__main__"):
        m = sys.modules.get(name)
        if m is not None and hasattr(m, "providers") and hasattr(m, "load_config"):
            return m
    return None


def default_endpoints(cloud: bool):
    """The first vision-capable provider from nimbusd's list: a local server, or (cloud=True) one that is not."""
    d = _daemon()
    if d is None:
        return None
    try:
        for p in d.providers(d.load_config()):
            if not p.get("vision", True) or not p.get("url") or not p.get("model"):
                continue
            ep = Endpoint(p["model"], p["url"], p.get("key", "") or "", cloud=not _is_local_host(urllib.parse.urlparse(p["url"]).hostname or ""))
            if ep.cloud == cloud:
                return ep
    except Exception:  # noqa: BLE001
        return None
    return None


def default_client(jpeg: bytes, prompt: str, system: str | None, ep: Endpoint) -> str:
    """One non-streaming OpenAI-compatible chat call carrying the frame as a data URI (the same message shape
    nimbusd's ApiBrain sends a screenshot in)."""
    import base64  # noqa: PLC0415
    body = {"model": ep.model, "temperature": 0.2, "max_tokens": 600, "stream": False,
            "messages": [{"role": "system", "content": system or DEFAULT_SYSTEM},
                         {"role": "user", "content": [
                             {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()}},
                             {"type": "text", "text": prompt}]}]}
    req = urllib.request.Request(ep.url.rstrip("/") + "/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {ep.key}"} if ep.key else {})})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            text = json.load(r)["choices"][0]["message"]["content"] or ""
    except Exception as e:  # noqa: BLE001
        raise CameraError(f"the vision model did not answer: {e}") from e
    return re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()


class Vision:
    """What a feature gets as ctx.vision. All collaborators can be injected for tests."""

    def __init__(self, broker=None, status=None, client=None, endpoints=None, consent_mod=consent) -> None:
        self._broker = broker
        self._status = status or (lambda text: None)
        self._client = client or default_client
        self._endpoints = endpoints or default_endpoints
        self._consent = consent_mod

    def _get_broker(self):
        if self._broker is None:
            from .broker import get_broker  # noqa: PLC0415
            return get_broker()
        return self._broker

    def ask(self, image_bgr, prompt: str, system: str | None = None, *, feature_id: str) -> str:
        want_cloud = self._consent.cloud_allowed(feature_id)
        ep = self._endpoints(want_cloud)
        if ep is None:
            raise CameraError("no cloud vision model is set up" if want_cloud else "no local vision model is running")
        if bool(ep.cloud) != want_cloud:
            raise CameraError("vision endpoint does not match the consent")  # never cloud without the flag
        jpeg = encode_jpeg(image_bgr)
        if want_cloud:
            self._get_broker().mark_cloud(feature_id, True)   # the indicator turns amber before the frame leaves
            self._status(f"Sending this frame to {ep.model} on {ep.host}")
        return self._client(jpeg, prompt, system, ep)

    def ocr(self, image_bgr, *, feature_id: str = "ocr") -> str:
        """Tesseract when it is installed (fully local), else the vision model with an OCR prompt."""
        exe = shutil.which("tesseract") or _tesseract_exe()   # Windows: the installer puts it in Program Files, not on PATH
        if exe:
            try:
                import pytesseract  # noqa: PLC0415
                from PIL import Image  # noqa: PLC0415
                pytesseract.pytesseract.tesseract_cmd = exe
                return pytesseract.image_to_string(Image.fromarray(image_bgr[:, :, ::-1])).strip()
            except ImportError:
                pass
        return self.ask(image_bgr, OCR_PROMPT, feature_id=feature_id)

    # landmarks: local, CPU, optional dependency
    def hands(self, image_bgr, max_hands: int = 2):
        return _landmarks("hand_landmarker", image_bgr, max_hands)

    def face(self, image_bgr, max_faces: int = 1):
        return _landmarks("face_landmarker", image_bgr, max_faces)

    def pose(self, image_bgr):
        return _landmarks("pose_landmarker", image_bgr, 1)


_MODELS = {"hand_landmarker": ("HandLandmarker", "num_hands", "hand_landmarks"),
           "face_landmarker": ("FaceLandmarker", "num_faces", "face_landmarks"),
           "pose_landmarker": ("PoseLandmarker", "num_poses", "pose_landmarks")}


def _landmarks(kind: str, image_bgr, n: int):
    """[[(x, y, z) normalised], ...] per hand/face/body using MediaPipe Tasks on the CPU. The model file
    (<config>/models/<kind>.task) is fetched by camera.models (Settings, Camera, Download model)."""
    try:
        import mediapipe as mp  # noqa: PLC0415
        from mediapipe.tasks import python as mpt  # noqa: PLC0415
        from mediapipe.tasks.python import vision as mpv  # noqa: PLC0415
    except ImportError:
        raise CameraError("mediapipe is not installed: pip install mediapipe") from None
    import os  # noqa: PLC0415
    from . import paths  # noqa: PLC0415
    model = os.path.join(paths.config_dir(), "models", kind + ".task")
    if not os.path.exists(model):
        raise CameraError(f"missing {kind}.task in {os.path.dirname(model)}: open Settings, Camera and press Download model")
    cls, nkey, out = _MODELS[kind]
    opts = getattr(mpv, cls + "Options")(
        base_options=mpt.BaseOptions(model_asset_path=model, delegate=mpt.BaseOptions.Delegate.CPU), **{nkey: n})
    with getattr(mpv, cls).create_from_options(opts) as det:
        res = det.detect(mp.Image(image_format=mp.ImageFormat.SRGB, data=image_bgr[:, :, ::-1].copy()))
    return [[(p.x, p.y, p.z) for p in pts] for pts in getattr(res, out)]


_default = None


def _vision() -> Vision:
    global _default
    if _default is None:
        _default = Vision()
    return _default


def ask(image_bgr, prompt: str, system: str | None = None, *, feature_id: str) -> str:
    return _vision().ask(image_bgr, prompt, system, feature_id=feature_id)


def ocr(image_bgr, *, feature_id: str = "ocr") -> str:
    return _vision().ocr(image_bgr, feature_id=feature_id)


def hands(image_bgr, max_hands: int = 2):
    return _vision().hands(image_bgr, max_hands)


def face(image_bgr, max_faces: int = 1):
    return _vision().face(image_bgr, max_faces)


def pose(image_bgr):
    return _vision().pose(image_bgr)
