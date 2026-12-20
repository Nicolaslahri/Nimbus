"""Onboarding part 4: microphone list, selection, live level meter, and the voice-engine status check.

Commands (daemon payload in, events out through daemon.emit):
  mic_list {probe?}   -> mic_devices {devices[{id,name,default}], selected, permission, os, code?, detail?}
                         and perm {id:"mic", status, how, os}. probe=true is the "Allow microphone" press: on Windows
                         it opens the input briefly (what triggers the OS path), on Linux it re-reads the sources.
  mic_select {id}     -> saved as config.json "mic", sent to the running voice process, mic_devices re-emitted
  mic_meter {on}      -> mic_meter {on} ack, and the meter switched on or off in the voice process
  mic_open_settings   -> mic_settings {opened, kind, target}   (ms-settings:privacy-microphone, or a sound panel)

The daemon does not own the voice process (the bar does), so commands for it go out as the event
  voice_cmd {line}    where `line` is one JSON line for voice/listen.py's stdin, e.g. {"cmd":"meter","on":true}
and the host writes it to the voice child (bar.py voiceSend / shell.qml voice process). Voice-process lines come back
as {"ev":"level"}, {"ev":"voice_status"} and {"ev":"mic_error"}.

CHECKS: `mic` (permission and device) and `voice_engine` (phase, device, model size) for the setup report.
Failures carry a code from nimbus_onboarding.errors: mic_denied, mic_none, mic_busy, voice_engine_failed,
model_download_failed, no_gpu_cpu_fallback. Nothing here logs or sends a secret; there is none to handle.
"""
from __future__ import annotations

import glob
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time

WIN = sys.platform == "win32"
OS = "windows" if WIN else "linux"

_SYNC = False  # tests flip this so handlers finish before they return
_lock = threading.Lock()
_meter = {"on": False}

# Download sizes shown before the speech model is fetched (faster-whisper repos, rounded).
MODEL_MB = {"tiny": 75, "base": 145, "small": 484, "medium": 1530, "large-v3": 3090, "large-v3-turbo": 1620}


