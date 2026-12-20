"""First-run checklist helpers, mostly for Windows: what is missing (mic, ffmpeg, voice packages, the Premiere
panel) and the actions behind the checklist's fix buttons. Every probe is cheap, cached and never raises, so
setup_state() can call it on each refresh. Platform is read from `sys.platform` at call time (tests patch it)."""
from __future__ import annotations

import base64
import json
import os
import sys
import threading
import time

from win_ps import ps_quote

_cache: dict = {}
_lock = threading.Lock()
panel_result = ""  # what premiere.install() last returned ("installed", "current" or why it failed)


def _win() -> bool:
    return sys.platform.startswith("win")


def cached(key: str, ttl: float, fn):
    with _lock:
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
    try:
        v = fn()
    except Exception:  # noqa: BLE001
        v = None
    with _lock:
        _cache[key] = (time.time(), v)
    return v


def forget() -> None:
    with _lock:
        _cache.clear()


# ---------------------------------------------------------------- Claude sign-in

def claude_signed_in() -> bool:
    """An API key or OAuth token in the environment, or Claude Code's own login on disk. The login file sits in
    ~/.claude (or CLAUDE_CONFIG_DIR); newer builds also keep the account in ~/.claude.json."""
    env = os.environ.get
    if env("ANTHROPIC_API_KEY") or env("CLAUDE_CODE_OAUTH_TOKEN"):
        return True
    home = os.path.expanduser("~")
    cfg_dir = env("CLAUDE_CONFIG_DIR") or os.path.join(home, ".claude")
    try:
        if os.path.getsize(os.path.join(cfg_dir, ".credentials.json")) > 2:
            return True
    except OSError:
        pass
    try:
        with open(os.path.join(env("CLAUDE_CONFIG_DIR") or home, ".claude.json"), encoding="utf-8") as f:
            return bool((json.load(f) or {}).get("oauthAccount"))
    except (OSError, ValueError, AttributeError):
        return False


def signin_argv(have: str | None) -> list[str]:
    """The Windows PowerShell window that signs in to Claude, or first installs Claude Code with Anthropic's own
    installer. The script travels as -EncodedCommand (UTF-16LE base64), so no quote in a path can break it."""
    if have:
        q = ps_quote(have)[1:-1]  # winfix-r2:quoting
        script = ("Write-Host 'Sign in to Claude in the browser window that opens, then close this window.'; "
                  f"& '{q}'")
    else:
        script = ("[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12; "
                  "Write-Host 'Installing Claude Code (Anthropic''s installer)...'; "
                  "irm https://claude.ai/install.ps1 | iex; "
                  "Write-Host ''; Write-Host 'Now sign in to Claude in the browser window that opens, then close this window.'; "
                  "$c = Join-Path $env:USERPROFILE '.local\\bin\\claude.exe'; "
                  "if (Test-Path $c) { & $c } else { & claude }")
    enc = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    return ["powershell.exe", "-NoExit", "-NoProfile", "-ExecutionPolicy", "Bypass", "-EncodedCommand", enc]


# ---------------------------------------------------------------- microphone

_CAPTURE = r"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Capture"
_CONSENT = r"SOFTWARE\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone"
# "Let desktop apps access your microphone" (what governs Nimbus's python.exe) lives here, per-app switches below it
_CONSENT_DESKTOP = _CONSENT + r"\NonPackaged"
# Group policy "Let Windows apps access the microphone": 0 user decides, 1 force allow, 2 force deny
_POLICY = r"SOFTWARE\Policies\Microsoft\Windows\AppPrivacy"


def _reg_str(winreg, root, path: str, name: str) -> str | None:
    try:
        with winreg.OpenKey(root, path) as k:
            return str(winreg.QueryValueEx(k, name)[0])
    except OSError:
        return None


def mic_state() -> str | None:
    """Windows: "ok", "none" (no active recording device) or "blocked" (Settings > Privacy > Microphone is off for
    apps). None when it cannot be told, or off Windows (Linux reads the mic through PipeWire at use)."""
    if not _win():
        return None
    return cached("mic", 10, _mic_state_win)


