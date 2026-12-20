"""Auto headset: when the default output or microphone is a headset, nothing from the speakers reaches the mic,
so the echo canceller and the media penalty only hurt (they cut the user's own words while a video plays).

probe()        what the system says about the default output and input (pactl on Linux, endpoint form factor
               and names on Windows) -> HeadsetInfo
AutoHeadset    applies the built-in 'headset' profile values (aec.mode off, no media bonus) to the live Config
               while a headset is the default device and puts the user's own values back when it is not.
               It stays out of the way when the user chose: a `profile` in listening.toml / NIMBUS_PROFILE, or an
               explicit aec.mode (file or environment).

Pure functions (is_headset_props, parse_pactl_json) are testable without a sound server; every OS call goes
through a `runner`, so tests never touch pactl.
"""
from __future__ import annotations

import json
import logging
import re
import subprocess
import sys
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Optional

log = logging.getLogger("nimbus.listening.headset")

FORM_FACTORS = frozenset({"headset", "headphone", "headphones", "hands-free", "handsfree"})
ICON_RE = re.compile(r"headset|headphone", re.I)
NAME_RE = re.compile(
    r"headset|headphone|earphone|earbud|\bbuds\b|airpods|arctis|hyperx|virtuoso|jabra|sennheiser|plantronics|"
    r"steelseries|beyerdynamic|\bepos\b|g pro x|wh-1000|\bnova (?:pro|\d)", re.I)
# Windows PKEY_AudioEndpoint_FormFactor: 3 = Headphones, 5 = Headset
WIN_FORM_HEADSET = (3, 5)
# env override for tests and odd setups: NIMBUS_HEADSET=1 / 0 forces the answer
_FORCE_ENV = "NIMBUS_HEADSET"

Runner = Callable[[list], Optional[str]]


@dataclass(frozen=True)
class DeviceInfo:
    name: str = ""
    description: str = ""
    bus: str = ""
    form_factor: str = ""
    icon: str = ""

    def headset(self) -> bool:
        return is_headset_props(self.name, self.description, self.bus, self.form_factor, self.icon)


@dataclass(frozen=True)
class HeadsetInfo:
    headset: bool = False
    sink: DeviceInfo = DeviceInfo()
    source: DeviceInfo = DeviceInfo()
    reason: str = ""

    @property
    def key(self) -> tuple:
        return (self.headset, self.sink.name, self.source.name)


def is_headset_props(name: str = "", description: str = "", bus: str = "", form_factor: str = "",
                     icon: str = "") -> bool:
    """Does one device say it is a headset? The form factor and icon are the sound server's own word for
    it ('Arctis Nova 7' reports form_factor=headset, bus=usb); the name is the fallback. A USB or Bluetooth
    bus alone is not enough: USB speakers and Bluetooth speakers share it."""
    f = (form_factor or "").strip().lower()
    if f in FORM_FACTORS:
        return True
    if f in ("speaker", "hifi", "tv", "computer", "webcam", "microphone", "portable", "car", "hdmi"):
        # the server classified it as something else; trust that over a name that merely contains "buds"
        return False
    if icon and ICON_RE.search(icon):
        return True
    return bool(NAME_RE.search(f"{name} {description}"))


def parse_pactl_json(text: Optional[str]) -> list[DeviceInfo]:
    """`pactl -f json list sinks|sources` -> devices (monitors of a sink are not microphones)."""
    try:
        rows = json.loads(text or "[]")
    except ValueError:
        return []
    out = []
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict):
            continue
        p = r.get("properties") or {}
        if str(p.get("device.class", "")) == "monitor" or str(r.get("name", "")).endswith(".monitor"):
            continue
        out.append(DeviceInfo(str(r.get("name", "")), str(r.get("description") or p.get("device.description") or ""),
                              str(p.get("device.bus", "")), str(p.get("device.form_factor", "")),
                              str(p.get("device.icon_name", ""))))
    return out


def _run(argv: list, timeout: float = 2.0) -> Optional[str]:
    try:
        p = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                           timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return p.stdout.decode("utf-8", "replace") if p.returncode == 0 else None


def probe_linux(runner: Optional[Runner] = None) -> HeadsetInfo:
    run = runner or _run
    out: dict[str, DeviceInfo] = {}
    for kind, getter, lister in (("sink", "get-default-sink", "sinks"), ("source", "get-default-source", "sources")):
        name = (run(["pactl", getter]) or "").strip()
        if not name:
            out[kind] = DeviceInfo()
            continue
        devs = parse_pactl_json(run(["pactl", "-f", "json", "list", lister]))
        out[kind] = next((d for d in devs if d.name == name), DeviceInfo(name))
    sink, source = out["sink"], out["source"]
    # what plays is what leaks into the mic: a headset output means no echo; a headset mic with speakers
    # for output still hears them, so the output decides when it is known
    if sink.name:
        hs, why = sink.headset(), f"output {sink.description or sink.name}"
    else:
        hs, why = source.headset(), f"input {source.description or source.name}"
    return HeadsetInfo(hs, sink, source, why)


