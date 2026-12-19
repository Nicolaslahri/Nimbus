"""Event-triggered automations: "when X happens, do Y".

Triggers live in ~/.config/nimbus/triggers.toml (%APPDATA%\\nimbus on Windows):

    [[trigger]]
    name = "monitor-plugged"
    type = "display_connected"       # see TYPES
    match = "HDMI"                   # optional: only events whose subject contains this (case-insensitive, globs ok)
    action = "move chrome to {display}"   # a sentence Nimbus would run, or "routine:NAME"
    cooldown = 60                    # seconds before it can fire again
    enabled = true

    [routines.work]
    steps = ["open slack", "open terminal"]

The action is run exactly like something the user typed, so anything that needs confirmation (sending, posting,
purchases, deletions) still asks first. Events: {display} {window} {class} {workspace} {ssid} {device} {path} {name}
{level} are replaced in the action.

Sources are polled (or read from the Hyprland event socket) only for trigger types that are actually in use.
Everything is injectable so tests can feed synthetic events through Engine.dispatch().
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time

try:
    import tomllib
except ImportError:  # pragma: no cover  (Python < 3.11)
    tomllib = None

HOME = os.path.expanduser("~")
WIN = sys.platform.startswith("win")
MAC = sys.platform == "darwin"
if WIN:
    CONFIG_DIR = os.path.join(os.environ.get("APPDATA") or os.path.join(HOME, "AppData", "Roaming"), "nimbus")
else:
    CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(HOME, ".config")), "nimbus")
PATH = os.path.join(CONFIG_DIR, "triggers.toml")

# type -> (what it needs to be told, default cooldown seconds)
TYPES = {
    "file_saved": ("path", 5),
    "display_connected": ("display", 30),
    "display_disconnected": ("display", 30),
    "window_opened": ("class", 5),
    "workspace_changed": ("workspace", 5),
    "wifi_joined": ("ssid", 60),
    "usb_plugged": ("device", 15),
    "battery_below": ("level", 900),
    "app_opened": ("name", 15),
    "download_finished": ("path", 3),
    "process_exit": ("name", 15),
}
SUBJECT = {  # which event field the "match" filter is compared against
    "file_saved": "path", "display_connected": "display", "display_disconnected": "display",
    "window_opened": "class", "workspace_changed": "workspace", "wifi_joined": "ssid", "usb_plugged": "device",
    "battery_below": "name", "app_opened": "name", "download_finished": "path", "process_exit": "name",
}


# ---------------------------------------------------------------------------------------------------- config

def _q(s) -> str:
    return json.dumps(str(s), ensure_ascii=False)


def _val(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, list):
        return "[" + ", ".join(_val(x) for x in v) + "]"
    return _q(v)


def dumps(cfg: dict) -> str:
    """The tiny subset of TOML triggers.toml uses ([[trigger]] and [routines.NAME])."""
    out = []
    for t in cfg.get("trigger", []):
        out.append("[[trigger]]")
        out += [f"{k} = {_val(v)}" for k, v in t.items()]
        out.append("")
    for name, r in cfg.get("routines", {}).items():
        out.append(f"[routines.{_q(name)}]")
        out += [f"{k} = {_val(v)}" for k, v in r.items()]
        out.append("")
    return "\n".join(out)


def load(path: str = PATH) -> dict:
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError:
        return {"trigger": [], "routines": {}}
    if tomllib is None:
        return {"trigger": [], "routines": {}}
    try:
        data = tomllib.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return {"trigger": [], "routines": {}}
    data.setdefault("trigger", [])
    data.setdefault("routines", {})
    return data


def save(cfg: dict, path: str = PATH) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(dumps(cfg))
    if not WIN:
        os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:40] or "trigger"


# ---------------------------------------------------------------------------------------------------- engine

class Engine:
    """Matches events against the configured triggers, applies per-trigger cooldowns, runs the bound action."""

    def __init__(self, runner, path: str = PATH, clock=time.time, notify=None, autoload: bool = True) -> None:
        self.runner = runner      # runner(text) -> anything; called once per step of an action
        self.path = path
        self.clock = clock
        self.notify = notify      # notify(trigger_name, action_text)
        self.cfg: dict = {"trigger": [], "routines": {}}
        self.mtime = -1.0
        self.last: dict[str, float] = {}     # trigger name -> time it last fired
        self.below: dict[str, bool] = {}     # battery triggers: already below the level (fire on the way down only)
        self.log: list[tuple[float, str, str]] = []
        self.lock = threading.RLock()
        if autoload:
            self.reload(force=True)

    def reload(self, force: bool = False) -> None:
        try:
            m = os.path.getmtime(self.path)
        except OSError:
            m = 0.0
        if not force and m == self.mtime:
            return
        self.mtime = m
        self.cfg = load(self.path)

    def triggers(self) -> list[dict]:
        self.reload()
        return [t for t in self.cfg.get("trigger", []) if isinstance(t, dict) and t.get("type") in TYPES]

    def needed(self) -> set[str]:
        return {t["type"] for t in self.triggers() if t.get("enabled", True)}

    def steps(self, action: str) -> list[str]:
        m = re.match(r"^routine:\s*(.+)$", action.strip(), re.I)
        if not m:
            return [action]
        r = self.cfg.get("routines", {}).get(m.group(1).strip())
        if not isinstance(r, dict):
            return []
        s = r.get("steps", [])
        return [str(x) for x in s] if isinstance(s, list) else []

    @staticmethod
    def fill(text: str, data: dict) -> str:
        return re.sub(r"\{(\w+)\}", lambda m: str(data.get(m.group(1), m.group(0))), text)

    @staticmethod
    def matches(t: dict, etype: str, data: dict) -> bool:
        if t.get("type") != etype or not t.get("enabled", True):
            return False
        want = str(t.get("match", "")).strip()
        if etype == "file_saved" and t.get("path"):
            folder = os.path.expanduser(str(t["path"]))
            p = str(data.get("path", ""))
            if not (p == folder or p.startswith(folder.rstrip("/\\") + os.sep)):
                return False
            if not want:
                return True
        if etype == "battery_below":
            return True
        if not want:
            return True
        subject = str(data.get(SUBJECT[etype], "")).lower()
        w = want.lower()
        return fnmatch.fnmatch(subject, w) if any(c in w for c in "*?[") else w in subject

    def dispatch(self, etype: str, **data) -> list[str]:
        """An event happened. Returns the names of the triggers that fired."""
        fired = []
        with self.lock:
            for t in self.triggers():
                name = str(t.get("name") or slug(f"{t['type']}-{t.get('match', '')}"))
                ev = data
                if t["type"] != etype:
                    continue
                if etype == "battery_below":
                    level = float(t.get("level", 20))
                    pct = float(data.get("pct", 100))
                    was = self.below.get(name, False)
                    now_below = pct < level and not data.get("charging")
                    self.below[name] = now_below
                    if not (now_below and not was and t.get("enabled", True)):
                        continue
                    ev = {**data, "level": int(level)}
                elif not self.matches(t, etype, data):
                    continue
                cool = float(t.get("cooldown", TYPES[t["type"]][1]))
                now = self.clock()
                if name in self.last and now - self.last[name] < cool:
                    continue
                self.last[name] = now
                action = str(t.get("action", "")).strip()
                self.log.append((now, name, action))
                self.log = self.log[-50:]
                fired.append(name)
                for step in self.steps(action):
                    try:
                        self.runner(self.fill(step, ev))
                    except Exception as e:  # noqa: BLE001  (one bad action must not stop the rest)
                        print(f"[triggers] {name}: {e}", file=sys.stderr)
                if self.notify:
                    try:
                        self.notify(name, self.fill(action, ev))
                    except Exception:  # noqa: BLE001
                        pass
        return fired


# ---------------------------------------------------------------------------------------------------- sources
# Each poller has .interval (seconds) and .poll() -> [(event type, data)]. The first poll only takes a baseline.

def _run(*cmd: str, timeout: float = 5) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, encoding="utf-8").stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def _ps(script: str) -> str:
    return _run("powershell", "-NoProfile", "-NonInteractive", "-Command", script, timeout=15)


class FolderPoller:
    """New or changed files under a folder (inotify-free: a cheap mtime scan, same on every OS)."""
    TEMP = (".crdownload", ".part", ".tmp", ".download", ".opdownload", ".partial", "~")

    def __init__(self, root: str, scan=None, interval: float = 2.0, limit: int = 5000) -> None:
        self.root, self.interval, self.limit = os.path.expanduser(root), interval, limit
        self.scan = scan or self._scan
        self.seen: dict[str, tuple] | None = None

    def _scan(self) -> dict[str, tuple]:
        out: dict[str, tuple] = {}
        for base, dirs, files in os.walk(self.root):
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            for f in files:
                p = os.path.join(base, f)
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                out[p] = (st.st_mtime, st.st_size)
                if len(out) >= self.limit:
                    return out
        return out

    def changed(self) -> list[str]:
        now = self.scan()
        old, self.seen = self.seen, now
        if old is None:
            return []
        return sorted(p for p, v in now.items() if old.get(p) != v and not p.endswith(self.TEMP))

    def poll(self) -> list[tuple[str, dict]]:
        return [("file_saved", {"path": p, "name": os.path.basename(p)}) for p in self.changed()]


class DownloadPoller(FolderPoller):
    """A file in Downloads that stopped growing and is not a browser's temporary name: the download finished."""

    def __init__(self, root: str = "", **kw) -> None:
        super().__init__(root or os.path.join(HOME, "Downloads"), **kw)
        self.pending: dict[str, int] = {}
        self.done: set[str] = set()

    def poll(self) -> list[tuple[str, dict]]:
        now = self.scan()
        if self.seen is None:      # baseline: what is already there is not a new download
            self.seen = now
            self.done = set(now)
            return []
        out = []
        for p, (_m, size) in now.items():
            if p in self.done or p.endswith(self.TEMP) or size == 0:
                continue
            if self.pending.get(p) == size:     # same size two polls running
                self.done.add(p)
                self.pending.pop(p, None)
                out.append(("download_finished", {"path": p, "name": os.path.basename(p)}))
            else:
                self.pending[p] = size
        self.seen = now
        return out


