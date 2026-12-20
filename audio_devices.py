"""Audio output control for Nimbus: list and switch the default output, send one app's sound to another device, set the
volume of a single device, connect and disconnect Bluetooth devices, and the card that shows all of it.

The logic (matching "my headphones" to a real device, building the card) is plain Python. Everything that talks to the
operating system sits behind a small backend class:

  PactlBackend   Linux, PipeWire or PulseAudio through pactl (JSON): outputs, volumes, per-app streams
  WpctlBackend   Linux without a usable pactl: outputs, default and volume through wpctl (no per-app routing)
  WindowsBackend Windows: pycaw / Core Audio for volume, the PolicyConfig COM object for the default output,
                 AudioDeviceCmdlets (PowerShell) as the fallback; per-app routing has no public API, so it opens
                 Settings > Sound > Volume mixer instead and says so
  MacBackend     macOS: SwitchAudioSource and blueutil when installed, otherwise a clear "not supported" message

Bluetooth: bluetoothctl on Linux, blueutil on macOS; Windows has no command that connects a paired device, so it opens the
Bluetooth page (a Bluetooth headset that is connected shows up as an output by itself).

Nothing here sends a message, deletes data or spends money, so nothing asks first. A word can be pinned to one device
("headphones" -> "WH-1000XM5") in audio.json inside the Nimbus config folder (mode 600 on Linux and macOS); a pinned word
wins over guessing, so a pair of headphones that is not the one in use can be the one "headphones" always means.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading

WIN = sys.platform.startswith("win")
MAC = sys.platform == "darwin"
HOME = os.path.expanduser("~")
NO_WINDOW = 0x08000000
if WIN:
    CONFIG_DIR = os.path.join(os.environ.get("APPDATA") or os.path.join(HOME, "AppData", "Roaming"), "nimbus")
else:
    CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(HOME, ".config")), "nimbus")
ALIAS_FILE = "audio.json"


class AudioError(RuntimeError):
    """Something the user should read: no such device, the tool is missing, the OS refused."""


# ================================================================ running tools

def run(cmd: list[str], timeout: float = 8) -> str:
    """Run a command, return stdout; raise AudioError if it is missing, times out or fails. The one place that spawns."""
    exe = shutil.which(cmd[0])
    if not exe:
        raise AudioError(f"{cmd[0]} is not installed")
    kw = {"creationflags": NO_WINDOW} if WIN else {}
    try:
        r = subprocess.run([exe, *cmd[1:]], capture_output=True, text=True, timeout=timeout,
                           stdin=subprocess.DEVNULL, errors="replace", **kw)
    except subprocess.TimeoutExpired as e:
        raise AudioError(f"{cmd[0]} did not answer in {timeout:g}s") from e
    if r.returncode:
        raise AudioError((r.stderr or r.stdout or f"{cmd[0]} failed").strip().splitlines()[-1])
    return r.stdout


def have(tool: str) -> bool:
    return shutil.which(tool) is not None


# ================================================================ device model

def _device(id_: str, name: str, *, default: bool = False, volume: int | None = None, muted: bool = False,
            kind: str = "speaker") -> dict:
    return {"id": str(id_), "name": name, "default": default, "volume": volume, "muted": muted, "kind": kind}


def kind_of(name: str, bus: str = "", form: str = "", api: str = "") -> str:
    """bluetooth | headphones | hdmi | usb | speaker, from whatever the OS told us about the device."""
    n, b, f, a = name.lower(), bus.lower(), form.lower(), api.lower()
    if "bluez" in a or b == "bluetooth" or "bluetooth" in n:
        return "bluetooth"
    if f in ("headphone", "headset", "hands-free", "handsfree") or re.search(r"headphone|headset|earbud|airpods|buds", n):
        return "headphones"
    if re.search(r"hdmi|displayport|\btv\b|monitor", n):
        return "hdmi"
    if b == "usb" or "usb" in n:
        return "usb"
    return "speaker"


def _pct(v) -> int | None:
    try:
        return max(0, round(float(str(v).strip().rstrip("%"))))
    except (TypeError, ValueError):
        return None


# ================================================================ Linux

class PactlBackend:
    name = "pactl"
    per_app = True

    @staticmethod
    def usable() -> bool:
        return have("pactl")

    def outputs(self) -> list[dict]:
        sinks = json.loads(run(["pactl", "-f", "json", "list", "sinks"]) or "[]")
        try:
            default = run(["pactl", "get-default-sink"]).strip()
        except AudioError:
            default = ""
        out = []
        for s in sinks:
            p = s.get("properties") or {}
            vols = [_pct(c.get("value_percent")) for c in (s.get("volume") or {}).values() if isinstance(c, dict)]
            vols = [v for v in vols if v is not None]
            out.append(_device(s["name"], s.get("description") or s["name"], default=s["name"] == default,
                               volume=max(vols) if vols else None, muted=bool(s.get("mute")),
                               kind=kind_of(s.get("description") or "", p.get("device.bus", ""),
                                            p.get("device.form_factor", ""), p.get("device.api", "") or s["name"])))
        return out

    def set_default(self, dev_id: str) -> None:
        run(["pactl", "set-default-sink", dev_id])

    def set_volume(self, dev_id: str, pct: int) -> None:
        run(["pactl", "set-sink-volume", dev_id, f"{pct}%"])
        if pct > 0:
            run(["pactl", "set-sink-mute", dev_id, "0"])

    def set_mute(self, dev_id: str, state: bool | None) -> None:
        run(["pactl", "set-sink-mute", dev_id, "toggle" if state is None else ("1" if state else "0")])

    def streams(self) -> list[dict]:
        """Apps that are playing (or paused) right now: [{id, app, title, device}]."""
        out = []
        for s in json.loads(run(["pactl", "-f", "json", "list", "sink-inputs"]) or "[]"):
            p = s.get("properties") or {}
            app = p.get("application.name") or p.get("application.process.binary") or ""
            out.append({"id": str(s["index"]), "app": app, "binary": p.get("application.process.binary", ""),
                        "title": p.get("media.name", ""), "device": s.get("sink")})
        return out

    def move_stream(self, stream_id: str, dev_id: str) -> None:
        run(["pactl", "move-sink-input", stream_id, dev_id])

    # Bluetooth ---------------------------------------------------------
    def bluetooth(self) -> list[dict]:
        return bluetoothctl_list()

    def bluetooth_set(self, dev: dict, on: bool) -> None:
        bluetoothctl_set(dev, on)


_SINK_LINE = re.compile(r"^[\s│├└─|`'-]*(\*)?\s*(\d+)\.\s+(.+?)\s*\[vol:\s*([\d.]+)(\s+MUTED)?\]\s*$")


def parse_wpctl_sinks(status: str) -> list[dict]:
    """The Sinks section of `wpctl status`: one dict per line, `*` marks the default."""
    if "Sinks:" not in status:
        return []
    sec = status.split("Sinks:", 1)[1]
    sec = re.split(r"^[\s│]*[├└]─\s*\w+:", sec, maxsplit=1, flags=re.M)[0]
    out = []
    for line in sec.splitlines():
        m = _SINK_LINE.match(line)
        if m:
            out.append(_device(m.group(2), m.group(3), default=bool(m.group(1)), volume=round(float(m.group(4)) * 100),
                               muted=bool(m.group(5)), kind=kind_of(m.group(3))))
    return out


class WpctlBackend(PactlBackend):
    name = "wpctl"
    per_app = False

    @staticmethod
    def usable() -> bool:
        return have("wpctl")

    def outputs(self) -> list[dict]:
        return parse_wpctl_sinks(run(["wpctl", "status"]))

    def set_default(self, dev_id: str) -> None:
        run(["wpctl", "set-default", dev_id])

    def set_volume(self, dev_id: str, pct: int) -> None:
        run(["wpctl", "set-volume", dev_id, f"{pct / 100:.2f}"])
        if pct > 0:
            run(["wpctl", "set-mute", dev_id, "0"])

    def set_mute(self, dev_id: str, state: bool | None) -> None:
        run(["wpctl", "set-mute", dev_id, "toggle" if state is None else ("1" if state else "0")])

    def streams(self) -> list[dict]:
        raise AudioError("moving one app's sound needs pactl (pipewire-pulse); install pulseaudio-utils")

    move_stream = streams  # type: ignore[assignment]


def bluetoothctl_list() -> list[dict]:
    """Paired Bluetooth devices: [{id: MAC, name, connected, icon}]."""
    try:
        text = run(["bluetoothctl", "devices", "Paired"])
    except AudioError:
        text = run(["bluetoothctl", "devices"])
    out = []
    for mac, name in re.findall(r"Device ([0-9A-Fa-f:]{17}) (.+)", text):
        try:
            info = run(["bluetoothctl", "info", mac], timeout=5)
        except AudioError:
            info = ""
        icon = re.search(r"Icon:\s*(\S+)", info)
        out.append({"id": mac, "name": name.strip(), "connected": "Connected: yes" in info,
                    "icon": icon.group(1) if icon else ""})
    return out


def bluetoothctl_set(dev: dict, on: bool) -> None:
    run(["bluetoothctl", "power", "on"], timeout=6)
    out = run(["bluetoothctl", "connect" if on else "disconnect", dev["id"]], timeout=15)
    if on and "successful" not in out.lower() and "already connected" not in out.lower():
        raise AudioError(f"{dev['name']} did not connect: {out.strip().splitlines()[-1] if out.strip() else 'no answer'}")


# ================================================================ Windows

class WindowsBackend:
    name = "windows"
    per_app = False

    @staticmethod
    def usable() -> bool:
        return WIN

    # -- helpers that touch Windows; tests replace these ------------------
    def _ps(self, script: str, timeout: float = 15) -> str:
        import winsys
        r = winsys.ps(script, timeout=timeout)
        if r.returncode:
            raise AudioError(r.stderr.splitlines()[-1] if r.stderr else "PowerShell failed")
        return r.stdout

    def _pycaw_devices(self) -> list[dict]:
        """Every active output with its volume, through Core Audio (pycaw)."""
        import winsys
        winsys._com()
        from comtypes import CLSCTX_ALL, CoCreateInstance
        from ctypes import POINTER, cast
        from pycaw.constants import CLSID_MMDeviceEnumerator
        from pycaw.pycaw import IAudioEndpointVolume, IMMDeviceEnumerator
        enum = CoCreateInstance(CLSID_MMDeviceEnumerator, IMMDeviceEnumerator, CLSCTX_ALL)
        try:
            default = enum.GetDefaultAudioEndpoint(0, 1).GetId()
        except Exception:  # noqa: BLE001
            default = ""
        out = []
        for dev_id, name in winsys.audio_outputs():
            vol, muted = None, False
            try:
                ep = cast(enum.GetDevice(dev_id).Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None),
                          POINTER(IAudioEndpointVolume))
                vol, muted = round(ep.GetMasterVolumeLevelScalar() * 100), bool(ep.GetMute())
            except Exception:  # noqa: BLE001
                pass
            out.append(_device(dev_id, name, default=dev_id.lower().endswith(default.lower()[-38:]) if default else False,
                               volume=vol, muted=muted, kind=kind_of(name)))
        return out

    def _pycaw_endpoint(self, dev_id: str):
        import winsys
        winsys._com()
        from comtypes import CLSCTX_ALL, CoCreateInstance
        from ctypes import POINTER, cast
        from pycaw.constants import CLSID_MMDeviceEnumerator
        from pycaw.pycaw import IAudioEndpointVolume, IMMDeviceEnumerator
        enum = CoCreateInstance(CLSID_MMDeviceEnumerator, IMMDeviceEnumerator, CLSCTX_ALL)
        return cast(enum.GetDevice(dev_id).Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None),
                    POINTER(IAudioEndpointVolume))

    def _policy_default(self, dev_id: str) -> None:
        import winsys
        winsys.set_default_output(dev_id)

    # -- the backend interface ---------------------------------------------
    def outputs(self) -> list[dict]:
        try:
            return self._pycaw_devices()
        except ImportError:
            pass  # pycaw is not installed: AudioDeviceCmdlets (PowerShell) lists them, without volumes
        raw = self._ps("Get-AudioDevice -List | Where-Object { $_.Type -eq 'Playback' } | "
                       "Select-Object ID,Name,Default | ConvertTo-Json -Compress")
        data = json.loads(raw) if raw else []
        if isinstance(data, dict):
            data = [data]
        return [_device(d["ID"], d["Name"], default=bool(d.get("Default")), kind=kind_of(d["Name"])) for d in data]

    def set_default(self, dev_id: str) -> None:
        try:
            self._policy_default(dev_id)
        except Exception:  # noqa: BLE001  (a COMError is none of the usual types)
            safe = dev_id.replace("'", "''")
            self._ps(f"Set-AudioDevice -ID '{safe}' | Out-Null")

    def set_volume(self, dev_id: str, pct: int) -> None:
        try:
            ep = self._pycaw_endpoint(dev_id)
        except ImportError as e:
            raise AudioError("volume per device needs pycaw (pip install pycaw)") from e
        ep.SetMasterVolumeLevelScalar(pct / 100, None)
        if pct > 0 and ep.GetMute():
            ep.SetMute(0, None)

    def set_mute(self, dev_id: str, state: bool | None) -> None:
        try:
            ep = self._pycaw_endpoint(dev_id)
        except ImportError as e:
            raise AudioError("muting a device needs pycaw (pip install pycaw)") from e
        ep.SetMute(int((not ep.GetMute()) if state is None else state), None)

    def streams(self) -> list[dict]:
        return []

    def move_stream(self, stream_id: str, dev_id: str) -> None:
        raise AudioError("Windows has no way to move one app's sound")

    def open_app_mixer(self) -> None:
        os.startfile("ms-settings:apps-volume")  # noqa: S606

    def bluetooth(self) -> list[dict]:
        import winsys
        return [{"id": n, "name": n, "connected": None, "icon": ""} for n in winsys.bt_devices()]

    def bluetooth_set(self, dev: dict, on: bool) -> str | None:
        os.startfile("ms-settings:bluetooth")  # noqa: S606
        return (f"Opened Bluetooth settings (Windows can't connect a paired device from a command): press "
                f"{'Connect' if on else 'Disconnect'} on {dev['name']}")


# ================================================================ macOS

class MacBackend:
    name = "macos"
    per_app = False

    @staticmethod
    def usable() -> bool:
        return MAC

    def outputs(self) -> list[dict]:
        if not have("SwitchAudioSource"):
            raise AudioError("switching outputs on macOS needs SwitchAudioSource (brew install switchaudio-osx)")
        cur = run(["SwitchAudioSource", "-c", "-t", "output"]).strip()
        names = [n.strip() for n in run(["SwitchAudioSource", "-a", "-t", "output"]).splitlines() if n.strip()]
        out = [_device(n, n, default=n == cur, kind=kind_of(n)) for n in names]
        for d in out:
            if d["default"]:
                d["volume"] = _pct(run(["osascript", "-e", "output volume of (get volume settings)"]).strip())
        return out

    def set_default(self, dev_id: str) -> None:
        run(["SwitchAudioSource", "-s", dev_id, "-t", "output"])

    def set_volume(self, dev_id: str, pct: int) -> None:
        if not next((d for d in self.outputs() if d["id"] == dev_id and d["default"]), None):
            raise AudioError("macOS can only change the volume of the output that is in use: switch to it first")
        run(["osascript", "-e", f"set volume output volume {pct}"])

    def set_mute(self, dev_id: str, state: bool | None) -> None:
        raise AudioError("muting one device is not supported on macOS")

    def streams(self) -> list[dict]:
        raise AudioError("moving one app's sound is not supported on macOS")

    move_stream = streams  # type: ignore[assignment]

    def bluetooth(self) -> list[dict]:
        if not have("blueutil"):
            raise AudioError("Bluetooth control on macOS needs blueutil (brew install blueutil)")
        data = json.loads(run(["blueutil", "--paired", "--format", "json"]) or "[]")
        return [{"id": d["address"], "name": d.get("name", d["address"]), "connected": bool(d.get("connected")),
                 "icon": ""} for d in data]

    def bluetooth_set(self, dev: dict, on: bool) -> None:
        run(["blueutil", "--connect" if on else "--disconnect", dev["id"]], timeout=15)


class NoBackend:
    name = "none"
    per_app = False

    def _no(self, *a, **k):
        raise AudioError("no audio control found here (install pipewire-pulse / pulseaudio-utils, or wireplumber)")

    outputs = set_default = set_volume = set_mute = streams = move_stream = bluetooth = bluetooth_set = _no


_BACKEND = None


def backend():
    """The backend for this machine, chosen once. Tests set `audio_devices._BACKEND` to a fake."""
    global _BACKEND
    if _BACKEND is None:
        for cls in ((WindowsBackend,) if WIN else (MacBackend,) if MAC else (PactlBackend, WpctlBackend)):
            if cls.usable():
                _BACKEND = cls()
                break
        else:
            _BACKEND = NoBackend()
    return _BACKEND


# ================================================================ finding the device the user means

HEADSETS = ("headphone", "headset", "buds", "airpods", "arctis", "steelseries", "hyperx", "razer", "corsair", "astro",
            "jabra", "sennheiser", "bose", "beats", "wh-", "wf-", "nova", "cloud", "logitech g", "pro x", "earbud")
WORDS: dict[str, tuple[str, ...]] = {
    "headphones": HEADSETS, "headphone": HEADSETS, "headset": HEADSETS, "earbuds": HEADSETS, "earphones": HEADSETS,
    "earbud": HEADSETS, "airpods": ("airpods",), "buds": ("buds",),
    "speakers": ("speaker", "analog", "line out", "soundbar", "ht-", "sonos", "edifier", "creative", "built-in", "internal"),
    "speaker": ("speaker", "analog", "line out", "soundbar", "ht-", "sonos", "edifier", "creative", "boom", "soundlink"),
    "soundbar": ("soundbar", "ht-", "sonos", "bar"), "tv": ("hdmi", "tv", "displayport"),
    "hdmi": ("hdmi", "displayport"), "monitor": ("hdmi", "displayport", "monitor"), "bluetooth": ("bluetooth",),
    "usb": ("usb",),
}
KIND_OF_WORD = {"headphones": ("headphones", "bluetooth"), "headphone": ("headphones", "bluetooth"),
                "headset": ("headphones", "bluetooth"), "earbuds": ("headphones", "bluetooth"),
                "earphones": ("headphones", "bluetooth"), "earbud": ("headphones", "bluetooth"),
                "airpods": ("bluetooth",), "buds": ("bluetooth",),
                "speakers": ("speaker",), "speaker": ("speaker", "bluetooth"), "soundbar": ("hdmi", "bluetooth", "speaker"),
                "tv": ("hdmi",), "hdmi": ("hdmi",), "monitor": ("hdmi",), "bluetooth": ("bluetooth",), "usb": ("usb",)}
DEVICE_WORD = re.compile(r"\b(?:" + "|".join(sorted(WORDS, key=len, reverse=True)) + r")\b", re.I)


def clean(q: str) -> str:
    q = re.sub(r"\b(?:my|the|a|an|to|on|output|device|sound|audio)\b", " ", q.lower())
    return re.sub(r"\s+", " ", q).strip()


def _alias_path() -> str:
    return os.path.join(CONFIG_DIR, ALIAS_FILE)


def _read_aliases() -> dict:
    try:
        with open(_alias_path(), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


_LOCK = threading.Lock()


def remember_alias(word: str, name: str) -> None:
    """Remember that the user's word (e.g. 'headphones') means this device name. Best effort: never raises."""
    word = clean(word)
    if not word or not name:
        return
    with _LOCK:
        data = _read_aliases()
        if data.get("aliases", {}).get(word) == name:
            return
        data.setdefault("aliases", {})[word] = name
        try:
            os.makedirs(CONFIG_DIR, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=CONFIG_DIR, prefix=".audio-")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=1)
            if not WIN:
                os.chmod(tmp, 0o600)
            os.replace(tmp, _alias_path())
        except OSError:
            pass


