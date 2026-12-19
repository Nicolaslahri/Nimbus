"""Nimbus camera core: one broker owns the device; features lease it, with consent, an indicator and a kill switch.

Importing this package opens nothing. Heavy libraries (opencv, mediapipe, onnxruntime) are imported lazily.
"""
from . import consent, kill
from .broker import Frame, get_broker
from .errors import CameraError
from .features import FeatureSpec, register_feature

__all__ = ["get_broker", "Frame", "CameraError", "FeatureSpec", "register_feature", "consent", "kill", "configure", "shutdown"]


def configure(emit=None, confirm=None, hotkeys=None) -> None:
    """The daemon's hook-up: emit(event, data) for the indicator and replies, confirm(question) -> bool, and
    hotkeys(name, callback) to bind the kill-switch key (all optional)."""
    from . import router
    if emit is not None:
        get_broker().set_emit(emit)
    router.configure(emit=emit, confirm=confirm)
    kill.bind_hotkey(hotkeys)


def shutdown() -> None:
    from . import broker
    broker._reset_broker()
