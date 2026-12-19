"""Which microphone Nimbus listens to: follow the system default or pin one device, and notice hot-plug changes.

Pure logic plus small OS adapters (PulseAudio/PipeWire via pactl on Linux, sounddevice on Windows and macOS). Nothing
here opens a microphone. A device is {"id": str, "name": str}; the id is what we hand to parec (Linux, the source name)
or sounddevice (Windows/macOS, the device name, which survives index reshuffles when a headset connects).

The choice is stored in <config dir>/voice_mic.json as {"mode": "follow"|"pin", "device": id}. It holds no secrets but
is written chmod 600 like the rest of the config.
"""
import json, os, subprocess, sys

WIN = sys.platform == "win32"
MAC = sys.platform == "darwin"


def config_dir():
    if WIN:
        return os.path.join(os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Roaming"), "nimbus")
    if MAC:
        return os.path.join(os.path.expanduser("~"), "Library", "Application Support", "nimbus")
    return os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(os.path.expanduser("~"), ".config")), "nimbus")


CONFIG_PATH = lambda: os.path.join(config_dir(), "voice_mic.json")  # noqa: E731  (looked up late so tests can patch)


# ---------------------------------------------------------------- config
def load_config(path=None):
    path = path or CONFIG_PATH()
    cfg = {"mode": "follow", "device": ""}
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            if raw.get("mode") == "pin" and isinstance(raw.get("device"), str) and raw["device"]:
                cfg = {"mode": "pin", "device": raw["device"]}
    except (OSError, ValueError):
        pass
    env = os.environ.get("NIMBUS_MIC")  # the old way to pin one; still wins
    if env:
        cfg = {"mode": "pin", "device": env}
    return cfg


def save_config(cfg, path=None):
    path = path or CONFIG_PATH()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    data = {"mode": "pin" if cfg.get("mode") == "pin" and cfg.get("device") else "follow", "device": cfg.get("device") or ""}
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f)
    try:
        os.chmod(tmp, 0o600)  # a no-op on Windows, where the user profile is already private
    except OSError:
        pass
    os.replace(tmp, path)
    return data


# ---------------------------------------------------------------- adapters: (devices, default_id)
def _run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=5, check=True, encoding="utf-8").stdout


def list_pulse(run=_run):
    """Real inputs on PulseAudio/PipeWire (monitors of outputs are not microphones)."""
    devices = []
    try:
        for s in json.loads(run(["pactl", "--format=json", "list", "sources"])):
            name = s.get("name", "")
            if name and not name.endswith(".monitor") and s.get("monitor_source", "") in ("", None):
                devices.append({"id": name, "name": s.get("description") or name})
    except (ValueError, TypeError, OSError, subprocess.SubprocessError):
        try:  # an older pactl without --format=json
            for line in run(["pactl", "list", "short", "sources"]).splitlines():
                parts = line.split("\t")
                if len(parts) > 1 and not parts[1].endswith(".monitor"):
                    devices.append({"id": parts[1], "name": parts[1]})
        except (OSError, subprocess.SubprocessError):
            return [], ""
    try:
        default = run(["pactl", "get-default-source"]).strip()
    except (OSError, subprocess.SubprocessError):
        default = ""
    return devices, default


def list_sounddevice(sd=None, reinit=False):
    """Inputs through sounddevice (Windows, macOS). Only the default host API: Windows lists every device once per API.
    reinit refreshes PortAudio's cached list, but that closes every open stream: only use it with nothing recording."""
    if sd is None:
        import sounddevice as sd
    if reinit:
        try:
            sd._terminate()
            sd._initialize()
        except Exception:  # noqa: BLE001
            pass
    devices, seen = [], set()
    try:
        api = sd.default.hostapi
        for d in sd.query_devices():
            if d.get("max_input_channels", 0) > 0 and d.get("hostapi", api) == api and d["name"] not in seen:
                seen.add(d["name"])
                devices.append({"id": d["name"], "name": d["name"]})
        default = ""
        idx = sd.default.device[0] if isinstance(sd.default.device, (list, tuple)) else sd.default.device
        if idx is not None and idx >= 0:
            default = sd.query_devices(idx)["name"]
        if not default:
            default = sd.query_devices(kind="input")["name"]
    except Exception:  # noqa: BLE001  (no input device at all raises)
        default = ""
    return devices, default


_SD_SCRIPT = ("import json, sys; sys.path.insert(0, sys.argv[1]); import mic_routing; "
              "print(json.dumps(mic_routing.list_sounddevice()))")


