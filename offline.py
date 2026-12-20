"""Offline mode for Nimbus: notice there is no internet, keep working on the PC, queue what needs the net.

Standard library only, no side effects on import, so voice/listen.py, nimbusd.py and the tests can all load it.

* Connectivity:  Connectivity watches the network (TCP connects to a few well-known addresses; no DNS, no data sent).
                 The config key "offline_mode" is "auto" (default), "on" (always offline, e.g. on a metered link or
                 for privacy) or "off" (never switch).
* Routing:       a cloud model (Claude CLI, API keys) is swapped for a local one (Ollama, LM Studio, a home server on
                 the LAN) for as long as the net is down. Speech recognition is already local (faster-whisper); this
                 module only makes it start without a download. Spoken replies use the system's own speech engine.
* Queue:         requests that need the internet (weather, web, messages, downloads...) are kept in a small file
                 and offered again when the net is back. Nothing runs by itself: messages are sent only when the
                 user names that item.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid

# Well-known anycast addresses: a TCP handshake to one of them proves the route to the internet is up.
PROBES = [("1.1.1.1", 443), ("8.8.8.8", 53), ("9.9.9.9", 443)]


# ---------------------------------------------------------------- where is this address?
def is_private_host(host: str) -> bool:
    """Reachable without the internet: this PC, the home LAN, a .local / .home / .lan / .internal name."""
    host = (host or "").strip().strip("[]").lower()
    if not host:
        return False
    if host == "localhost" or host.endswith((".local", ".localhost", ".home", ".lan", ".internal", ".test")):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return "." not in host  # a bare machine name ("homeserver")
    return ip.is_loopback or ip.is_private or ip.is_link_local


def host_of(url: str) -> str:
    m = re.match(r"^(?:[a-z][a-z0-9+.-]*://)?(?:[^@/]*@)?(\[[^\]]+\]|[^:/?#]+)", (url or "").strip(), re.I)
    return m.group(1) if m else ""


# ---------------------------------------------------------------- connectivity
def tcp_probe(timeout: float = 1.5) -> bool:
    for host, port in PROBES:
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except OSError:
            continue
    return False


def parse_mode(value) -> str:
    """The config's "offline_mode": auto | on | off (also True/False)."""
    if value is True:
        return "on"
    if value is False:
        return "off"
    v = str(value or "auto").strip().lower()
    return v if v in ("auto", "on", "off") else "auto"


class Connectivity:
    """Online or not, with a little hysteresis: it takes `fails` failed checks in a row to go offline (one lost
    packet is not an outage) and one good check to come back."""

    def __init__(self, probe=tcp_probe, mode="auto", fails: int = 2) -> None:
        self.probe, self.mode, self.fails_needed = probe, parse_mode(mode), fails
        self._fails = 0
        self._online = True
        self._lock = threading.Lock()
        self.on_change = None
        self._stop = threading.Event()

    @property
    def offline(self) -> bool:
        if self.mode == "on":
            return True
        if self.mode == "off":
            return False
        return not self._online

    def set_mode(self, mode) -> bool:
        """Returns True when the offline state changed because of it."""
        before = self.offline
        self.mode = parse_mode(mode)
        return before != self.offline

    def check(self) -> bool:
        """One probe. Returns True when `offline` changed."""
        before = self.offline
        try:
            ok = bool(self.probe())
        except Exception:  # noqa: BLE001  (a probe must never take Nimbus down)
            ok = False
        with self._lock:
            if ok:
                self._fails, self._online = 0, True
            else:
                self._fails += 1
                if self._fails >= self.fails_needed:
                    self._online = False
        return before != self.offline

    def start(self, on_change, fast: float = 4.0, slow: float = 20.0) -> None:
        """Watch in a background thread: often while offline (so the way back is noticed), seldom while online."""
        self.on_change = on_change

        def run():
            while not self._stop.is_set():
                if self.mode != "auto":
                    self._stop.wait(2)
                    continue
                if self.check():
                    try:
                        on_change(self.offline)
                    except Exception:  # noqa: BLE001
                        pass
                self._stop.wait(fast if (self._fails or not self._online) else slow)
        threading.Thread(target=run, daemon=True, name="nimbus-net").start()

    def stop(self) -> None:
        self._stop.set()


# ---------------------------------------------------------------- is there a network at all?
_SKIP_IFACES = ("lo", "docker", "veth", "br-", "virbr", "tailscale", "tun", "tap", "zt", "wg")


def link_up() -> bool | None:
    """Is any real network link up (Wi-Fi, Ethernet)? False = this computer is not connected to anything, which is a different
    story from 'the internet is down' (a router with no uplink still has a link). None = cannot tell."""
    try:
        if sys.platform.startswith("linux"):
            base = "/sys/class/net"
            for name in os.listdir(base):
                if name == "lo" or name.startswith(_SKIP_IFACES[1:]):
                    continue
                try:
                    with open(f"{base}/{name}/operstate", encoding="ascii") as f:
                        if f.read().strip() == "up":
                            return True
                except OSError:
                    continue
            return False
        # Windows / macOS: this machine has an address on a real interface (loopback and 169.254 self-assigned do not count)
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith(("127.", "169.254.")):
                return True
        return False
    except OSError:
        return None


_NET_TOOLS = (["nm-connection-editor"], ["gnome-control-center", "network"], ["kcmshell6", "kcm_networkmanagement"],
              ["kcmshell5", "kcm_networkmanagement"], ["cinnamon-settings", "network"], ["xfce4-settings-manager"])


def open_network_settings(platform: str = "", which=shutil.which, popen=subprocess.Popen) -> bool:
    """Open the system's own network page. True when something was started."""
    plat = platform or sys.platform
    try:
        if plat.startswith("win"):
            os.startfile("ms-settings:network")  # type: ignore[attr-defined]  # noqa: S606
            return True
        if plat == "darwin":
            popen(["open", "x-apple.systempreferences:com.apple.Network-Settings.extension"])
            return True
        for cmd in _NET_TOOLS:
            if which(cmd[0]):
                popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                return True
    except (OSError, AttributeError):
        return False
    return False


# ---------------------------------------------------------------- what needs the internet?
_MSG = re.compile(r"^\W*(?:(?:hey\s+)?nimbus\W+)?(?:send|text|message|dm|email|e-mail|whatsapp|reply)\b|"
                  r"\b(?:whatsapp|discord|telegram|slack|gmail|e-mail|email)\b", re.I)
_MEDIA = re.compile(r"\b(?:play|put on|queue)\b.+\b(?:on|from|in)\s+(?:spotify|youtube|soundcloud)\b|\byoutube\b|"
                    r"\b(?:netflix|twitch|soundcloud)\b", re.I)
_DOWNLOAD = re.compile(r"\b(?:download|install|upgrade|git (?:clone|pull|push)|pip install|npm install|"
                       r"update (?:the )?(?:system|packages|apps?|software))\b", re.I)
_WEB = re.compile(r"\b(?:weather|forecast|news|headlines|stock price|exchange rate|google|wikipedia|reddit|twitter|"
                  r"search (?:the )?(?:web|online|internet)|look (?:it |that )?up online)\b|https?://|\bwww\.|"
                  r"\b\S+\.(?:com|org|net|io|in|co|dev|app)\b(?!\.\w)", re.I)


def classify(text: str) -> str | None:
    """'message' | 'media' | 'download' | 'web' for a request that cannot work without the internet, else None.
    Deliberately a short, boring list: a miss costs a failed task, a false hit only a queued request the user can
    run by hand ('run queued 1')."""
    t = (text or "").strip()
    if not t or parse_queue_command(t) or parse_mode_command(t):
        return None
    for kind, rx in (("message", _MSG), ("download", _DOWNLOAD), ("media", _MEDIA), ("web", _WEB)):
        if rx.search(t):
            return kind
    return None


# ---------------------------------------------------------------- typed commands about offline mode itself
def parse_mode_command(text: str):
    """'go offline' / 'offline mode on|off|auto' / 'go online' -> 'on' | 'off' | 'auto', else None."""
    t = re.sub(r"^\W*(?:(?:hey\s+)?nimbus\W+)", "", (text or "").strip().lower()).strip(" .!?")
    m = re.fullmatch(r"(?:(?:go|switch to|turn on|work|stay)\s+)?offline(?: mode)?(?:\s+(on|off|auto))?", t)
    if m:
        return {"on": "on", "off": "auto", "auto": "auto"}[m.group(1)] if m.group(1) else "on"
    m = re.fullmatch(r"(?:turn off offline mode|(?:go|back|switch to) online|online mode|auto(?:matic)? offline)", t)
    return "auto" if m else None


def parse_queue_command(text: str):
    """'what's queued' -> ('list', None); 'run queued' / 'run queued 2' -> ('run', n|None); 'clear queue' -> ('clear', None)."""
    t = re.sub(r"^\W*(?:(?:hey\s+)?nimbus\W+)", "", (text or "").strip().lower()).strip(" .!?")
    if re.fullmatch(r"(?:what(?:'s| is| was)?|show(?: me)?|list)(?: is| me)?(?: the| my)?\s*(?:queued|queue|waiting|offline queue)"
                    r"(?: items| tasks| requests)?|what(?:'s| is) waiting for (?:the )?(?:internet|net|wi-?fi)", t):
        return ("list", None)
    m = re.fullmatch(r"(?:run|do|start|send|process|retry)\s+(?:the\s+)?(?:queued|queue|waiting)(?:\s+(?:item|task|request))?(?:\s+#?(\d+))?", t)
    if m:
        return ("run", int(m.group(1)) if m.group(1) else None)
    if re.fullmatch(r"(?:clear|empty|drop|discard|forget)\s+(?:the\s+)?(?:queued|queue|waiting)(?:\s+(?:items|tasks|requests))?", t):
        return ("clear", None)
    return None


# ---------------------------------------------------------------- the queue
def secure_dir(path: str) -> None:
    os.makedirs(path, exist_ok=True)


def secure_file(path: str) -> None:
    """Owner-only (chmod 600). On Windows the file lives in the user's own profile; chmod is a no-op there."""
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


class Queue:
    """Requests kept for when the internet is back. One small JSON file in the Nimbus config folder."""
    MAX = 50

    def __init__(self, path: str) -> None:
        self.path = path
        self.lock = threading.Lock()
        self.items: list[dict] = []
        self.load()

    def load(self) -> None:
        try:
            data = json.load(open(self.path, encoding="utf-8"))
            self.items = [i for i in data if isinstance(i, dict) and i.get("text")][-self.MAX:]
        except (OSError, ValueError, TypeError):
            self.items = []

    def _save(self) -> None:
        secure_dir(os.path.dirname(self.path) or ".")
        tmp = self.path + ".tmp"
        # created owner-only from the start: queued messages must never be world-readable, not even for a moment
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
            json.dump(self.items, f, ensure_ascii=False, indent=1)
        secure_file(tmp)
        os.replace(tmp, self.path)
        secure_file(self.path)

    def add(self, text: str, kind: str, why: str = "") -> dict:
        with self.lock:
            dup = next((i for i in self.items if i["text"].strip().lower() == text.strip().lower()), None)
            if dup:
                return dup
            item = {"id": uuid.uuid4().hex[:8], "text": text.strip(), "kind": kind, "why": why, "at": time.time()}
            self.items = (self.items + [item])[-self.MAX:]
            self._save()
            return item

    def __len__(self) -> int:
        return len(self.items)

    def numbered(self) -> list[tuple[int, dict]]:
        return list(enumerate(self.items, 1))

    def take(self, n: int | None = None) -> dict | None:
        """Remove and return item number n (1-based). Without n: the oldest one that is safe to run unasked
        (anything that sends a message waits until the user names it)."""
        with self.lock:
            if n is None:
                idx = next((i for i, it in enumerate(self.items) if it.get("kind") != "message"), None)
            else:
                idx = n - 1 if 1 <= n <= len(self.items) else None
            if idx is None:
                return None
            item = self.items.pop(idx)
            self._save()
            return item

    def clear(self) -> int:
        with self.lock:
            n = len(self.items)
            self.items = []
            self._save()
            return n


def describe_queue(q: Queue) -> list[str]:
    return [f"{n}. {i['text']}" + ("  (sends a message: say 'run queued %d')" % n if i.get("kind") == "message" else "")
            for n, i in q.numbered()]


# ---------------------------------------------------------------- which model while offline
def is_local_model(model_id: str, providers: list[dict]) -> bool:
    """True when the model answers without the internet: a server on this PC or the LAN. The Claude CLI, key
    providers and other cloud models are not."""
    if not model_id:
        return False
    p = next((p for p in providers if p.get("id") == model_id), None)
    if p:
        return is_private_host(host_of(p.get("url", "")))
    m = re.match(r"^srv:(.+?)#", model_id)
    return bool(m and is_private_host(host_of(m.group(1))))


def pick_local_model(providers: list[dict], current: str = "", preferred: str = "") -> dict | None:
    """The provider to use while offline: the configured offline model, else the current one if it is local,
    else the first local one (vision models are listed first by nimbusd)."""
    local = [p for p in providers if p.get("id") and p.get("model") and is_private_host(host_of(p.get("url", "")))]
    for want in (preferred, current):
        if want:
            hit = next((p for p in local if p["id"] == want or p.get("model") == want), None)
            if hit:
                return hit
    return local[0] if local else None


# ---------------------------------------------------------------- local speech recognition
WHISPER_ORDER = ["large-v3-turbo", "large-v3", "distil-large-v3", "medium", "small", "base", "tiny"]


def cached_whisper_models(hub: str) -> list[str]:
    """faster-whisper models already in the Hugging Face cache folder, best first."""
    try:
        names = os.listdir(hub)
    except OSError:
        return []
    have = set()
    for d in names:
        m = re.match(r"^models--.+?--faster-(?:distil-)?whisper-(.+)$", d)
        if m:
            have.add(("distil-" if "distil-whisper" in d else "") + m.group(1))
    return [n for n in WHISPER_ORDER if n in have] + sorted(n for n in have if n not in WHISPER_ORDER and not n.endswith(".en"))


def choose_whisper(wanted: str, hub: str, online: bool) -> tuple[str, str]:
    """(model to load, note). Cached: load it, no network check. Not cached and online: download as before.
    Not cached and offline: the best cached model instead, or '' when there is none."""
    have = cached_whisper_models(hub)
    if wanted in have:
        return wanted, ""
    if online:
        return wanted, "download"
    if have:
        return have[0], f"Offline: using the {have[0]} speech model ({wanted} is not downloaded)"
    return "", "Offline and no speech model is downloaded yet: type for now"


# ---------------------------------------------------------------- local speech output
class LocalTTS:
    """Spoken replies from the system's own speech engine: nothing leaves the PC. One adapter per OS; the
    command runner is injectable so tests never make a sound."""

    def __init__(self, platform: str | None = None, which=shutil.which, popen=subprocess.Popen) -> None:
        self.platform = platform or sys.platform
        self.which, self.popen = which, popen
        self.proc = None
        self.lock = threading.Lock()

    def command(self) -> tuple[list[str], bool] | None:
        """(argv, text_goes_on_stdin) for the best engine here, or None."""
        p = self.platform
        if p.startswith("win"):
            ps = self.which("powershell") or self.which("pwsh") or "powershell"
            script = ("[Console]::InputEncoding = [System.Text.Encoding]::UTF8; "  # stdin is UTF-8 (Hindi, accents)
                      "Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                      "$s.Speak([Console]::In.ReadToEnd())")
            return [ps, "-NoProfile", "-NonInteractive", "-Command", script], True
        if p == "darwin":
            return [self.which("say") or "say", "-f", "-"], True
        for name in ("espeak-ng", "espeak"):
            if self.which(name):
                return [self.which(name), "--stdin"], True
        if self.which("spd-say"):
            return [self.which("spd-say"), "--wait", "-e"], True
        return None

    @property
    def name(self) -> str:
        c = self.command()
        if not c:
            return ""
        exe = re.split(r"[\\/]", c[0][0])[-1].lower().removesuffix(".exe")
        return {"powershell": "Windows speech", "pwsh": "Windows speech", "say": "macOS say"}.get(exe, exe)

    def available(self) -> bool:
        return self.command() is not None

    def speak(self, text: str) -> bool:
        """Say it, replacing whatever is being said. Returns False when there is no engine."""
        text = re.sub(r"\s+", " ", text or "").strip()[:400]
        c = self.command()
        if not text or not c:
            return False
        argv, stdin = c
        with self.lock:
            self.stop()
            try:
                extra = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if self.platform.startswith("win") else {}
                self.proc = self.popen(argv, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **extra)
                if stdin and self.proc.stdin:
                    self.proc.stdin.write(text.encode("utf-8"))
                    self.proc.stdin.close()
            except (OSError, ValueError):
                self.proc = None
                return False
        return True

    def stop(self) -> None:
        p, self.proc = self.proc, None
        if p is not None:
            try:
                p.terminate()
            except (OSError, AttributeError):
                pass


# ---------------------------------------------------------------- the whole thing, for the daemon
class Offline:
    """Connectivity + queue + speech, and the snapshot the bar shows."""

    def __init__(self, queue_path: str, mode="auto", probe=tcp_probe, tts: LocalTTS | None = None) -> None:
        self.net = Connectivity(probe=probe, mode=mode)
        self.queue = Queue(queue_path)
        self.tts = tts or LocalTTS()
        self.speak_until = 0.0  # a spoken request was heard: answer out loud until then
        self.model_label = ""

    @property
    def offline(self) -> bool:
        return self.net.offline

    def heard_voice(self, secs: float = 20.0) -> None:
        self.speak_until = time.time() + secs

    def maybe_speak(self, text: str, enabled: bool = True) -> bool:
        if enabled and self.offline and time.time() < self.speak_until:
            return self.tts.speak(text)
        return False

    def snapshot(self) -> dict:
        n = len(self.queue)
        if self.offline:
            parts = ["No internet" if self.net.mode == "auto" else "Offline mode is on"]
            if self.net.mode == "auto" and link_up() is False:
                parts = ["No network connection"]
            parts.append(f"using {self.model_label}" if self.model_label else "no local model found")
            parts.append("speech recognition on this PC")
            if self.tts.available():
                parts.append(f"voice: {self.tts.name}")
            if n:
                parts.append(f"{n} waiting for the net")
            hint = ", ".join(parts)
        else:
            hint = f"{n} waiting: say 'run queued'" if n else ""
        link = link_up() if self.offline else True      # False: not connected to anything (the "No network" pill); only asked while offline
        return {"offline": self.offline, "mode": self.net.mode, "queued": n, "model": self.model_label, "hint": hint, "link": link}