def _score(d: dict, q: str, words: tuple[str, ...], kinds: tuple[str, ...]) -> int:
    n = d["name"].lower()
    if q and n == q:
        return 100
    s = 0
    if q and q in n:
        s += 60
    if q and all(t in n for t in q.split()):
        s += 40
    if any(w in n for w in words):
        s += 20
    if d.get("kind") in kinds:
        s += 15
    return s


def find_device(devices: list[dict], query: str) -> dict:
    """The device the user's words point at. Order: a remembered meaning, an exact or partial name, then the group a word
    like 'headphones' stands for. Several equally good matches raise an AudioError that lists them."""
    q = clean(query)
    if not q:
        raise AudioError("which device?")
    if not devices:
        raise AudioError("no audio output found")
    learned = _read_aliases().get("aliases", {}).get(q)
    if learned:
        hit = next((d for d in devices if d["name"] == learned), None)
        if hit:
            return hit
    first = q.split()[0]
    words = WORDS.get(q, WORDS.get(first, ()) if len(q.split()) == 1 else ())
    kinds = KIND_OF_WORD.get(q, ())
    scored = sorted(((_score(d, q, words, kinds), i, d) for i, d in enumerate(devices)), key=lambda x: (-x[0], x[1]))
    best = scored[0][0]
    if best < 15:
        raise AudioError(f"no audio output like '{query.strip()}' (have: {', '.join(d['name'] for d in devices)})")
    top = [d for s, _, d in scored if s == best]
    if len(top) > 1:
        # a group word with several members: the one in use wins, then a lone Bluetooth device, otherwise ask
        pick = next((d for d in top if d["default"]), None)
        if not pick:
            bts = [d for d in top if d["kind"] == "bluetooth"]
            pick = bts[0] if len(bts) == 1 else None
        if not pick:
            raise AudioError(f"more than one output matches '{query.strip()}': " + ", ".join(d["name"] for d in top)
                             + ". Say which one")
        top = [pick]
    return top[0]


def find_bluetooth(devs: list[dict], query: str) -> dict:
    q = clean(query)
    aliases = {"headphones": ("headphone", "buds", "airpods", "wh-", "wf-", "headset", "earbuds", "jbl", "sony", "bose", "audio"),
               "earbuds": ("buds", "airpods", "wf-", "earbuds"), "speaker": ("speaker", "jbl", "soundlink", "boom"),
               "mouse": ("mouse", "mx"), "keyboard": ("keyboard", "keys"),
               "soundbar": ("soundbar", "ht-", "sonos", "bar"), "controller": ("controller", "dualsense", "xbox", "gamepad", "pad"),
               "phone": ("iphone", "phone", "galaxy", "pixel")}
    keys = aliases.get(q, aliases.get(q.rstrip("s"), ())) + (q,)
    icons = {"headphones": ("audio-headphones", "audio-headset"), "headset": ("audio-headset", "audio-headphones"),
             "speaker": ("audio-speakers",), "mouse": ("input-mouse",), "keyboard": ("input-keyboard",),
             "controller": ("input-gaming",)}
    icon_keys = icons.get(q, icons.get(q.rstrip("s"), ()))
    hits = [d for d in devs if q and d["name"].lower() == q]
    hits = hits or [d for d in devs if any(k in d["name"].lower() for k in keys if k)]
    hits = hits or [d for d in devs if d.get("icon") in icon_keys]
    if not hits:
        known = ", ".join(d["name"] for d in devs[:6]) or "none"
        raise AudioError(f"no paired Bluetooth device like '{query.strip()}' (paired: {known})")
    if len(hits) > 1 and icon_keys:
        hits = [d for d in hits if d.get("icon") in icon_keys] or hits  # "headphones" should not pick the speaker
    if len(hits) > 1:
        # a connected one when switching off, a disconnected one when switching on is decided by the caller; ask if unsure
        raise AudioError(f"more than one Bluetooth device matches '{query.strip()}': " + ", ".join(d["name"] for d in hits))
    return hits[0]


