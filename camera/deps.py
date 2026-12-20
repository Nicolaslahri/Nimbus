"""What the camera features need installed (OpenCV for reading the camera, MediaPipe for hands and faces), and the one
way to install it from Settings. Looking never opens a camera and never imports OpenCV or MediaPipe (find_spec only).
Installing runs only on an explicit op from the local Settings page, in a background thread.
"""
import importlib
import importlib.util
import os
import subprocess
import sys
import threading
import time

from . import devices, models

PIP_TIMEOUT_S = 1500
INSTALL_HINT = "Install the camera packages with the Install button in Settings, Camera (or: python -m pip install mediapipe)."
VIDEO_CAMERA_KEY = r"SYSTEM\CurrentControlSet\Control\DeviceClasses\{e5323777-f976-4f5b-9b55-b94699c46e44}"  # KSCATEGORY_VIDEO_CAMERA

_lock = threading.Lock()
_st = {"installing": False, "error": "", "done_at": 0.0, "log": ""}
_notify = None
_cam_cache = {"at": 0.0, "n": 0}


def set_notifier(fn) -> None:
    """fn() is called whenever the install state changes (the daemon re-sends camera_settings)."""
    global _notify
    _notify = fn


def _poke() -> None:
    fn = _notify
    if fn is not None:
        try:
            fn()
        except Exception:  # noqa: BLE001
            pass


def have(mod: str) -> bool:
    try:
        return importlib.util.find_spec(mod) is not None
    except (ImportError, ValueError):
        return False


def camera_count() -> int:
    """How many cameras the system lists, without opening any (cached for a few seconds). Linux: /sys/class/video4linux.
    Windows: the registry's camera device class. 0 when unknown."""
    now = time.monotonic()
    if now - _cam_cache["at"] < 5.0 and _cam_cache["at"]:
        return _cam_cache["n"]
    n = 0
    try:
        if sys.platform == "win32":
            import winreg  # noqa: PLC0415
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, VIDEO_CAMERA_KEY) as k:
                n = winreg.QueryInfoKey(k)[0]
        else:
            n = len(devices._linux_devices(devices.SYS_V4L, devices.DEV_DIR))
    except Exception:  # noqa: BLE001
        n = 0
    _cam_cache.update(at=now, n=n)
    return n


def missing() -> list:
    """Package names to install, in the order they are installed. mediapipe brings its own OpenCV, so cv2 is only
    listed alone when mediapipe is already there (a second OpenCV build next to it would overwrite files)."""
    cv2_ok, mp_ok = have("cv2"), have("mediapipe")
    if not mp_ok:
        return ["mediapipe"] + ([] if cv2_ok else ["opencv"])
    return [] if cv2_ok else ["opencv"]


def info() -> dict:
    with _lock:
        installing, error = _st["installing"], _st["error"]
    cv2_ok, mp_ok = have("cv2"), have("mediapipe")
    miss = [name for name, ok in (("opencv", cv2_ok), ("mediapipe", mp_ok)) if not ok]
    mm = models.missing()
    return {"cv2": cv2_ok, "mediapipe": mp_ok, "cameras": camera_count(), "missing": miss,
            "install_hint": INSTALL_HINT if miss else "", "installing": installing, "error": error,
            "models_missing": mm, "models_hint": models.how_to_get("") if mm else ""}


def _in_venv() -> bool:
    return sys.prefix != getattr(sys, "base_prefix", sys.prefix) or bool(os.environ.get("VIRTUAL_ENV"))


def _pip(args: list) -> tuple:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    r = subprocess.run([sys.executable, "-m", "pip", *args], capture_output=True, text=True, timeout=PIP_TIMEOUT_S, creationflags=flags)
    return r.returncode, ((r.stderr or "") + (r.stdout or "")).strip()


def _install(pkgs: list) -> str:
    """pip install into this interpreter's environment. "" on success, else a short reason."""
    base = ["install", "--disable-pip-version-check", "--upgrade-strategy", "only-if-needed"]
    if not _in_venv():
        base.append("--user")
    rc, out = _pip(base + pkgs)
    if rc != 0 and "No module named pip" in out:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.run([sys.executable, "-m", "ensurepip", "--upgrade"], capture_output=True, timeout=300, creationflags=flags)
        rc, out = _pip(base + pkgs)
    if rc != 0 and "externally-managed" in out.lower():   # a distro Python (PEP 668): the user-site install is the safe fallback
        rc, out = _pip(base + ["--break-system-packages"] + pkgs)
    if rc == 0:
        return ""
    tail = [l for l in out.splitlines() if l.strip()][-3:]
    return " ".join(tail)[:400] or "pip failed."


def _worker() -> None:
    err = ""
    try:
        for step in range(2):   # mediapipe first (it brings OpenCV); then OpenCV alone if it is still missing
            todo = missing()
            if not todo:
                break
            pkgs = ["mediapipe"] if "mediapipe" in todo else ["opencv-python-headless"]
            err = _install(pkgs)
            importlib.invalidate_caches()
            if err:
                err = f"{pkgs[0]}: {err}"
                break
        if not err and missing():
            err = "The packages installed but Python cannot find them. Restart Nimbus."
        if not err:   # the MediaPipe model files (gesture recognizer, hand, face, pose): official Google storage, checked
            err = models.fetch_missing()
    except subprocess.TimeoutExpired:
        err = "The install took too long and was stopped."
    except Exception as e:  # noqa: BLE001
        err = f"{type(e).__name__}: {e}"
    with _lock:
        _st.update(installing=False, error=err, done_at=time.time())
    _poke()


def install() -> str:
    """Start the background install. Returns "" or a sentence (nothing to do / already running)."""
    with _lock:
        if _st["installing"]:
            return "Already installing."
        if not missing() and not models.missing():
            return "The camera packages are already installed."
        _st.update(installing=True, error="")
    _poke()
    threading.Thread(target=_worker, name="camera-deps", daemon=True).start()
    return ""


def download_models() -> str:
    """The Download model button: fetch only the missing model files, in the background. Returns "" or a sentence."""
    with _lock:
        if _st["installing"]:
            return "Already installing."
        if not models.missing():
            return "The camera models are already downloaded."
        _st.update(installing=True, error="")
    _poke()

    def work():
        try:
            err = models.fetch_missing()
        except Exception as e:  # noqa: BLE001
            err = f"{type(e).__name__}: {e}"
        with _lock:
            _st.update(installing=False, error=err, done_at=time.time())
        _poke()
    threading.Thread(target=work, name="camera-models", daemon=True).start()
    return ""