def parse_hypr_line(line: str) -> tuple[str, dict] | None:
    """One line of Hyprland's socket2 (EVENT>>DATA) as a trigger event, or None."""
    ev, sep, data = line.strip().partition(">>")
    if not sep:
        return None
    if ev == "monitoraddedv2":
        p = data.split(",", 2)
        return "display_connected", {"display": p[1] if len(p) > 1 else data, "name": p[1] if len(p) > 1 else data}
    if ev == "monitoradded":
        return "display_connected", {"display": data, "name": data}
    if ev == "monitorremoved":
        return "display_disconnected", {"display": data, "name": data}
    if ev == "openwindow":
        p = data.split(",", 3)
        if len(p) >= 3:
            return "window_opened", {"window": p[3] if len(p) > 3 else "", "class": p[2], "name": p[2],
                                     "workspace": p[1], "address": p[0]}
    if ev in ("workspace", "workspacev2"):
        p = data.split(",", 1)
        ws = p[1] if ev == "workspacev2" and len(p) > 1 else p[0]
        return "workspace_changed", {"workspace": ws, "name": ws}
    return None


class HyprSource:
    """Reads Hyprland's event socket (.socket2.sock). Runs in its own thread; reconnects if the socket drops."""

    def __init__(self, emit, sock_path: str | None = None) -> None:
        self.emit = emit
        self.sock_path = sock_path or self.find()
        self.stopped = False

    @staticmethod
    def find() -> str | None:
        sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
        run = os.environ.get("XDG_RUNTIME_DIR")
        if not (sig and run):
            return None
        p = os.path.join(run, "hypr", sig, ".socket2.sock")
        return p if os.path.exists(p) else None

    def feed(self, line: str) -> None:
        ev = parse_hypr_line(line)
        if ev:
            self.emit(ev[0], **ev[1])

    def run(self) -> None:
        while not self.stopped and self.sock_path:
            try:
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s.connect(self.sock_path)
                buf = b""
                while not self.stopped:
                    chunk = s.recv(4096)
                    if not chunk:
                        break
                    buf += chunk
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        self.feed(line.decode("utf-8", "replace"))
            except OSError:
                pass
            time.sleep(2)

    def start(self) -> None:
        if self.sock_path:
            threading.Thread(target=self.run, daemon=True).start()


