"""Looking at a camera frame with a model.

Frames are JPEG-encoded in memory (long edge <= 1024 px, quality 85) and never written anywhere. The request goes to
the local vision model by default. A cloud model is used only when the user turned on "send frames to cloud" for that
feature; then the feature's lease flips to cloud (the indicator turns amber) and a status line names the model and
host on every call.

Cloud route: the model is the brain Nimbus already uses for screen questions (config "model": Claude through the claude
CLI, a plan CLI, or a vision-capable API provider), reached through nimbusd.make_brain with the frame as an image, the
same path "what's on my screen" takes. A cloud HTTP provider from the provider list is the fallback when there is no such
brain. With cloud allowed but no cloud model reachable, the local model answers and the status line says so.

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
    brain: bool = False   # reached through nimbusd.make_brain (the configured main model), not an OpenAI-style URL
    via: str = ""         # where a brain runs, in words ("Claude", "your Codex plan", an API host)
    label: str = ""       # the model as a person says it ("Sonnet 5.5")

    @property
    def host(self) -> str:
        if self.brain:
            return self.via or "your assistant's model"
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


def brain_endpoint():
    """The configured main brain as a cloud endpoint, or None when it is not a cloud model that can look at a picture
    (no daemon, no model, a local server, a provider that cannot see)."""
    d = _daemon()
    if d is None or not hasattr(d, "make_brain"):
        return None
    try:
        cfg = d.load_config()
        model = str(cfg.get("model") or "").strip()
        if not model:
            return None
        name, via = "", "Claude"
        if model.startswith("cli:"):
            via = "your " + model[4:].partition("#")[0] + " plan"
        else:
            prov = next((p for p in d.providers(cfg) if p.get("id") == model), None)
            if prov is not None:
                host = urllib.parse.urlparse(prov.get("url") or "").hostname or ""
                if not prov.get("vision", True) or _is_local_host(host):
                    return None
                name, via = prov.get("name", ""), host
        try:
            import feedback  # noqa: PLC0415
            label = feedback.model_label(model, name)
        except Exception:  # noqa: BLE001
            label = name or model
        return Endpoint(model, "", "", cloud=True, brain=True, via=via, label=label)
    except Exception:  # noqa: BLE001
        return None


def brain_client(jpeg: bytes, prompt: str, system: str | None, ep: Endpoint) -> str:
    """Ask the main brain about one frame: the image goes in the same message shape a screenshot does, one turn, and the
    frame is not kept (the brain is closed afterwards)."""
    import base64  # noqa: PLC0415
    d = _daemon()
    if d is None:
        raise CameraError("the assistant's model is not available")
    sysmsg = ((system or DEFAULT_SYSTEM) + ' You cannot act here. Reply with ONE JSON object and nothing else: {"say": "<your answer>"}')
    try:
        brain = d.make_brain(d.load_config(), ep.model, None, sysmsg)
        try:
            reply = brain.ask([{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(jpeg).decode()}},
                               {"type": "text", "text": prompt}])
        finally:
            try:
                brain.close()
            except Exception:  # noqa: BLE001
                pass
    except Exception as e:  # noqa: BLE001
        raise CameraError(f"the assistant's model did not answer: {e}") from e
    text = str((reply or {}).get("say") or (reply or {}).get("answer") or (reply or {}).get("text") or "").strip() if isinstance(reply, dict) else str(reply or "").strip()
    if not text:
        raise CameraError("the assistant's model gave no answer")
    return re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()


def default_endpoints(cloud: bool):
    """The first vision-capable provider from nimbusd's list: a local server, or (cloud=True) the configured main brain,
    else a provider that is not local."""
    d = _daemon()
    if d is None:
        return None
    if cloud:
        ep = brain_endpoint()
        if ep is not None:
            return ep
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
    nimbusd's ApiBrain sends a screenshot in). A brain endpoint goes through the daemon's own brain instead."""
    if ep.brain:
        return brain_client(jpeg, prompt, system, ep)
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
        if want_cloud and ep is None:   # no cloud brain here: the local model answers, and the user is told
            ep = self._endpoints(False)
            if ep is None:
                raise CameraError("no cloud vision model is set up and no local vision model is running")
            want_cloud = False
            self._status(f"No cloud model is set up, so {ep.label or ep.model} on this computer is looking at this frame")
        elif ep is None:
            raise CameraError("no local vision model is running")
        if bool(ep.cloud) != want_cloud:
            raise CameraError("vision endpoint does not match the consent")  # never cloud without the flag
        jpeg = encode_jpeg(image_bgr)
        if not want_cloud:
            return self._client(jpeg, prompt, system, ep)
        self._get_broker().mark_cloud(feature_id, True)   # the indicator turns amber before the frame leaves
        self._status(f"Sending this frame to {ep.label or ep.model} on {ep.host}")
        try:
            return self._client(jpeg, prompt, system, ep)
        except CameraError as e:
            local = self._endpoints(False)
            if local is None:
                raise
            self._get_broker().mark_cloud(feature_id, False)   # the frame now stays on this computer
            self._status(f"{ep.label or ep.model} did not answer ({e}); {local.label or local.model} on this computer is looking instead")
            return self._client(jpeg, prompt, system, local)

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
