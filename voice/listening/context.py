"""Context sensing: what is the machine doing right now, as a Mode.

A Probe samples the desktop (media playing, other apps on the mic, fullscreen
window, headset). ModeTracker turns samples into a Mode with hysteresis.
ContextSensor is the stage: its own thread polls the probe (every sample runs
in a helper thread with a hard timeout, so a hung pactl/COM call can never
block anything), publishes mode.changed on the bus, beats a heartbeat every
poll, and provides ctx.* features to the decision thread.

Never stuck rules:
- a probe call that hangs or raises keeps the previous state and is counted;
- after probe_stale_s of consecutive failures the sensed modes decay to ACTIVE
  (a dead probe must not leave the user muted by a stale CALL/MEDIA);
- PAUSED always has a hard expiry; PRIVACY is explicit and cleared explicitly.
"""
from __future__ import annotations

import collections
import json
import os
import re
import socket
import subprocess
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Protocol, Sequence

from .core import (Evidence, FeatureSet, Health, Mode, Reason, StageBase,
                   Verdict, register)

__all__ = [
    "ProbeSample", "Probe", "FakeProbe", "LinuxProbe", "WindowsProbe",
    "TimedProbe", "ModeTracker", "ContextSensor", "HyprEvents",
    "CALL_APPS", "CALL_TITLE_RE", "HEADSET_RE", "make_probe",
]

PROBE_TIMEOUT_S = 0.8
MAX_MUTE_S = 4 * 3600.0
PROBE_STALE_S = 20.0

# Apps that mean "the user is in a call" when they hold the microphone.
CALL_APPS = ("zoom", "teams", "discord", "meet", "huddle", "skype", "webex",
             "slack", "facetime", "whereby", "jitsi", "gotomeeting", "signal",
             "telegram", "whatsapp")
# A browser (or anything) on the mic with one of these titles is a call.
CALL_TITLE_RE = re.compile(
    r"(meet\.google|google meet|\bmeet\b\s*[-–]|zoom meeting|zoom\.us|"
    r"microsoft teams|\bteams\b|huddle|discord|skype|webex|jitsi|whereby|"
    r"\bon a call\b|video call|voice call)", re.I)
HEADSET_RE = re.compile(r"(headset|headphone|bluez|bluetooth|usb|airpods|buds|earphone)", re.I)
_SINK_KIND: dict = {}


_MIC_HEADSET_RE = re.compile(r"headset|headphone|arctis|hyperx|cloud|airpods|buds|earbud|bluez_input|hands.?free|hfp|hsp", re.I)


def mic_is_headset(cache: dict = {}) -> bool:  # noqa: B006 - a deliberate 10 s cache
    """Is the default microphone a headset's (at the mouth: it does not hear the speakers)? Arctis-style USB headsets
    report no form factor, so the name decides."""
    hit = cache.get("v")
    if hit and time.monotonic() - hit[0] < 10.0:
        return hit[1]
    try:
        src = subprocess.run(["pactl", "get-default-source"], capture_output=True, text=True, timeout=0.5).stdout.strip()
    except Exception:  # noqa: BLE001
        src = ""
    v = bool(src) and bool(_MIC_HEADSET_RE.search(src))
    cache["v"] = (time.monotonic(), v)
    return v


def sink_is_headset(sink: str, headset_re=HEADSET_RE) -> bool:
    """Does this output go to the ears? The device's own form factor first (a Bluetooth soundbar such as the HT-A9 says
    "speaker"; live 2026-12-21 it was taken for headphones by its bluez name), the name pattern only as a fallback."""
    if not sink:
        return False
    hit = _SINK_KIND.get(sink)
    if hit and time.monotonic() - hit[0] < 10.0:
        return hit[1]
    hs = bool(headset_re.search(sink))
    try:
        info = subprocess.run(["pactl", "list", "sinks"], capture_output=True, text=True, timeout=0.5).stdout
        block = next((b for b in info.split("Sink #") if f"Name: {sink}\n" in b), "")
        ff = (re.search(r'device\.form_factor = "([^"]*)"', block) or [None, ""])[1].lower()
        icon = (re.search(r'device\.icon_name = "([^"]*)"', block) or [None, ""])[1].lower()
        port = (re.search(r"Active Port: (\S+)", block) or [None, ""])[1].lower()
        if "headphone" in port or "headset" in port:
            hs = True                   # a laptop's jack with headphones in: same device, the port says it
        elif "speaker" in port or "hdmi" in port:
            hs = False
        elif ff in ("speaker", "tv", "computer", "hifi", "car") or "speaker" in icon:
            hs = False
        elif ff in ("headset", "headphone", "hands-free", "handset", "earbud") or any(k in icon for k in ("headset", "headphone")):
            hs = True
        elif block and "usb" in sink.lower() and not re.search(r"headset|headphone|arctis|hyperx|airpods|buds", sink, re.I):
            hs = False                  # an unknown USB device: speakers (a needless duck beats hearing a video)
    except Exception:  # noqa: BLE001
        pass
    _SINK_KIND[sink] = (time.monotonic(), hs)
    return hs
