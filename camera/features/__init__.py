"""Camera features: the registry, the spec every feature fills in, and the context a feature runs with.

(The spec calls this camera/features.py; it is the package's __init__ so camera/features/<id>.py can sit beside it.)

A feature is one file, camera/features/<id>.py, that calls register_feature(FeatureSpec(...)) at import. discover()
imports every such file (files starting with "_" are examples and are skipped); one that fails to import is logged to
the returned list and never stops the others. A feature gets a FeatureContext and nothing else: it cannot reach the
device, the indicator or the consent store.
"""
import importlib
import pkgutil
import re
from dataclasses import dataclass, field
from typing import Callable

from ..errors import CameraError


@dataclass
class Result:
    ok: bool = True
    text: str = ""          # what to say
    card: dict | None = None  # a ResultCard payload, if any
    data: dict = field(default_factory=dict)


@dataclass
class FeatureContext:
    broker: object                       # CameraBroker: ctx.broker.lease(id, purpose) is the only way to frames
    vision: object                       # .ask(image, prompt, system=None, *, feature_id) and .ocr(image)
    say: Callable[[str], None]
    card: Callable[[dict], None]
    draw: Callable[[dict], None]
    status: Callable[[str], None]
    confirm: Callable[[str], bool]       # ask the user a yes/no question; False when nobody can answer
    settings: Callable[..., object]      # settings(key, default=None): this feature's own non-consent options


@dataclass
class FeatureSpec:
    id: str
    title: str
    icon: str
    default_fps: float
    phrases: list                         # regex strings; a match routes the request to this feature
    needs_vision: bool
    cloud_capable: bool
    run: Callable[[FeatureContext, str], Result]
    description: str = ""
    start_loop: Callable | None = None    # optional: called once at daemon boot, only if the user has granted this feature
    open_phrases: list = field(default_factory=list)  # subset of phrases that run even without consent (never open the camera)
    live_phrases: list = field(default_factory=list)   # extra phrases that only match while is_live() says the feature is running
    is_live: Callable | None = None
    defer_when_off: bool = False          # a phrase that other skills also understand: when this feature is not enabled, let them have it
    uses_camera: bool = True              # False for features that never take a lease (the ledger): no consent toggle, no gate
    _compiled: list = field(default_factory=list, repr=False)
    _compiled_live: list = field(default_factory=list, repr=False)
    _open_compiled: list = field(default_factory=list, repr=False)

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[a-z][a-z0-9_-]*", self.id or ""):
            raise CameraError(f"bad feature id {self.id!r}")
        self._compiled = [re.compile(p, re.I) for p in self.phrases]
        self._open_compiled = [re.compile(p, re.I) for p in self.open_phrases]
        self._compiled_live = [re.compile(p, re.I) for p in self.live_phrases]

    def is_open(self, text: str) -> bool:
        """True when text is one of the phrases that may run without consent (turning off, or explaining). The broker
        still refuses a lease without consent, so this can never open a camera."""
        t = (text or "").strip()
        return any(rx.search(t) for rx in self._open_compiled)



registry: dict = {}
card_actions: dict = {}     # button name on a result card -> (feature id, handler(ctx, arg))


def register_feature(spec: FeatureSpec) -> FeatureSpec:
    registry[spec.id] = spec
    return spec


def unregister_feature(feature_id: str) -> None:
    registry.pop(feature_id, None)


def register_card_action(feature_id: str, what: str, handler: Callable) -> None:
    """A feature's result card has a button named `what`. The router runs handler(ctx, arg) when it is pressed, and only
    while the feature is enabled and the camera is not switched off."""
    card_actions[what] = (feature_id, handler)


def match_phrase(text: str):
    """(spec, text) for the first registered feature whose phrase matches, else None."""
    t = (text or "").strip()
    for spec in registry.values():
        if any(rx.search(t) for rx in spec._compiled):
            return spec, t
        if spec._compiled_live and spec.is_live is not None and any(rx.search(t) for rx in spec._compiled_live):
            try:
                live = bool(spec.is_live())
            except Exception:  # noqa: BLE001
                live = False
            if live:
                return spec, t
    return None


def discover() -> list:
    """Import every camera/features/<id>.py. Returns [(module_name, error_text)] for the ones that failed."""
    failed = []
    for m in pkgutil.iter_modules(__path__):
        if m.name.startswith("_"):
            continue
        try:
            importlib.import_module(f"{__name__}.{m.name}")
        except Exception as e:  # noqa: BLE001  (one broken feature never breaks the rest)
            failed.append((m.name, f"{type(e).__name__}: {e}"))
    return failed