class DisplayPoller:
    """Monitors connected, for desktops without Hyprland's socket (other Linux sessions, Windows)."""
    interval = 3.0

    def __init__(self, read=None) -> None:
        self.read = read or self._read
        self.known: set[str] | None = None

    @staticmethod
    def _read() -> set[str]:
        if WIN:
            out = _ps("Get-CimInstance -Namespace root\\wmi -ClassName WmiMonitorID | ForEach-Object "
                      "{ ($_.UserFriendlyName | Where-Object {$_ -ne 0} | ForEach-Object {[char]$_}) -join '' }")
            return {l.strip() or "Display" for l in out.splitlines() if l.strip()}
        names = set()
        base = "/sys/class/drm"
        for d in os.listdir(base) if os.path.isdir(base) else []:
            try:
                if open(f"{base}/{d}/status", encoding="utf-8").read().strip() == "connected":
                    names.add(re.sub(r"^card\d+-", "", d))
            except OSError:
                pass
        return names

    def poll(self) -> list[tuple[str, dict]]:
        now = set(self.read())
        old, self.known = self.known, now
        if old is None:
            return []
        return [("display_connected", {"display": n, "name": n}) for n in sorted(now - old)] + \
               [("display_disconnected", {"display": n, "name": n}) for n in sorted(old - now)]


class WifiPoller:
    interval = 5.0

    def __init__(self, read=None) -> None:
        self.read = read or self.current_ssid
        self.ssid: str | None = None

    @staticmethod
    def current_ssid() -> str:
        if WIN:
            m = re.search(r"^\s*SSID\s*:\s*(.+)$", _run("netsh", "wlan", "show", "interfaces"), re.M)
            return m.group(1).strip() if m else ""
        if MAC:
            m = re.search(r"Current Network: (.+):", _run("networksetup", "-getairportnetwork", "en0"))
            return m.group(1).strip() if m else ""
        for line in _run("nmcli", "-t", "-f", "active,ssid", "dev", "wifi").splitlines():
            if line.startswith("yes:"):
                return line[4:].replace("\\:", ":").strip()
        return _run("iwgetid", "-r").strip()

    def poll(self) -> list[tuple[str, dict]]:
        now = self.read() or ""
        old, self.ssid = self.ssid, now
        if old is None or not now or now == old:
            return []
        return [("wifi_joined", {"ssid": now, "name": now})]


class UsbPoller:
    interval = 3.0

    def __init__(self, read=None) -> None:
        self.read = read or self._read
        self.known: set[str] | None = None

    @staticmethod
    def _read() -> set[str]:
        if WIN:
            out = _ps("Get-PnpDevice -PresentOnly | Where-Object { $_.InstanceId -like 'USB\\VID*' } | "
                      "ForEach-Object { $_.FriendlyName }")
            return {l.strip() for l in out.splitlines() if l.strip()}
        if MAC:
            return set(re.findall(r"^\s{8}(\S.*):$", _run("system_profiler", "SPUSBDataType"), re.M))
        found = set()
        base = "/sys/bus/usb/devices"
        for d in os.listdir(base) if os.path.isdir(base) else []:
            if ":" in d or d.startswith("usb"):
                continue
            def rd(f):
                try:
                    return open(f"{base}/{d}/{f}", encoding="utf-8").read().strip()
                except OSError:
                    return ""
            vid, pid = rd("idVendor"), rd("idProduct")
            if vid:
                found.add(rd("product") or f"{vid}:{pid}")
        return found

    def poll(self) -> list[tuple[str, dict]]:
        now = set(self.read())
        old, self.known = self.known, now
        if old is None:
            return []
        return [("usb_plugged", {"device": n, "name": n}) for n in sorted(now - old)]


class BatteryPoller:
    interval = 30.0

    def __init__(self, read=None) -> None:
        self.read = read or self._read

    @staticmethod
    def _read() -> list[dict]:
        try:
            import quick
            return quick.batteries()
        except Exception:  # noqa: BLE001
            return []

    def poll(self) -> list[tuple[str, dict]]:
        return [("battery_below", {"pct": b["pct"], "charging": b.get("charging", False), "name": b["name"]})
                for b in self.read() if not b.get("device")]


def list_processes() -> list[str]:
    if WIN:
        out = _run("tasklist", "/fo", "csv", "/nh", timeout=10)
        return [l.split('","')[0].strip('"') for l in out.splitlines() if l]
    if MAC:
        return [os.path.basename(l.strip()) for l in _run("ps", "-axo", "comm=").splitlines() if l.strip()]
    names = []
    for pid in os.listdir("/proc"):
        if pid.isdigit():
            try:
                names.append(open(f"/proc/{pid}/comm", encoding="utf-8").read().strip())
            except OSError:
                pass
    return names