def probe_windows(runner: Optional[Callable[[], tuple]] = None) -> HeadsetInfo:
    """Default output and input names (sounddevice) plus the endpoint form factor from the registry."""
    try:
        if runner is not None:
            (oname, oform), (iname, iform) = runner()
        else:
            import sounddevice as sd                     # type: ignore
            oname = str(sd.query_devices(kind="output").get("name", ""))
            iname = str(sd.query_devices(kind="input").get("name", ""))
            oform = iform = -1
            try:
                import winsys                            # type: ignore
                oform = winsys.default_form_factor(oname, capture=False)
                iform = winsys.default_form_factor(iname, capture=True)
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001
        return HeadsetInfo()

    def dev(name, form):
        # a form factor other than headphones/headset is not trusted over the name (USB dongles lie)
        return DeviceInfo(name, name, "", "headset" if form in WIN_FORM_HEADSET else "")
    sink, source = dev(oname, oform), dev(iname, iform)
    if sink.name:
        hs, why = sink.headset(), f"output {sink.name}"
    else:
        hs, why = source.headset(), f"input {source.name}"
    return HeadsetInfo(hs, sink, source, why)


def probe(platform: str = "", runner: Optional[Callable] = None) -> HeadsetInfo:
    import os
    forced = os.environ.get(_FORCE_ENV, "").strip().lower()
    if forced in ("1", "true", "yes", "on", "0", "false", "no", "off"):
        return HeadsetInfo(forced in ("1", "true", "yes", "on"), reason=f"{_FORCE_ENV}={forced}")
    platform = platform or ("win" if sys.platform.startswith("win") else "linux")
    try:
        return probe_windows(runner) if platform == "win" else probe_linux(runner)
    except Exception as e:  # noqa: BLE001
        log.debug("headset probe failed: %r", e)
        return HeadsetInfo()


# the values the 'headset' profile sets; read from the profile so the two can never drift apart
def profile_ops() -> list[tuple]:
    from .config import PROFILES
    return list(PROFILES.get("headset", []))


class AutoHeadset:
    """Applies / reverts the headset profile values on a live Config as the default device changes."""

    def __init__(self, cfg: Any, emit: Optional[Callable[[str, dict], None]] = None):
        self.cfg = cfg
        self.emit = emit
        self.active = False
        self.last: Optional[HeadsetInfo] = None
        self._baseline: dict[str, Any] = {}
        self._logged: Optional[tuple] = None

    def allowed(self) -> bool:
        """False when the user picked a profile or set aec.mode themselves: their choice stands."""
        c = self.cfg
        if getattr(c, "_profile", ""):
            return False
        if "aec.mode" in getattr(c, "_explicit", frozenset()):
            return False
        # only the stock "auto" is ours to change (a Config built in code with another mode chose it)
        return self.active or str(self._get("aec.mode")).lower() == "auto"

    def _get(self, key: str):
        s, k = key.split(".", 1)
        return getattr(getattr(self.cfg, s), k)

    def _set(self, key: str, val) -> None:
        s, k = key.split(".", 1)
        setattr(getattr(self.cfg, s), k, val)

    def update(self, info: HeadsetInfo) -> bool:
        """Apply the decision for `info`. Returns True when the settings changed."""
        self.last = info
        want = info.headset and self.allowed()
        if info.key != self._logged:
            self._logged = info.key
            if not self.allowed():
                msg = "headset: default device is %s, profile/aec set by the user: left alone" % (
                    info.reason if info.headset else "not a headset")
            elif info.headset:
                msg = "headset: %s is a headset: echo canceller off, no media bonus" % info.reason
            else:
                msg = "headset: %s is not a headset: echo canceller as configured" % info.reason
            log.info(msg)
            if self.emit:
                try:
                    self.emit("headset.changed", {"headset": bool(info.headset), "applied": want,
                                                  "sink": info.sink.name, "source": info.source.name,
                                                  "reason": info.reason})
                except Exception:  # noqa: BLE001
                    pass
        if want == self.active:
            return False
        if want:
            explicit = getattr(self.cfg, "_explicit", frozenset())
            for key, how, val in profile_ops():
                if how != "set" or key in explicit:
                    continue
                self._baseline.setdefault(key, self._get(key))
                self._set(key, val)
        else:
            for key, val in self._baseline.items():
                self._set(key, val)
            self._baseline = {}
        self.active = want
        return True
