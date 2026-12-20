"""The MediaPipe model files the camera features need, and the one way to fetch them.

Each file comes from MediaPipe's official storage (https://storage.googleapis.com/mediapipe-models/...), is checked for
size and SHA-256 before it is used, and is written atomically (a .part file, then a rename), so a dropped connection
never leaves a half file where a model should be. Looking never touches the network. Fetching only happens from the
installers, `python -m camera.models`, or the Download model button in Settings, Camera. No frame or personal data is
sent: these are plain public downloads.
"""
import hashlib
import os
import socket
import sys
import urllib.error
import urllib.request

from . import paths
from .errors import CameraError

BASE = "https://storage.googleapis.com/mediapipe-models/"
CHUNK = 1 << 16
TIMEOUT_S = 30

# file name in <config>/models -> (path under BASE, size in bytes, sha256, what uses it)
MODELS = {
    "gesture_recognizer.task": ("gesture_recognizer/gesture_recognizer/float16/1/gesture_recognizer.task",
                                8373440, "97952348cf6a6a4915c2ea1496b4b37ebabc50cbbf80571435643c455f2b0482", "gestures"),
    "hand_landmarker.task": ("hand_landmarker/hand_landmarker/float16/1/hand_landmarker.task",
                             7819105, "fbc2a30080c3c557093b5ddfc334698132eb341044ccee322ccf8bcf3607cde1", "hand tracking"),
    "face_landmarker.task": ("face_landmarker/face_landmarker/float16/1/face_landmarker.task",
                             3758596, "64184e229b263107bc2b804c6625db1341ff2bb731874b0bcc2fe6544e0bc9ff", "face landmarks"),
    "pose_landmarker.task": ("pose_landmarker/pose_landmarker_lite/float16/1/pose_landmarker_lite.task",
                             5777746, "59929e1d1ee95287735ddd833b19cf4ac46d29bc7afddbbf6753c459690d574a", "posture"),
    "face_detector.tflite": ("face_detector/blaze_face_short_range/float16/1/blaze_face_short_range.tflite",
                             229746, "b4578f35940bf5a1a655214a1cce5cab13eba73c1297cd78e1a04c2380b0152f", "auto framing"),
}


class ModelError(CameraError):
    pass


def models_dir() -> str:
    return os.path.join(paths.config_dir(), "models")


def model_path(name: str) -> str:
    return os.path.join(models_dir(), name)


def url(name: str) -> str:
    return BASE + MODELS[name][0]


def have(name: str) -> bool:
    """Present with the right size (cheap; the hash is checked when it is downloaded, or by verify())."""
    try:
        return os.path.getsize(model_path(name)) == MODELS[name][1]
    except OSError:
        return False


def verify(name: str) -> bool:
    h = hashlib.sha256()
    try:
        with open(model_path(name), "rb") as f:
            for chunk in iter(lambda: f.read(CHUNK), b""):
                h.update(chunk)
    except OSError:
        return False
    return h.hexdigest() == MODELS[name][2]


def missing(names=None) -> list:
    return [n for n in (names or MODELS) if not have(n)]


def how_to_get(name: str) -> str:
    return "Open Settings, Camera and press Download model (or run: python -m camera.models)."


def _offline(e) -> ModelError:
    return ModelError("Could not reach storage.googleapis.com to download the camera model. Check the internet connection "
                      f"and try again ({type(e).__name__}).")


def download(name: str, *, opener=None, progress=None) -> str:
    """Fetch one model. Returns the path. Raises ModelError (offline, wrong size or checksum, cannot write)."""
    if name not in MODELS:
        raise ModelError(f"Unknown camera model {name}.")
    _rel, size, sha, _use = MODELS[name]
    dest = model_path(name)
    if have(name):
        return dest
    opener = opener or (lambda u: urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "nimbus-camera"}), timeout=TIMEOUT_S))
    tmp = f"{dest}.{os.getpid()}.part"
    try:
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        h, got = hashlib.sha256(), 0
        try:
            with opener(url(name)) as r, open(tmp, "wb") as f:
                while True:
                    chunk = r.read(CHUNK)
                    if not chunk:
                        break
                    got += len(chunk)
                    if got > size:      # more than the pinned size: not the file we expect; stop before filling the disk
                        raise ModelError(f"{name} is larger than expected; not saved.")
                    h.update(chunk)
                    f.write(chunk)
                    if progress:
                        progress(name, got, size)
        except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError) as e:
            raise _offline(e) from None
        if got != size:
            raise ModelError(f"{name} downloaded incompletely ({got} of {size} bytes); try again.")
        if h.hexdigest() != sha:
            raise ModelError(f"{name} failed its SHA-256 check; it was not saved. Try again.")
        os.replace(tmp, dest)
        return dest
    except ModelError:
        raise
    except OSError as e:
        raise ModelError(f"Could not save {name} in {os.path.dirname(dest)}: {e.strerror or e}") from None
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def fetch_missing(names=None, *, opener=None, progress=None) -> str:
    """Download every missing model. "" when all are in place, else one sentence per failure."""
    errs = []
    for n in missing(names):
        try:
            download(n, opener=opener, progress=progress)
        except ModelError as e:
            errs.append(str(e))
            if "Could not reach" in str(e):   # offline: the rest would fail the same way
                break
    return " ".join(errs)


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    names = [a for a in argv if a in MODELS] or None
    if "--check" in argv:
        m = missing(names)
        print("missing: " + ", ".join(m) if m else "all camera models present")
        return 1 if m else 0

    def prog(n, got, size):
        if got == size or got % (1 << 20) < CHUNK:
            print(f"  {n}: {got * 100 // size}%", flush=True)
    err = fetch_missing(names, progress=prog)
    print(err or "camera models ready in " + models_dir())
    return 1 if err else 0


if __name__ == "__main__":
    raise SystemExit(main())