# ================================================================ what the commands do

def list_outputs() -> list[dict]:
    return backend().outputs()


def switch_default(query: str) -> str:
    b = backend()
    dev = find_device(b.outputs(), query)
    b.set_default(dev["id"])
    return f"Audio → {dev['name']}"


def route_app(app: str, query: str) -> str:
    """Send one app's sound to a device ("play Spotify on my headphones")."""
    b = backend()
    devices = b.outputs()
    dev = find_device(devices, query)
    if not b.per_app:
        if isinstance(b, WindowsBackend):
            b.open_app_mixer()
            return f"Windows can't be told per app from here. Opened the volume mixer: pick {dev['name']} for {app.strip()}"
        raise AudioError(f"can't move one app's sound with {b.name}")
    want = re.sub(r"[^a-z0-9]", "", app.lower())
    streams = [s for s in b.streams() if want and want in re.sub(r"[^a-z0-9]", "", (s["app"] + s["binary"]).lower())]
    if not streams:
        raise AudioError(f"{app.strip()} isn't playing sound right now")
    for s in streams:
        b.move_stream(s["id"], dev["id"])
    return f"{streams[0]['app'] or app.strip()} → {dev['name']}"


def set_device_volume(query: str, pct: float) -> str:
    b = backend()
    dev = find_device(b.outputs(), query)
    pct = max(0, min(100, round(pct)))
    b.set_volume(dev["id"], pct)
    return f"{dev['name']} volume {pct}%"