def list_sounddevice_isolated(run=None):
    """PortAudio only sees a headset plugged in later after a re-init, and a re-init kills the stream that is
    recording. So ask a short-lived child process, whose PortAudio starts fresh, and leave ours alone."""
    try:
        cmd = [sys.executable, "-I", "-c", _SD_SCRIPT, os.path.dirname(os.path.abspath(__file__))]
        if run is None:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=10, check=True,
                                 creationflags=0x08000000 if WIN else 0, encoding="utf-8").stdout  # CREATE_NO_WINDOW
        else:
            out = run(cmd)
        devices, default = json.loads(out.strip().splitlines()[-1])
        return [{"id": str(d["id"]), "name": str(d["name"])} for d in devices], str(default or "")
    except Exception:  # noqa: BLE001  (no python to spawn, sounddevice missing there, junk output)
        return list_sounddevice()


def list_devices():
    """(devices, default_id) for this OS. Empty list when nothing can be asked (e.g. no pactl)."""
    try:
        return list_sounddevice_isolated() if (WIN or MAC) else list_pulse()
    except Exception:  # noqa: BLE001
        return [], ""


# ---------------------------------------------------------------- choice
def resolve(devices, default_id, cfg):
    """Pick the device to record from. Returns (device_id or None, status) where status is
    follow | pinned | pinned_missing (pinned one is gone, using the default meanwhile) | none (no microphone)."""
    ids = [d["id"] for d in devices]
    fallback = default_id if default_id in ids else (ids[0] if ids else None)
    if cfg.get("mode") == "pin" and cfg.get("device"):
        if cfg["device"] in ids:
            return cfg["device"], "pinned"
        return fallback, ("pinned_missing" if fallback else "none")
    return fallback, ("follow" if fallback else "none")


def label(devices, device_id):
    for d in devices:
        if d["id"] == device_id:
            return d["name"]
    return device_id or ""


class MicMonitor:
    """Call poll() every couple of seconds. It returns events, and `target` is the device to record from now.

    Event kinds: changed (target moved: new default or pinned device returned; restart the stream), lost (the pinned
    microphone vanished), restored (it came back), none (no microphone at all), available (one came back after none).
    Each event is {"kind", "device", "name", "message"}."""

    def __init__(self, get_devices=list_devices, get_config=load_config):
        self.get_devices, self.get_config = get_devices, get_config
        self.target, self.status, self.devices, self.default = None, "", [], ""
        self._started = False

    def poll(self):
        devices, default = self.get_devices()
        cfg = self.get_config()
        target, status = resolve(devices, default, cfg)
        old_target, old_status = self.target, self.status
        self.devices, self.default, self.target, self.status = devices, default, target, status
        events = []
        if not self._started:  # first look: report only a problem, not a change
            self._started = True
            if status == "pinned_missing":
                events.append(self._ev("lost", cfg["device"], f"Your pinned microphone is not connected. Using {label(devices, target)}."))
            elif status == "none":
                events.append(self._ev("none", "", "No microphone found."))
            return events
        if status == "pinned_missing" and old_status != "pinned_missing":
            msg = f"Microphone {cfg['device']} disconnected." + (f" Using {label(devices, target)}." if target else " No microphone left.")
            events.append(self._ev("lost", cfg["device"], msg))
        elif old_status == "pinned_missing" and status == "pinned":
            events.append(self._ev("restored", target, f"Microphone {label(devices, target)} is back."))
        if status == "none" and old_status != "none":
            events.append(self._ev("none", "", "No microphone found."))
        elif old_status == "none" and target:
            events.append(self._ev("available", target, f"Microphone {label(devices, target)} connected."))
        if target != old_target and target:
            if not events:
                what = "Switched to" if status == "follow" else "Using"
                events.append(self._ev("changed", target, f"{what} microphone {label(devices, target)}."))
            else:
                events.append(self._ev("changed", target, ""))
        return events

    @staticmethod
    def _ev(kind, device, message):
        return {"kind": kind, "device": device, "name": device, "message": message}

    def snapshot(self, cfg=None):
        cfg = cfg or self.get_config()
        return {"mode": cfg["mode"], "pinned": cfg["device"], "status": self.status, "selected": self.target,
                "default": self.default,
                "devices": [{"id": d["id"], "name": d["name"], "default": d["id"] == self.default,
                             "selected": d["id"] == self.target} for d in self.devices]}


def notify(title, body="", run=subprocess.Popen):
    """Desktop notification where there is a plain tool for it; the bar also shows the message, so silence is fine."""
    try:
        if sys.platform.startswith("linux"):
            run(["notify-send", "-a", "Nimbus", title, body], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif MAC:
            run(["osascript", "-e", f'display notification {json.dumps(body)} with title {json.dumps(title)}'],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass
