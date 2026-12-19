"""Microphone setup for Nimbus: list input devices, remember the chosen one, measure the room, suggest a gain.

Pure helpers plus two small OS adapters (PipeWire/PulseAudio on Linux, sounddevice/WASAPI on Windows), so the
setup card, the listener and the tests all share one place. Nothing here opens a microphone by itself except
`capture`, which the listener calls on request. The saved choice lives in mic.json in the Nimbus config folder.
"""
import json
import os
import shutil
import subprocess
import sys

WIN = sys.platform == "win32"
RATE = 16000
TARGET_RMS = 0.08        # about -22 dBFS: a comfortable speech level for the wake word and for Whisper
MIN_GAIN, MAX_GAIN = 0.5, 8.0
DEFAULTS = {"device": "", "gain": 1.0, "floor": 0.0}


# ---------------------------------------------------------------- config
def config_dir():
    if WIN:
        return os.path.join(os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Roaming"), "nimbus")
    return os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "nimbus")


def config_path():
    return os.path.join(config_dir(), "mic.json")


def _clean(cfg):
    out = dict(DEFAULTS)
    try:
        out["device"] = str(cfg.get("device") or "")
        out["gain"] = max(MIN_GAIN, min(MAX_GAIN, float(cfg.get("gain", 1.0))))
        out["floor"] = max(0.0, min(1.0, float(cfg.get("floor", 0.0))))
    except (TypeError, ValueError, AttributeError):
        return dict(DEFAULTS)
    return out


def load(path=None):
    try:
        with open(path or config_path(), encoding="utf-8") as f:
            return _clean(json.load(f))
    except (OSError, ValueError):
        return dict(DEFAULTS)


def save(cfg, path=None):
    """Write the settings (device, gain, noise floor); private to the user. Returns the cleaned settings."""
    path = path or config_path()
    cfg = _clean(cfg)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=1)
    if not WIN:
        os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    return cfg


def update(path=None, **changes):
    cfg = load(path)
    cfg.update({k: v for k, v in changes.items() if k in DEFAULTS})
    return save(cfg, path)


def configured_device(path=None):
    """The device to record from: NIMBUS_MIC wins (as before), then the saved choice, else '' (the system default)."""
    return os.environ.get("NIMBUS_MIC") or load(path)["device"]


# ---------------------------------------------------------------- device lists
def parse_pactl_sources(text, default=""):
    """`pactl --format=json list sources` -> [{id, name, default}], skipping monitors of outputs."""
    try:
        items = json.loads(text)
    except ValueError:
        return []
    out = []
    for s in items if isinstance(items, list) else []:
        name = s.get("name", "")
        if not name or name.endswith(".monitor") or s.get("monitor_of_sink"):
            continue
        props = s.get("properties") or {}
        label = s.get("description") or props.get("device.description") or name
        out.append({"id": name, "name": label, "default": name == default})
    return out


def parse_pw_dump(text, default=""):
    """pw-dump JSON -> input devices (Audio/Source nodes), for systems whose pactl cannot print JSON."""
    try:
        items = json.loads(text)
    except ValueError:
        return []
    out = []
    for o in items if isinstance(items, list) else []:
        props = (o.get("info") or {}).get("props") or {}
        if props.get("media.class") != "Audio/Source":
            continue
        name = props.get("node.name", "")
        if not name:
            continue
        label = props.get("node.description") or props.get("node.nick") or name
        out.append({"id": name, "name": label, "default": name == default})
    return out


def _run(cmd, timeout=3):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, encoding="utf-8")
        return r.stdout if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def list_linux():
    default = _run(["pactl", "get-default-source"]).strip() if shutil.which("pactl") else ""
    devs = parse_pactl_sources(_run(["pactl", "--format=json", "list", "sources"]), default) if shutil.which("pactl") else []
    if not devs and shutil.which("pw-dump"):
        devs = parse_pw_dump(_run(["pw-dump"], 5), default)
    return devs


# MME first: it resamples, so the 16 kHz mono stream always opens. WASAPI shared mode refuses a rate that is not the
# device's mix format, and WDM-KS wants exclusive access.
_SD_RANK = {"mme": 0, "windows directsound": 1, "windows wasapi": 2, "windows wdm-ks": 3}


def _sd_key(name):
    return name.strip()[:31].lower()  # MME truncates names to 31 characters; the same device in another API is longer


def parse_sd_devices(devices, hostapis, default_in=None):
    """sounddevice.query_devices()/query_hostapis() -> input devices, one per physical device, id = its name.
    The name, not the index: indices shift when a headset is plugged in, and a saved index would pick another mic."""
    best = {}
    for i, d in enumerate(devices):
        if d.get("max_input_channels", 0) < 1:
            continue
        api = hostapis[d.get("hostapi", 0)].get("name", "") if 0 <= d.get("hostapi", 0) < len(hostapis) else ""
        name = d.get("name", "").strip()
        r = _SD_RANK.get(api.lower(), 9)
        if _sd_key(name) not in best or r < best[_sd_key(name)][0]:
            best[_sd_key(name)] = (r, i, name)
    out = [{"id": n, "name": n, "default": False} for _, i, n in sorted(best.values(), key=lambda t: t[1])]
    if default_in is not None and 0 <= default_in < len(devices):
        dkey = _sd_key(devices[default_in].get("name", ""))
        for o in out:
            if _sd_key(o["name"]) == dkey:
                o["default"] = True
                break
    return out


def sd_index(device, devices, hostapis):
    """A saved device name -> the sounddevice index to open (best host API); None when it is not plugged in."""
    best = None
    for i, d in enumerate(devices):
        if d.get("max_input_channels", 0) < 1 or _sd_key(d.get("name", "")) != _sd_key(device):
            continue
        api = hostapis[d.get("hostapi", 0)].get("name", "") if 0 <= d.get("hostapi", 0) < len(hostapis) else ""
        r = _SD_RANK.get(api.lower(), 9)
        if best is None or r < best[0]:
            best = (r, i)
    return best[1] if best else None


def list_windows():
    try:
        import sounddevice as sd
        return parse_sd_devices(list(sd.query_devices()), list(sd.query_hostapis()), sd.default.device[0])
    except Exception:  # noqa: BLE001  (no sounddevice, no audio service)
        return []


def list_devices():
    """Input devices, best effort: [] when the OS lists none (macOS or no audio service: the default mic is used)."""
    try:
        return list_windows() if WIN else list_linux() if sys.platform.startswith("linux") else []
    except Exception:  # noqa: BLE001
        return []


# ---------------------------------------------------------------- levels
def rms_of(samples):
    n = len(samples)
    return (sum(float(x) * float(x) for x in samples) / n) ** 0.5 if n else 0.0


def to_db(rms):
    import math
    return round(20 * math.log10(max(rms, 1e-5)), 1)


def percentile(vals, p):
    v = sorted(vals)
    return v[min(len(v) - 1, int(len(v) * p))] if v else 0.0


def floor_report(frame_rms):
    """Noise floor from frames of a quiet room: a high percentile, so a cough does not hide a hum."""
    floor = percentile(frame_rms, 0.9)
    db = to_db(floor)
    quality = "quiet" if db < -55 else "fine" if db < -45 else "noisy" if db < -35 else "very noisy"
    return {"floor": round(floor, 5), "db": db, "quality": quality}


def speech_report(frame_rms, floor=0.0):
    """Speech level from frames while talking: the louder frames, which are the words rather than the gaps."""
    loud = [r for r in frame_rms if r > max(floor * 2.5, 0.004)]
    level = percentile(loud, 0.5) if len(loud) >= 5 else 0.0
    peak = max(frame_rms) if frame_rms else 0.0
    return {"level": round(level, 5), "db": to_db(level), "peak": round(peak, 4), "heard": len(loud) >= 5}


def suggest_gain(speech, floor=0.0):
    """Gain to bring speech to TARGET_RMS without clipping or lifting the noise too far. Returns (gain, advice)."""
    if not speech.get("heard"):
        return 1.0, "I could not hear you. Check the right microphone is chosen, then speak normally."
    gain = TARGET_RMS / max(speech["level"], 1e-4)
    if speech.get("peak", 0) * gain > 0.95:  # a boost that would clip the loudest syllable
        gain = 0.95 / speech["peak"]
    gain = round(max(MIN_GAIN, min(MAX_GAIN, gain)), 2)
    snr = speech["level"] * gain / max(floor * gain, 1e-5) if floor else 99
    if floor and snr < 6:
        advice = "The room is loud compared with your voice. Move closer to the mic or pick a closer one."
    elif gain >= 1.15:
        advice = f"Your voice is quiet. A boost of {gain:g}x will help."
    elif gain <= 0.85:
        advice = f"Your voice is hot. Lowering to {gain:g}x avoids distortion."
    else:
        advice = "Levels look good as they are."
    return gain, advice


def apply_gain(pcm, gain):
    """s16le bytes -> s16le bytes scaled by gain, clipped. gain == 1 returns the input untouched."""
    if abs(gain - 1.0) < 0.01 or not pcm:
        return pcm
    import numpy as np
    a = np.frombuffer(pcm[: len(pcm) // 2 * 2], np.int16).astype(np.float32) * gain
    return np.clip(a, -32768, 32767).astype(np.int16).tobytes()


def frame_levels(pcm, frame=RATE // 20):
    """s16le bytes -> rms (0..1) of each 50 ms frame."""
    import numpy as np
    a = np.frombuffer(pcm[: len(pcm) // 2 * 2], np.int16).astype(np.float32) / 32768
    return [float(np.sqrt(np.mean(a[i:i + frame] ** 2))) for i in range(0, a.size - frame + 1, frame)]


def parec_cmd(device, latency_ms):
    cmd = ["parec", "--raw", "--format=s16le", f"--rate={RATE}", "--channels=1", f"--latency-msec={latency_ms}"]
    if device:
        cmd.append(f"--device={device}")
    return cmd


def device_info(devices, selected, cfg):
    return {"kind": "devices", "devices": devices, "selected": selected, "gain": cfg["gain"], "floor": cfg["floor"]}


class GainProc:
    """Wraps a recorder (parec Popen or the Windows SDProc): same stdout.read/terminate/wait, samples scaled by gain."""

    def __init__(self, proc, gain):
        self.proc, self.gain, self.stdout = proc, gain, self

    def read(self, n=-1):
        return apply_gain(self.proc.stdout.read(n), self.gain)

    def terminate(self):
        self.proc.terminate()

    def wait(self, *a):
        return self.proc.wait(*a)