def nudge_device_volume(query: str, delta: int) -> str:
    b = backend()
    dev = find_device(b.outputs(), query)
    cur = dev.get("volume")
    if cur is None:
        raise AudioError(f"can't read the volume of {dev['name']}")
    pct = max(0, min(100, cur + delta))
    b.set_volume(dev["id"], pct)
    return f"{dev['name']} volume {pct}%"


def mute_device(query: str, state: bool | None) -> str:
    b = backend()
    dev = find_device(b.outputs(), query)
    b.set_mute(dev["id"], state)
    return f"{dev['name']} {'muted' if state else 'unmuted' if state is False else 'mute toggled'}"


def bluetooth_device(query: str, on: bool) -> str:
    b = backend()
    dev = find_bluetooth(b.bluetooth(), query)
    if dev.get("connected") is on:
        return f"{dev['name']} is already {'connected' if on else 'disconnected'}"
    note = b.bluetooth_set(dev, on)
    return note or f"{'Connected' if on else 'Disconnected'} {dev['name']}"


# ================================================================ the card

def card(focus: str = "") -> dict:
    """{say, card}: the outputs with volumes and the paired Bluetooth devices. Parts the OS can't give are left out."""
    b = backend()
    outs = b.outputs()
    try:
        bt = b.bluetooth()
    except (AudioError, json.JSONDecodeError, OSError):
        bt = []
    default = next((d for d in outs if d["default"]), None)
    say = f"Playing on {default['name']}" if default else "No default output"
    if len(outs) > 1:
        say += f", {len(outs) - 1} other{'s' if len(outs) > 2 else ''}"
    return {"say": say, "card": {"type": "audio", "title": "Audio output", "focus": focus, "outputs": outs,
                                 "bluetooth": [{"id": d["id"], "name": d["name"], "connected": d.get("connected")}
                                               for d in bt][:8],
                                 "per_app": bool(getattr(b, "per_app", False))}}


