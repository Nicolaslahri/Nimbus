"""Where the camera's small files live: the Nimbus config folder (the same one nimbusd uses)."""
import os
import sys


def config_dir() -> str:
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "nimbus")


def consent_path() -> str:
    return os.environ.get("NIMBUS_CAMERA_CONSENT") or os.path.join(config_dir(), "camera_consent.json")


def config_path() -> str:
    return os.environ.get("NIMBUS_CAMERA_CONFIG") or os.path.join(config_dir(), "camera.json")


def face_path() -> str:
    return os.path.join(config_dir(), "face.bin")