# ----------------------------------------------------------------- small seams (tests replace these)
def _run(*cmd: str, timeout: float = 1.5) -> tuple[int, str]:
    try:
        p = subprocess.run(list(cmd), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        return p.returncode, p.stdout
    except (OSError, subprocess.SubprocessError):
        return 127, ""


def _which(name: str):
    return shutil.which(name)


def _winreg():
    try:
        import winreg  # type: ignore
        return winreg
    except ImportError:
        return None


def _sounddevice():
    try:
        import sounddevice  # type: ignore
        return sounddevice
    except Exception:  # noqa: BLE001  (also OSError when PortAudio is missing)
        return None


def _ctranslate2():
    try:
        import ctranslate2  # type: ignore
        return ctranslate2
    except Exception:  # noqa: BLE001
        return None


def _open_uri(uri: str) -> bool:
    try:
        os.startfile(uri)  # type: ignore[attr-defined]  # Windows only
        return True
    except Exception:  # noqa: BLE001
        return False


def _spawn(*cmd: str) -> bool:
    try:
        subprocess.Popen(list(cmd), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return True
    except OSError:
        return False


def _config_path() -> str:
    if WIN:
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
    else:
        base = os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config"))
    return os.path.join(base, "nimbus", "config.json")


def _status_path() -> str:
    if WIN:
        base = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "nimbus")
    else:
        base = os.environ.get("XDG_CACHE_HOME", os.path.expanduser("~/.cache"))
    return os.path.join(base, "nimbus-voice-status.json")


def _hub() -> str:
    return os.environ.get("HF_HUB_CACHE") or os.path.join(
        os.environ.get("HF_HOME") or os.path.join(os.path.expanduser("~"), ".cache", "huggingface"), "hub")


def _pid_alive(pid) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    if WIN:
        return _win_pid_alive(pid)  # os.kill(pid, 0) would terminate the process on Windows
    return os.path.exists(f"/proc/{pid}")


def _win_pid_alive(pid: int) -> bool:
    """OpenProcess + GetExitCodeProcess: a status file left by a voice process that crashed or was killed while it said
    "loading" is not trusted (it used to be, so Setup > Microphone sat on "Loading the speech model" for good).
    Unknown (the call itself fails) counts as alive: the file is only ignored when the process is known to be gone."""
    try:
        import ctypes
        k = ctypes.windll.kernel32
        k.OpenProcess.restype = ctypes.c_void_p
        h = k.OpenProcess(0x1000, False, int(pid))   # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ctypes.get_last_error() == 5 or ctypes.GetLastError() == 5   # access denied: it exists
        try:
            code = ctypes.c_ulong(0)
            if not k.GetExitCodeProcess(ctypes.c_void_p(h), ctypes.byref(code)):
                return True
            return code.value == 259   # STILL_ACTIVE
        finally:
            k.CloseHandle(ctypes.c_void_p(h))
    except Exception:  # noqa: BLE001
        return True


# ----------------------------------------------------------------- errors
def _code(code: str, detail: str = "") -> str:
    try:
        from nimbus_onboarding.errors import classify
        return classify(detail or code, {"code": code})
    except Exception:  # noqa: BLE001
        return code


def _failure(code: str, detail: str = "") -> dict:
    try:
        from nimbus_onboarding.errors import describe
        d = describe(detail or code, {"code": code})
        return {"code": d["code"], "detail": d["detail"]}
    except Exception:  # noqa: BLE001
        return {"code": code, "detail": (detail or "")[:200]}


# ----------------------------------------------------------------- devices
def _devices_windows() -> list[dict]:
    sd = _sounddevice()
    if sd is None:
        return []
    try:
        devs = sd.query_devices()
        try:
            api = sd.query_hostapis(sd.default.hostapi)["name"]  # MME, WASAPI and DirectSound each list every mic
            apis = {i: h["name"] for i, h in enumerate(sd.query_hostapis())}
        except Exception:  # noqa: BLE001
            api, apis = None, {}
        try:
            default = sd.default.device[0]
        except Exception:  # noqa: BLE001
            default = None
        out = []
        for i, d in enumerate(devs):
            if int(d.get("max_input_channels", 0)) <= 0:
                continue
            if api and apis.get(d.get("hostapi")) not in (None, api):
                continue
            out.append({"id": str(i), "name": str(d.get("name", f"Input {i}")), "default": default == i})
        if out and not any(x["default"] for x in out):
            out[0]["default"] = True
        return out
    except Exception:  # noqa: BLE001
        return []


def _devices_linux() -> list[dict]:
    if not _which("pactl"):
        return []
    default = ""
    rc, txt = _run("pactl", "get-default-source")
    if rc == 0:
        default = txt.strip()
    out: list[dict] = []
    rc, txt = _run("pactl", "-f", "json", "list", "sources")
    if rc == 0 and txt.strip().startswith("["):
        try:
            for s in json.loads(txt):
                name = s.get("name", "")
                if not name or name.endswith(".monitor") or s.get("monitor_of_sink"):
                    continue
                out.append({"id": name, "name": s.get("description") or name, "default": name == default})
        except (ValueError, AttributeError):
            out = []
    if not out:
        rc, txt = _run("pactl", "list", "short", "sources")
        if rc == 0:
            for ln in txt.splitlines():
                cols = ln.split("\t")
                if len(cols) >= 2 and not cols[1].endswith(".monitor"):
                    out.append({"id": cols[1], "name": cols[1], "default": cols[1] == default})
    if out and not any(x["default"] for x in out):
        out[0]["default"] = True
    return out


def list_devices() -> list[dict]:
    return _devices_windows() if WIN else _devices_linux()


# ----------------------------------------------------------------- permission
def _consent(sub: str = "") -> str:
    """The Windows privacy value ("Allow" or "Deny") under ConsentStore\\microphone[\\NonPackaged], or "" when unset."""
    wr = _winreg()
    if wr is None:
        return ""
    path = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone" + (("\\" + sub) if sub else "")
    found = []
    for hive in (wr.HKEY_CURRENT_USER, wr.HKEY_LOCAL_MACHINE):
        try:
            with wr.OpenKey(hive, path) as k:
                found.append(str(wr.QueryValueEx(k, "Value")[0]))
        except OSError:
            continue
    return "Deny" if any(v.lower() == "deny" for v in found) else (found[0] if found else "")


def windows_permission() -> str:
    vals = [_consent(), _consent("NonPackaged")]
    if any(v.lower() == "deny" for v in vals):
        return "denied"
    if any(v.lower() == "allow" for v in vals):
        return "granted"
    return "unknown"


def probe_windows_input(device) -> tuple[bool, str]:
    """Open the input for a moment, the call that makes Windows apply its microphone privacy rules."""
    sd = _sounddevice()
    if sd is None:
        return False, "sounddevice is not installed"
    try:
        dev = int(device) if str(device or "").isdigit() else (device or None)
        with sd.InputStream(samplerate=16000, channels=1, dtype="int16", device=dev, blocksize=1600):
            time.sleep(0.15)
        return True, ""
    except Exception as e:  # noqa: BLE001
        return False, str(e)


def _pinned() -> str:
    """The device the user pinned ("" = follow the system default)."""
    want = os.environ.get("NIMBUS_MIC", "")
    if not want:
        try:
            with open(_config_path(), encoding="utf-8") as f:
                want = str(json.load(f).get("mic") or "")
        except (OSError, ValueError, AttributeError):
            want = ""
    return want


def _selected(devices: list[dict]) -> str:
    want = _pinned()
    if want and any(d["id"] == want for d in devices):
        return want
    for d in devices:
        if d["default"]:
            return d["id"]
    return devices[0]["id"] if devices else ""


def snapshot(probe: bool = False) -> dict:
    """Everything the mic screen needs in one dict (devices, selected, permission, failure code)."""
    devices = list_devices()
    selected = _selected(devices)
    out = {"devices": devices, "selected": selected, "pinned": _pinned(), "os": OS, "permission": "unknown", "how": ""}
    if WIN:
        perm = windows_permission()
        out["how"] = "Windows privacy setting"
        if perm != "denied" and devices and probe:
            ok, why = probe_windows_input(selected)
            if ok:
                perm = "granted"
            elif "denied" in why.lower() or "access" in why.lower() or "-9999" in why:
                perm = "denied"
            else:
                out.update(_failure("mic_busy", why))
        out["permission"] = perm
        if perm == "denied":
            out.update(_failure("mic_denied", "Windows has the microphone turned off for desktop apps."))
        elif not devices:
            out.update(_failure("mic_none", "No microphone input device was found."))
    else:
        out["how"] = "PipeWire input source"
        if not _which("pactl"):
            out.update(_failure("mic_none", "pactl is missing, so the microphone could not be checked."))
        elif devices:
            out["permission"] = "granted"
        else:
            out.update(_failure("mic_none", "No microphone input device was found."))
    return out


def _perm_event(snap: dict) -> dict:
    ev = {"id": "mic", "status": snap["permission"], "how": snap["how"], "os": snap["os"]}
    if snap.get("code") in ("mic_denied", "mic_none", "mic_busy"):
        ev.update(code=snap["code"], detail=snap.get("detail", ""))
    return ev


# ----------------------------------------------------------------- commands
def _go(fn, *a) -> None:
    if _SYNC:
        fn(*a)
    else:
        threading.Thread(target=fn, args=a, daemon=True).start()


def _list_now(daemon, probe: bool) -> None:
    snap = snapshot(probe)
    daemon.emit("mic_devices", {k: snap[k] for k in ("devices", "selected", "pinned", "permission", "os", "code", "detail") if k in snap})
    daemon.emit("perm", _perm_event(snap))


def mic_list(daemon, payload) -> None:
    probe = bool((payload or {}).get("probe"))
    _go(_list_now, daemon, probe)


def _save_config(key: str, value) -> None:
    path = _config_path()
    try:
        with open(path, encoding="utf-8") as f:
            cur = json.load(f)
        if not isinstance(cur, dict):
            cur = {}
    except (OSError, ValueError):
        cur = {}
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.exists(path):
        try:
            shutil.copy2(path, path + ".bak")
        except OSError:
            pass
    cur[key] = value
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix="config.", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(cur, f, indent=2)
    if not WIN:
        os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _voice(daemon, obj: dict) -> None:
    daemon.emit("voice_cmd", {"line": json.dumps(obj)})


def mic_select(daemon, payload) -> None:
    dev = str((payload or {}).get("id", "") or "")
    try:
        _save_config("mic", dev)
    except OSError as e:
        daemon.emit("mic_devices", {**_failure("mic_busy", f"could not save the choice: {e}"), "devices": [], "selected": dev,
                                    "permission": "unknown", "os": OS})
        return
    _voice(daemon, {"cmd": "mic", "id": dev})
    _go(_list_now, daemon, False)


def mic_meter(daemon, payload) -> None:
    on = bool((payload or {}).get("on"))
    with _lock:
        _meter["on"] = on
    _voice(daemon, {"cmd": "meter", "on": on})
    daemon.emit("mic_meter", {"on": on})


def mic_open_settings(daemon, payload) -> None:
    opened, kind, target = False, "none", ""
    if WIN:
        kind, target = "url", "ms-settings:privacy-microphone"
        opened = _open_uri(target)
    else:
        for exe, args in (("gnome-control-center", ["sound"]), ("systemsettings", ["kcm_pulseaudio"]),
                          ("pavucontrol", ["--tab=4"]), ("pwvucontrol", [])):
            if _which(exe):
                kind, target = "command", " ".join([exe] + args)
                opened = _spawn(exe, *args)
                if opened:
                    break
        if not opened:
            kind, target = "command", "pactl list short sources"
    daemon.emit("mic_settings", {"opened": opened, "kind": kind, "target": target})


COMMANDS = {"mic_list": mic_list, "mic_select": mic_select, "mic_meter": mic_meter, "mic_open_settings": mic_open_settings}


# ----------------------------------------------------------------- checks
def check_mic() -> dict:
    snap = snapshot(False)
    n = len(snap["devices"])
    if snap.get("code") == "mic_denied":
        return {"status": "fail", "detail": snap["detail"], "code": "mic_denied",
                "fix": {"label": "Open settings", "do": "mic_open_settings"}, "permission": "denied", "devices": n}
    if not n:
        return {"status": "fail", "detail": snap.get("detail", "No microphone input device was found."), "code": "mic_none",
                "fix": {"label": "Check again", "do": "mic_list"}, "permission": snap["permission"], "devices": 0}
    name = next((d["name"] for d in snap["devices"] if d["id"] == snap["selected"]), snap["devices"][0]["name"])
    if snap["permission"] == "granted":
        return {"status": "ok", "detail": name, "fix": None, "permission": "granted", "devices": n}
    return {"status": "todo", "detail": f"{name}. Windows has not been asked yet.", "fix": {"label": "Allow microphone", "do": "mic_list"},
            "permission": snap["permission"], "devices": n}


def model_present(name: str) -> bool:
    patterns = (f"models--*--faster-whisper-{name}", f"models--*--faster-whisper-{name}*")
    hub = _hub()
    for pat in patterns:
        for d in glob.glob(os.path.join(hub, pat)):
            if glob.glob(os.path.join(d, "snapshots", "*", "model.bin")):
                return True
    return False


def _model_name(device: str) -> str:
    forced = os.environ.get("NIMBUS_WHISPER")
    if forced:
        return forced
    return "large-v3-turbo" if device == "cuda" else "small"


def _read_voice_status() -> dict:
    try:
        with open(_status_path(), encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(d, dict):
        return {}
    if d.get("pid") and not _pid_alive(d.get("pid")):
        return {}  # the voice process that wrote it is gone
    return d


def check_voice_engine() -> dict:
    ct = _ctranslate2()
    gpu = False
    try:
        gpu = bool(ct and ct.get_cuda_device_count() > 0)
    except Exception:  # noqa: BLE001
        gpu = False
    st = _read_voice_status()
    phase = st.get("phase") or "unknown"
    device = st.get("device") or ("cuda" if gpu else "cpu")
    name = st.get("detail") if phase in ("ready", "loading") and st.get("detail") in MODEL_MB else _model_name(device)
    size_mb = MODEL_MB.get(name, 0)
    present = model_present(name)
    base = {"phase": phase if phase != "unknown" else ("ready" if present else "todo"), "device": device, "model": name,
            "size_mb": size_mb, "present": present, "gpu": gpu}
    if phase == "error":
        code = _code(st.get("code") or "voice_engine_failed", st.get("detail") or "")
        return {**base, "status": "fail", "detail": st.get("detail") or "The speech engine did not start.", "code": code,
                "fix": {"label": "Retry", "do": "voice_engine_retry"}}
    if phase == "downloading":
        return {**base, "status": "checking", "detail": f"Downloading the speech model {st.get('pct') or 0}%", "fix": None,
                "pct": st.get("pct")}
    if phase == "ready":
        if device == "cpu":
            return {**base, "status": "ok", "detail": "Using your CPU. Replies take a little longer.", "fix": None,
                    "code": "no_gpu_cpu_fallback"}
        return {**base, "status": "ok", "detail": f"Ready on your GPU ({name})", "fix": None}
    if phase == "loading":
        return {**base, "status": "checking", "detail": "Loading the speech model", "fix": None}
    if present:
        return {**base, "status": "todo", "detail": f"Speech model {name} is on this PC. It loads when voice starts.", "fix": None}
    return {**base, "status": "todo", "detail": f"The speech model downloads the first time ({size_mb} MB).", "fix": None}


def voice_engine_retry(daemon, payload) -> None:
    _voice(daemon, {"cmd": "reload"})


COMMANDS["voice_engine_retry"] = voice_engine_retry
CHECKS = {"mic": check_mic, "voice_engine": check_voice_engine}