# Fullscreen windows of these classes are not games (video is MEDIA, not GAME).
_NON_GAME_CLASSES = re.compile(
    r"^(firefox|chromium|google-chrome|chrome|brave|vivaldi|opera|zen|librewolf|"
    r"mpv|vlc|celluloid|totem|kodi|jellyfin|plex|netflix|youtube|kitty|alacritty|"
    r"foot|wezterm|konsole|gnome-terminal|code|obsidian|libreoffice.*|soffice.*|"
    r"org\.pwmt\.zathura|evince|okular|feh|imv|slideshow.*)$", re.I)
_GAME_CLASS_RE = re.compile(r"^(steam_app_\d+|gamescope|lutris|heroic|.*\.exe|minecraft.*|"
                            r"cs2|dota2|valorant.*|league.*|wine.*|proton.*)$", re.I)
OWN_NAMES = ("nimbus", "piper", "espeak", "speech-dispatcher", "kokoro", "spd-say")
_IGNORED_CAPTURE = ("pavucontrol", "pulseaudio volume control", "peak detect",
                    "wireplumber", "pipewire", "volume meter", "cava", "easyeffects",
                    "helvum", "qpwgraph", "carla", "kdeconnect")


# --------------------------------------------------------------------------
# Probe interface
# --------------------------------------------------------------------------
@dataclass
class ProbeSample:
    playing: bool = False
    playing_apps: list = field(default_factory=list)
    mic_other_apps: list = field(default_factory=list)
    fullscreen: bool = False
    focus_class: str = ""
    focus_title: str = ""
    headset: bool = False


class Probe(Protocol):
    def sample(self) -> ProbeSample: ...


class FakeProbe:
    """Scripted probe for tests. script items: ProbeSample, Exception (raised),
    callable (called), or ("sleep", secs) to hang. The last item repeats."""

    def __init__(self, script=None):
        self.script = list(script) if script else [ProbeSample()]
        self.i = 0
        self.calls = 0
        self._lock = threading.Lock()
        self.release = threading.Event()

    def set(self, item) -> None:
        with self._lock:
            self.script = [item]
            self.i = 0

    def sample(self) -> ProbeSample:
        with self._lock:
            self.calls += 1
            item = self.script[min(self.i, len(self.script) - 1)]
            self.i += 1
        if isinstance(item, tuple) and item and item[0] == "sleep":
            self.release.wait(float(item[1]))
            return ProbeSample()
        if isinstance(item, BaseException):
            raise item
        if callable(item):
            item = item()
        return item


# --------------------------------------------------------------------------
# Timeout wrapper: every sample runs in a helper thread, joined with a timeout
# --------------------------------------------------------------------------
class TimedProbe:
    """Runs probe.sample() in a helper thread with a hard timeout. A hung call
    is abandoned (daemon thread); no new call starts until it finishes, so
    hung probes cannot pile up threads."""

    def __init__(self, probe: Probe, timeout_s: float = PROBE_TIMEOUT_S):
        self.probe = probe
        self.timeout_s = timeout_s
        self.counters: collections.Counter = collections.Counter()
        self._busy = threading.Event()
        self._lock = threading.Lock()

    def sample(self) -> Optional[ProbeSample]:
        """Return a sample, or None on timeout/error (counted)."""
        if self._busy.is_set():
            self.counters["probe_busy"] += 1
            return None
        box: dict[str, Any] = {}
        done = threading.Event()
        self._busy.set()

        def run():
            try:
                box["s"] = self.probe.sample()
            except BaseException as e:      # noqa: BLE001 - helper thread must not leak
                box["e"] = e
            finally:
                self._busy.clear()
                done.set()

        threading.Thread(target=run, name="nimbus-ctx-probe", daemon=True).start()
        if not done.wait(self.timeout_s):
            self.counters["probe_timeout"] += 1
            return None
        if "e" in box or not isinstance(box.get("s"), ProbeSample):
            self.counters["probe_error"] += 1
            return None
        self.counters["probe_ok"] += 1
        return box["s"]


