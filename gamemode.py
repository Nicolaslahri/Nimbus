"""Game mode: when a game (or OBS) is running, quiet the desktop; when it ends, put everything back.

Detection (any one is enough, all switchable in config):
  * a running process whose name is in the exe list (config "game_mode"."exes", plus a built-in OBS list)
  * a Steam / Proton game: the process command line carries a Steam app id (``AppId=1234``, ``SteamAppId``) or lives
    under ``steamapps/common``
  * the focused window is fullscreen

Profile applied on entry (each step is optional and each one records what it changed, so exit undoes exactly that):
  * notifications to Do Not Disturb            (skipped when it was already on, so exit leaves it on)
  * notification sounds muted                  (GNOME event sounds; other desktops: DND already silences them)
  * default audio device switched to a named one
  * updaters and clipboard sync paused         (Nimbus's own flags, plus optional systemd user units)
  * kill list: background apps asked to quit   (opt-in; they are only restarted when "restart_killed" is true)
  * CPU governor / power profile to performance

The undo information is written to disk (state dir, gamemode.json, owner-only), so a daemon restart or crash
mid-game still reverts cleanly. All system access goes through ``Adapter``; tests pass a fake one.
macOS has no adapter: detection by process name works, the profile steps report "not supported" and are skipped.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time

WIN = sys.platform.startswith("win")
MAC = sys.platform == "darwin"

DEFAULTS = {
    "auto": True,                 # watch for games and switch by itself
    "exes": [],                   # process names (with or without .exe), any case
    "obs": True,                  # OBS counts as a game
    "steam": True,                # Steam / Proton app ids
    "fullscreen": False,          # a fullscreen focused window counts (off by default: video players are fullscreen too)
    "dnd": True,
    "mute_sounds": True,
    "audio_device": "",           # e.g. "headphones"; empty leaves the audio alone
    "pause": ["updates", "clipboard"],  # Nimbus services to pause; "units": systemd user units to stop
    "units": [],
    "kill": [],                   # process names to ask to quit on entry
    "restart_killed": False,
    "governor": "",               # "performance" etc.; empty leaves it alone
    "poll": 5,                    # seconds between checks
    "grace": 3,                   # checks in a row without a game before leaving (a launcher closing is not exit)
}
OBS_EXES = ("obs", "obs64", "obs32", "obs-studio", "streamlabs obs", "streamlabs desktop")
# Launchers and helpers that are not games even though they sit under steamapps or carry an app id.
NOT_GAMES = ("steam", "steamwebhelper", "steamerrorreporter", "steamservice", "gameoverlayui", "pressure-vessel",
             "pv-bwrap", "srt-bwrap", "proton", "wineserver", "winedevice", "services", "explorer", "rpcss", "plugplay",
             "svchost", "conhost", "start", "reaper", "legendary", "heroic", "lutris")
WIN_GOV = {"performance": "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c", "balanced": "381b4222-f694-41f0-9685-ff5bb260df2e",
           "power-saver": "a1841308-3541-4fab-bc81-f71556f20b4a", "powersave": "a1841308-3541-4fab-bc81-f71556f20b4a"}
_APPID = re.compile(r"(?:AppId=|SteamAppId=|SteamGameId=)(\d+)")


def norm(name: str) -> str:
    n = os.path.basename(str(name).replace("\\", "/")).lower().strip()
    return n[:-4] if n.endswith(".exe") else n


# ================================================================ OS access (replaced by a fake in tests)

class Adapter:
    """Everything that touches the machine. Methods raise or return None when a thing is not available here."""

    def processes(self) -> list[dict]:
        """[{"pid": int, "name": str, "cmd": str}]"""
        out = []
        if WIN:
            r = subprocess.run(["tasklist", "/fo", "csv", "/nh"], capture_output=True, text=True, timeout=10, encoding="utf-8")
            for line in r.stdout.splitlines():
                p = [x.strip('"') for x in line.split('","')]
                if len(p) >= 2 and p[1].isdigit():
                    out.append({"pid": int(p[1]), "name": p[0], "cmd": p[0]})
        elif os.path.isdir("/proc"):
            for d in os.listdir("/proc"):
                if not d.isdigit():
                    continue
                try:
                    with open(f"/proc/{d}/cmdline", "rb") as f:
                        argv = [a for a in f.read().decode("utf-8", "replace").split("\0") if a]
                    with open(f"/proc/{d}/comm", encoding="utf-8") as f:
                        comm = f.read().strip()
                except OSError:
                    continue
                out.append({"pid": int(d), "name": comm, "cmd": " ".join(argv), "argv": argv})
        else:  # macOS
            r = subprocess.run(["ps", "-axo", "pid=,comm="], capture_output=True, text=True, timeout=10, encoding="utf-8")
            for line in r.stdout.splitlines():
                p = line.strip().split(None, 1)
                if len(p) == 2 and p[0].isdigit():
                    out.append({"pid": int(p[0]), "name": os.path.basename(p[1]), "cmd": p[1]})
        return out

    def fullscreen(self) -> bool:
        """Is the focused window fullscreen?"""
        if WIN:
            import ctypes
            from ctypes import wintypes
            u = ctypes.windll.user32
            hwnd = u.GetForegroundWindow()
            if not hwnd:
                return False
            r, m = wintypes.RECT(), wintypes.RECT()
            u.GetWindowRect(hwnd, ctypes.byref(r))
            m.right, m.bottom = u.GetSystemMetrics(0), u.GetSystemMetrics(1)
            cls = ctypes.create_unicode_buffer(256)
            u.GetClassNameW(hwnd, cls, 256)
            if cls.value in ("Progman", "WorkerW"):  # the desktop itself
                return False
            return r.left <= 0 and r.top <= 0 and r.right >= m.right and r.bottom >= m.bottom
        if shutil.which("hyprctl"):
            r = subprocess.run(["hyprctl", "activewindow", "-j"], capture_output=True, text=True, timeout=3, encoding="utf-8")
            try:
                return bool(json.loads(r.stdout).get("fullscreen"))
            except ValueError:
                return False
        if shutil.which("xdotool") and shutil.which("xprop"):
            wid = subprocess.run(["xdotool", "getactivewindow"], capture_output=True, text=True, timeout=3, encoding="utf-8").stdout.strip()
            if wid:
                st = subprocess.run(["xprop", "-id", wid, "_NET_WM_STATE"], capture_output=True, text=True, timeout=3, encoding="utf-8").stdout
                return "_NET_WM_STATE_FULLSCREEN" in st
        return False

    # -- notifications
    def dnd_get(self) -> bool | None:
        def run(*c):
            return subprocess.run(c, capture_output=True, text=True, timeout=4, encoding="utf-8").stdout.strip()
        if WIN:
            import winreg
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\PushNotifications") as k:
                    return winreg.QueryValueEx(k, "ToastEnabled")[0] == 0
            except OSError:
                return False
        if shutil.which("caelestia"):
            return "true" in run("caelestia", "shell", "notifs", "isDndEnabled")
        if shutil.which("dunstctl"):
            return run("dunstctl", "is-paused") == "true"
        if shutil.which("makoctl"):
            return "do-not-disturb" in run("makoctl", "mode").split()
        if shutil.which("swaync-client"):
            return run("swaync-client", "-D") == "true"
        if shutil.which("gsettings"):
            return run("gsettings", "get", "org.gnome.desktop.notifications", "show-banners") == "false"
        return None

    def dnd_set(self, on: bool) -> None:
        import quick
        quick.dnd(on)

    # -- sounds
    def sounds_get(self) -> bool | None:
        """True when event sounds are on."""
        if shutil.which("gsettings") and not WIN:
            out = subprocess.run(["gsettings", "get", "org.gnome.desktop.sound", "event-sounds"], capture_output=True,
                                 text=True, timeout=4, encoding="utf-8").stdout.strip()
            return {"true": True, "false": False}.get(out)
        return None

    def sounds_set(self, on: bool) -> None:
        subprocess.run(["gsettings", "set", "org.gnome.desktop.sound", "event-sounds", "true" if on else "false"],
                       capture_output=True, timeout=4)

    # -- audio device
    def audio_get(self) -> str | None:
        """Name (Linux) of the current default output, or None when it cannot be read."""
        if WIN or not shutil.which("wpctl"):
            return None
        st = subprocess.run(["wpctl", "status"], capture_output=True, text=True, timeout=4, encoding="utf-8").stdout
        if "Sinks:" not in st:
            return None
        part = st.split("Sinks:")[1].split("Sources:")[0]
        m = re.search(r"^\s*│?\s*\*\s*(\d+)\.\s+(.+?)\s*\[vol", part, re.M)
        return m.group(1) if m else None

    def audio_set(self, name_or_id: str) -> str:
        import quick
        if re.fullmatch(r"\d+", name_or_id) and not WIN:
            subprocess.run(["wpctl", "set-default", name_or_id], capture_output=True, timeout=4)
            return name_or_id
        return quick.audio_output(name_or_id)

    # -- services
    def unit_active(self, unit: str) -> bool:
        if WIN or not shutil.which("systemctl"):
            return False
        return subprocess.run(["systemctl", "--user", "is-active", "--quiet", unit], timeout=5).returncode == 0

    def unit_set(self, unit: str, on: bool) -> None:
        subprocess.run(["systemctl", "--user", "start" if on else "stop", unit], capture_output=True, timeout=20)

    # -- processes
    def terminate(self, pid: int) -> None:
        if WIN:
            subprocess.run(["taskkill", "/PID", str(pid)], capture_output=True, timeout=10)  # polite: no /F
        else:
            os.kill(pid, signal.SIGTERM)

    def launch(self, argv: list[str]) -> None:
        subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=not WIN)

    # -- CPU
    def governor_get(self) -> str | None:
        if WIN:
            out = subprocess.run(["powercfg", "/getactivescheme"], capture_output=True, text=True, timeout=5, encoding="utf-8").stdout
            m = re.search(r"([0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12})", out, re.I)
            return m.group(1) if m else None
        if shutil.which("powerprofilesctl"):
            return subprocess.run(["powerprofilesctl", "get"], capture_output=True, text=True, timeout=4, encoding="utf-8").stdout.strip() or None
        return None

    def governor_set(self, value: str) -> None:
        if WIN:
            subprocess.run(["powercfg", "/setactive", WIN_GOV.get(value.lower(), value)], capture_output=True, timeout=8)
        elif shutil.which("powerprofilesctl"):
            r = subprocess.run(["powerprofilesctl", "set", value], capture_output=True, text=True, timeout=5, encoding="utf-8")
            if r.returncode:
                raise RuntimeError(r.stderr.strip() or "powerprofilesctl failed")
        else:
            raise RuntimeError("no power profile tool")


# ================================================================ detection

def detect(procs: list[dict], cfg: dict, fullscreen: bool = False) -> str:
    """Why game mode should be on ('' when it should not). Pure: takes a process list."""
    names = {norm(x) for x in cfg.get("exes", [])}
    if cfg.get("obs", True):
        names |= set(OBS_EXES)
    for p in procs:
        n = norm(p.get("name", ""))
        if n in names:
            return f"{p.get('name')} is running"
    if cfg.get("steam", True):
        for p in procs:
            n = norm(p.get("name", ""))
            cmd = p.get("cmd", "")
            if n in NOT_GAMES or n.startswith(("steam", "pressure-vessel")):
                continue
            m = _APPID.search(cmd)
            if m and "steamapps" in cmd.replace("\\", "/").lower():
                return f"Steam game {m.group(1)} ({p.get('name')})"
            if "steamapps/common/" in cmd.replace("\\", "/").lower() and not cmd.lower().startswith(("steam ", "/usr/bin/steam")):
                return f"Steam game {p.get('name')}"
    if cfg.get("fullscreen") and fullscreen:
        return "a fullscreen window is in front"
    return ""


# ================================================================ the profile

_FLAGS: set[str] = set()


def paused(what: str) -> bool:
    """Other Nimbus code asks this before background work: ``if gamemode.paused("updates"): skip``."""
    return what in _FLAGS


def _state_dir() -> str:
    try:
        import quick
        return quick.STATE
    except Exception:  # noqa: BLE001
        return os.path.join(os.path.expanduser("~"), ".local", "state", "nimbus")


class GameMode:
    def __init__(self, adapter: Adapter | None = None, cfg: dict | None = None, state_path: str | None = None,
                 emit=None) -> None:
        self.ad = adapter or Adapter()
        self.cfg = dict(DEFAULTS)
        self.cfg.update(cfg or {})
        self.state_path = state_path or os.path.join(_state_dir(), "gamemode.json")
        self.emit = emit or (lambda *a, **k: None)
        self.lock = threading.RLock()
        self.on = False
        self.reason = ""
        self.undo: dict = {}
        self.manual = False       # the user said "game mode on": stays on until they say off
        self.suppressed = False   # the user said "off" while a game ran: do not switch back on for the same game
        self.misses = 0
        self._resume()

    # -- persistence
    def _save(self) -> None:
        try:
            os.makedirs(os.path.dirname(self.state_path), exist_ok=True)
            tmp = self.state_path + ".tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"on": self.on, "reason": self.reason, "undo": self.undo, "manual": self.manual}, f)
            os.replace(tmp, self.state_path)
        except OSError:
            pass

    def _resume(self) -> None:
        """A crash or restart mid-game left undo information: take it back over, so exit still reverts."""
        try:
            with open(self.state_path, encoding="utf-8") as f:
                st = json.load(f)
        except (OSError, ValueError):
            return
        if st.get("on"):
            self.on, self.reason, self.undo, self.manual = True, st.get("reason", ""), st.get("undo", {}), bool(st.get("manual"))
            self._flags()

    def _flags(self) -> None:
        _FLAGS.clear()
        if self.on:
            _FLAGS.update(self.cfg.get("pause", []))

    # -- on / off
    def enable(self, reason: str = "", manual: bool = False) -> list[str]:
        with self.lock:
            if self.on:
                if manual:
                    self.manual = True
                return []
            self.on, self.reason, self.manual, self.suppressed, self.misses = True, reason, manual, False, 0
            self.undo = {}
            done: list[str] = []
            c = self.cfg

            def step(key, label, fn):
                try:
                    r = fn()
                    if r:
                        done.append(label)
                except Exception as e:  # noqa: BLE001  one failing step must not stop the others
                    done.append(f"{label} failed ({str(e)[:60]})")

            def dnd():
                before = self.ad.dnd_get()
                if before is True:
                    return False  # already on: leave it on at exit
                self.ad.dnd_set(True)
                self.undo["dnd"] = True
                return True
            if c["dnd"]:
                step("dnd", "do not disturb", dnd)

            def sounds():
                before = self.ad.sounds_get()
                if before is not True:
                    return False
                self.ad.sounds_set(False)
                self.undo["sounds"] = True
                return True
            if c["mute_sounds"]:
                step("sounds", "notification sounds muted", sounds)

            def audio():
                before = self.ad.audio_get()
                self.ad.audio_set(c["audio_device"])
                if before is not None:
                    self.undo["audio"] = before
                return True
            if c["audio_device"]:
                step("audio", f"audio to {c['audio_device']}", audio)

            def units():
                stopped = []
                for u in c.get("units", []):
                    if self.ad.unit_active(u):
                        self.ad.unit_set(u, False)
                        stopped.append(u)
                if stopped:
                    self.undo["units"] = stopped
                return bool(stopped)
            if c.get("units"):
                step("units", "services paused", units)

            def kill():
                want = {norm(k) for k in c["kill"]}
                hit = [p for p in self.ad.processes() if norm(p["name"]) in want]
                for p in hit:
                    self.ad.terminate(p["pid"])
                if c["restart_killed"] and hit:
                    self.undo["restart"] = [p.get("argv") or p["cmd"].split() for p in hit]
                return bool(hit)
            if c["kill"]:
                step("kill", "background apps closed", kill)

            def gov():
                before = self.ad.governor_get()
                self.ad.governor_set(c["governor"])
                if before:
                    self.undo["governor"] = before
                return True
            if c["governor"]:
                step("governor", f"CPU profile {c['governor']}", gov)

            self._flags()
            if _FLAGS:
                done.append("updates and sync paused")
            self._save()
            self.emit("game_mode", {"on": True, "reason": reason, "did": done})
            return done

    def disable(self, manual: bool = False) -> list[str]:
        with self.lock:
            if not self.on:
                return []
            u, done = self.undo, []

            def back(label, fn):
                try:
                    fn()
                    done.append(label)
                except Exception as e:  # noqa: BLE001
                    done.append(f"{label} failed ({str(e)[:60]})")
            if u.get("dnd"):
                back("notifications back", lambda: self.ad.dnd_set(False))
            if u.get("sounds"):
                back("notification sounds back", lambda: self.ad.sounds_set(True))
            if u.get("audio"):
                back("audio device restored", lambda: self.ad.audio_set(u["audio"]))
            for unit in u.get("units", []):
                back(f"{unit} started", lambda unit=unit: self.ad.unit_set(unit, True))
            for argv in u.get("restart", []):
                back(f"{os.path.basename(argv[0])} restarted", lambda argv=argv: self.ad.launch(argv))
            if u.get("governor"):
                back("CPU profile restored", lambda: self.ad.governor_set(u["governor"]))
            self.on, self.reason, self.undo, self.manual = False, "", {}, False
            self.suppressed = manual  # "off" by hand: stay off until the game goes away
            self._flags()
            self._save()
            self.emit("game_mode", {"on": False, "did": done})
            return done

    # -- the loop
    def tick(self) -> str:
        """One check. Returns 'on', 'off' when it switched, else ''."""
        if not self.cfg["auto"] and not self.on:
            return ""
        try:
            why = detect(self.ad.processes(), self.cfg, self.ad.fullscreen() if self.cfg["fullscreen"] else False)
        except Exception:  # noqa: BLE001
            return ""
        with self.lock:
            if why:
                self.misses = 0
                if self.on or self.suppressed:
                    return ""
                self.enable(why)
                return "on"
            self.suppressed = False
            if self.on and not self.manual:
                self.misses += 1
                if self.misses >= int(self.cfg["grace"]):
                    self.disable()
                    return "off"
            return ""

    def run(self, stop: threading.Event | None = None) -> None:
        stop = stop or threading.Event()
        while not stop.wait(float(self.cfg["poll"])):
            self.tick()

    def status(self) -> str:
        return f"Game mode on ({self.reason or 'by hand'})" if self.on else "Game mode off"


# ================================================================ voice / quick commands

_GM: GameMode | None = None


def get(cfg: dict | None = None) -> GameMode:
    global _GM
    if _GM is None:
        if cfg is None:
            try:
                import quick
                cfg = quick._config().get("game_mode", {})
            except Exception:  # noqa: BLE001
                cfg = {}
        _GM = GameMode(cfg=cfg)
    return _GM


def command(on: bool | None, gm: GameMode | None = None) -> str:
    """'game mode on / off / (toggle)'. Returns the line to say."""
    gm = gm or get()
    if on is None:
        on = not gm.on
    if on:
        if gm.on:
            gm.manual = True
            return "Game mode already on"
        did = gm.enable("you asked", manual=True)
        return "Game mode on" + (": " + ", ".join(did) if did else "")
    if not gm.on:
        gm.suppressed = False
        return "Game mode already off"
    did = gm.disable(manual=True)
    return "Game mode off" + (": " + ", ".join(did) if did else "")


def start_watcher(cfg: dict | None = None, emit=None) -> threading.Thread | None:
    """Daemon hook: start the auto switch (unless turned off in config). Safe to call once."""
    if MAC and not (cfg or {}).get("macos"):
        return None  # macOS: detection works but there are no profile steps; stay out of the way
    gm = get(cfg)
    if emit:
        gm.emit = emit
    if not gm.cfg["auto"] and not gm.on:
        return None
    t = threading.Thread(target=gm.run, daemon=True, name="game-mode")
    t.start()
    return t