class ProcessPoller:
    """app_opened when a process name appears with none running before; process_exit when the last one is gone."""
    interval = 3.0

    def __init__(self, read=None, want_open: bool = True, want_exit: bool = True) -> None:
        self.read, self.want_open, self.want_exit = read or list_processes, want_open, want_exit
        self.known: set[str] | None = None

    def poll(self) -> list[tuple[str, dict]]:
        now = set(self.read())
        old, self.known = self.known, now
        if old is None:
            return []
        out = []
        if self.want_open:
            out += [("app_opened", {"name": n}) for n in sorted(now - old)]
        if self.want_exit:
            out += [("process_exit", {"name": n}) for n in sorted(old - now)]
        return out


# ---------------------------------------------------------------------------------------------------- supervisor

class Triggers:
    """Owns the Engine and the sources. start() runs one background thread; only sources that triggers need are polled."""

    def __init__(self, runner, notify=None, path: str = PATH, pollers=None, hypr: HyprSource | None = None,
                 clock=time.time) -> None:
        self.engine = Engine(runner, path, clock=clock, notify=notify)
        self.clock = clock
        self.custom = pollers          # tests: {type: poller}; skips the real sources
        self.pollers: dict[str, object] = {}
        self.due: dict[str, float] = {}
        self.hypr = hypr
        self.stopped = False

    def _make(self, key: str, need: set[str]):
        folders = [t for t in self.engine.triggers() if t["type"] == "file_saved" and t.get("enabled", True)]
        if key == "display":
            return DisplayPoller()
        if key == "wifi":
            return WifiPoller()
        if key == "usb":
            return UsbPoller()
        if key == "battery":
            return BatteryPoller()
        if key == "downloads":
            return DownloadPoller()
        if key == "process":
            return ProcessPoller(want_open="app_opened" in need, want_exit="process_exit" in need)
        return None

    def tick(self) -> None:
        """Poll whatever is due; feed events to the engine. Called by the loop (and directly by tests)."""
        need = self.engine.needed()
        wanted = {"wifi_joined": "wifi", "usb_plugged": "usb", "battery_below": "battery",
                  "download_finished": "downloads", "app_opened": "process", "process_exit": "process"}
        keys = {wanted[t] for t in need if t in wanted}
        if need & {"display_connected", "display_disconnected"} and not (self.hypr and self.hypr.sock_path):
            keys.add("display")
        now = self.clock()
        for key in keys:
            if key not in self.pollers:
                p = (self.custom or {}).get(key) or self._make(key, need)
                if p is None:
                    continue
                self.pollers[key] = p
            if now < self.due.get(key, 0):
                continue
            p = self.pollers[key]
            self.due[key] = now + getattr(p, "interval", 3.0)
            self._feed(p, key)
        # one folder poller per configured folder
        for t in self.engine.triggers():
            if t["type"] != "file_saved" or not t.get("enabled", True) or not t.get("path"):
                continue
            key = "folder:" + os.path.expanduser(str(t["path"]))
            if key not in self.pollers:
                self.pollers[key] = (self.custom or {}).get(key) or FolderPoller(str(t["path"]))
            if now >= self.due.get(key, 0):
                self.due[key] = now + self.pollers[key].interval
                self._feed(self.pollers[key], key)

    def _feed(self, poller, key: str) -> None:
        try:
            events = poller.poll()
        except Exception as e:  # noqa: BLE001
            print(f"[triggers] {key} poll failed: {e}", file=sys.stderr)
            return
        for etype, data in events:
            self.engine.dispatch(etype, **data)

    def emit(self, etype: str, **data) -> None:
        self.engine.dispatch(etype, **data)

    def start(self) -> None:
        if self.hypr is None and not WIN:
            self.hypr = HyprSource(self.emit)
        if self.hypr and self.hypr.sock_path and not self.custom:
            self.hypr.start()

        def loop():
            while not self.stopped:
                try:
                    self.tick()
                except Exception as e:  # noqa: BLE001
                    print(f"[triggers] tick failed: {e}", file=sys.stderr)
                time.sleep(1)
        threading.Thread(target=loop, daemon=True).start()


# ---------------------------------------------------------------------------------------------------- voice

LEAD = r"^(?:when|whenever|if|every time|each time|once)\s+"
SPLIT = re.compile(LEAD + r"(.+?)\s*(?:,\s*(?:then\s+)?|\s+then\s+)(.+)$", re.I)
DISPLAY_WORD = r"(?:monitor|display|screen|external (?:monitor|display))"
CONDITIONS = [  # (regex on the "when" clause, builder)
    (r"^(?:i\s+)?(?:plug|plugs|plugged|hook|hooks|connect|connects)\s+(?:in|up)?\s*(?:my |the |an? )?" + DISPLAY_WORD + r"(?:\s+(?:in|up))?$",
     lambda m: ("display_connected", {})),
    (r"^(?:my |the |an? )?" + DISPLAY_WORD + r"\s+(?:is |gets |get )?(?:plugged in|connected|connects|plugs in)$",
     lambda m: ("display_connected", {})),
    (r"^(?:i\s+)?(?:unplug|disconnect)\s+(?:my |the |an? )?" + DISPLAY_WORD + r"$|^(?:my |the |an? )?" + DISPLAY_WORD +
     r"\s+(?:is |gets )?(?:unplugged|disconnected|disconnects)$",
     lambda m: ("display_disconnected", {})),
    (r"^(?:i\s+)?(?:join|joined|connect(?:ed)?(?: to)?)\s+(?:the\s+)?(?:wi-?fi|network)\s*(?:called |named )?[\"']?(.+?)[\"']?$",
     lambda m: ("wifi_joined", {"match": m.group(1)})),
    (r"^(?:i\s+)?(?:join|joined|connect(?:ed)? to)\s+(?:the\s+)?[\"']?(.+?)[\"']?\s+(?:wi-?fi|network)$",
     lambda m: ("wifi_joined", {"match": m.group(1)})),
    (r"^(?:i\s+)?(?:plug|plugs|plugged)\s+in\s+(?:a |an |my |the )?usb(?:\s+(?:drive|stick|device|disk|key))?$|"
     r"^(?:a |an |my |the )?usb(?:\s+(?:drive|stick|device|disk|key))?\s+(?:is |gets )?(?:plugged in|connected)$",
     lambda m: ("usb_plugged", {})),
    (r"^(?:my |the )?battery\s+(?:drops|dropped|goes|falls|gets|is|gets down)?\s*(?:below|under|to)\s+(\d{1,3})\s*(?:%|percent)?$",
     lambda m: ("battery_below", {"level": int(m.group(1))})),
    (r"^(?:a |the |my |any )?downloads?\s+(?:finish(?:es)?|complete[sd]?|is done|are done|ends?)$",
     lambda m: ("download_finished", {})),
    (r"^(?:a |the )?file\s+(?:is\s+)?saved\s+(?:in|to)\s+(?:the\s+)?(?:folder\s+)?(\S+)$",
     lambda m: ("file_saved", {"path": m.group(1)})),
    (r"^(?:i\s+)?(?:open|opens|launch|launches|start|starts)\s+(?:the\s+)?(?:app\s+)?([\w. -]+?)(?:\s+app)?$",
     lambda m: ("app_opened", {"match": m.group(1).strip()})),
    (r"^(?:a |the )?(?:window|new window)\s+(?:for\s+)?(?:opens|opened)\s*(?:for\s+)?([\w.-]*)$|^([\w.-]+)\s+window\s+opens$",
     lambda m: ("window_opened", {"match": m.group(1) or m.group(2) or ""})),
    (r"^(?:the\s+)?(?:process\s+)?([\w.-]+?)(?:\s+process)?\s+(?:exits|quits|closes|finishes|stops|ends|is done)$",
     lambda m: ("process_exit", {"match": m.group(1)})),
]


def parse_voice(text: str) -> dict | None:
    """'when I plug in the monitor, move Chrome to it' -> a trigger dict (not saved), or None if not a trigger."""
    t = re.sub(r"\s+", " ", text.strip().rstrip(".!?").strip())
    t = re.sub(r"^(?:hey\s+)?(?:nimbus[, ]+)?(?:please\s+)?", "", t, flags=re.I)
    m = SPLIT.match(t)
    if not m:
        return None
    clause, action = m.group(1).strip(), re.sub(r"^(?:please\s+)", "", m.group(2).strip(), flags=re.I)
    for rx, build in CONDITIONS:
        c = re.match(rx, clause, re.I)
        if not c:
            continue
        etype, extra = build(c)
        if etype == "app_opened" and re.match(r"^(?:a |any )", clause, re.I):
            continue
        if etype == "battery_below" and not 1 <= extra["level"] <= 100:
            return None
        pron = {"display_connected": "{display}", "display_disconnected": "{display}", "wifi_joined": "{ssid}",
                "usb_plugged": "{device}", "download_finished": "{path}", "file_saved": "{path}",
                "window_opened": "{window}"}.get(etype)
        if pron:
            action = re.sub(r"\b(to|on|with|into|in) (?:it|that|them|there)$", rf"\1 {pron}", action)
            action = re.sub(r"\b(open|show|move|play|read|run|sort|copy|unzip|extract) (?:it|that|them)\b", rf"\1 {pron}", action)
        return {"type": etype, "action": action, **extra}
    return None


def add(spec: dict, path: str = PATH) -> dict:
    """Save a trigger from parse_voice(); returns the stored trigger (with its unique name)."""
    cfg = load(path)
    names = {t.get("name") for t in cfg["trigger"]}
    base = slug(f"{spec['type']} {spec.get('match') or spec.get('path') or ''}")
    name, n = base, 2
    while name in names:
        name, n = f"{base}-{n}", n + 1
    t = {"name": name, "type": spec["type"]}
    for k in ("match", "path", "level"):
        if spec.get(k) not in (None, ""):
            t[k] = spec[k]
    t.update(action=spec["action"], cooldown=TYPES[spec["type"]][1], enabled=True)
    cfg["trigger"].append(t)
    save(cfg, path)
    return t


def find(name: str, cfg: dict) -> dict | None:
    want = slug(name)
    ts = [t for t in cfg["trigger"] if isinstance(t, dict)]
    for t in ts:
        if slug(str(t.get("name", ""))) == want:
            return t
    hits = [t for t in ts if want and want in slug(str(t.get("name", "")) + " " + str(t.get("type", "")))]
    return hits[0] if len(hits) == 1 else None


def set_enabled(name: str, on: bool, path: str = PATH) -> str:
    cfg = load(path)
    t = find(name, cfg)
    if not t:
        return f"I have no trigger called {name}"
    t["enabled"] = on
    save(cfg, path)
    return f"Trigger {t['name']} {'on' if on else 'off'}"


def describe(t: dict) -> str:
    what = t["type"].replace("_", " ")
    sub = t.get("match") or t.get("path") or (f"below {t['level']}%" if t.get("level") else "")
    return f"{t.get('name')}: {what}{' ' + str(sub) if sub else ''} -> {t.get('action')}" + ("" if t.get("enabled", True) else " (off)")


def list_text(path: str = PATH) -> str:
    ts = load(path)["trigger"]
    return "No triggers yet. Say \"when I plug in the monitor, move Chrome to it\"." if not ts else \
        f"{len(ts)} trigger{'s' if len(ts) != 1 else ''}: " + "; ".join(describe(t) for t in ts)


def voice_rule(text: str) -> dict | None:
    """What quick.py's matcher calls for any sentence: an args dict for run(), or None."""
    t = re.sub(r"^(?:hey\s+)?(?:nimbus[, ]+)?(?:please\s+)?", "", re.sub(r"\s+", " ", text.strip().rstrip(".!?")), flags=re.I)
    if re.match(r"^(?:list|show|what are)\s+(?:me\s+)?(?:all\s+)?(?:my\s+)?triggers$|^what triggers do i have$|^(?:list|show)\s+(?:my\s+)?automations$", t, re.I):
        return {"do": "trigger", "op": "list"}
    m = re.match(r"^(disable|turn off|pause|enable|turn on|resume)\s+(?:the\s+)?(?:trigger|automation)\s+(.+?)$|"
                 r"^(disable|turn off|pause|enable|turn on|resume)\s+(?:the\s+)?(.+?)\s+(?:trigger|automation)$", t, re.I)
    if m:
        verb, name = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
        return {"do": "trigger", "op": "enable" if verb.lower() in ("enable", "turn on", "resume") else "disable", "name": name}
    spec = parse_voice(t)
    return {"do": "trigger", "op": "create", "spec": spec} if spec else None


def voice_run(a: dict, path: str = PATH) -> dict:
    op = a.get("op")
    if op == "list":
        text = list_text(path)
        return {"say": text if len(text) < 160 else text.split(":")[0], "card": {"type": "info", "icon": "bolt",
                "title": "Triggers", "text": text}}
    if op in ("enable", "disable"):
        return {"say": set_enabled(a["name"], op == "enable", path)}
    t = add(a["spec"], path)
    return {"say": f"Trigger saved: {describe(t)}",
            "card": {"type": "info", "icon": "bolt", "title": "Trigger saved", "text": describe(t)}}