def card_action(what: str, arg, emit) -> None:
    """Buttons on the audio card. arg is {id} or {id, delta}; the card is sent again afterwards with the new state."""
    arg = arg if isinstance(arg, dict) else {}
    b = backend()
    try:
        if what == "audio_default":
            b.set_default(str(arg["id"]))
        elif what == "audio_volume":
            dev = next((d for d in b.outputs() if d["id"] == str(arg["id"])), None)
            if dev and dev.get("volume") is not None:
                b.set_volume(dev["id"], max(0, min(100, dev["volume"] + int(arg.get("delta", 0)))))
        elif what == "audio_mute":
            b.set_mute(str(arg["id"]), None)
        elif what == "audio_bt":
            dev = next((d for d in b.bluetooth() if d["id"] == str(arg["id"])), None)
            if dev:
                note = b.bluetooth_set(dev, not dev.get("connected"))
                if note:
                    emit("say", note)
        else:
            return
    except (AudioError, KeyError, ValueError) as e:
        emit("say", str(e))
    try:
        c = card()["card"]
        c["quiet"] = True
        emit("card", c)
    except AudioError as e:
        emit("say", str(e))


# ================================================================ settings page (Settings > Audio)

def settings_outputs() -> list[dict]:
    """The outputs as Settings > Audio shows them: volume 0..1, bt flag."""
    return [{"id": d["id"], "name": d["name"], "default": bool(d["default"]), "bt": d.get("kind") == "bluetooth",
             "volume": (d["volume"] / 100.0) if d.get("volume") is not None else 0.5}
            for d in backend().outputs()]


def settings_command(o: dict, emit) -> None:
    """{"cmd":"audio","op":"list"|"default"|"volume","id":..,"volume":0..1} -> emit("audio_outputs", {outputs[, error]}).
    Every op answers with the fresh list, so the page shows what the system now says."""
    err = ""
    try:
        b = backend()
        op = str(o.get("op") or "list")
        if op == "default":
            b.set_default(str(o["id"]))
        elif op == "volume":
            b.set_volume(str(o["id"]), max(0, min(100, round(float(o["volume"]) * 100))))
    except (AudioError, KeyError, ValueError, TypeError) as e:
        err = "Couldn't change the audio output: " + str(e)
    try:
        emit("audio_outputs", {"outputs": settings_outputs(), "error": err})
    except (AudioError, json.JSONDecodeError, OSError) as e:
        emit("audio_outputs", {"outputs": [], "error": err or "Couldn't list the audio outputs: " + str(e)})