def _mic_blocked(winreg) -> bool:
    """Is the microphone denied to this desktop app? Checks the global switch, the desktop-apps switch, the
    per-app switch of this interpreter, and the group-policy force-deny."""
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for path in (_CONSENT, _CONSENT_DESKTOP):
            if _reg_str(winreg, root, path, "Value") == "Deny":
                return True
    me = {x.lower().replace("/", "\\").replace("\\", "#") for x in (sys.executable, getattr(sys, "_base_executable", "") or "")
          if x}  # per-app keys are the exe path with "\" written as "#"
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.OpenKey(root, _CONSENT_DESKTOP) as k:
                i = 0
                while True:
                    try:
                        sub = winreg.EnumKey(k, i)
                    except OSError:
                        break
                    i += 1
                    if sub.lower() in me and _reg_str(winreg, root, _CONSENT_DESKTOP + "\\" + sub, "Value") == "Deny":
                        return True
        except OSError:
            continue
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _POLICY) as k:
            if int(winreg.QueryValueEx(k, "LetAppsAccessMicrophone")[0]) == 2:
                return True
    except (OSError, ValueError, TypeError):
        pass
    return False


def _mic_state_win() -> str | None:
    import winreg
    if _mic_blocked(winreg):
        return "blocked"
    active = 0
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _CAPTURE) as k:
            i = 0
            while True:
                try:
                    sub = winreg.EnumKey(k, i)
                except OSError:
                    break
                i += 1
                try:
                    with winreg.OpenKey(k, sub) as d:
                        if int(winreg.QueryValueEx(d, "DeviceState")[0]) == 1:  # 1 = active (not disabled/unplugged)
                            active += 1
                except OSError:
                    continue
    except OSError:
        return None
    return "ok" if active else "none"


# ---------------------------------------------------------------- ffmpeg and voice packages

def ffmpeg_ready() -> bool | None:
    """Can video editing find ffmpeg (Nimbus's own download, PATH, winget's link folder, imageio-ffmpeg)? nimbusd
    imports video at start-up, so the import here costs nothing; the 30 s cache keeps the file probes off each refresh."""
    def probe():
        import video
        try:
            video.ffmpeg_path()
            return True
        except video.VideoError:
            return False
    return cached("ffmpeg", 30, probe)


def voice_packages() -> bool | None:
    """Are the speech packages importable here? Windows: sounddevice and faster-whisper (the installer's -NoVoice
    leaves them out). Linux reads the mic through parec, so only faster-whisper counts."""
    def probe():
        import importlib.util as u
        need = ("faster_whisper", "sounddevice") if _win() else ("faster_whisper",)
        return all(u.find_spec(n) is not None for n in need)
    return cached("voice_pkgs", 60, probe)


def extras() -> dict:
    """Extra checklist facts for setup_state(); keys appear only when known, so older bars ignore them."""
    out: dict = {}
    if _win():  # Linux keeps its old checklist: these two steps are Windows-installer concerns
        f = ffmpeg_ready()
        if f is not None:
            out["ffmpeg"] = f
        v = voice_packages()
        if v is not None:
            out["voice_packages"] = v
    m = mic_state()
    if m:
        out["mic"] = m
    if panel_result and panel_result not in ("installed", "current"):
        out["premiere_error"] = panel_result
    return out


# ---------------------------------------------------------------- fix buttons

def fix(what: str, opener=None) -> str:
    """Run one checklist fix. Returns a short message for the user ("" when nothing needs saying)."""
    global panel_result
    if what == "premiere":
        import premiere
        try:
            panel_result = premiere.install(force=True)
        except Exception as e:  # noqa: BLE001
            panel_result = f"failed: {e}"
        if panel_result == "installed":
            return "Premiere Pro panel installed: restart Premiere once to connect it." if premiere.premiere_running() \
                else "Premiere Pro panel installed. It connects when you open Premiere."
        return "" if panel_result == "current" else f"Could not set up the Premiere panel: {panel_result}"
    if what == "mic":
        if not _win():
            return "Check your microphone in the system sound settings."
        page = "ms-settings:privacy-microphone" if mic_state() == "blocked" else "ms-settings:sound"
        (opener or os.startfile)(page)  # noqa: S606
        forget()
        return "Opened Settings: allow apps to use the microphone and pick an input device." if "privacy" in page \
            else "Opened Sound settings: plug in or enable a microphone."
    return f"Unknown setup step: {what}"
