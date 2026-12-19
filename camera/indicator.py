"""The camera-active indicator event. Only the broker drives this; feature code has no way to emit it.

Payload (event "camera"): {"active", "level": "off"|"local"|"cloud", "features", "purposes", "fps", "killed"}.
While active the broker repeats it once a second; the UI hides the dot itself after 3 s of silence.
"""
from .errors import CameraError


def build(leases, killed: bool = False) -> dict:
    """leases: iterable of (feature_id, purpose, fps, cloud)."""
    leases = list(leases)
    active = bool(leases) and not killed
    cloud = any(c for *_, c in leases)
    feats, purposes = [], []
    for fid, purpose, _fps, _c in leases:
        if fid not in feats:
            feats.append(fid)
        if purpose not in purposes:
            purposes.append(purpose)
    return {"active": active, "level": ("cloud" if cloud else "local") if active else "off",
            "features": feats if active else [], "purposes": purposes if active else [],
            "fps": max((f for _, _, f, _ in leases), default=0) if active else 0, "killed": bool(killed)}


def default_emit():
    """nimbusd.emit, found without importing (the daemon may be running as __main__). None when not available."""
    import sys
    for name in ("nimbusd", "__main__"):
        fn = getattr(sys.modules.get(name), "emit", None)
        if callable(fn):
            return lambda ev, data, fn=fn: fn(ev, data)
    return None


class Indicator:
    def __init__(self, emit=None, use_default: bool = False) -> None:
        """emit=None with use_default=False means no way to emit: the broker then refuses to open the camera."""
        self._emit = emit
        self._use_default = use_default
        self.last: dict | None = None

    def set_emit(self, emit) -> None:
        self._emit = emit

    def _fn(self):
        if callable(self._emit):
            return self._emit
        return default_emit() if self._use_default else None

    def available(self) -> bool:
        return self._fn() is not None

    def push(self, payload: dict, *, strict: bool = True) -> bool:
        """Emit and wait for it to return. strict: a missing or failing emit raises CameraError (fail closed)."""
        fn = self._fn()
        if fn is None:
            if strict:
                raise CameraError("indicator unavailable")
            return False
        try:
            fn("camera", payload)
        except Exception as e:  # noqa: BLE001
            if strict:
                raise CameraError("indicator failed") from e
            return False
        self.last = payload
        return True