# --------------------------------------------------------------------------
# Linux probe
# --------------------------------------------------------------------------
def _default_runner(cmd: Sequence[str], timeout: float) -> Optional[str]:
    try:
        p = subprocess.run(list(cmd), capture_output=True, text=True, timeout=timeout,
                           stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace")
    except Exception:       # TimeoutExpired kills the child; FileNotFound etc.
        return None
    return p.stdout if p.returncode == 0 else None


def parse_pactl_streams(text: str) -> list[dict]:
    """Parse `pactl list sink-inputs|source-outputs` into dicts of lowercase
    keys: corked(bool), props(dict)."""
    out: list[dict] = []
    cur: Optional[dict] = None
    for line in (text or "").splitlines():
        s = line.strip()
        if re.match(r"^(Sink Input|Source Output) #\d+", s):
            cur = {"corked": False, "props": {}, "id": s.split("#")[-1]}
            out.append(cur)
        elif cur is None:
            continue
        elif s.startswith("Corked:"):
            cur["corked"] = s.split(":", 1)[1].strip().lower() == "yes"
        elif " = " in s:
            k, v = s.split(" = ", 1)
            cur["props"][k.strip()] = v.strip().strip('"')
    return out


def _stream_name(st: dict) -> str:
    p = st["props"]
    return (p.get("application.name") or p.get("application.process.binary")
            or p.get("media.name") or "").strip()


class LinuxProbe:
    """MPRIS via busctl, pactl streams, Hyprland IPC. Each external command has
    its own short timeout inside one overall budget. A piece that fails keeps
    its previous value, so one slow tool never blanks the others."""

    def __init__(self, runner: Optional[Callable[[Sequence[str], float], Optional[str]]] = None,
                 budget_s: float = 0.65, own_pids: Optional[set] = None,
                 own_names: Sequence[str] = OWN_NAMES, headset_re=HEADSET_RE,
                 proc_ppid: Optional[Callable[[int], Optional[int]]] = None):
        self.run = runner or _default_runner
        self.budget_s = budget_s
        self.own_pids = set(own_pids) if own_pids is not None else {os.getpid()}
        self.own_names = tuple(n.lower() for n in own_names)
        self.headset_re = headset_re
        self._ppid = proc_ppid or self._proc_ppid
        self.last = ProbeSample()
        self._piece: dict[str, Any] = {}
        self.piece_failures: collections.Counter = collections.Counter()

    @staticmethod
    def _proc_ppid(pid: int) -> Optional[int]:
        try:
            with open(f"/proc/{pid}/stat", "rb") as f:
                data = f.read().decode("utf-8", "replace")
            return int(data.rsplit(")", 1)[1].split()[1])
        except Exception:
            return None

    def _is_own(self, st: dict) -> bool:
        name = _stream_name(st).lower()
        if any(n in name for n in self.own_names):
            return True
        pid_s = st["props"].get("application.process.id", "")
        if pid_s.isdigit():
            pid = int(pid_s)
            for _ in range(6):               # walk up: capture helpers are our children
                if pid in self.own_pids:
                    return True
                nxt = self._ppid(pid)
                if not nxt or nxt <= 1:
                    break
                pid = nxt
        return False

    def _cmd(self, key: str, cmd: Sequence[str], deadline: float) -> Optional[str]:
        left = deadline - time.monotonic()
        if left <= 0.02:
            self.piece_failures[key] += 1
            return None
        out = self.run(cmd, min(0.5, left))
        if out is None:
            self.piece_failures[key] += 1
        return out

    def sample(self) -> ProbeSample:
        deadline = time.monotonic() + self.budget_s
        pc = self._piece

        out = self._cmd("sink_inputs", ("pactl", "list", "sink-inputs"), deadline)
        if out is not None:
            apps = sorted({_stream_name(s) for s in parse_pactl_streams(out)
                           if not s["corked"] and not self._is_own(s) and _stream_name(s)})
            pc["sink_apps"] = apps

        out = self._cmd("source_outputs", ("pactl", "list", "source-outputs"), deadline)
        if out is not None:
            pc["mic_apps"] = sorted({
                _stream_name(s) for s in parse_pactl_streams(out)
                if not s["corked"] and not self._is_own(s) and _stream_name(s)
                and not any(i in _stream_name(s).lower() for i in _IGNORED_CAPTURE)})

        out = self._cmd("mpris_list", ("busctl", "--user", "--no-legend", "list"), deadline)
        if out is not None:
            players = [ln.split()[0] for ln in out.splitlines()
                       if ln.split() and ln.split()[0].startswith("org.mpris.MediaPlayer2.")]
            playing = []
            for pl in players[:6]:
                st = self._cmd("mpris_status",
                               ("busctl", "--user", "get-property", pl, "/org/mpris/MediaPlayer2",
                                "org.mpris.MediaPlayer2.Player", "PlaybackStatus"), deadline)
                if st and "Playing" in st:
                    playing.append(pl.split("org.mpris.MediaPlayer2.", 1)[1])
            pc["mpris"] = playing

        out = self._cmd("default_sink", ("pactl", "get-default-sink"), deadline)
        if out is not None:
            pc["sink"] = out.strip()
        out = self._cmd("default_source", ("pactl", "get-default-source"), deadline)
        if out is not None:
            pc["source"] = out.strip()

        out = self._cmd("hypr", ("hyprctl", "activewindow", "-j"), deadline)
        if out is not None:
            try:
                w = json.loads(out) if out.strip() else {}
            except ValueError:
                w = {}
                self.piece_failures["hypr_json"] += 1
            fs = w.get("fullscreen", 0)
            pc["focus"] = (str(w.get("class", "") or ""), str(w.get("title", "") or ""),
                           bool(fs) and fs not in ("0", 0, False))

        playing_apps = sorted(set(pc.get("sink_apps", [])) | set(pc.get("mpris", [])))
        sink = pc.get("sink", "")
        source = pc.get("source", "")
        headset = sink_is_headset(sink, self.headset_re) if sink else bool(
            source and self.headset_re.search(source))
        fcls, ftitle, ffs = pc.get("focus", ("", "", False))
        self.last = ProbeSample(
            playing=bool(playing_apps), playing_apps=playing_apps,
            mic_other_apps=list(pc.get("mic_apps", [])), fullscreen=ffs,
            focus_class=fcls, focus_title=ftitle, headset=headset)
        return self.last


class HyprEvents:
    """Optional Hyprland socket2 reader. Sets `changed` when the active window
    or fullscreen state changes so the poller can resample early. Never raises,
    reconnects with backoff, stop() returns promptly."""

    WATCH = ("activewindow", "fullscreen", "closewindow", "openwindow", "workspace")

    def __init__(self, path: Optional[str] = None):
        self.path = path or self._default_path()
        self.changed = threading.Event()
        self.connects = 0
        self._stop = threading.Event()
        self._t: Optional[threading.Thread] = None
        self._sock: Optional[socket.socket] = None

    @staticmethod
    def _default_path() -> Optional[str]:
        sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
        rt = os.environ.get("XDG_RUNTIME_DIR")
        if not sig or not rt:
            return None
        return f"{rt}/hypr/{sig}/.socket2.sock"

    def start(self) -> bool:
        if not self.path or (self._t and self._t.is_alive()):
            return bool(self._t)
        self._stop.clear()
        self._t = threading.Thread(target=self._run, name="nimbus-ctx-hypr", daemon=True)
        self._t.start()
        return True

    def stop(self) -> None:
        self._stop.set()
        s = self._sock
        if s is not None:
            try:
                s.close()
            except OSError:
                pass

    def _run(self) -> None:
        backoff = 0.5
        while not self._stop.is_set():
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                s.settimeout(1.0)
                s.connect(self.path)       # type: ignore[arg-type]
                self._sock = s
                self.connects += 1
                backoff = 0.5
                buf = b""
                while not self._stop.is_set():
                    try:
                        data = s.recv(4096)
                    except socket.timeout:
                        continue
                    if not data:
                        break
                    buf += data
                    *lines, buf = buf.split(b"\n")
                    buf = buf[-4096:]
                    for ln in lines:
                        if ln.split(b">>", 1)[0].decode("ascii", "ignore") in self.WATCH:
                            self.changed.set()
            except Exception:
                pass
            finally:
                try:
                    s.close()
                except OSError:
                    pass
            self._stop.wait(backoff)
            backoff = min(backoff * 2, 10.0)


# --------------------------------------------------------------------------
# Windows probe (lazy imports; unavailable elsewhere)
# --------------------------------------------------------------------------
class WindowsProbe:
    PEAK_MIN = 0.02

    def __init__(self, own_pids: Optional[set] = None, headset_re=HEADSET_RE):
        self.own_pids = set(own_pids) if own_pids is not None else {os.getpid()}
        self.headset_re = headset_re
        self.available = True
        self.why = ""
        try:
            import ctypes  # noqa: F401
            if os.name != "nt":
                raise RuntimeError("not windows")
            from pycaw.pycaw import AudioUtilities  # noqa: F401
        except Exception as e:
            self.available = False
            self.why = f"pycaw/winsys not available: {e}"

    def _pname(self, s) -> str:
        try:
            return s.Process.name() if s.Process else ""
        except Exception:
            return ""

    def _render(self) -> tuple[list, bool]:
        from pycaw.pycaw import AudioUtilities
        from pycaw.api.endpointvolume import IAudioMeterInformation
        apps = []
        for s in AudioUtilities.GetAllSessions():
            try:
                if s.State != 1:
                    continue
                if s.ProcessId in self.own_pids:
                    continue
                peak = s._ctl.QueryInterface(IAudioMeterInformation).GetPeakValue()
                if peak > self.PEAK_MIN:
                    apps.append(self._pname(s) or f"pid{s.ProcessId}")
            except Exception:
                continue
        headset = False
        try:
            sp = AudioUtilities.GetSpeakers()
            name = getattr(sp, "FriendlyName", "") or ""
            if not name:
                for d in AudioUtilities.GetAllDevices():
                    if d.id == getattr(sp, "id", None):
                        name = d.FriendlyName or ""
            headset = bool(self.headset_re.search(name))
        except Exception:
            pass
        return sorted(set(apps)), headset

    def _capture(self) -> list:
        import comtypes
        from comtypes import CLSCTX_ALL
        from pycaw.constants import CLSID_MMDeviceEnumerator
        from pycaw.api.mmdeviceapi import IMMDeviceEnumerator
        from pycaw.api.audiopolicy import IAudioSessionManager2
        from pycaw.pycaw import AudioUtilities
        apps = []
        enum = comtypes.CoCreateInstance(CLSID_MMDeviceEnumerator, IMMDeviceEnumerator,
                                         comtypes.CLSCTX_INPROC_SERVER)
        coll = enum.EnumAudioEndpoints(1, 1)          # eCapture, DEVICE_STATE_ACTIVE
        for i in range(coll.GetCount()):
            dev = coll.Item(i)
            iface = dev.Activate(IAudioSessionManager2._iid_, CLSCTX_ALL, None)
            mgr = iface.QueryInterface(IAudioSessionManager2)
            senum = mgr.GetSessionEnumerator()
            for j in range(senum.GetCount()):
                ctl = senum.GetSession(j)
                try:
                    from pycaw.api.audiopolicy import IAudioSessionControl2
                    c2 = ctl.QueryInterface(IAudioSessionControl2)
                    if ctl.GetState() != 1:
                        continue
                    pid = c2.GetProcessId()
                    if pid in self.own_pids or pid == 0:
                        continue
                    import psutil
                    apps.append(psutil.Process(pid).name())
                except Exception:
                    continue
        return sorted(set(apps))

    def _foreground(self) -> tuple[str, str, bool]:
        import ctypes
        from ctypes import wintypes
        u = ctypes.windll.user32            # type: ignore[attr-defined]
        h = u.GetForegroundWindow()
        if not h:
            return "", "", False
        cls = ctypes.create_unicode_buffer(256)
        u.GetClassNameW(h, cls, 256)
        ttl = ctypes.create_unicode_buffer(512)
        u.GetWindowTextW(h, ttl, 512)
        rect = wintypes.RECT()
        u.GetWindowRect(h, ctypes.byref(rect))

        class MI(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                        ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]
        mon = u.MonitorFromWindow(h, 2)
        mi = MI()
        mi.cbSize = ctypes.sizeof(MI)
        fs = False
        if u.GetMonitorInfoW(mon, ctypes.byref(mi)):
            m = mi.rcMonitor
            fs = (rect.left <= m.left and rect.top <= m.top and
                  rect.right >= m.right and rect.bottom >= m.bottom)
            if cls.value in ("Progman", "WorkerW", "Shell_TrayWnd"):
                fs = False
        return cls.value, ttl.value, fs

    def sample(self) -> ProbeSample:
        if not self.available:
            raise RuntimeError(self.why)
        apps, headset = self._render()
        try:
            mic = self._capture()
        except Exception:
            mic = []
        cls, ttl, fs = self._foreground()
        return ProbeSample(bool(apps), apps, mic, fs, cls, ttl, headset)


def make_probe(platform: str) -> Probe:
    return WindowsProbe() if platform == "win" else LinuxProbe()


# --------------------------------------------------------------------------
# Mode tracker (pure logic, no threads, no I/O)
# --------------------------------------------------------------------------
class _Hyst:
    """Boolean with enter/exit hold times. raw must stay true enter_s to turn
    on and stay false exit_s to turn off."""

    def __init__(self, enter_s: float, exit_s: float):
        self.enter_s, self.exit_s = enter_s, exit_s
        self.on = False
        self._since: Optional[float] = None    # time raw first differed from `on`

    def update(self, raw: bool, now: float) -> bool:
        if raw == self.on:
            self._since = None
            return self.on
        if self._since is None:
            self._since = now
        if now - self._since >= (self.exit_s if self.on else self.enter_s):
            self.on = raw
            self._since = None
        return self.on

    def reset(self) -> None:
        self.on = False
        self._since = None


class ModeTracker:
    def __init__(self, clock, *, call_enter_s: float = 2.0, call_exit_s: float = 5.0,
                 media_enter_s: float = 1.0, media_exit_s: float = 3.0,
                 game_enter_s: float = 1.0, game_exit_s: float = 3.0,
                 stale_s: float = PROBE_STALE_S, call_apps: Sequence[str] = CALL_APPS,
                 call_title_re=CALL_TITLE_RE,
                 on_change: Optional[Callable[[Mode, Mode, list], None]] = None):
        self.clock = clock
        self._lock = threading.RLock()
        self._call = _Hyst(call_enter_s, call_exit_s)
        self._media = _Hyst(media_enter_s, media_exit_s)
        self._game = _Hyst(game_enter_s, game_exit_s)
        self.stale_s = stale_s
        self.call_apps = tuple(a.lower() for a in call_apps)
        self.call_title_re = call_title_re
        self.on_change = on_change
        self._sample = ProbeSample()
        self._last_ok: Optional[float] = None
        self._first_fail: Optional[float] = None
        self._muted_until: Optional[float] = None
        self._privacy = False
        self._privacy_until: Optional[float] = None
        self._mode = Mode.ACTIVE
        self._reasons: list = []
        self.stale = False

    # -- inputs ---------------------------------------------------------
    def mute(self, secs: float) -> None:
        """Pause for secs (hard expiry, capped). secs <= 0 clears."""
        with self._lock:
            now = self.clock.now()
            self._muted_until = now + min(float(secs), MAX_MUTE_S) if secs and secs > 0 else None
        self._eval()

    def set_privacy(self, on: bool, max_s: Optional[float] = None) -> None:
        with self._lock:
            self._privacy = bool(on)
            self._privacy_until = (self.clock.now() + max_s) if (on and max_s) else None
        self._eval()

    def update(self, sample: Optional[ProbeSample]) -> Mode:
        """Feed a probe result; None means the probe failed this round."""
        with self._lock:
            now = self.clock.now()
            if sample is None:
                if self._first_fail is None:
                    self._first_fail = now
            else:
                self._sample = sample
                self._first_fail = None
                self._last_ok = now
        return self._eval()

    def tick(self) -> Mode:
        """Re-evaluate time-based transitions without a new sample."""
        return self._eval()

    # -- derivation -----------------------------------------------------
    def _call_match(self, s: ProbeSample) -> Optional[str]:
        if not s.mic_other_apps:
            return None
        for a in s.mic_other_apps:
            al = a.lower()
            if any(c in al for c in self.call_apps):
                return a
        if self.call_title_re is not None and self.call_title_re.search(s.focus_title or ""):
            return s.mic_other_apps[0]
        return None

    @staticmethod
    def _is_game(s: ProbeSample) -> Optional[str]:
        cls = s.focus_class or ""
        if _GAME_CLASS_RE.match(cls):
            return cls
        if s.fullscreen and cls and not _NON_GAME_CLASSES.match(cls) and not s.playing:
            return cls
        return None

    def _eval(self) -> Mode:
        changed = None
        with self._lock:
            now = self.clock.now()
            if self._privacy_until is not None and now >= self._privacy_until:
                self._privacy, self._privacy_until = False, None
            if self._muted_until is not None and now >= self._muted_until:
                self._muted_until = None
            self.stale = (self._first_fail is not None and now - self._first_fail >= self.stale_s)
            s = self._sample
            if self.stale:
                s = ProbeSample()            # a dead probe must not leave us deaf
                for h in (self._call, self._media, self._game):
                    h.reset()
            call_app = self._call_match(s)
            game = self._is_game(s)
            media_raw = s.playing and not s.headset
            call_on = self._call.update(call_app is not None, now)
            game_on = self._game.update(game is not None, now)
            media_on = self._media.update(media_raw, now)
            if self._privacy:
                mode, reasons = Mode.PRIVACY, ["privacy"]
            elif self._muted_until is not None:
                mode, reasons = Mode.PAUSED, [f"muted:{int(self._muted_until - now)}s"]
            elif call_on:
                mode, reasons = Mode.CALL, [f"call:{call_app or 'recent'}"]
            elif game_on:
                mode, reasons = Mode.GAME, [f"game:{game or 'recent'}"]
            elif media_on:
                mode, reasons = Mode.MEDIA, ["media:" + ",".join(s.playing_apps[:3] or ["unknown"])]
            else:
                mode, reasons = Mode.ACTIVE, (["probe_stale"] if self.stale else [])
            if mode != self._mode:
                changed = (self._mode, mode, list(reasons))
                self._mode = mode
            self._reasons = reasons
            result = self._mode
        if changed and self.on_change:
            try:
                self.on_change(*changed)
            except Exception:
                pass
        return result

    # -- outputs --------------------------------------------------------
    @property
    def mode(self) -> Mode:
        return self._eval()

    @property
    def reasons(self) -> list:
        with self._lock:
            return list(self._reasons)

    @property
    def headset(self) -> bool:
        return self._sample.headset


# --------------------------------------------------------------------------
# The stage
# --------------------------------------------------------------------------
@register("context")
class ContextSensor(StageBase):
    name = "context"
    SPK_HIGH = 0.55

    def __init__(self, ctx=None, probe: Optional[Probe] = None, *,
                 probe_timeout_s: float = PROBE_TIMEOUT_S, hypr_events: Optional[HyprEvents] = None):
        super().__init__(ctx)
        self._probe_override = probe
        self.probe_timeout_s = probe_timeout_s
        self.hypr = hypr_events
        self.timed: Optional[TimedProbe] = None
        self.tracker: Optional[ModeTracker] = None
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._unsub: list = []
        self.polls = 0
        if ctx is not None:
            self._build(ctx)

    def _build(self, ctx) -> None:
        cfg = ctx.cfg.context
        self.timed = TimedProbe(self._probe_override or make_probe(ctx.platform),
                                self.probe_timeout_s)
        self.tracker = ModeTracker(ctx.clock, call_enter_s=cfg.call_enter_s,
                                   call_exit_s=cfg.call_exit_s, on_change=self._publish)

    # -- lifecycle ------------------------------------------------------
    def start(self, ctx) -> None:
        super().start(ctx)
        self._build(ctx)
        ctx.beats.register(self.name, max(5.0, ctx.cfg.context.poll_s * 6), self.restart)
        self._unsub.append(ctx.bus.subscribe("mute", self._on_mute))
        self._stop.clear()
        if self.hypr is None and ctx.platform == "linux" and self._probe_override is None:
            self.hypr = HyprEvents()
        if self.hypr is not None:
            self.hypr.start()
        self._spawn()

    def _spawn(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._loop, name="nimbus-context", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        for u in self._unsub:
            try:
                u()
            except Exception:
                pass
        self._unsub.clear()
        if self.hypr is not None:
            self.hypr.stop()
        if self.ctx is not None:
            self.ctx.beats.unregister(self.name)
        super().stop()

    def restart(self, level: int = 1) -> None:
        """Supervisor hook: level 0 clears hysteresis, 1+ also respawns the thread."""
        self.reset()
        if level >= 1 and not self._stop.is_set():
            self._spawn()

    def reset(self) -> None:
        if self.tracker is not None:
            for h in (self.tracker._call, self.tracker._media, self.tracker._game):
                h.reset()
            self.tracker._first_fail = None
            self.tracker.tick()

    # -- polling --------------------------------------------------------
    def _loop(self) -> None:
        poll = self.ctx.cfg.context.poll_s if self.ctx else 1.5
        while not self._stop.is_set():
            try:
                self.poll_once()
            except Exception:
                self.counters["loop_error"] += 1
            woke = False
            if self.hypr is not None:
                woke = self.hypr.changed.wait(poll)
                self.hypr.changed.clear()
                if woke and self._stop.wait(0.05):    # debounce bursts of events
                    break
            elif self._stop.wait(poll):
                break

    def poll_once(self) -> Mode:
        assert self.ctx is not None and self.tracker is not None and self.timed is not None
        self.polls += 1
        sample: Optional[ProbeSample]
        try:
            self.ctx.fault.hit("context.poll")
            sample = self.timed.sample()
        except Exception:
            self.counters["probe_error"] += 1
            sample = None
        if sample is None:
            self.counters["probe_failed"] += 1
        mode = self.tracker.update(sample)
        self.beat()                       # every poll, success or not
        return mode

    def _publish(self, old: Mode, new: Mode, reasons: list) -> None:
        if self.ctx is None:
            return
        self.ctx.bus.publish("mode.changed", {"mode": new.value, "prev": old.value,
                                              "reasons": reasons})

    def _on_mute(self, p: dict) -> None:
        if self.tracker is None:
            return
        if p.get("privacy") is not None:
            self.tracker.set_privacy(bool(p["privacy"]))
        if "secs" in p or p.get("off"):
            try:
                secs = 0.0 if p.get("off") else float(p.get("secs", 0))
            except (TypeError, ValueError):
                return
            if secs != secs:        # NaN must not silently count as "clear the mute"
                return
            self.tracker.mute(secs)

    # -- public API -----------------------------------------------------
    def get_mode(self) -> Mode:
        return self.tracker.mode if self.tracker else Mode.ACTIVE

    def set_privacy(self, on: bool) -> None:
        if self.tracker:
            self.tracker.set_privacy(on)

    def health(self) -> Health:
        c = dict(self.counters)
        if self.timed:
            c.update(self.timed.counters)
        ok = self._started and bool(self._thread and self._thread.is_alive())
        state = "stale" if (self.tracker and self.tracker.stale) else (
            "running" if ok else "stopped")
        return Health(ok, state, self._last_beat, c)

    # -- FeatureProvider ------------------------------------------------
    def compute(self, ev: Evidence) -> FeatureSet:
        mode = self.get_mode()
        f = ev.feats
        vals = {
            "ctx.media": 1.0 if mode == Mode.MEDIA else 0.0,
            "ctx.call": 1.0 if mode == Mode.CALL else 0.0,
            "ctx.game": 1.0 if mode == Mode.GAME else 0.0,
            "ctx.headset": 1.0 if (self.tracker and self.tracker.headset) else 0.0,
        }
        reasons: list = []
        hard = None
        if mode == Mode.CALL:
            wake = f.get("wake.text", 0.0) >= 0.5
            enrolled = f.get("spk.enrolled", 1.0) >= 0.5
            spk_ok = f.get("spk.sim", -1.0) >= self.SPK_HIGH
            # Unenrolled speaker cannot be verified: the wake phrase alone must do.
            if not (wake and (spk_ok or not enrolled)):
                reasons.append(Reason("call_mode", self.name, -1.0,
                                      "wake+speaker required in a call"))
                hard = (Verdict.IGNORE, "call_mode")
        elif mode == Mode.MEDIA:
            reasons.append(Reason("media_mode", self.name, -0.1, "media playing on speakers"))
        return FeatureSet(vals, tuple(reasons), hard)
