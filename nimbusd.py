#!/usr/bin/env python3
"""nimbusd: the Nimbus daemon. Nimbus is a voice/typed desktop assistant for Hyprland: it clicks, types, scrolls,
opens things and draws on the screen for you.

A few ideas come from Freefall (MIT, github.com/walidboulanouar/freefall): Esc twice stops, a pointer that flies
to each target first, the bar's event stream.

It runs for as long as the bar does, so every task starts warm:
  - common commands (open X, search YouTube for Y, play Y, volume, pause) run instantly, no model;
  - everything else goes to Claude through the user's own Claude plan (the `claude` CLI, no API key),
    with a Claude session already started and waiting;
  - in the browser it works by element through the Nimbus Hands extension (no pixel guessing);
    elsewhere by screenshot + Hyprland's pointer + ydotool.

Protocol (the bar): stdin JSON lines
  {"cmd":"run","text":"...","mode":"drive"|"dry-run","model":"claude-sonnet-5-5"}
  {"cmd":"rewrite","preset":"proofread"|"instruction":"..."|"undo":true}
  {"cmd":"actions_menu"} {"cmd":"stop"} {"cmd":"esc"} {"cmd":"confirm","id":..,"ok":true|false} {"cmd":"model","model":..}
stdout JSON lines {"ev": ..., "data": ...}: ready, bridge, status, think, say, step, result, confirm, exit.
"""
from __future__ import annotations

import base64
import hashlib
import glob
import hmac
import secrets
import io
import json
from dataclasses import dataclass
import os
import queue
import re
import socket
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse

from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bridge_auth  # noqa: E402  (pairing, challenge-response and sealed frames for the browser bridge)
import desktop  # noqa: E402
import memory  # noqa: E402
import premiere  # noqa: E402
import skillpacks  # noqa: E402  (installable SKILL.md packs)
import setup_checks  # noqa: E402
import editing  # noqa: E402  (Premiere editing skills; each module loads on its own)
import video  # noqa: E402
import win_uia  # noqa: E402  (UI Automation controls list; inert off Windows)
import media_jobs
import nimbus_onboarding as onboarding  # noqa: E402  (setup detection and first-run state)
from nimbus_onboarding import detect as _ob_detect  # noqa: E402
import quick  # noqa: E402
import instant_cmds  # noqa: E402  # speed-live: volume set/read, missing app, clear drawings
import screen_gate  # noqa: E402  # speed-live: screenshot gate, draw label, silent clear
import where_is  # noqa: E402  # speed-live: 'show me where X is' without the model
import vision_answer  # noqa: E402  # speed-live: describe-only requests (short prompt, small picture, streamed first sentence)
import review_pause  # noqa: E402  (the short hold before a send / post / submit)
import script_commands  # noqa: E402  (drop-in scripts: ~/.config/nimbus/scripts)
import tutor  # noqa: E402  (guided 'show me how' walkthroughs)
import vocab  # noqa: E402
import actions_menu  # noqa: E402  (the selection/URL/file action chips)
import vgit  # noqa: E402
try:  # the camera layer is optional: if it is missing or broken the daemon runs without it
    import camera  # noqa: E402
    from camera import router as camera_router, settings_api as camera_settings  # noqa: E402
except Exception:  # noqa: BLE001
    camera = camera_router = camera_settings = None
from voice import listen_commands  # noqa: E402  (spoken commands about the listener itself)
from safety import risk as safety_risk, settings as safety_settings  # noqa: E402
import repo_setup  # noqa: E402  (set up a GitHub repo on this PC)
import win_proc  # noqa: E402
import win_models  # noqa: E402
import win_store  # noqa: E402
from desktop import Hands, Screen, dispatch, hypr, hypr_exec, open_command, run  # noqa: E402
from drawing import host as drawing_host  # noqa: E402  (drawing v2: shapes, anchors, following, pen mode)
from drawing.prompt import DRAW_PROMPT  # noqa: E402

HOME = os.path.expanduser("~")
WIN = sys.platform.startswith("win")
if WIN:
    # Config and memory live in %APPDATA%\\nimbus, the log (and state) in %LOCALAPPDATA%\\nimbus. Pipes to the bar speak
    # UTF-8 whatever the console code page is.
    for _stream in (sys.stdout, sys.stderr, sys.stdin):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass
    CONFIG = os.path.join(quick.CONFIG_DIR, "config.json")
    LOG = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.join(HOME, "AppData", "Local"), "nimbus", "nimbus.log")
    for _d in (os.path.dirname(CONFIG), os.path.dirname(LOG)):
        os.makedirs(_d, exist_ok=True)
    import win_perf  # noqa: E402
    win_perf.install()  # shutil.which remembers its answers: the PATH scan is slow on Windows
    import winsys  # noqa: E402
else:
    CONFIG = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(HOME, ".config")), "nimbus", "config.json")
    LOG = os.path.join(os.environ.get("XDG_CACHE_HOME", os.path.join(HOME, ".cache")), "nimbus.log")
LOG_DEFAULT = LOG  # speed-live: the real log; NIMBUS_LOG may point elsewhere (tests and benchmarks use a temp file)
LOG = os.environ.get("NIMBUS_LOG") or LOG  # speed-live
DEFAULTS = {"model": "claude-sonnet-5-5", "port": 8777, "takeover": False, "max_turns": 30}
FLY = 0.22  # the pointer's flight in the bar before input lands
TURN_TIMEOUT = 40  # seconds one model turn may take before it counts as stuck

_out = threading.Lock()

# --- wallet redaction hooks (begin): every sink goes through wallet.redact; if redaction fails the data is dropped
try:
    from wallet import events as _wallet_events, redact as _wallet_redact
    _wallet_redact.install_logging_hook()
    _wallet_redact.install_crash_hooks()
    _wallet_redact.install_stream_hook()   # warnings and stray tracebacks on stderr
    _wallet_redact.harden_process()        # no core dump of a process that briefly holds a master password or CVV
except Exception:  # noqa: BLE001  (the wallet package is optional; without it there are no wallet secrets to leak)
    _wallet_events = None
    _wallet_redact = None


def model_json(note) -> str:
    """json.dumps for anything sent to the model: deep-scrubbed first."""
    if _wallet_events is None:
        return json.dumps(note, ensure_ascii=False)
    return _wallet_events.safe_model_json(note)


def _guard_copied(text: str) -> str:
    """Clipboard or selection text for a model: a lone password-looking string is withheld, the rest is redacted later."""
    if _wallet_redact is None:
        return text
    try:
        return _wallet_redact.guard_clipboard(str(text or ""))
    except Exception:  # noqa: BLE001
        return ""


def model_content(content: list) -> list:
    """The last stop before any model transport (Claude CLI, HTTP providers, ACP agents, the sentence gate): every
    text part is redacted again, whoever built it. Images cannot be redacted here; the extension masks secret
    fields on the page itself (wallet/mask.js), so a screenshot shows bullets."""
    if _wallet_events is None:
        return content
    return [{**c, "text": _wallet_events.safe_line(c["text"])} if isinstance(c, dict) and c.get("type") == "text"
            and isinstance(c.get("text"), str) else c for c in content]
# --- wallet redaction hooks (end)


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    try:
        cfg.update(json.loads(win_store.read_text(CONFIG)))  # BOM-safe: Notepad adds one
    except (OSError, ValueError):
        pass
    return cfg


def emit(ev: str, data) -> None:
    if _wallet_events is not None:  # wallet hook: allow-listed schemas for wallet events, deep scrub for the rest
        safe = _wallet_events.safe_event(ev, data)
        if safe is None:
            return  # redaction failed: drop the event, never emit it raw
        ev, data = safe
    line = json.dumps({"ev": ev, "data": data}, ensure_ascii=False, default=str)  # bytes and sets (already scrubbed) must not crash emit
    with _out:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()
    if camera:  # camera events never leave a diary or a picture in the log (camera/logsafe.py)
        from camera import logsafe  # noqa: PLC0415
        line = logsafe.line_for_log(ev, line)
    if line is not None:
        log_line(line)
    if ev in onboarding.REFRESH_ON or ev == "first_win":  # a setup change or a first win updates onboarding
        try:
            onboarding.on_event(ev, data)
        except Exception:  # noqa: BLE001
            pass
    if ev == "say" and isinstance(data, str) and data.strip():
        if SPEAKING.aloud:
            SPEAKING.begin(data)
        else:   # shown, not spoken: still a reply, so a follow-up needs no wake word (and a question expects its answer)
            listen_cmd("reply " + " ".join(data.split())[:300])


# ---------------------------------------------------------------- what the listener must know (voice/listen.py)
def listen_cmd(line: str) -> None:
    """A line for the listener's stdin; the bar relays it (`voice` event). Never raises."""
    try:
        emit("voice", {"line": line})
    except Exception:  # noqa: BLE001
        pass


class Speaking:
    """Tells the listener when Nimbus makes sound, so it can tell its own voice from the user's and so that
    "stop" can interrupt it. A TTS engine calls begin(text, secs) / end(); with NIMBUS_SPEAK=1 every `say`
    counts as spoken for its estimated length. Overlapping calls extend the same stretch; a lost end() is
    covered by the timer, so the listener can never be left thinking Nimbus talks for ever."""

    MAX_S = 60.0

    def __init__(self) -> None:
        self.aloud = os.environ.get("NIMBUS_SPEAK", "").lower() in ("1", "true", "yes")
        self._lock = threading.Lock()
        self._timer: threading.Timer | None = None
        self._on = False

    @staticmethod
    def estimate(text: str) -> float:
        return min(Speaking.MAX_S, max(0.8, len(text.split()) / 2.6 + 0.4))   # about 155 words a minute

    def begin(self, text: str = "", secs: float | None = None) -> None:
        secs = min(self.MAX_S, secs if secs is not None else self.estimate(text))
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
            first = not self._on
            self._on = True
            self._timer = threading.Timer(secs + 0.3, self.end)
            self._timer.daemon = True
            self._timer.start()
        if first:
            listen_cmd("tts_start " + " ".join(text.split())[:300])

    def end(self) -> None:
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            was, self._on = self._on, False
        if was:
            listen_cmd("tts_end")


SPEAKING = Speaking()


def _key_path(path: str) -> str:
    """A key file path from the config; ~/.config/nimbus/x means the config folder (%APPDATA%\\nimbus on Windows)."""
    path = os.path.expanduser(path)
    m = re.match(r"^.*[\\/]\.config[\\/]nimbus[\\/](.+)$", path)
    if m:  # the config folder wherever it really is (%APPDATA%\\nimbus, $XDG_CONFIG_HOME/nimbus)
        return os.path.join(os.path.dirname(CONFIG), m.group(1))
    return path


_REAL_LOG = LOG  # the user's own log: tests never write to it


def log_line(line: str) -> None:
    """Append to the log (dated, so a report covers several days); rotate at 5 MB, keeping one old file."""
    if _wallet_events is not None:  # wallet hook
        line = _wallet_events.safe_line(line)
    if LOG == LOG_DEFAULT and (os.environ.get("NIMBUS_TEST") == "1" or any(m in sys.modules for m in ("unittest", "pytest"))):
        return  # tests drive fake tasks: their steps must not land in the user's real log (a NIMBUS_LOG override is fine)
    try:
        win_store.rotate_log(LOG)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%m-%d %H:%M:%S')} {line}\n")
    except OSError:
        pass


def log_error(where: str) -> None:
    """The full traceback of the exception being handled, for debug reports (the user only sees one line)."""
    import traceback
    log_line(json.dumps({"ev": "traceback", "data": {"where": where, "trace": traceback.format_exc()[-3000:]}}))


# ================================================================ browser bridge (Nimbus Hands)

import nimbus_bridge  # noqa: E402


class Bridge(nimbus_bridge.Bridge):
    """The websocket server for the browser extension (nimbus_bridge.py has the protocol, the checks and the calls).
    Here it only gets this daemon's emit and log, and the pairing code if one was made (`python3 nimbus_bridge.py pair`):
    only an extension that sends it connects (the code is made on first start; NIMBUS_BRIDGE_OPEN=1 keeps the old open behaviour).
    NIMBUS_EXTENSION_IDS (comma separated) pins the allowed extension ids."""

    def __init__(self, port: int, token: str | None = None, serve: bool = True) -> None:
        ids = [x.strip() for x in os.environ.get("NIMBUS_EXTENSION_IDS", "").split(",") if x.strip()]
        super().__init__(port, emit=emit, log=log_line, token=token or nimbus_bridge.ensure_token(log=log_line), ext_ids=ids,
                         start=serve)

BROWSERS = re.compile(r"chrom|brave|vivaldi|edge|opera|thorium|helium", re.I)
NON_PREMIERE_WIN = re.compile(r"mozilla|firefox|cabinetwclass", re.I)  # Windows classes that are never Premiere (Firefox, Explorer)


def norm_url(u: str) -> str:
    return re.sub(r"^https?://(?:www\.)?", "", str(u).strip().lower()).split("#")[0].rstrip("/")


def active_workspace() -> str:
    """Name of the active workspace of the focused monitor (read-only)."""
    mon = next(m for m in hypr("monitors") if m.get("focused"))
    return mon["activeWorkspace"]["name"]


def visible_browser_window(windows: list[dict]) -> dict | None:
    """The browser window the user can see: the focused one, else a browser on the focused monitor's active
    workspace (most recently used first), else none. A browser on another workspace is not on screen."""
    ws = [w for w in windows if BROWSERS.search(w["app"])]
    foc = [w for w in ws if w.get("focused")]
    if foc:
        return foc[0]
    try:
        here = active_workspace()
    except (OSError, ValueError, KeyError, StopIteration, subprocess.SubprocessError, RuntimeError):
        return browser_window(windows)  # cannot tell which workspace is shown (Windows, no Hyprland): the last-used one
    on = [w for w in ws if w.get("workspace") == here]
    return min(on, key=lambda w: w["recent"]) if on else None


def browser_window(windows: list[dict]) -> dict | None:
    """The browser window the extension lives in: the most recently used Chromium window."""
    ws = [w for w in windows if BROWSERS.search(w["app"])]
    return min(ws, key=lambda w: w["recent"]) if ws else None


# ================================================================ media players (MPRIS): talk to each player directly

BROWSER_BUS = re.compile(r"chrom|firefox|brave|vivaldi|edge|opera|plasma-browser", re.I)
_media = {"last_paused": []}


def _dbus(*args: str) -> str:
    return run("dbus-send", "--session", "--print-reply", *args, check=False)


def mpris_players() -> list[dict]:
    if WIN:  # Windows' own media session list; "bus" keeps the shape the rest of this file matches on
        try:
            return [{"bus": "winmedia." + x["id"], "sid": x["sid"], "name": x["name"], "status": x["status"]}
                    for x in winsys.media_sessions()]
        except Exception:  # noqa: BLE001
            return []
    out = _dbus("--dest=org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus.ListNames")
    players = []
    for bus in re.findall(r'"(org\.mpris\.MediaPlayer2\.[^"]+)"', out):
        def prop(iface: str, name: str) -> str:
            m = re.search(r'string "([^"]*)"', _dbus(f"--dest={bus}", "/org/mpris/MediaPlayer2",
                                                    "org.freedesktop.DBus.Properties.Get", f"string:{iface}", f"string:{name}"))
            return m.group(1) if m else ""
        players.append({"bus": bus, "name": prop("org.mpris.MediaPlayer2", "Identity") or bus.split(".")[3],
                        "status": prop("org.mpris.MediaPlayer2.Player", "PlaybackStatus")})
    return players


def spotify_installed() -> bool:
    import shutil
    if WIN:
        return winsys.spotify_installed()
    return bool(shutil.which("spotify") or shutil.which("flatpak") and
                subprocess.run(["flatpak", "info", "com.spotify.Client"], capture_output=True).returncode == 0
                or any(p["bus"].endswith(".spotify") for p in mpris_players()))


_sp_token: dict = {}


def spotify_token(c: dict, timeout: float = 10) -> None:
    import urllib.request
    auth = base64.b64encode(f"{c['client_id']}:{c['client_secret']}".encode()).decode()
    r = json.load(urllib.request.urlopen(urllib.request.Request(
        "https://accounts.spotify.com/api/token", data=b"grant_type=client_credentials",
        headers={"Authorization": f"Basic {auth}", "Content-Type": "application/x-www-form-urlencoded"}), timeout=timeout))
    _sp_token.update(token=r["access_token"], until=time.time() + r.get("expires_in", 3600) - 60)


def spotify_token_keeper() -> None:
    """Fetch Spotify's search token ahead of time and renew it before it runs out: its login server can take seconds
    to answer on a poor connection, which used to happen in the middle of "play X"."""
    while True:
        c = load_config().get("spotify") or {}
        if c.get("client_id") and c.get("client_secret") and _sp_token.get("until", 0) - time.time() < 600:
            try:
                spotify_token(c, timeout=20)
            except Exception:  # noqa: BLE001
                time.sleep(60)
                continue
        time.sleep(300)


def spotify_api_find(query: str) -> str | None:
    """Spotify's own search, if the user put a (free) developer app's client id and secret in the config
    ("spotify": {"client_id": ..., "client_secret": ...}). Reliable and ~0.3 s."""
    import urllib.parse
    import urllib.request
    c = load_config().get("spotify") or {}
    if not (c.get("client_id") and c.get("client_secret")):
        return None
    try:
        if _sp_token.get("until", 0) < time.time():
            spotify_token(c, timeout=6)
        low = re.sub(r"^(?:my|the|some)\s+", "", query.lower().strip())
        kind = next((k for k in ("playlist", "album", "artist") if re.search(rf"\b{k}\b", low)), "track")
        qq = re.sub(r"\b(playlist|album|artist|song|track)\b", "", low).strip()
        m = re.match(r"^(.+?)\s+by\s+(.+)$", qq)
        if m and kind in ("track", "album"):  # "X by Y": search the artist field, so covers don't win
            qq = f'{kind}:"{m.group(1).strip()}" artist:"{m.group(2).strip()}"'
        qq = re.sub(r"\s+", " ", qq)
        r = json.load(urllib.request.urlopen(urllib.request.Request(
            "https://api.spotify.com/v1/search?" + urllib.parse.urlencode({"q": qq, "type": kind, "limit": 5}),
            headers={"Authorization": f"Bearer {_sp_token['token']}"}), timeout=4))
        items = (r.get(kind + "s") or {}).get("items") or []
        items = [i for i in items if i]
        return items[0]["uri"] if items else None
    except Exception as e:  # noqa: BLE001
        emit("status", f"Spotify search failed: {e}")
        return None


def spotify_find(query: str) -> str | None:
    """A spotify: URI for a song/album/playlist/artist, found with a web search (no Spotify account or key needed)."""
    import urllib.parse
    import urllib.request
    kinds = "track|album|playlist|artist"
    api = spotify_api_find(query)
    if api:
        return api
    ua = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
    for qq, base in ((f"spotify track {query}", "https://search.brave.com/search?q="),
                     (f"spotify {query}", "https://search.brave.com/search?q="),
                     (f"spotify {query}", "https://html.duckduckgo.com/html/?q=")):
        url = base + urllib.parse.quote_plus(qq)
        req = urllib.request.Request(url, headers={"User-Agent": ua})
        try:
            html = urllib.request.urlopen(req, timeout=6).read().decode("utf-8", "replace")
        except OSError:
            continue
        html = urllib.parse.unquote(html)
        m = re.search(rf"open\.spotify\.com/(?:intl-\w+/)?({kinds})/([A-Za-z0-9]{{22}})", html)
        if m:
            return f"spotify:{m.group(1)}:{m.group(2)}"
    return None


def spotify_running() -> bool:
    """Is the Spotify app already open (its window, or its media player)?"""
    try:
        return bool(find_app_window("spotify", strict=True) or any(p["bus"].endswith(".spotify") for p in mpris_players()))
    except Exception:  # noqa: BLE001
        return False


def spotify_play_win(query: str, launch: bool = True) -> str:
    """Windows: start Spotify if needed, open the spotify: link with ':play' on the end (the desktop app starts it),
    and press play through the media session when that was not enough."""
    box: dict = {}
    look = threading.Thread(target=lambda: box.update(uri=spotify_find(query)))
    look.start()  # search while Spotify starts
    if not find_app_window("spotify", strict=True):
        if not launch:
            raise RuntimeError("Spotify is not open and was not asked for")
        hypr_exec(open_command("spotify"))
        for _ in range(80):
            time.sleep(0.25)
            if find_app_window("spotify", strict=True):
                break
        else:
            raise RuntimeError("Spotify did not start")
        time.sleep(2.0)
    look.join()
    uri = box.get("uri")
    if not uri:
        os.startfile("spotify:search:" + urllib.parse.quote(query))  # noqa: S606
        return (f"FAILED: could not look up {query!r}; Spotify now shows its search for it: click the top result's "
                f"play button (or double-click the first song)")
    for p in mpris_players():  # one thing at a time
        if "sid" in p and not p["bus"].endswith(".spotify") and p["status"] == "Playing":
            winsys.media_command(p["sid"], "pause")
    os.startfile(uri + ":play")  # noqa: S606
    for _ in range(12):
        time.sleep(0.5)
        sp = next((p for p in mpris_players() if p["bus"].endswith(".spotify")), None)
        if sp and sp["status"] == "Playing":
            return f"playing {uri}"
    sp = next((p for p in mpris_players() if p["bus"].endswith(".spotify")), None)
    if sp:
        winsys.media_command(sp["sid"], "play")
    return f"playing {uri}"


def spotify_play(query: str, launch: bool = True) -> str:
    """Play on Spotify. launch=False: only if the app is already open (never start it unasked)."""
    if WIN:
        return spotify_play_win(query, launch)
    bus = next((p["bus"] for p in mpris_players() if p["bus"].endswith(".spotify")), None)
    box: dict = {}

    def look():
        box["uri"] = spotify_find(query)
    found = threading.Thread(target=look)
    found.start()  # search while Spotify starts
    if not bus:
        if not launch:
            raise RuntimeError("Spotify is not open and was not asked for")
        hypr_exec("spotify")
        for _ in range(60):
            time.sleep(0.25)
            bus = next((p["bus"] for p in mpris_players() if p["bus"].endswith(".spotify")), None)
            if bus:
                break
        if not bus:
            raise RuntimeError("Spotify did not start")
        time.sleep(1.0)
    found.join()
    uri = box.get("uri")
    if not uri:
        run("dbus-send", "--session", "--type=method_call", f"--dest={bus}", "/org/mpris/MediaPlayer2",
            "org.mpris.MediaPlayer2.Player.OpenUri", f"string:spotify:search:{query}")
        return (f"FAILED: could not look up {query!r}; Spotify now shows its search for it: click the top result's "
                f"play button (or double-click the first song)")
    for p in mpris_players():  # one thing at a time
        if p["bus"] != bus and p["status"] == "Playing":
            run("dbus-send", "--session", "--type=method_call", f"--dest={p['bus']}", "/org/mpris/MediaPlayer2",
                "org.mpris.MediaPlayer2.Player.Pause")
    run("dbus-send", "--session", "--type=method_call", f"--dest={bus}", "/org/mpris/MediaPlayer2",
        "org.mpris.MediaPlayer2.Player.OpenUri", f"string:{uri}")
    if not uri.startswith("spotify:track:"):  # albums, playlists and artists open; start them
        time.sleep(1.2)
        run("dbus-send", "--session", "--type=method_call", f"--dest={bus}", "/org/mpris/MediaPlayer2",
            "org.mpris.MediaPlayer2.Player.Play")
    return f"playing {uri}"


CHAT_APPS = r"claude|chatgpt|discord|slack|telegram|whatsapp|signal|element|teams|messenger"


def find_app_window(app: str, strict: bool = False) -> dict | None:
    """The open window of an app named by the user ("claude", "discord", "terminal"...), by class or title."""
    want = re.sub(r"[^a-z0-9]", "", app.lower())
    if not want:
        return None
    aliases = {"terminal": ("kitty", "foot", "alacritty", "wezterm", "konsole", "gnometerminal", "ghostty", "xterm"),
               "browser": ("chrome", "chromium", "firefox", "brave", "zen"), "chrome": ("googlechrome", "chromium"),
               "files": ("nautilus", "thunar", "dolphin", "nemo"), "code": ("code", "vscodium", "cursor")}
    if WIN:  # Windows' own names (win_windows) plus window classes that are program names here
        import win_windows
        extra = {"terminal": ("windowsterminal", "cmd", "powershell", "pwsh", "conhost", "wezterm", "alacritty"),
                 "browser": ("chrome", "msedge", "firefox", "brave", "vivaldi", "opera"), "chrome": ("googlechrome",),
                 "edge": ("msedge",), "files": ("explorer",), "explorer": ("explorer",), "code": ("code", "cursor"),
                 "calculator": ("calculator", "calc"), "notepad": ("notepad",)}
        wants = tuple(dict.fromkeys(win_windows.aliases_for(want) + extra.get(want, ())))
    else:
        wants = (want,) + aliases.get(want, ())
    best = None
    for c in desktop.list_windows():
        cls = re.sub(r"[^a-z0-9]", "", c.get("class", "").lower())
        title = re.sub(r"[^a-z0-9]", "", c.get("title", "").lower())
        if WIN:  # a Win32 class is "Chrome_WidgetWin_1" for half the apps: the program's own name tells them apart
            exe = c.get("exe")  # cached by the window list: no process opened per window per call
            if exe is None:
                try:
                    exe = winsys.window_exe(int(c["address"]))
                except Exception:  # noqa: BLE001
                    exe = ""
            exe_n = re.sub(r"[^a-z0-9]", "", exe.lower().removesuffix(".exe"))
            cls += " " + exe_n
        else:
            exe_n = ""
        # on Windows the alternatives are whole program names ("wt"): substring matching them would hit anything
        if want in cls or (exe_n and exe_n in wants[1:]) or (not WIN and any(w in cls for w in wants)):
            score = 2
        elif want in title and not strict:
            score = 1
        else:
            continue
        if not best or (score, -c.get("recent", 99)) > best[0]:
            best = ((score, -c.get("recent", 99)), c)
    return best[1] if best else None


def toggle_sink_mute() -> str:
    """Mute or unmute the speakers (a hand gesture uses this)."""
    if WIN:
        winsys.volume_mute(None)
        return "toggled mute"
    run("wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "toggle")
    return "toggled mute"


def hypr_view() -> tuple[int, str, set[int]] | None:
    """(id, name of the workspace the user is on, ids of every workspace shown on some monitor); None where that
    cannot be told (Windows, no Hyprland). Windows on these are in front of the user; the rest are somewhere else."""
    if WIN:
        return None
    try:
        ws = hypr("activeworkspace")
        here = ws["id"], str(ws.get("name", ws["id"]))
    except Exception:  # noqa: BLE001
        return None
    shown = {here[0]}
    try:
        shown |= {m["activeWorkspace"]["id"] for m in hypr("monitors")}
    except Exception:  # noqa: BLE001
        pass
    return here[0], here[1], shown


# Words that mean the user wants to be taken to the app; without them, work in other windows leaves them where they were.
GO_THERE = re.compile(r"\b(?:open|go to|switch to|take me|bring|show me|focus|launch|start)\b", re.I)
FILE_MANAGERS = re.compile(r"dolphin|nautilus|thunar|nemo|pcmanfm|caja|\bfiles\b", re.I)


def visible_player(players: list[dict], bridge=None) -> dict | None:
    """The media the user is looking at: the front window decides, not whatever happens to be playing.
    {"kind": "browser", "paused": bool} when the front browser tab has a video/audio (asked through the bridge),
    {"kind": "mpris", "player": p} when the front window is Spotify / mpv / VLC...; None when nothing visible plays media."""
    try:
        w = media_window()
    except Exception:  # noqa: BLE001
        return None
    if not w:
        return None
    app = f"{w.get('app') or ''} {w.get('class') or ''}"
    if BROWSERS.search(app) or BROWSER_BUS.search(app):
        if bridge is not None and getattr(bridge, "up", False):
            try:
                st = bridge.call("media", action="status")
            except Exception:  # noqa: BLE001
                return None
            if isinstance(st, dict) and "paused" in st:
                return {"kind": "browser", "paused": bool(st["paused"])}
        return None
    front = re.sub(r"[^a-z0-9]", "", app.lower())
    for p in players:
        if BROWSER_BUS.search(p["bus"]):
            continue
        keys = {re.sub(r"[^a-z0-9]", "", (p["bus"].split(".")[3] if p["bus"].startswith("org.mpris") else "").lower()),
                re.sub(r"[^a-z0-9]", "", (p["name"].split() or [""])[0].lower())}
        if any(k and k in front for k in keys):
            return {"kind": "mpris", "player": p}
    return None


def media_control(action: str, hint: str = "", bridge=None) -> str:
    """Pause / play / toggle / next / previous on the player the user means: the one on screen unless they name another.
    hint: words from the request ("video", "youtube", "music", "spotify"...). bridge: the browser extension, if up."""
    players = mpris_players()
    h = hint.lower()
    everything = bool(re.search(r"everything|\ball\b|\bonly\b", h))
    vis = None if everything or "spotify" in h else visible_player(players, bridge)
    if vis and vis["kind"] == "mpris" and re.search(r"video|youtube|tab|browser|chrome|movie|stream", h):
        vis = None  # "pause the video" with Spotify in front still means the video

    def call(p: dict, method: str) -> None:
        if WIN:
            winsys.media_command(p["sid"], method.lower())
            return
        run("dbus-send", "--session", "--type=method_call", f"--dest={p['bus']}", "/org/mpris/MediaPlayer2",
            f"org.mpris.MediaPlayer2.Player.{method}")

    if vis and vis["kind"] == "browser":  # the tab on screen: its own video, nothing else touched
        if action in ("pause", "play", "toggle"):
            r = bridge.call("media", action=action) or {}
            return "paused the video" if r.get("paused") else "playing the video"
        if action == "next":
            r = bridge.call("video", action="next", value=None) or {}
            if not r.get("error"):
                return "next video"
        else:
            bridge.call("video", action="seek_to", value=0)
            return "back to the start of the video"
    elif vis:  # Spotify, mpv, VLC in front: that player alone
        p = vis["player"]
        if action == "toggle":
            action = "pause" if p["status"] == "Playing" else "play"
        call(p, {"pause": "Pause", "play": "Play", "next": "Next", "previous": "Previous"}[action])
        if action == "pause":
            _media["last_paused"] = [p["bus"]]
        return f"{action} on {p['name']}" if action in ("next", "previous") else f"{'paused' if action == 'pause' else 'playing'} {p['name']}"
    if not players and WIN and not winsys.media_available():  # no winrt: the keyboard's own media keys
        winsys.media_key({"play": "play", "pause": "pause", "toggle": "toggle", "next": "next", "previous": "previous"}[action])
        return f"sent the {action} media key"
    if not players:
        raise RuntimeError("no media player is running")
    if re.search(r"video|youtube|tab|browser|chrome|movie|stream", h):
        want = [p for p in players if BROWSER_BUS.search(p["bus"])]
    elif re.search(r"music|song|spotify|track|album|playlist|podcast", h):
        want = [p for p in players if "spotify" in p["bus"].lower()] or [p for p in players if not BROWSER_BUS.search(p["bus"])]
    else:
        want = []
    playing = [p for p in players if p["status"] == "Playing"]
    if action == "toggle":
        action = "pause" if (want and any(p["status"] == "Playing" for p in want)) or (not want and playing) else "play"

    if action == "pause":
        targets = [p for p in want if p["status"] == "Playing"] or (want if hint and want else playing)
        if not targets:
            return "nothing is playing"
        for p in targets:
            call(p, "Pause")
        _media["last_paused"] = [p["bus"] for p in targets]
        return "paused " + ", ".join(p["name"] for p in targets)
    if action == "play":
        if want:
            target = want[0]
        else:
            last = [p for p in players if p["bus"] in _media["last_paused"]]
            target = (last or [p for p in players if p["status"] == "Paused"] or players)[0]
        for p in playing:  # one thing at a time
            if p["bus"] != target["bus"]:
                call(p, "Pause")
        call(target, "Play")
        return "playing " + target["name"]
    if action in ("next", "previous"):
        target = (want or playing or players)[0]
        if (action == "next" and bridge is not None and getattr(bridge, "up", False) and BROWSER_BUS.search(target["bus"])
                and not re.search(r"music|song|spotify|track|podcast", h)):
            # A browser's media "next" does nothing on a lone YouTube video: press the player's own Next button.
            r = bridge.call("video", action="next", value=None) or {}
            if not r.get("error"):
                return "next video"
        call(target, "Next" if action == "next" else "Previous")
        return f"{action} on {target['name']}"
    raise ValueError(f"unknown media action {action!r}")


# ================================================================ instant commands (no model)

WORDNUM = {w: str(i) for i, w in enumerate(
    "zero one two three four five six seven eight nine ten".split())}


SEARCH_APPS = {"claude": "claude", "chatgpt": "chatgpt", "discord": "discord", "slack": "slack"}  # Ctrl+K finds a chat


VIDEO_RULES = [  # (pattern, action, value or group number) for the video in the browser
    (r"^(?:skip|close)(?: the| this)? ads?$", "skip_ad", None),
    (r"^(?:like|thumbs up)(?: this| the)?(?: video)?$", "like", None),
    (r"^(?:dislike|thumbs down)(?: this| the)?(?: video)?$", "dislike", None),
    (r"^subscribe(?: to (?:this|the|their) (?:channel|guy|creator))?$", "subscribe", None),
    (r"^(?:turn |switch )?(?:on|off) (?:the )?(?:captions|subtitles|cc)$|^(?:captions|subtitles|cc)(?: on| off)?$"
     r"|^(?:turn |switch )?(?:the )?(?:captions|subtitles) (?:on|off)$|^toggle (?:captions|subtitles)$", "captions", None),
    (r"^(?:theat(?:er|re) mode|toggle theat(?:er|re) mode|(?:turn |switch )?(?:on|off) theat(?:er|re) mode)$", "theater", None),
    (r"^(?:next video|play the next video|skip (?:this |the )?video|go to the next video)$", "next", None),
    (r"^mute (?:the |this )?video$", "mute", True),
    (r"^unmute (?:the |this )?video$", "mute", False),
    (r"^(?:(?:skip|go|jump|move) (?:ahead )?to (?:the )?)?next (?:section|chapter|part|segment)$|^skip (?:this |the )?(?:section|chapter|part)$",
     "next_chapter", None),
    (r"^(?:(?:go|jump|skip) (?:back )?to (?:the )?)?(?:previous|last|prior) (?:section|chapter|part|segment)$"
     r"|^(?:go )?back (?:a|one) (?:section|chapter)$|^restart (?:this |the )?(?:section|chapter)$", "prev_chapter", None),
    (r"^(?:go|skip|jump|take me) to (?:the )?(?:section|chapter|part) (\d+)$|^(?:section|chapter) (\d+)$", "chapter", 1),
    (r"^(?:go|skip|jump|take me) to (?:the )?(?:section|chapter|part|bit) (?:about|on|called|named|with|where (?:they|he|she) (?:talks? about|explains?|shows?))\s+(.+)$"
     r"|^(?:skip|go|jump) to (?:where|when) (?:they|he|she) (?:talk|talks|explain|explains|show|shows|start|starts)(?: about)?\s+(.+)$", "chapter", 1),
    (r"^(?:list|show|what are) (?:the |this video'?s )?(?:sections|chapters)$", "chapters", None),
    (r"^(?:skip|jump) (?:ahead )?to (?!(?:the )?(?:next|previous|last|end|start|beginning|\d)\b)(?:the )?(.+?)(?: part| section| chapter| bit)?$",
     "chapter", 1),
    (r"^(?:speed up|faster)(?: the video)?$", "speed", "up"),
    (r"^(?:slow down|slower)(?: the video)?$", "speed", "down"),
    (r"^(?:normal speed|reset (?:the )?speed|speed (?:to )?normal|1x speed)$", "speed", "1"),
    (r"^(?:play |set |change |speed )?(?:it |this |the )?(?:video )?(?:up )?(?:at |to )?(?:speed (?:to |at )?)?(\d(?:\.\d+)?)\s*(?:x|times)(?: speed)?$"
     r"|^speed (?:it |this |the video )?up to (\d(?:\.\d+)?)\s*(?:x|times)?$"
     r"|^(?:set |change )?(?:the )?(?:playback )?speed (?:to |at )?(\d(?:\.\d+)?)\s*x?$", "speed", 1),
    (r"^(?:make |put )?(?:the |this )?video (?:full ?screen|big)$|^full ?screen (?:the |this )?video$|^watch (?:it|this) full ?screen$",
     "fullscreen", None),
]


def video_command(low: str) -> tuple[str, list[dict]] | None:
    low = re.sub(r"^(?:hey\s+)?(?:nimbus[, ]+)?(?:please\s+|can you\s+)?", "", low).strip()
    for pat, action, val in VIDEO_RULES:
        m = re.match(pat, low)
        if m:
            if isinstance(val, int) and not isinstance(val, bool):
                val = next((g for g in m.groups() if g), None)
            label = {"skip_ad": "Skip ad", "next_chapter": "Next section", "prev_chapter": "Previous section",
                     "chapter": "Go to section", "chapters": "Sections"}.get(action, action.replace("_", " ").capitalize())
            return label, [{"do": "video", "action": action, "value": val}]
    return None


# "open youtube", "go to github in a new tab": a known site (or a typed domain, when a tab is asked for) opens at once.
SITES = {"youtube": "www.youtube.com", "you tube": "www.youtube.com", "youtube music": "music.youtube.com",
         "gmail": "mail.google.com", "google": "www.google.com", "google maps": "maps.google.com",
         "github": "github.com", "git hub": "github.com", "reddit": "www.reddit.com",
         "spotify": "open.spotify.com", "chatgpt": "chatgpt.com", "discord": "discord.com"}
SITE_REQUEST = re.compile(
    r"(?:(?:hey|ok(?:ay)?)[, ]+)?(?:(?:can|could|would|will) you )?(?:please )?"
    r"(?:open(?: up)?|visit|go to|launch) (?:(?:a|the|my) )?(?:new )?"
    r"(?P<site>[\w.-]+(?: \w+){0,2}?)(?P<tab> (?:in (?:a )?(?:(?:new|na(?:ya|ye|yi)) )?)?(?:browser )?tab)?(?: for me)?(?:,? please)?")


def site_url(low: str) -> str | None:
    m = SITE_REQUEST.fullmatch(low)
    if not m:
        return None
    site = re.sub(r"(?: (?:home ?page|home|main page|front page))+$", "", m["site"])  # "youtube home page" is youtube.com
    if not m["tab"] and site in {"spotify", "chatgpt", "discord"}:  # these have desktop apps: open the app
        return None
    host = SITES.get(site)
    if not host and m["tab"] and re.fullmatch(r"(?:[\w-]+\.)+(?:com|net|org|io|dev|in|co)", site):
        host = site
    return "https://" + host if host else None


def active_window_address() -> str:
    """The focused window on Hyprland ("" elsewhere or when it cannot be told)."""
    if WIN:  # the foreground window's handle, the same "address" the window list uses
        try:
            w = desktop.active_window()
            return str(w["address"]) if w and w.get("recent") == 0 else ""  # 0: really the foreground one
        except Exception:  # noqa: BLE001
            return ""
    if not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return ""
    try:
        return json.loads(subprocess.run(["hyprctl", "activewindow", "-j"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                                         timeout=2).stdout or "{}").get("address", "")
    except (OSError, ValueError, subprocess.SubprocessError):
        return ""


review_pause.EMIT, review_pause.ACTIVE_WINDOW = emit, active_window_address


def quiet_others() -> list[str]:
    """Pause every player that is playing (Linux MPRIS), so a new song or video is the only sound.
    Returns the buses it paused, so a request that turns out to be about what was playing can resume them."""
    paused: list[str] = []
    if WIN:
        try:
            import win_audio
            win_audio.pause_playing()
        except Exception:  # noqa: BLE001  (no winrt: nothing to pause through)
            pass
        return paused
    for p in mpris_players():
        if p["status"] == "Playing":
            run("dbus-send", "--session", "--type=method_call", f"--dest={p['bus']}", "/org/mpris/MediaPlayer2",
                "org.mpris.MediaPlayer2.Player.Pause", check=False)
            paused.append(p["bus"])
    return paused


def resume_players(buses: list[str]) -> None:
    for bus in buses:
        run("dbus-send", "--session", "--type=method_call", f"--dest={bus}", "/org/mpris/MediaPlayer2",
            "org.mpris.MediaPlayer2.Player.Play", check=False)


DEICTIC_REF = re.compile(r"\b(?:it|that|this|here|them|those|these|the (?:video|song|one|page|tab))\b", re.I)


def yt_first(query: str) -> dict:
    """The click that starts a YouTube search's result: an album or playlist asked for plays as a playlist
    (so "next" is its next song), not YouTube's own mixes; anything else plays the first video."""
    if re.search(r"\b(?:album|playlist|ep|mixtape|discography)\b", query, re.I):
        return {"do": "web_click_selector", "label": "First playlist",
                "selector": 'ytd-section-list-renderer a[href*="/watch"][href*="list="]:not([href*="list=RD"])'}
    return {"do": "web_click_selector", "selector": "ytd-video-renderer a#video-title, a#video-title", "label": "First video"}


CLAUSE_SPLIT = r"(?:[.;!?]\s+|\s*,?\s+and then\s+|\s*,?\s+then\s+|\s*,\s+and\s+|\s+and\s+(?=(?:turn|put|play|pause|set|open|do not|dnd|mute|unmute|remind|show|what|volume)\b))"


VIDEO_WORDS = re.compile(r"\b(video|clip|recording|footage|mp4|mov|caption|subtitle|silence|pauses|vertical|short|reel|"
                         r"hook title|name tag|end card|cut check|grade|grading|color|colour|lut|hdr|recipe|zoom|j-cut|l-cut|tiktok|whatsapp|audio|sound|loudness|trim|render|export|reframe|9:16|retake|transcri)", re.I)
_T = r"(\d[\d:.]*\s*(?:(?:h|hours?|m|mins?|minutes?|s|secs?|seconds?)\b\s*)*)"
_IT = r"(?:\s+(?:this|it|the|my|that)(?:\s+(?:video|clip|recording|one))?)?"
VIDEO_QUICK = [
    (re.compile(rf"^(?:trim|keep){_IT}(?:\s+(?:from|to))?\s+{_T}\s*(?:to|-|–|until|till)\s*{_T}$"), lambda m: {"op": "trim", "start": m[1].strip(), "end": m[2].strip()}),
    (re.compile(rf"^(?:cut|remove|delete)(?:\s+out)?{_IT}(?:\s+from)?\s+{_T}\s*(?:to|-|–|until|till)\s*{_T}$"), lambda m: {"op": "cut", "start": m[1].strip(), "end": m[2].strip()}),
    (re.compile(rf"^(?:cut|remove|trim|delete|take out)(?:\s+out)?\s+(?:all\s+)?(?:the\s+)?(?:silences?|pauses|dead air|gaps)(?:\s+(?:from|in|out of){_IT})?$"), lambda m: {"op": "remove_silence"}),
    (re.compile(rf"^(?:add|put|burn(?: in)?)\s+(?:some\s+)?(?:(yellow|white|boxed|box|highlighted|highlight|green|pop|word by word)\s+)?(?:captions|subtitles|subs)(?:\s+(?:to|on|in){_IT})?$"),
     lambda m: {"op": "captions", **({"style": {"boxed": "box", "highlighted": "highlight", "green": "highlight-green", "word by word": "pop"}.get(m[1], m[1])} if m[1] else {})}),
    (re.compile(rf"^(?:make|turn|convert)(?:{_IT})?(?:\s+into)?\s+(?:a\s+)?(?:vertical|portrait|9:16)(?:\s+(?:short|video|version))?$|^make (?:a\s+)?(?:vertical\s+)?short(?:\s+(?:of|from){_IT})?$"), lambda m: {"op": "target", "platform": "shorts"}),
    (re.compile(rf"^(?:make|turn|convert)(?:{_IT})?(?:\s+into)?\s+(?:a\s+)?(square|1:1|4:5)(?:\s+(?:video|version))?$"), lambda m: {"op": "reframe", "aspect": "1:1" if m[1] in ("square", "1:1") else "4:5"}),
    (re.compile(rf"^(?:compress|shrink|make){_IT}(?:\s+small(?:er)?)?(?:\s+(?:enough\s+)?(?:for|to send on|to send in|to send over)\s+whats ?app)$"), lambda m: {"op": "compress"}),
    (re.compile(rf"^(?:extract|take out|rip|get|save|pull out)\s+(?:the\s+)?(?:audio|sound|music)(?:\s+(?:from|out of|of){_IT})?(?:\s+as\s+(?:an?\s+)?(mp3|m4a|wav|flac))?$"), lambda m: {"op": "extract_audio", **({"fmt": m[1]} if m[1] else {})}),
    (re.compile(rf"^(?:render|export|ready|prepare|make){_IT}(?:\s+ready)?\s+for\s+(youtube shorts|youtube|shorts|reels|instagram reels|instagram|tiktok|tik tok)$"),
     lambda m: {"op": "target", "platform": {"youtube shorts": "shorts", "instagram reels": "reels", "tik tok": "tiktok"}.get(m[1], m[1])}),
    (re.compile(r"^(?:fix|even out|normalize|normalise|level)\s+(?:the\s+)?(?:loudness|(?:volume|audio|sound|levels)\s+(?:of|in)\s+(?:this|the|my)\s+(?:video|clip|recording))$"), lambda m: {"op": "loudness"}),
    (re.compile(rf"^(?:remove|cut)\s+(?:the\s+)?(?:repeated takes|retakes|repeats|bad takes)(?:\s+(?:from|in){_IT})?$"), lambda m: {"op": "remove_retakes"}),
]


REPO_SETUP = None  # the daemon's repo_setup.Service, for the module-level quick routes


def video_quick(text: str, in_premiere: bool = False) -> dict | None:
    """An edit said plainly ("trim this from 0:10 to 0:45", "cut the silences", "add captions"): no model needed."""
    request = re.sub(r"^(?:please|can you|could you|nimbus,?)\s+", "", text.strip().rstrip(".!?"), flags=re.I)
    t = re.sub(r"\s+", " ", request.lower())
    if in_premiere:
        if re.fullmatch(r"(?:sync|synchroni[sz]e|align) (?:the |my |these )?(?:selected )?(?:clips by audio|audio(?: (?:to|with) (?:the )?(?:video|camera))?|external audio|camera and (?:mic|audio)|these clips by waveform)",t):
            return {"op":"premiere_sync"}
        proxies = re.fullmatch(r"(?:make|create|generate|build) (?:a )?(?:proxy|proxies)(?: for (?:the )?(selected clips?|these clips|this clip|all (?:the )?clips|(?:whole |entire |this )?(?:sequence|timeline)))?", t)
        if proxies:
            target = proxies[1] or "selected clips"
            scope = "one" if target == "this clip" else "selected" if target in ("selected clip","selected clips","these clips") else "all"
            return {"op":"premiere_proxies","scope":scope}
    scoped = premiere.clip_grade_request(t, in_premiere)
    if scoped:
        return scoped
    scenes = re.fullmatch(
        r"(?:auto[- ]?grade|(?:colou?r )?(?:grade|correct)) (?:this |the |my )?(?:entire |whole |full )?"
        r"(?:premiere(?: pro)? )?(sequence|timeline|video|clip)( scene by scene| shot by shot)?"
        r"(?: in premiere(?: pro)?)?(?: (?:with |using )?(teal[- ]orange|warm|cool|film fade|bleach bypass|b&w|matte))?"
        r"(?: at (\d+)%?)?", t)
    if scenes and (scenes[1] in ("sequence","timeline") or scenes[2]):
        return {"op":"scene_grade" if scenes[1] in ("video","clip") else "sequence_grade",
                "detect_cuts": bool(scenes[2]), "look":(scenes[3] or "").replace("teal orange","teal-orange"),"strength":int(scenes[4] or 100)}
    photo = re.fullmatch(r"""(?:auto[- ]?correct|colou?r correct|grade) (?:((?:this |my |the )?(?:image|photo|picture))|["']?(.+\.(?:png|jpe?g|webp))["']?)""",
                         request, re.I)
    if photo:
        return {"op":"grade", "photo":True, "file":photo[2] or ""}
    m = re.fullmatch(r"(?:auto[- ]?(?:correct|grade)|(?:colou?r )?grade|colou?r correct)" + _IT +
                     r"(?: (?:with |using )?(teal[- ]orange|warm|cool|film fade|bleach bypass|b&w|matte))?(?: at (\d+)%?)?", t)
    if m:
        return {"op":"grade", "look":(m[1] or "").replace("teal orange","teal-orange"), "strength":int(m[2] or 100)}
    m = re.fullmatch(r"install (?:media tool )?(ffmpeg|yt-dlp|whisper-small|anton|opencv)", t)
    if m:
        return {"op":"install_tool","name":m[1]}
    if t in ("transcribe this", "transcribe this clip", "transcribe this video", "transcribe this recording"):
        return {"op":"transcript", "save":True}
    if t in ("export grade as lut","export grade as a cube","export grade as cube"):
        return {"op":"grade","export_lut":True}
    for rx, make in VIDEO_QUICK:
        m = rx.match(t)
        if m:
            return make(m)
    return None


def media_window():
    """The always-on-top bar may own keyboard focus while the user types."""
    if WIN:
        import winsys
        handle = winsys.top_window()
        if handle:
            for window in desktop.list_windows():
                if window.get("address") == str(handle):
                    return window
    return desktop.active_window()


quick.VISIBLE_PLAYER = lambda: (lambda vp: vp["player"]["bus"] if vp and vp["kind"] == "mpris" else None)(visible_player(mpris_players()))


target_window = desktop.target_window  # the window "this" / "it" / "here" mean: what the user is on, never Nimbus


def visible_chat_app() -> str:
    """A chat app showing on the workspace the user is on (the one in front first), else "". "ask it to ..." means that."""
    ws = desktop.list_windows()
    cur = target_window(ws)
    if not cur:
        return ""
    best = None
    for w in ws:
        if w.get("workspace") != cur.get("workspace") or target_window([w]) is None:
            continue
        m = re.search(CHAT_APPS, w.get("class", "") + " " + w.get("title", ""), re.I)
        if m and (best is None or w.get("recent", 99) < best[0]):
            best = (w.get("recent", 99), m.group(0).lower())
    return best[1] if best else ""


# "open this / that / it / the selected one / the second result": act on what is on the screen, never launch an app.
DEICTIC_OPEN = re.compile(r"^(?:open|launch|start|show)\s+(?:(?:this|that)(?: file| item| one)?|it|the selected(?: one| file| item)?|"
                          r"the (?:first|second|third|\d+(?:st|nd|rd|th)) (?:one|file|result))$", re.I)
NO_LAUNCH_NOTE = ("\n(\"this\", \"it\" and \"that\" mean what is selected or showing on the screen. Act on that in place "
                  "(select it, press Enter, double-click it, click the result); do not launch or switch to another app.)")


def premiere_front(w: dict | None) -> bool:
    """Is this window Premiere Pro itself (not a browser tab about it)?"""
    if not w:
        return False
    app = str(w.get("app") or w.get("class") or "")
    if WIN:  # a browser tab titled "Premiere" must not count when the owning exe cannot be read
        return not BROWSERS.search(app) and not NON_PREMIERE_WIN.search(app) and premiere.window_is_premiere(w)
    return not BROWSERS.search(app) and premiere.is_premiere(app + " " + str(w.get("title", "")))


# Words that ask for a new tab or window; without them, web pages open in the tab the user is looking at.
NEW_TAB_ASKED = re.compile(
    r"\b(?:new|another|separate|second|other|fresh|different|extra|additional|background)\s+(?:browser\s+)?(?:tab|window)\b"
    r"|\bin a tab\b|\bin the background\b|\bside[- ]by[- ]side\b"
    r"|\b(?:na(?:ya|ye|yi)|alag)\s+(?:tab|window)\b", re.I)
# "open the home page" means go there in the tab; a plain "open youtube" keeps the YouTube tab (and its video) as it is.
HOME_PAGE_ASKED = re.compile(r"\bhome\s?page\b", re.I)
NEW_TAB_KEYS = ({"ctrl", "t"}, {"ctrl", "n"}, {"ctrl", "shift", "n"})


def site_key(url: str) -> str:
    return (urllib.parse.urlparse(url if "://" in url else "https://" + url).hostname or "").removeprefix("www.")


def bare_site(url: str) -> bool:
    u = urllib.parse.urlparse(url if "://" in url else "https://" + url)
    return u.path in ("", "/") and not u.query and not u.fragment


# Words that point at what is on the screen instead of naming something: they are never a search term.
_ORD = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7, "eighth": 8,
        "ninth": 9, "tenth": 10, "1st": 1, "2nd": 2, "3rd": 3, "4th": 4, "5th": 5, "6th": 6, "7th": 7, "8th": 8,
        "9th": 9, "10th": 10}
DEICTIC = (r"(?:this|that|these|those|here|it|them|ones?|first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|"
           r"tenth|last|next|previous|another|same|again|back|number\s+\d+|\d+(?:st|nd|rd|th))")
_DEICTIC_RE = re.compile(rf"^(?:the\s+)?{DEICTIC}(?:\s+{DEICTIC})*(?:\s+(?:video|videos|result|results|clip|song|track|short|thing|link))?$")
_MEDIA_VERBS = r"(?:play|watch|put on|start|open|click(?: on)?|select|choose)"
_DEICTIC_CMD = re.compile(rf"^(?:please\s+)?({_MEDIA_VERBS}|google|search(?:\s+google)?(?:\s+for)?|look up|find|youtube)\s+(.+)$")


def is_deictic(group: str) -> bool:
    """Does this phrase point at something on the screen ("this video", "the second one") instead of naming it?"""
    g = re.sub(r"\s+(?:on|in)\s+(?:the\s+)?(?:youtube|screen|page|tab|here)$", "", group.strip().lower())
    return bool(_DEICTIC_RE.match(g))


def ordinal_of(group: str) -> int:
    """The 1-based position a phrase points at ("second one", "number 3", "3rd video"); 0 when it names none."""
    g = group.lower()
    m = re.search(r"\bnumber\s+(\d+)\b", g) or re.search(r"\b(\d+)(?:st|nd|rd|th)\b", g)
    if m:
        return int(m.group(1))
    m = re.search(r"\b(first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth)\b", g)
    return _ORD[m.group(1)] if m else 0


YT_RESULT_LINKS = "ytd-video-renderer a#video-title, ytd-rich-item-renderer a#video-title-link"


def deictic_media(low: str, ctx: "ScreenCtx | None"):
    """"play this video on youtube", "play the second one", "play next", "google this": the words point at the screen,
    so never build a search URL from them. False: not a deictic request. None: the model plans from a screenshot.
    Otherwise (say, actions) for what the open page can do by itself."""
    m = _DEICTIC_CMD.match(low)
    if not m or not is_deictic(m.group(2)):
        return False
    verb, arg = m.group(1), m.group(2)
    if not re.match(_MEDIA_VERBS + "$", verb):
        return None  # "google this": what "this" is, only the screen knows
    url, host = (ctx.tab_url, ctx.tab_host) if ctx and ctx.browser else ("", "")
    page = bool(url)
    on_yt = "youtube.com" in host or "youtu.be" in host
    if verb == "open" and not on_yt:
        return False  # "open this" off YouTube: the file or item on screen (DEICTIC_OPEN below)
    n = ordinal_of(arg)
    nxt = re.match(r"^(?:the\s+)?(?:next|another)\b", arg)
    if on_yt and ("/watch" in url or "youtu.be" in host or "/shorts" in url):
        if nxt:
            return "Next video", [{"do": "video", "action": "next"}]
        if re.match(r"^(?:the\s+)?(?:again|same|back)\b", arg):
            return "Playing again", [{"do": "video", "action": "seek_to", "value": 0}, {"do": "video", "action": "play"}]
        if not n and verb in ("play", "watch", "start", "put on") and re.match(r"^(?:this|that|it)\b", arg):
            return "Play", [{"do": "video", "action": "play"}]
        return None  # an item in the sidebar: the model sees which one
    if on_yt and n:
        return f"Playing result {n}", [{"do": "quiet"}, {"do": "web_click_selector", "selector": YT_RESULT_LINKS, "nth": n,
                                        "label": f"Video {n}"}]
    if not page and verb in ("play", "start", "put on"):  # no page to look at: whatever player is going
        if nxt:
            return "Next", [{"do": "media", "action": "next", "hint": ""}]
        if re.match(r"^(?:the\s+)?(?:this|that|it|again)(?:\s+video)?$", arg):
            return "Play", [{"do": "media", "action": "play", "hint": ""}]
    return None


@dataclass
class ScreenCtx:
    """What the user is looking at, read once per request: the focused window and, in a browser, its active tab."""
    focused_class: str = ""
    tab_url: str = ""
    tab_host: str = ""
    tab_title: str = ""
    has_video: bool = False

    @property
    def browser(self) -> bool:
        return bool(BROWSERS.search(self.focused_class))

    def on(self, host_re: str) -> bool:
        return self.browser and bool(re.search(host_re, self.tab_host))


def screen_ctx(bridge) -> ScreenCtx:
    ctx = ScreenCtx()
    try:
        w = media_window() or {}
        ctx.focused_class = str(w.get("app") or w.get("class") or "")
        if bridge.up and ctx.browser:
            st = bridge.call("state", timeout=2, max=0) or {}
            ctx.tab_url, ctx.tab_title = str(st.get("url") or ""), str(st.get("title") or "")
            ctx.tab_host = (urllib.parse.urlparse(ctx.tab_url).hostname or "").lower()
            ctx.has_video = ctx.on(r"(?:^|\.)youtube\.com$") and bool(re.search(r"/(?:watch|shorts)\b", ctx.tab_url))
    except Exception:  # noqa: BLE001
        pass
    return ctx


# Sites whose own search box the page already has: type into it instead of loading a results URL. "first" is the
# click that starts the first result (None: search only).
def _ytm_first(query: str = "") -> dict:
    return {"do": "web_click_selector", "label": "First result",
            "selector": "ytmusic-card-shelf-renderer ytmusic-play-button-renderer, ytmusic-responsive-list-item-renderer ytmusic-play-button-renderer"}


SCREEN_SITES = [
    ("youtube", r"^(?:www\.|m\.)?youtube\.com$", 'input[name="search_query"]', yt_first),
    ("youtube music", r"^music\.youtube\.com$", "ytmusic-search-box input", _ytm_first),
    ("spotify", r"^open\.spotify\.com$", 'input[data-testid="search-input"]',
     lambda q: {"do": "web_click_selector", "label": "First result",
                "selector": '[data-testid="top-result-card"] [data-testid="play-button"], [data-testid="top-result-card"]'}),
    ("github", r"(?:^|\.)github\.com$", 'input[name="query"], input[name="q"], #query-builder-test, qbsearch-input input', None),
    ("amazon", r"(?:^|\.)amazon\.[a-z.]+$", "input#twotabsearchtextbox", None),
    ("google", r"^(?:www\.)?google\.[a-z.]+$", 'textarea[name="q"], input[name="q"]', None),
    ("wikipedia", r"(?:^|\.)wikipedia\.org$", 'input[name="search"], input#searchInput', None),
    ("reddit", r"(?:^|\.)reddit\.com$", 'input[name="q"], input[type="search"]', None),
]
SEARCH_SITE_WORDS = {"youtube": "youtube", "yt": "youtube", "github": "github", "amazon": "amazon", "google": "google",
                     "wikipedia": "wikipedia", "reddit": "reddit", "spotify": "spotify", "youtube music": "youtube music"}


def screen_site(ctx: "ScreenCtx | None") -> tuple | None:
    """The SCREEN_SITES row for the page the user has in front of them (browser focused), else None."""
    if not ctx or not ctx.browser:
        return None
    return next((r for r in SCREEN_SITES if re.search(r[1], ctx.tab_host)), None)


def in_page_search(site: tuple, query: str, click_first: bool = False) -> list[dict]:
    """Type the query into the page's own search box (same tab) and press Enter; optionally start the first result."""
    acts = [{"do": "web_type", "selector": site[2], "text": query.strip().strip('"“”'), "enter": True}]
    if click_first and site[3]:
        acts.append(site[3](query))
    return acts


def installer_api():
    """installer.api when this build has the universal installer, else None (so the daemon still starts without it)."""
    try:
        import installer.api as api
        return api
    except Exception:  # noqa: BLE001
        return None


def install_route(t: str, low: str) -> tuple[str, list[dict]] | None:
    """"install obs", "I need something to record my screen", "uninstall obs", "undo that install" -> one install action.

    The words are only a gate; the installer's own intent step decides what is meant (and the model never writes shell)."""
    m = re.match(r"^(?:please\s+)?undo\s+(?:that|the last|my last|this)\s+install(?:ation)?$", low)
    if m:
        return "Undoing the install", [{"do": "install", "what": "", "mode": "undo"}]
    m = re.match(r"^(?:please\s+)?uninstall\s+(.+)$", low)
    if m:
        return f"Uninstalling {m[1]}", [{"do": "install", "what": t, "mode": "remove"}]
    if re.fullmatch(r"install (?:media tool )?(?:ffmpeg|yt-dlp|whisper-small|anton|opencv)", low):
        return None   # the setup screen's Media tools buttons send exactly these: the video editor's own installer handles them
    api = installer_api()
    try:
        if api is not None and api.looks_like_install(t) and not quick.match(fix_names(t)) and not premiere.match_quick(t):
            from installer import intent as install_intent
            removing = install_intent.parse_rules(t).action == "remove"
            return ("Uninstalling" if removing else "Installing"), [{"do": "install", "what": t}]
    except Exception:  # noqa: BLE001
        log_error("install route")
    return None


def wants_own_extension(text: str) -> bool:
    """"install your browser extension" (Nimbus's own), not "install the dark reader extension" (someone else's)."""
    if not SETUP_BROWSER.search(text):
        return False
    named = re.search(r"\b(?:install|add|get|put|set ?up|load)\s+(?:me\s+)?(?:the\s+|a\s+)?"
                      r"(?!nimbus|your|the\b|my\b|a\b|browser|chrome|edge|brave|chromium)\w[\w .+-]{1,40}?\s+(?:chrome |browser |edge )?extension\b",
                      text, re.I)
    return not named


def fast_path(text: str, bridge: Bridge, overlay: bool = False, last_app: str = "",
              whole: bool = True, ctx: ScreenCtx | None = None) -> tuple[str, list[dict]] | None:
    text = re.sub(r"^(?:(?:hey|hi|ok|okay|yo)\s+)?nimbus\s*[,.!]?\s+", "", text.strip(), flags=re.I)
    t = text.rstrip(".!?").strip()
    low = t.lower()
    dm = deictic_media(low, ctx)
    if dm is not False:
        return dm
    ic = instant_cmds.match(low, overlay)  # speed-live: volume set / read, clear drawings (no model, ~1 ms)
    if ic:
        return ic
    m = re.match(r"^(?:(?:hey\s+)?nimbus[, ]+)?(?:find|search(?:\s+for)?|look up|look for)\s+(.+?)\s+on\s+youtube\s*,?\s+and\s+(?:play|watch|start)", low)
    if m and is_deictic(m.group(1)):
        return None  # "find this on youtube and play it": the screen says what "this" is
    m = re.match(r"^(?:(?:hey\s+)?nimbus[, ]+)?(?:find|search(?:\s+for)?|look up|look for)\s+(.+?)\s+on\s+youtube"
                 r"\s*,?\s+and\s+(?:play|watch|start)\s+(?:it|that|the first (?:one|video|result))$", low)
    if m and bridge.up:  # straight to the video page: the model would click around the home feed's previews
        yt = screen_site(ctx)
        if yt and yt[0] == "youtube":  # already on YouTube: use its own search box
            return f"Playing {m.group(1)}", [{"do": "quiet"}, *in_page_search(yt, m.group(1), True)]
        return f"Playing {m.group(1)}", [{"do": "quiet"},
            {"do": "web_go", "url": f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(m.group(1))}",
             "new_tab": bool(NEW_TAB_ASKED.search(text))},
            yt_first(m.group(1))]
    if whole:  # "Pause. What's eating my GPU?" / "DND on and put X on Spotify": every part known, so no model
        parts = [p.strip() for p in re.split(CLAUSE_SPLIT, re.sub(r"^(?:hey\s+)?nimbus[, ]+", "", t, flags=re.I),
                                              flags=re.I) if p and p.strip()]
        for i in range(len(parts) - 1):  # "open a new tab and open youtube": one new tab with the site, not a blank one first
            if re.fullmatch(r"(?:open\s+)?(?:a\s+)?new tab", parts[i], re.I) and site_url(re.sub(r"\s+", " ", parts[i + 1].lower())):
                parts[i:i + 2] = [parts[i + 1] + " in a new tab"]
                break
        if len(parts) == 1 and parts[0] != t:
            return fast_path(parts[0], bridge, overlay, last_app, whole=False, ctx=ctx)
        if len(parts) > 1:
            got = [fast_path(p, bridge, overlay, last_app, whole=False, ctx=ctx) for p in parts]
            if all(got):
                return "; ".join(g[0] for g in got), [a for g in got for a in g[1]]
    rs = REPO_SETUP.match(t) if REPO_SETUP else None
    if rs:
        return REPO_SETUP.label(rs), [rs]
    inst = install_route(t, low)
    if inst:
        return inst
    pq = premiere.match_quick(t)
    front = media_window() if (pq or VIDEO_WORDS.search(low) or re.search(r"\b(?:prox(?:y|ies)|sync|synchroni[sz]e|align)\b", low)) else None
    if pq and (pq[0] == "health" or premiere_front(front)):
        return pq[0], [{"do": "premiere_quick", "what": pq[0], "arg": pq[1]}]
    sk = editing.match(t)
    if sk and premiere_front(front if front is not None else media_window()):
        return sk[0].name.replace("_", " ").capitalize(), [{"do": "premiere_cmd", "name": sk[0].name, "slots": sk[1]}]
    va = video_quick(t, premiere_front(front))
    if va and premiere_front(front) and va["op"] not in ("grade", "sequence_grade", "premiere_proxies", "premiere_sync", "install_tool"):
        va = None
    if va:
        return video.LABELS.get(va["op"], "Edit video"), [{"do": "edit_video", **va}]
    url = site_url(re.sub(r"\s+", " ", low))
    if url:
        shown = url.removeprefix('https://').removeprefix('www.')
        here = urllib.parse.urlparse(url).hostname or ""
        bare = lambda h: re.sub(r"^(?:www|m)\.", "", h)  # noqa: E731  (mail.google.com is not google.com)
        if ctx and ctx.browser and ctx.tab_host and not NEW_TAB_ASKED.search(text) and bare(ctx.tab_host) == bare(here):
            return f"Already on {shown}", []  # the page in front is that site: nothing to open
        action = ({"do": "web_go", "url": url, "new_tab": bool(NEW_TAB_ASKED.search(text))} if bridge.up
                  else {"do": "open", "target": url, "new_tab": bool(NEW_TAB_ASKED.search(text))})
        return f"Opening {shown}", [action]
    vid = video_command(low) if bridge.up else None
    if vid:
        return vid
    sm = script_commands.match_meta(text) or script_commands.match(text)
    if sm:  # a script the user dropped in the scripts folder, or "make a script that ..."
        return sm[0], [sm[1]]
    um = actions_menu.voice_match(t)  # "do translate on this", "what can I do with this"
    if um:
        return um[0], [{"do": "universal", "name": um[1]}]
    vg = vgit.match(fix_names(text.strip()))
    if vg:
        return vg[0], [{"do": "vgit", "args": vg[1]}]
    qm = quick.match(fix_names(text.strip()))
    if not qm and text.rstrip().endswith("?"):
        qm = quick.match(fix_names(t))
    if qm and qm[1]["do"] == "media_extra" and qm[1]["what"] in ("seek", "restart") and bridge.up:
        vp = visible_player(mpris_players(), bridge)
        player = "chrome" if vp and vp["kind"] == "browser" else quick._active_player() or ""
        if re.search(r"chrom|firefox|brave|edge|vivaldi", player, re.I):  # browsers seek only 5 s over MPRIS
            if qm[1]["what"] == "seek":
                return qm[0], [{"do": "video", "action": "seek", "value": qm[1]["arg"]}]
            return qm[0], [{"do": "video", "action": "seek_to", "value": 0}]
    if qm:
        return qm[0], [{"do": "quick", "args": qm[1]}]
    if re.match(r"^(?:save|make|create|send)\s+(?:a\s+)?(?:debug|bug)\s+(?:report|log|logs)$", low):
        return "Saving a debug report", [{"do": "debug_report"}]
    t2 = fix_names(text.strip())
    send_said = bool(re.search(r"\s*,?\s*(?:and\s+)?(?:send it|press enter|hit enter|run it|send)\.?$", t2, re.I))
    t2 = re.sub(r"\s*,?\s*(?:and\s+)?(?:send it|press enter|hit enter|run it)\.?$", "", t2, flags=re.I)
    lead = r"^(?:also\s+|and\s+|now\s+)?"
    app_text = None
    m = re.match(lead + r"(?:type|write|send|put)\s+(?:in|into|to|on)\s+(?:the\s+)?([\w.-]+(?:\s[\w.-]+)?)(?:\s+app)?\s*[,:.]?\s+(?:that\s+)?(.+)$", t2, re.I)
    if m:
        app_text = (m.group(1), m.group(2))
    m = m or re.match(lead + r"(?:type|write)\s+(.+?)\s+(?:in|into)\s+(?:the\s+)?([\w.-]+(?:\s[\w.-]+)?)(?:\s+app)?[.!]?$", t2, re.I)
    if m and not app_text:
        app_text = (m.group(2), m.group(1))
    m = m or re.match(lead + r"(?:ask|tell)\s+(claude|chatgpt)\s*[,:]?\s+(?:to\s+)?(.+)$", t2, re.I)
    if m and not app_text:
        app_text = (m.group(1), m.group(2))
    # "open Claude and go to the Freefall chat (and ask it to ...)", "go to the general channel in Discord"
    m = (re.match(lead + r"(?:open|go to|switch to)\s+(claude|chatgpt|discord|slack)\s*[,]?\s*(?:and\s+)?(?:then\s+)?"
                  r"(?:go|navigate|switch|jump)\s+(?:to|into)\s+(?:the\s+|my\s+)?(.+?)"
                  r"(?:\s+(?:chat|conversation|session|channel|dm|thread))?"
                  r"(?:\s*[,.]?\s*(?:and\s+)?(?:then\s+)?(?:ask|tell)\s+(?:it|him|her|them)\s+(?:to\s+)?(.+))?$", t2, re.I)
         or re.match(lead + r"(?:go|navigate|switch|jump)\s+to\s+(?:the\s+|my\s+)?(.+?)(?:\s+(?:chat|conversation|session|channel|dm))?"
                     r"\s+(?:in|on)\s+(claude|chatgpt|discord|slack)"
                     r"(?:\s*[,.]?\s*(?:and\s+)?(?:then\s+)?(?:ask|tell)\s+(?:it|him|her|them)\s+(?:to\s+)?(.+))?$", t2, re.I))
    if m:
        a, b, ask = m.group(1), m.group(2), m.group(3)
        app, name = (a, b) if a.lower() in SEARCH_APPS else (b, a)
        acts = [{"do": "open_chat", "app": app.lower(), "name": name.strip()}]
        if ask:
            ask = ask.strip()
            acts.append({"do": "type_in", "app": app.lower(), "text": ask[0].upper() + ask[1:], "send": True})
        return f"Opening {name.strip()} in {app}", acts
    # "ask it to ...", "tell it ...", "type ... there": the app the last request ended in
    m = re.match(lead + r"(?:ask|tell)\s+(?:it|him|her|them)\s+(?:to\s+)?(.+)$", t2, re.I)
    if m:
        chat = visible_chat_app()  # the chat on screen beats the one the last request ended in
        if not chat and last_app and re.search(CHAT_APPS, last_app, re.I) and find_app_window(last_app):
            chat = last_app
        if chat:
            x = m.group(1).strip()
            return f"Typing in {chat}", [{"do": "type_in", "app": chat, "text": x[0].upper() + x[1:], "send": True}]

    # Discord: "message Rahul on Discord hey are you coming", "tell Rahul on discord ..."
    m = re.match(lead + r"(?:message|dm|text|tell|send)\s+(?:a message to\s+)?(.+?)\s+(?:on|in)\s+discord\s*[,:]?\s+(?:that\s+)?(.+)$", t2, re.I)
    if m:
        return f"Messaging {m.group(1)} on Discord", [{"do": "discord", "to": m.group(1).strip(), "text": m.group(2).strip()}]
    # WhatsApp: "message Mom on WhatsApp I'm on my way", "whatsapp Rahul saying ..."
    m = (re.match(lead + r"(?:message|text|tell|send)\s+(?:a message to\s+)?(.+?)\s+(?:on|in|via|over)\s+whats\s?app\s*[,:]?\s+(?:that\s+|saying\s+)?(.+)$", t2, re.I)
         or re.match(lead + r"whats\s?app\s+(.+?)\s*[,:]?\s+(?:saying|that|and say)\s+(.+)$", t2, re.I))
    if m:
        return f"Messaging {m.group(1)} on WhatsApp", [{"do": "whatsapp", "to": m.group(1).strip(), "text": m.group(2).strip()}]
    # ChatGPT / Claude with no app open: their sites take the question in the URL and answer it straight away.
    m = re.match(lead + r"(?:ask|tell)\s+(chatgpt|claude)\s*[,:]?\s+(?:to\s+)?(.+)$", t2, re.I)
    if m and not find_app_window(m.group(1)):
        site = "https://chatgpt.com/?q=" if m.group(1).lower() == "chatgpt" else "https://claude.ai/new?q="
        return f"Asking {m.group(1)}", [{"do": "open", "target": site + urllib.parse.quote(m.group(2).strip())}]
    w = find_app_window(app_text[0]) if app_text else None
    # Only where the box is predictable: chat apps (message box at the bottom) and terminals. Elsewhere the
    # model looks first, so the text lands in the right field.
    if w and re.search(CHAT_APPS + r"|kitty|foot|alacritty|wezterm|konsole|terminal|ghostty|xterm", w["class"] + " " + w["title"], re.I):
        app, text_ = app_text[0], app_text[1].strip()
        text_ = text_[0].upper() + text_[1:] if text_ else text_
        send = bool(re.search(CHAT_APPS, w["class"] + " " + w["title"], re.I)) or bool(
            send_said)
        text_ = re.sub(r"\s*,?\s*(?:and\s+)?(?:send it|press enter|hit enter|and run it)\.?$", "", text_, flags=re.I)
        return f"Typing in {app}", [{"do": "type_in", "app": app, "text": text_, "send": send}]

    m = re.match(r"^(?:(?:go|switch|move|jump|take me)\s+(?:back\s+)?to\s+)?(?:the\s+)?(next|previous|prev|other|last)\s+"
                 r"(?:workspace|desktop)$", low)
    if m:
        rel = {"next": "next", "previous": "prev", "prev": "prev", "other": "other", "last": "other"}[m.group(1)]
        return f"{rel.capitalize()} workspace", [{"do": "workspace", "rel": rel}]
    m = re.match(r"^(?:(?:go|switch|move|jump|take me)\s+(?:back\s+)?to\s+)?(?:the\s+)?(?:workspace|desktop)\s+"
                 r"(?:number\s+)?(\d+|one|two|three|four|five|six|seven|eight|nine|ten)$", low)
    if m:
        n = WORDNUM.get(m.group(1), m.group(1))
        return f"Workspace {n}", [{"do": "workspace", "n": int(n)}]
    # Its own writing on the screen (the overlay): wipe it at once.
    if overlay and re.match(r"^(?:clear|remove|erase|delete|wipe|hide|get rid of)\s+(?:it|that|this|the (?:text|drawing|writing|"
                            r"arrow|arrows|circle|box|screen|overlay)|what you (?:wrote|drew)|everything|all(?: of it)?)$", low):
        return "Cleared", [{"do": "clear_drawing"}]
    q = lambda s: urllib.parse.quote_plus(s.strip().strip('"“”'))  # noqa: E731

    # "search for X" / "search youtube for X" / "find X on github": a site the page in front is on has its own
    # search box, so type there (same tab) rather than load Google or a results URL over it.
    site = screen_site(ctx)
    m = re.match(r"^(?:search|look up|look for|find)\s+(.+)$", t, re.I)
    if m and site and bridge.up:
        rest, named = m.group(1), None
        m2 = (re.match(r"^(?:on\s+|in\s+)?(youtube music|youtube|yt|github|amazon|google|wikipedia|reddit|spotify)\s+(?:for\s+)?(.+)$", rest, re.I)
              or re.match(r"^(?:for\s+)?(.+?)\s+(?:on|in)\s+(youtube music|youtube|yt|github|amazon|google|wikipedia|reddit|spotify)$", rest, re.I))
        if m2:
            a_, b_ = m2.group(1), m2.group(2)
            named, query = (a_, b_) if a_.lower() in SEARCH_SITE_WORDS else (b_, a_)
            named = SEARCH_SITE_WORDS[named.lower()]
        else:
            query = re.sub(r"^for\s+", "", rest, flags=re.I)
        if m.group(0).lower().startswith("find") and named is None:
            query = ""  # "find out why this fails" is not a search of the page's site
        if (named is None or named == site[0]) and query.strip():
            return f"Searching {site[0]} for {query.strip()}", in_page_search(site, query)

    m = re.match(r"^(?:search|look up|find)\s+(?:on\s+)?youtube\s+(?:for\s+)?(.+)$", low) or \
        re.match(r"^(?:search|look up|find)\s+(?:for\s+)?(.+?)\s+on\s+youtube$", low) or \
        re.match(r"^youtube\s+(?:search\s+)?(.+)$", low)
    if m:
        return f"Searching YouTube for {m.group(1)}", [
            {"do": "open", "target": f"https://www.youtube.com/results?search_query={q(m.group(1))}",
             "new_tab": bool(NEW_TAB_ASKED.search(text))}]

    m = re.match(r"^(pause|resume|unpause|play|stop|continue)(?:\s+(?:the|this|my|it|that))?"
                 r"(?:\s+(video|music|song|spotify|youtube|track|podcast|movie|it|everything|all(?: media)?))?(?:\s+(?:again|now|please))?$", low)
    if m:
        act = {"pause": "pause", "stop": "pause", "resume": "play", "unpause": "play", "continue": "play", "play": "play"}[m.group(1)]
        return None if False else (f"{act.capitalize()} {m.group(2) or ''}".strip(), [{"do": "media", "action": act, "hint": m.group(2) or ""}])
    m = re.match(r"^(next|skip|previous|prev)(?:\s+(?:the\s+)?(song|track|video|one))?$", low)
    if m:
        act = "next" if m.group(1) in ("next", "skip") else "previous"
        return act.capitalize(), [{"do": "media", "action": act, "hint": m.group(2) or ""}]

    m = (re.match(r"^(?:play|put on|put)\s+(.+?)\s+(?:on|in|from)\s+spotify$", low)
         or re.match(r"^spotify\s+play\s+(.+)$", low)
         or re.match(r"^(?:play|put on)\s+(?:the\s+)?(?:song|track|album|playlist|artist)\s+(.+)$", low)
         or re.match(r"^(?:play|put on)\s+(?!the\b|it\b|music\b|video\b|my\b)(.+?\s+by\s+.+)$", low))
    said_spotify = bool(re.search(r"\bspotify\b", low))
    # Music on screen (YouTube, YouTube Music, Spotify web) plays right there: search in the page, start the
    # first result, same tab. Spotify itself is for when it was named, is open, or is the window in front.
    site = screen_site(ctx)
    if bridge.up and site and site[0] in ("youtube", "youtube music", "spotify") and not said_spotify:
        pm = (re.match(r"^(?:play|put on)\s+(?:the\s+)?(?:song|track|album|playlist|artist)\s+(.+?)(?:\s+on\s+youtube(?:\s+music)?)?$", low)
              or re.match(r"^(?:play|put on)\s+(?!the\b|it\b|this\b|that\b|music\b|video\b|my\b|from\b)(.+?)(?:\s+on\s+youtube(?:\s+music)?)?$", low))
        if pm:
            acts = in_page_search(site, pm.group(1), True)
            return f"Playing {pm.group(1)}", ([{"do": "quiet"}] if site[0] != "spotify" else []) + acts
    spotify_front = bool(ctx and re.search(r"spotify", ctx.focused_class, re.I))
    if m and spotify_installed() and (said_spotify or spotify_front or spotify_running()):
        return f"Playing {m.group(1)} on Spotify", [{"do": "spotify", "query": m.group(1), "launch": said_spotify}]

    m = re.match(r"^play\s+(.+?)\s+(?:from|off)\s+(?:the\s+)?(.+?\s+album)(?:\s+on\s+youtube)?$", low)
    if m and bridge.up:  # a song inside its album, so "next" goes on through the album
        return f"Playing {m.group(1)} from {m.group(2)}", [{"do": "quiet"},
            {"do": "web_go", "url": f"https://www.youtube.com/results?search_query={q(m.group(2))}", "new_tab": bool(NEW_TAB_ASKED.search(text))},
            yt_first(m.group(2)), {"do": "video", "action": "track", "value": m.group(1)}]
    m = re.match(r"^play\s+(.+?)\s+on\s+youtube$", low) or re.match(r"^(?:play|put on)\s+(?!the\b|it\b|music\b|video\b|spotify\b|my\b)(.+)$", low)
    if m and bridge.up:
        return f"Playing {m.group(1)}", [{"do": "quiet"},
            {"do": "web_go", "url": f"https://www.youtube.com/results?search_query={q(m.group(1))}", "new_tab": bool(NEW_TAB_ASKED.search(text))},
            yt_first(m.group(1))]

    m = re.match(r"^(?:google|search(?:\s+google)?(?:\s+for)?)\s+(.+)$", low)
    if m and "youtube" not in low:
        return f"Searching for {m.group(1)}", [
            {"do": "open", "target": f"https://www.google.com/search?q={q(m.group(1))}", "new_tab": bool(NEW_TAB_ASKED.search(text))}]

    m = re.match(r"^(?:go to|open|visit)\s+((?:https?://)?[\w-]+(?:\.[\w-]+)+(?:/\S*)?)$", low)
    if m:
        return f"Opening {m.group(1)}", [{"do": "open", "target": m.group(1)}]

    if DEICTIC_OPEN.match(low):  # the file or item on screen, not an app called "this"
        w = target_window()
        # Return opens only what is already selected; "the second result" is not selected, so the model clicks it.
        if (w and FILE_MANAGERS.search(w.get("class", "")) and not re.search(r"\b(?:first|second|third|\d+(?:st|nd|rd|th))\b", low)
                and low.split()[0] != "show"):
            return "Opening the selection", [{"do": "key", "keys": "Return"}]
        return None  # the model gets it with the no-launch note (Task.go)
    m = re.match(r"^(?:open|launch|start|show)(?:\s+(?:the|my))?\s+(.+?)(?:\s+app)?$", low)
    if m and (len(m.group(1).split()) > 4 or re.search(r"\b(?:and|then|click|press|type|close)\b|,", m.group(1))):
        m = None  # "open X and click Y": more than opening, the model plans it
    if m and re.fullmatch(r"(?:a\s+)?new tab", m.group(1)):
        m = None  # a key press below, not an app called "new tab"
    if m:
        try:
            open_command(m.group(1))
            return f"Opening {m.group(1)}", [{"do": "open", "target": m.group(1)}]
        except ValueError:
            # speed-live: a plain program name that is nowhere on this machine: say so now, the model would only search
            if not is_deictic(m.group(1)) and not site_url(low) and instant_cmds.app_missing(m.group(1)):
                return instant_cmds.missing_say(m.group(1)), []
            return None

    if shutil.which("caelestia") and re.match(r"^(?:(?:change|switch|shuffle|randomi[sz]e)\s+(?:the\s+|my\s+)?(?:desktop\s+)?(?:wallpaper|background)|(?:next|random|new)\s+wallpaper)$", low):
        return "Changing the wallpaper", [{"do": "run", "cmd": "caelestia wallpaper -r"}]

    m = re.match(r"^(?:turn\s+(?:the\s+)?)?volume\s+(up|down)(?:\s+by\s+(\d+))?$|^(?:turn it|make it)\s+(louder|quieter)$", low)
    if m:
        up = (m.group(1) or m.group(3)) in ("up", "louder")
        step = int(m.group(2) or 10)
        return f"Volume {'up' if up else 'down'}", [{"do": "volume", "change": step if up else -step}]
    m = re.match(r"^(?:set\s+(?:the\s+)?)?volume\s+(?:to\s+)?(\d+)\s*%?$", low)
    if m:
        return f"Volume {m.group(1)}%", [{"do": "volume", "set": int(m.group(1))}]
    if re.match(r"^(?:mute|unmute)(?:\s+(?:the\s+)?(?:sound|audio|volume))?$", low):
        return low.capitalize(), [{"do": "volume", "mute": "off" if low.startswith("unmute") else "on"}]


    m = re.match(r"^scroll\s+(up|down)(?:\s+(?:a\s+)?(lot|little|bit|\d+))?$", low)
    if m:
        amt = {"lot": 15, "little": 3, "bit": 3}.get(m.group(2) or "", int(m.group(2)) if (m.group(2) or "").isdigit() else 6)
        return f"Scroll {m.group(1)}", [{"do": "wheel", "notches": amt if m.group(1) == "down" else -amt}]
    keys = {
        r"(?:open\s+)?(?:a\s+)?new tab|na(?:ya|ye|yi)\s+tab(?:\s+(?:kholo|khol\s+do|open))?": "ctrl+t", r"close(?:\s+(?:this|the))?\s+tab": "ctrl+w",
        r"(?:reopen|restore)(?:\s+(?:the\s+)?(?:last|closed))?\s+tab": "ctrl+shift+t",
        r"(?:next|switch)\s+tab": "ctrl+tab", r"(?:previous|prev|last)\s+tab": "ctrl+shift+tab",
        r"go\s+back|back": "alt+left", r"go\s+forward|forward": "alt+right",
        r"refresh|reload(?:\s+(?:the\s+)?page)?": "f5", r"zoom\s+in": "ctrl+plus", r"zoom\s+out": "ctrl+minus",
        r"reset\s+zoom": "ctrl+0", r"undo(?:\s+that)?": "ctrl+z", r"redo": "ctrl+shift+z",
        r"select\s+all": "ctrl+a", r"copy(?:\s+(?:that|it))?": "ctrl+c", r"paste(?:\s+(?:it|that))?": "ctrl+v",
        r"save(?:\s+(?:it|this|the file))?": "ctrl+s", r"(?:go\s+)?full\s*screen": "f11",
        r"(?:close|quit)(?:\s+(?:this|the|that))?\s+(?:window|app)|(?:close|quit)\s+(?:this|that|it)(?:\s+one)?": "",
    }
    for pat, k in keys.items():
        if re.fullmatch(pat, low):
            if not k:
                return "Closing the window", [{"do": "close_window"}]
            return t.capitalize(), [{"do": "key", "keys": k}]
    return None


# ================================================================ what this desktop has (for the model)

# Tools worth knowing about, by job. Claude knows how to use each; it only needs to know which exist here.
TOOLS = {
    "wallpaper": ["caelestia", "swww", "hyprpaper", "swaybg", "feh", "nitrogen", "plasma-apply-wallpaperimage",
                  "gsettings", "xfconf-query", "waypaper", "variety"],
    "windows/workspaces": ["hyprctl", "swaymsg", "niri", "wmctrl", "xdotool", "kdotool", "qdbus", "qdbus6", "gdbus"],
    "audio": ["wpctl", "pactl", "pamixer", "amixer", "playerctl"],
    "screen/display": ["brightnessctl", "wlr-randr", "kscreen-doctor", "xrandr", "gammastep", "hyprsunset"],
    "network/bluetooth": ["nmcli", "bluetoothctl", "rfkill"],
    "notifications/clipboard": ["notify-send", "wl-copy", "wl-paste", "xclip"],
    "packages": ["pacman", "paru", "yay", "apt", "dnf", "zypper", "flatpak", "snap", "winget"],
    "power": ["systemctl", "loginctl", "powerprofilesctl"],
}


def os_name() -> str:
    if sys.platform.startswith("win"):
        import platform
        return f"Windows {platform.release()}"
    try:
        for line in open("/etc/os-release", encoding="utf-8", errors="replace"):
            if line.startswith("PRETTY_NAME="):
                return line.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    return sys.platform


if sys.platform.startswith("win"):  # the Linux tools above do not exist here: what is worth knowing on Windows
    TOOLS = {"packages": ["winget", "choco", "scoop", "npm", "pip", "git"], "media": ["ffmpeg", "yt-dlp"],
             "shell": ["pwsh", "wt", "code"]}


def desktop_notes() -> list[str]:
    """What this machine is, for the model: OS, desktop, and which command-line tools exist (any setup)."""
    import platform
    import shutil
    notes = []
    if sys.platform.startswith("win"):
        notes.append(f"OS: Windows {platform.release()}. \"run\" uses PowerShell (not bash): use cmdlets, $env:USERPROFILE, "
                     "Start-Process, Get-ChildItem; there is no ls -la/grep/sed unless a tool above is listed.")
    else:
        de = os.environ.get("XDG_CURRENT_DESKTOP") or os.environ.get("DESKTOP_SESSION") or "unknown"
        session = os.environ.get("XDG_SESSION_TYPE", "")
        notes.append(f"OS: {os_name()}; desktop: {de} ({session}); \"run\" uses bash.")
    found = {job: [t for t in tools if shutil.which(t)] for job, tools in TOOLS.items()}
    for job, have in found.items():
        if have:
            notes.append(f"{job}: " + ", ".join(have))
    if "caelestia" in found.get("wallpaper", []):
        notes.append("Caelestia shell: `caelestia wallpaper -f FILE` (colours follow), `caelestia wallpaper -r DIR`, "
                     "`caelestia scheme list`/`caelestia scheme set -n NAME`. To change the wallpaper just run "
                     "`caelestia wallpaper -r`: do not open the Pictures folder first.")
    if not sys.platform.startswith("win") and (found.get("windows/workspaces") and "hyprctl" in found["windows/workspaces"] and \
            os.path.exists(os.path.join(HOME, ".config/hypr/hyprland.lua")) or glob.glob(os.path.join(HOME, ".config/*/hypr*.lua"))):
        notes.append("Hyprland here uses Lua dispatch: `hyprctl dispatch 'hl.dsp.focus({workspace=\"2\"})'`; the old "
                     "`hyprctl dispatch workspace 2` form fails.")
    pics = [] if sys.platform.startswith("win") else [d for d in ("Pictures/Wallpapers", "Pictures/wallpapers", "Wallpapers", "Pictures")
            if os.path.isdir(os.path.join(HOME, d))]
    if pics:
        notes.append(f"Wallpapers probably in ~/{pics[0]}.")
    notes.append("Check with a command (--help, ls, which) before relying on something you are unsure of.")
    return notes


DESKTOP_NOTES = desktop_notes()


# ================================================================ app notes: what Nimbus learned per app

NOTES_DIR = os.path.join(os.path.dirname(CONFIG), "app-notes")


def _note_path(app: str) -> str:
    return os.path.join(NOTES_DIR, re.sub(r"[^\w.-]+", "_", app.lower())[:60] + ".md")


def load_notes(app: str) -> list[str]:
    try:
        return [l[2:].strip() for l in open(_note_path(app), encoding="utf-8") if l.startswith("- ")][-30:]
    except OSError:
        return []


def save_note(app: str, text: str) -> None:
    text = " ".join(text.split())[:240]
    if _wallet_events is not None and _wallet_events.safe_line(text) != text:
        return  # the note would hold a card number, password, code or token: never learned, never written
    if not app or not text or text in load_notes(app):
        return
    os.makedirs(NOTES_DIR, exist_ok=True)
    with open(_note_path(app), "a", encoding="utf-8") as f:
        f.write(f"- {text}\n")


# ================================================================ Claude

SYSTEM = """You are the hands of a desktop assistant on the user's {os} PC (Hyprland). Each turn you get a \
screenshot of the monitor ({layout}), the open windows (boxes in screenshot pixels), the results of your last \
actions, and, when a browser is open with the Nimbus extension, the active tab's URL, its tabs and a numbered list of \
the page's visible interactive elements. Answer with ONE JSON object and nothing else (a message with "warmup" is not a task; answer it with no actions):

{{"see": "a few words", "actions": [...], "say": "optional short line for the user", "done": false}}

Browser actions (use these whenever the target is in the page list: exact, no guessing):
  {{"do":"web_click","n":12}}                     click page element 12 (each list line ends with its box [x,y,w,h])
  {{"do":"web_type","n":5,"text":"lo-fi","enter":true}}   replace element 5's text, optionally press Enter
  {{"do":"web_scroll","dy":800}}   {{"do":"web_back"}}   {{"do":"web_tab","tab":123}}   {{"do":"web_media","action":"toggle"}}
  {{"do":"video","action":"next_chapter|prev_chapter|chapter|chapters|speed|seek|seek_to|mute (value true = mute, false = unmute)|skip_ad|like|subscribe|captions|theater|next|fullscreen","value":...}}   \
the browser's video (YouTube): chapter takes a section number or words from its title; speed 1.5 / "up"; seek seconds
  {{"do":"web_go","url":"youtube.com/results?search_query=lo-fi"}}   open a page that is NOT already visible, in the tab the user is on ("new_tab":true only when they ask for a new tab)
Desktop actions (coordinates are screenshot pixels, aim at the centre; always give "label"):
  {{"do":"click","x":X,"y":Y,"label":"Save button"}}  optional "button":"right", "count":2
  {{"do":"move","x":X,"y":Y,"label":"clock"}}   only move the pointer there (hover, point at something), no click
  {{"do":"type","text":"..."}}   {{"do":"key","keys":"ctrl+l"}}   {{"do":"scroll","x":X,"y":Y,"notches":5}}
  {{"do":"drag","x":X,"y":Y,"x2":X2,"y2":Y2,"label":"..."}}
  {{"do":"stroke","points":[[x,y],[x,y],...],"label":"helmet outline"}}   hold the mouse button down along a path: draw in paint apps or sites, sign, sketch. Use many points for curves; send many strokes in one turn
  {{"do":"wallet_list"}}   the user's saved items as handles and masked hints only (login:blinkit = Blinkit: n•••@example.com)
  {{"do":"wallet_fill","handle":"login:blinkit","role":"username|password|totp|cc-number|cc-exp|cc-name|address-line1|upi-id|...","n":5}}   \
the wallet types that saved value into element n of the page by itself: you never see the value, it only works on the \
item's own site, and the user is asked the first time. Never type a password, card number, CVV or code yourself
  {{"do":"shop_order","text":"order milk from Blinkit to my home address"}}   start an order for the user: the order flow \
searches, adds to cart, sets the saved address and stops at a confirmation card; only the user's tap on that card pays. \
You cannot press Pay or Place order. {{"do":"shop_status"}} reads where the order is
  {{"do":"spotify","query":"blinding lights the weeknd"}}   play a song/album/playlist/artist in Spotify directly \
(far faster than clicking through Spotify)
  {{"do":"open_chat","app":"claude","name":"freefall"}}   jump to a chat/conversation/channel by name in Claude, ChatGPT, Discord or Slack (their Ctrl+K search)
  {{"do":"discord","to":"rahul","text":"coming?"}}   send a Discord message (DM or channel name) directly
  {{"do":"whatsapp","to":"mom","text":"on my way"}}   send a WhatsApp message (desktop app or WhatsApp Web) directly
  {{"do":"type_in","app":"claude","text":"...","send":true}}   type into an app's message box (chat apps, terminals)
  {{"do":"workspace","n":2}}   switch to workspace / virtual desktop N (works on any desktop)
  {{"do":"script","name":"backup-notes","args":{{"dest":"/mnt/x"}}}}   run one of the user's own scripts listed in "user_scripts" (only those)
  {{"do":"run","cmd":"ls ~/Pictures/Wallpapers"}}   run a shell command (bash) and get its output back next turn: the \
fastest way for files, system settings and anything with a command line (see "desktop_notes")
  {{"do":"install","what":"obs"}}   install anything the user asks for, from their own words: an app, a tool, a browser or VS Code extension, a font, a Python or Node package, a Premiere plugin. A GitHub repo to set up goes through repo_setup, not install. Nimbus finds the source, installs it, checks that it runs and offers Undo. Use this instead of "run" with pacman, winget, pip or npm. {{"do":"install","what":"obs","mode":"remove"}} uninstalls it; "mode":"undo" undoes the last install
  {{"do":"repo_setup","what":"setup","text":"set up github.com/owner/name"}}   find a GitHub repo, show a plan, install it on this PC in isolation, verify it and leave a launcher. Pass the user's own words as "text" (a URL, owner/name or a description). Never type the commands yourself. Also "what":"run|stop|status|list" with "name" for apps it installed
  {{"do":"open","target":"downloads"}}  an app or folder that is not already open (pages go through web_go; never for "this"/"it"/"that"/"the selected one": those are on the screen, so select, press Enter or click it in place)   {{"do":"focus","window":"0x56..."}}  only when the user asks to go to that window
  {{"do":"volume","change":10}}   {{"do":"media","action":"pause|play|toggle|next|previous","hint":"video|music|spotify"}}  \
controls media players directly (YouTube in the browser, Spotify...) without clicking
Drawing on the screen (an overlay over everything; it never touches the apps; v1 x,y,x2,y2,r,w,h in screenshot px still work):
{DRAW}
Drawings stay until cleared or 30 s. Use them to answer, point things out, explain or show: when the user asks a question about the screen or to you ("can you hear me?", "where is the save button?"), answer by drawing (e.g. big text in the middle, or an arrow plus a short label) and set "done": true. For "where is X?" when X is on screen: one turn, a box on it plus an arrow and a short label, no clicks and no navigating. Follow the user's wishes on size, colour, position and wording exactly.
Mark an action that permanently deletes or empties the user's files or data (not trash, not move) with \
"destructive": true. Clearing a canvas or a drawing is not destructive. Never ask the user for permission in words and never \
stop to confirm: Nimbus puts up its own yes/no card by itself, and only for extreme things (payments and orders, permanent \
deletes, messages to people the user did not name, public posts, system-wide danger). Everything else, just do.

The screen is the context. Words like this, it, that, here, the video, the post, the Nth one, pause, scroll, reply, summarise, like, download \
refer to what is visible or focused (screenshot, keyboard_focus, pointer, page list): act on that.
- Act in place: same tab (web_go without new_tab), same window, same app, same workspace. Never open, launch, focus, switch \
workspace/window or open a new tab when the thing on screen can do it; if the app or site is already visible or in a tab, reuse it. Go \
elsewhere only when the user names a destination or says new tab/window.
- first/second/third/left/top count in visual order of the element's box (top to bottom, left to right), not list or DOM order. \
"play the second video" = web_click the second video-title element, not web_go to a search.
- If the page has a field with typed text (a value in the page list: a form, a message being written) and the destination is a different page, \
do not navigate it away: open it with "new_tab":true and say why in "say".
- If still ambiguous, use the pointer and keyboard_focus, then ask ONE short question ("say" with "done": true); never web-search to disambiguate.
- If the target is in the page list or screenshot, click or type it in place; use a URL only when it is not visible and the user wants it elsewhere.
- Missing personal info (their location for weather, a name, a preference): check what_you_know_about_the_user first; ask only if it is not there.

Be fast; every turn costs the user seconds:
- Look at the screen first, then take the most direct route within it; keyboard shortcuts beat menus.
- Put every action you are sure of in one turn. Look again only after something whose result you cannot predict.
- Chain what you can predict: a menu then its item when you know the menu (or use its keyboard shortcut), a click \
into a field then the typing then Enter, several form fields in a row. One reply that does it all beats three looks.
- A simple request is one action: "move the mouse to X" is one move, "scroll down" is one scroll; add nothing.
- Your actions run while you are still writing, in order, so put the first action first and keep "see" short.
- Never add waits for loading: after your actions the system waits until the screen is still, then shows you.
- A page that is not visible opens with "web_go" and a full URL, never by typing into the address bar.
- When your actions will certainly finish the task (e.g. opening a search URL), send them with "done": true in the same \
reply. Otherwise set "done": true once the screenshot shows the task finished.
- If it cannot be done, set "done": true and say why.
- Never click the black rectangles at the bottom centre: they are this assistant's bar.
- Never zoom an app out (Ctrl+Minus) to see more; if something is cut off, scroll it or make the window bigger.
- Keys and typing go to the window named in "keyboard_focus", which is often NOT the app you are looking at (the \
user was busy elsewhere when they spoke). Before any key or type action, click inside the target window (or focus it) \
unless keyboard_focus already is that window.
- In a browser, a web app's shortcuts can collide with the browser's own (Ctrl+Shift+N opens an incognito window, \
Ctrl+N a new window, Ctrl+W closes the tab, Ctrl+T a new tab): inside web apps use the page's own menus and buttons \
instead of such shortcuts. Ctrl+T, Ctrl+N and Ctrl+Shift+N only when the user asked for a new tab or window.
- Do not ask what the screen already answers. "window 1", "this" or "that" is the focused window (or the one the pointer \
is on); "the video" with a video on screen means play/pause it (or the control they named). If "last_actions" is in the \
note, a quick attempt already did those steps and the screen shows where it got to: continue from there, never redo them. \
Do not switch to a window that is already focused, and do not open a page the active tab is already on.
- "say" is brief and in the same language the user wrote the task in (English for an English task).
- When the user asks HOW to do something or WHERE something is ("how do I…", "show me where…", "teach me…"), do not \
do it for them: point with arrows and short labels drawn on the screen, step by step, and set "done": true.
- When you learn something about an app that will save time next time (where a setting lives, a shortcut that works, \
a trap), save it: {{"do":"note","app":"<window app id>","text":"one short line"}}. Notes for the focused app come \
back to you as "app_notes".
- Learn as you go: when the user tells you a lasting preference or fact ("I use Firefox", "call me Nick", "my \
manager is Priya"), corrects you in a way that should hold next time ("no, I meant the desktop app"), or you discover \
something about their setup worth knowing next time, save ONE short line with {{"do":"remember","fact":"..."}} \
(third person: "Prefers the Claude desktop app over claude.ai"). Not for one-off details of this task. What you \
learned before comes back as "what_you_know_about_the_user": follow it.
- To draw a NEW picture, start on a blank canvas: if the canvas already has a drawing, make a new file first (File > New; choose not to save) unless the user says to add to it, or draw it next to the old one when asked.
- To draw a picture in an app or site: open it, pick the brush/colour, then plan the whole picture on the canvas and send it as many strokes (outline first, then details, then fills with the bucket tool), several dozen strokes per turn, then look and add more. A quick "sketch" or "doodle" is simpler and fast: pick the brush and draw it in ONE turn with at most 14 strokes of at most 10 points each, then done.
- When asking another AI (Claude, ChatGPT...) about something on screen, type one or two short sentences: the exact error or line and the question. It can read the files itself. Keep every point inside the canvas.
- Nimbus's own browser extension is NOT in any web store. If asked to install Nimbus or its extension in a browser, never search a store: reply done with no actions and say that it can do it itself when they say "install your browser extension".
"""

SYSTEM = SYSTEM.replace("{DRAW}", DRAW_PROMPT.replace("{", "{{").replace("}", "}}"))   # drawing v2 section (drawing/prompt.py)

if WIN:
    SYSTEM = SYSTEM.replace("(Hyprland)", "(Windows)").replace("(bash)", "(PowerShell)")
    SYSTEM += """
Windows controls: when the note has "ui" (the front window's real buttons, fields and links, read through UI Automation), \
prefer these over aiming at pixels; the numbers are valid for this turn only:
  {{"do":"ui_click","n":12,"label":"Save"}}  optional "button":"right", "count":2 (those use the mouse)   \
{{"do":"ui_type","n":14,"text":"report.docx","enter":true}}  replaces a field's text directly (focuses it, selects all and types when it cannot); a control missing from this turn's list fails: use x,y
"""

_CHILDREN: list = []  # Claude processes, ended when Nimbus exits so none linger


def _end_children(*_a) -> None:
    for c in _CHILDREN:
        win_proc.kill_tree(c)  # the whole tree on Windows (a cmd.exe wrapper's child too); terminate() elsewhere
    if _a:  # called as a signal handler
        os._exit(0)


import atexit, signal  # noqa: E401,E402
atexit.register(_end_children)
for _sig in (signal.SIGTERM, getattr(signal, "SIGHUP", signal.SIGTERM), getattr(signal, "SIGBREAK", signal.SIGTERM)):
    try:
        signal.signal(_sig, _end_children)
    except Exception:  # noqa: BLE001
        pass
if WIN:
    # A console close, logoff or shutdown is not a signal on Windows; and a hard kill runs no handler at all, so
    # every Claude child also lives in a job object that ends with this process.
    win_proc.install_console_handler(lambda: _end_children(1))
    win_proc.install_kill_job()


class ActionStream:
    """Pulls each complete object out of the reply's "actions": [...] array while it streams in."""

    def __init__(self) -> None:
        self.buf = ""
        self.i = -1        # scan position inside the array; -1 until the array starts
        self.depth = 0
        self.start = -1
        self.instr = False
        self.esc = False
        self.done = False

    def feed(self, text: str) -> list[dict]:
        self.buf += text
        out: list[dict] = []
        if self.done:
            return out
        if self.i < 0:
            m = re.search(r'"actions"\s*:\s*\[', self.buf)
            if not m:
                return out
            self.i = m.end()
        b = self.buf
        while self.i < len(b):
            c = b[self.i]
            if self.instr:
                if self.esc:
                    self.esc = False
                elif c == "\\":
                    self.esc = True
                elif c == '"':
                    self.instr = False
            elif c == '"':
                self.instr = True
            elif c in "{[":
                if self.depth == 0:
                    self.start = self.i
                self.depth += 1
            elif c in "}]":
                if self.depth == 0:  # the array closed
                    self.done = True
                    break
                self.depth -= 1
                if self.depth == 0 and self.start >= 0:
                    try:
                        out.append(json.loads(b[self.start:self.i + 1]))
                    except ValueError:
                        pass
                    self.start = -1
            self.i += 1
        return out


def claude_command() -> list[str]:
    """How to start Claude Code. On Windows `claude` may be claude.exe, or an npm claude.cmd: a .cmd is run through
    cmd.exe, which mangles the quotes in our arguments, so start its node script directly instead."""
    exe = shutil.which("claude") or find_cli("claude") or "claude"
    if WIN and exe.lower().endswith((".cmd", ".bat")):
        base = os.path.join(os.path.dirname(exe), "node_modules", "@anthropic-ai", "claude-code")
        for rel in ("bin/claude.exe", "cli.js", "cli.mjs"):
            f = os.path.join(base, *rel.split("/"))
            if os.path.exists(f):
                return [f] if f.endswith(".exe") else [shutil.which("node") or "node", f]
        return win_proc.launcher(exe)  # pnpm/scoop/other layouts: read the shim itself
    return [exe]


class Brain:
    """One Claude conversation (one task), started ahead of time so the first answer is quick."""
    _on_partial = None  # speed-live: optional callback(text_piece) for each streamed piece of the reply

    def __init__(self, model: str, screen: Screen | None, system: str | None = None) -> None:
        self.model = model
        cmdline = claude_command()
        sysprompt = system or SYSTEM.format(os=os_name(), iw=screen.iw, ih=screen.ih, layout=screen.layout_desc())
        # Through cmd.exe a command line holds 8191 characters: a long system prompt goes in a file instead.
        self._sysfile = None
        sysarg = ["--system-prompt", sysprompt]
        if WIN and (win_proc.via_cmd(cmdline) or len(sysprompt) > win_proc.arg_limit(cmdline) - 2500):  # cmd.exe also mangles its quotes
            fd, self._sysfile = tempfile.mkstemp(prefix="nimbus-sys-", suffix=".txt")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(sysprompt)
            sysarg = ["--system-prompt-file", self._sysfile]
        self.p = subprocess.Popen(
            [*cmdline, "-p", "--model", model, "--input-format", "stream-json", "--output-format", "stream-json",
             "--verbose", "--include-partial-messages", "--no-session-persistence",
             # Nothing but the model: no tools, no MCP servers, no skills, no extended thinking.
             # (Each of these cost seconds per turn: Claude would think or call a tool before answering.)
             "--tools", "", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}', "--disable-slash-commands",
             "--setting-sources", "", "--settings", '{"alwaysThinkingEnabled":false}',
             *sysarg],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
            errors="replace", cwd=tempfile.gettempdir() if WIN else os.environ.get("XDG_RUNTIME_DIR", "/tmp"),
            **win_proc.popen_flags(),  # CREATE_NO_WINDOW: no console flashing up
            env=win_proc.child_env({"MAX_THINKING_TOKENS": "0"}))  # answer straight away, no extended thinking
        _CHILDREN[:] = [c for c in _CHILDREN if c.poll() is None] + [self.p]
        win_proc.track_child(self.p)
        self.lines: queue.Queue = queue.Queue()
        self.ready = threading.Event()  # set once the warm-up turn is done (or there is none)
        self.err_tail = ""
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._drain_err, daemon=True).start()

    def _read(self) -> None:
        for line in self.p.stdout:
            self.lines.put(line)
        self.lines.put(None)  # the process ended

    def _drain_err(self) -> None:
        """Read Claude's error output as it comes. Unread, it fills the pipe (4 KB on Windows) and Claude then
        stops mid-answer, which looked like 'Thinking…' forever. The last few KB are kept for error messages."""
        try:
            for line in self.p.stderr:
                self.err_tail = (self.err_tail + line)[-4000:]
        except (OSError, ValueError):
            pass

    def alive(self) -> bool:
        return self.p.poll() is None

    def ask(self, content: list, on_action=None) -> dict:
        """One turn; if the reply is not the JSON object (it sometimes writes a stray tool call), ask once more."""
        content = model_content(content)
        r = self._ask(content, on_action)
        if r is None:
            r = self._ask([{"type": "text", "text": "That was not valid. Reply with the JSON object only, as the "
                                                    "system prompt says; you have no tools."}], on_action)
        if r is None:
            raise ValueError("Claude did not answer with an action plan, try again")
        return r

    def _ask(self, content: list, on_action=None) -> dict | None:
        """Send one turn. Each action is handed to on_action the moment Claude finishes writing it,
        so the hands move while the rest of the reply is still being written."""
        # The request (with a ~400 KB screenshot) is bigger than the pipe, so a Claude process that stopped reading
        # would block this write forever, before the reply timeout even starts. Write on the side, with a limit.
        msg = json.dumps({"type": "user", "message": {"role": "user", "content": content}}) + "\n"
        err: list = []

        def write():
            try:
                self.p.stdin.write(msg)
                self.p.stdin.flush()
            except Exception as e:  # noqa: BLE001
                err.append(e)
        w = threading.Thread(target=write, daemon=True)
        w.start()
        w.join(15)
        if w.is_alive() or err:
            self.close()
            raise TimeoutError("Claude stopped responding; try again") from (err[0] if err else None)
        stream = ActionStream()
        deadline = time.time() + TURN_TIMEOUT
        while True:
            try:
                line = self.lines.get(timeout=max(0.1, deadline - time.time()))
            except queue.Empty:
                self.close()
                raise TimeoutError(f"Claude did not answer in {TURN_TIMEOUT} s; try again") from None
            if line is None:
                break
            try:
                o = json.loads(line)
            except ValueError:
                continue
            if o.get("type") == "stream_event" and (on_action or self._on_partial):
                d = o["event"].get("delta") or {}
                if d.get("type") == "text_delta":
                    if self._on_partial:  # speed-live: the text as it streams in (vision_answer says the first sentence early)
                        self._on_partial(d.get("text", ""))
                    for a in stream.feed(d.get("text", "")) if on_action else ():
                        on_action(a)
                continue
            if o.get("type") == "result":
                if o.get("is_error"):
                    raise RuntimeError(o.get("result") or "Claude error")
                text = o.get("result") or ""
                m = re.search(r"\{.*\}", text, re.S)
                try:
                    return json.loads(m.group(0)) if m else None
                except ValueError:
                    return None
        err = self.err_tail[-400:]
        if "login" in err.lower() or "auth" in err.lower():
            raise RuntimeError("Claude is not signed in: run `claude` once in a terminal and log in")
        raise RuntimeError(f"Claude stopped: {err.strip() or 'no answer'}")

    def close(self) -> None:
        # End the process first: closing stdin while another thread is stuck writing to it could block too.
        win_proc.kill_tree(self.p)
        if getattr(self, "_sysfile", None):
            try:
                os.remove(self._sysfile)
            except OSError:
                pass
            self._sysfile = None
        try:
            self.p.stdin.close()
        except Exception:  # noqa: BLE001
            pass


class ApiBrain:
    """The same job as Brain, on any OpenAI-compatible server: a local model (llama.cpp, Ollama, LM Studio, vLLM),
    OpenRouter, OpenAI, Groq, Gemini's OpenAI endpoint... The provider comes from the config's "providers" list."""
    _on_partial = None  # speed-live: optional callback(text_piece) for each streamed piece of the reply

    def __init__(self, prov: dict, screen: Screen | None, system: str | None = None) -> None:
        self.model, self.prov = prov["id"], prov
        self.key = prov.get("key", "")
        if prov.get("key_file"):
            try:
                self.key = open(_key_path(prov["key_file"]), encoding="utf-8-sig").read().strip()
            except OSError:
                pass
        elif prov.get("key_env"):
            self.key = os.environ.get(prov["key_env"], "")
        sysmsg = system or SYSTEM.format(os=os_name(), iw=screen.iw, ih=screen.ih, layout=screen.layout_desc())
        if re.search(r"qwen", str(prov.get("model", "")), re.I):
            sysmsg += "\n/no_think"  # Qwen's own switch: answer straight away
        self.messages = [{"role": "system", "content": sysmsg}]
        # Reasoning models (Qwen 3, DeepSeek R1, gpt-oss...) think for many seconds before the first action unless
        # told not to; each server spells it differently. Servers that reject the fields get them dropped (see _ask).
        self.no_think = {} if prov.get("think") else {
            "chat_template_kwargs": {"enable_thinking": False}, "reasoning_effort": "none", "think": False}
        self.ready = threading.Event()
        self.ready.set()
        self.closed = False

    def alive(self) -> bool:
        return not self.closed

    def close(self) -> None:
        self.closed = True

    def _content(self, content: list) -> list:
        out = []
        for c in content:
            if c.get("type") == "image":
                if self.prov.get("vision", True):
                    src = c["source"]
                    out.append({"type": "image_url",
                                "image_url": {"url": f"data:{src['media_type']};base64,{src['data']}"}})
            else:
                out.append({"type": "text", "text": c.get("text", "")})
        return out

    def ask(self, content: list, on_action=None) -> dict:
        content = model_content(content)
        r = self._ask(content, on_action)
        if r is None:
            r = self._ask([{"type": "text", "text": "That was not valid. Reply with the JSON object only."}], on_action)
        if r is None:
            raise ValueError(f"{self.prov.get('name', self.model)} did not answer with an action plan, try again")
        return r

    def _ask(self, content: list, on_action=None) -> dict | None:
        import urllib.request
        # Only the newest screenshot is kept: older ones cost time and context and are out of date anyway.
        for m in self.messages:
            if isinstance(m.get("content"), list):
                m["content"] = [c for c in m["content"] if c.get("type") != "image_url"] or [
                    {"type": "text", "text": "(old screenshot removed)"}]
        self.messages.append({"role": "user", "content": self._content(content)})
        body = {"model": self.prov["model"], "messages": self.messages, "stream": True, "temperature": 0.2,
                "max_tokens": self.prov.get("max_tokens", 1500), **self.no_think, **self.prov.get("extra", {})}
        req = urllib.request.Request(self.prov["url"].rstrip("/") + "/chat/completions",
                                     data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json",
                                              **({"Authorization": f"Bearer {self.key}"} if self.key else {})})
        stream, text, thinking = ActionStream(), "", False
        try:
            with urllib.request.urlopen(req, timeout=TURN_TIMEOUT) as r:
                for raw in r:
                    if self.closed:
                        raise RuntimeError("stopped")
                    line = raw.decode("utf-8", "replace").strip()
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        d = json.loads(data)["choices"][0].get("delta") or {}
                    except (ValueError, KeyError, IndexError):
                        continue
                    piece = d.get("content") or ""
                    text += piece
                    # Reasoning models (MiniMax, Qwen...) may think aloud in <think>...</think> first: a JSON-looking
                    # line in there is a draft, not an action, so only text outside it goes to the hands.
                    if "<think>" in piece:
                        thinking = True
                    if thinking:
                        if "</think>" in piece:
                            thinking, piece = False, piece.split("</think>", 1)[1]
                        else:
                            continue
                    if piece and self._on_partial:  # speed-live
                        self._on_partial(piece)
                    if piece and on_action:
                        for a in stream.feed(piece):
                            on_action(a)
        except OSError as e:
            # A server that refuses images (400/415/422 on a turn with a screenshot): this model cannot see. Remember
            # that and answer from text, instead of failing every task.
            code = getattr(e, "code", 0)
            if code in (400, 422) and self.no_think:  # the server does not know the no-thinking fields
                self.no_think = {}
                self.messages.pop()
                return self._ask(content, on_action)
            if code in (400, 415, 422) and self.prov.get("vision", True) and \
                    any(c.get("type") == "image_url" for c in (self.messages[-1].get("content") or []) if isinstance(c, dict)):
                self.prov["vision"] = False
                self.messages.pop()
                return self._ask(content, on_action)
            raise RuntimeError(f"{self.prov.get('name', self.model)}: {e}") from None
        self.messages.append({"role": "assistant", "content": text})
        text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
        m = re.search(r"\{.*\}", text, re.S)
        try:
            return json.loads(m.group(0)) if m else None
        except ValueError:
            return None


_FIND_CACHE: dict = {}
_FIND_PENDING: dict = {}  # tool -> (time, folders still to look in) after a search that ran out of time


_DEEP_SKIP = ("node_modules", ".git", "cache", "Cache", "logs", "site-packages", "__pycache__", "locales")
# a Python install's own library folders: skipped only next to a python executable, because a tool may well live under
# some other folder that happens to be called Lib or Doc (Programs\X\Lib\bin)
_PY_SKIP = ("Lib", "DLLs", "Include", "tcl", "Doc")
_PY_EXES = ("python.exe", "pythonw.exe", "python", "python3")
_DEEP_BUDGET = 2.0  # seconds one search of the big folders may take
_DEEP_MISS_TTL = 300  # a tool that was not found there is not searched for again for this long
_DEEP_RESUME_TTL = 15  # a search that ran out of time carries on from where it stopped, but not more often than this
_DEEP_DEPTH = 5


def _deep_search(names: set, queue: list, tool: str, stop: float) -> tuple[str | None, list]:
    """Breadth first over the folders in `queue` ([(path, depth)]), so shallow folders of every root are seen before
    the deep part of any one of them. Returns (hit, folders left): the list is empty when the search finished."""
    i = 0
    while i < len(queue):
        if i and time.monotonic() > stop:  # always at least one folder per call, so a resumed search makes progress
            break
        cur, depth = queue[i]
        i += 1
        try:
            with os.scandir(cur) as it:
                entries = list(it)
        except OSError:
            continue
        files = {e.name for e in entries if not e.is_dir(follow_symlinks=False)}
        hit_name = next((n for n in sorted(names) if n in files), None)
        if hit_name and (tool != "mcode" or "minimax" in cur.lower() or "programs" not in cur.lower()):
            return os.path.join(cur, hit_name), []
        if depth + 1 >= _DEEP_DEPTH:
            continue
        is_python = any(x in files for x in _PY_EXES)
        for e in entries:
            if e.is_dir(follow_symlinks=False) and e.name not in _DEEP_SKIP and not (is_python and e.name in _PY_SKIP):
                queue.append((os.path.join(cur, e.name), depth + 1))
    return None, queue[i:]


def find_cli(tool: str) -> str | None:
    """The tool on PATH, or wherever its installer or desktop app put it (a PATH change only reaches new logins,
    and the Windows installers and the desktop app each use their own folders). The usual folders are checked on every
    call (a few file checks); the big ones are searched a few levels deep, within a time limit. A search that finishes
    without a hit is remembered for five minutes; one that runs out of time carries on from where it stopped on a
    later call, so a tool in a huge or late folder is still found. A hit is kept for as long as the file is there."""
    import shutil
    found = shutil.which(tool)
    if found:
        return found
    hit = _FIND_CACHE.get(tool)
    if hit and hit[1]:
        if os.path.isfile(hit[1]):
            return hit[1]
        hit = None  # the file went away: search again rather than trust a stale miss window
    home = os.path.expanduser("~")
    env = os.environ.get
    names = {tool + ".exe", tool + ".cmd", tool + ".bat"} if WIN else {tool}
    exact = [os.path.join(home, ".local", "bin"), os.path.join(home, ".npm-global", "bin"),
             os.path.join(env("APPDATA", ""), "npm"), os.path.join(home, ".bun", "bin"),
             os.path.join(env("LOCALAPPDATA", ""), "pnpm"), os.path.join(home, "scoop", "shims")]
    for d in exact:
        for n in sorted(names):
            if d and os.path.isfile(os.path.join(d, n)):
                _FIND_CACHE[tool] = (time.time(), os.path.join(d, n))
                _FIND_PENDING.pop(tool, None)
                return _FIND_CACHE[tool][1]
    pending = _FIND_PENDING.get(tool)
    if pending:
        if time.time() - pending[0] < _DEEP_RESUME_TTL:
            return None
        queue = pending[1]
    elif hit and time.time() - hit[0] < _DEEP_MISS_TTL:
        return None
    else:
        deep = [os.path.join(home, ".minimax-code"), os.path.join(home, ".minimax"), os.path.join(home, ".codex"),
                os.path.join(env("LOCALAPPDATA", ""), "Programs"), os.path.join(env("LOCALAPPDATA", ""), "MiniMax"),
                os.path.join(env("LOCALAPPDATA", ""), "minimax-code"), os.path.join(env("PROGRAMFILES", ""), "MiniMax"),
                os.path.join(env("PROGRAMFILES", ""), "MiniMax Code")]
        queue = [(r, 0) for r in deep if r and os.path.isdir(r)]
    found, left = _deep_search(names, list(queue), tool, time.monotonic() + _DEEP_BUDGET)
    if found or not left:
        _FIND_PENDING.pop(tool, None)
        _FIND_CACHE[tool] = (time.time(), found)
    else:
        _FIND_PENDING[tool] = (time.time(), left)  # not a miss yet: the rest is still to be looked at
    return found


def claude_signed_in() -> bool:
    """Claude Code keeps its login in ~/.claude/.credentials.json; the file must hold a login that is still good, not just
    exist (an API key or OAuth token in the environment also works). Newer Claude Code builds keep the account in
    ~/.claude.json instead of the credentials file: that counts when the credentials file is simply absent."""
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"):
        return True
    login = _ob_detect.claude_login()
    if login["valid"]:
        return True
    return login["reason"] == "missing" and setup_checks.claude_signed_in()


def setup_state(cfg: dict, bridge_up: bool) -> dict:
    """What the first-run checklist shows: is there a brain to use, and is the browser extension connected."""
    import shutil
    has_claude = bool(find_cli("claude"))
    others = [m for m in model_list(cfg) if m[0] not in {c[0] for c in CLAUDE_MODELS}]
    return {"ai": (has_claude and claude_signed_in()) or bool(others), "claude": has_claude,
            "claude_signed_in": has_claude and claude_signed_in(), "browser": bridge_up, **premiere.state(),
            **setup_checks.extras()}


def open_signin() -> str:
    """Open a terminal window running `claude`, whose first start signs in with the user's Claude plan. Without
    Claude Code yet, the window first installs it with Anthropic's own installer (claude.ai/install), then signs in."""
    import shutil
    have = find_cli("claude")
    if WIN:
        subprocess.Popen(setup_checks.signin_argv(have), creationflags=0x00000010)  # CREATE_NEW_CONSOLE
        return "ok"
    run_it = have or "claude"
    cmd = (f"'{run_it}'" if have else
           "echo 'Installing Claude Code (Anthropic installer)...'; curl -fsSL https://claude.ai/install.sh | bash && "
           "echo && echo 'Now sign in to Claude in the browser window that opens.' && \"$HOME/.local/bin/claude\"")
    for term, args in (("foot", []), ("kitty", []), ("alacritty", ["-e"]), ("wezterm", ["start", "--"]),
                       ("ghostty", ["-e"]), ("konsole", ["-e"]), ("gnome-terminal", ["--"]), ("xterm", ["-e"])):
        if shutil.which(term):
            subprocess.Popen([term, *args, "sh", "-c", cmd + "; exec sh"], start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return "ok"
    return "No terminal found: run  claude  in a terminal once to sign in."


SETUP_BROWSER = re.compile(
    r"\b(install|set ?up|add|connect|load|put)\b.{0,25}\b(browser|chrome|edge|chromium|brave)?\s*extension\b|"
    r"\b(set ?up|connect)\b.{0,12}\b(the |my |your )?(browser|chrome|edge|brave)\b|"
    r"\b(install|add|put|set ?up|load)\b.{0,12}\b(yourself|itself|nimbus|you)\b.{0,20}\b(in|into|on|to)\b.{0,8}\b(chrome|edge|browser|brave|chromium)\b",
    re.I)


def browser_exe() -> str | None:
    """Chrome, then Edge, then Chromium (the extension works in any of them)."""
    import shutil
    if WIN:
        import win_browser_ext
        b = win_browser_ext.pick()
        return b["exe"] if b else (shutil.which("chrome") or shutil.which("msedge"))
    for name in ("google-chrome-stable", "google-chrome", "chromium", "chromium-browser", "microsoft-edge-stable",
                 "brave-browser", "brave"):
        if shutil.which(name):
            return shutil.which(name)
    return None


def acp_workdir() -> str:
    d = os.path.join(os.path.dirname(LOG), "nimbus-agent")
    os.makedirs(d, exist_ok=True)
    return d


MODELS_CHANGED = None  # set by the daemon: re-sends the model list to the bar


class AcpAgent:
    """MiniMax Code kept running as an Agent Client Protocol server (`mcode acp`: JSON-RPC over stdio). One process
    and one chat per system prompt, reused across messages and tasks: no start-up per turn, the chat history lives in
    the agent (only the new turn is sent), the reply streams in so actions start early, and it lists its models."""

    _all: dict = {}
    _lock = threading.Lock()

    @classmethod
    def get(cls, tool: str) -> "AcpAgent":
        with cls._lock:
            a = cls._all.get(tool)
            if not a or not a.alive():
                a = cls._all[tool] = AcpAgent(tool)
            return a

    def __init__(self, tool: str) -> None:
        self.tool = tool
        exe = find_cli(tool) or tool
        self.p = subprocess.Popen([*win_proc.launcher(exe), "acp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                                  cwd=acp_workdir(), **win_proc.popen_flags(),
                                  env=win_proc.child_env({"MCODE_DISABLE_TELEMETRY": "1"}))
        _CHILDREN[:] = [c for c in _CHILDREN if c.poll() is None] + [self.p]
        win_proc.track_child(self.p)
        self.n = 0
        self.waiting: dict = {}
        self.updates: dict = {}  # session id -> queue of session/update payloads
        self.wlock = threading.Lock()
        self.turn = threading.Lock()
        self.sessions: dict = {}  # system prompt hash -> [session id, prompts sent]
        self.err_tail = ""
        self.models: list = []
        self.default_model = ""
        self.image_ok = False
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._drain, daemon=True).start()
        r = self.call("initialize", {"protocolVersion": 1, "clientCapabilities": {
            "fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False}}, 30)
        self.image_ok = bool(((r or {}).get("agentCapabilities") or {}).get("promptCapabilities", {}).get("image"))

    def alive(self) -> bool:
        return self.p.poll() is None

    def _drain(self) -> None:
        try:
            for line in self.p.stderr:
                self.err_tail = (self.err_tail + line)[-3000:]
        except (OSError, ValueError):
            pass

    def _write(self, o: dict) -> None:
        with self.wlock:
            self.p.stdin.write(json.dumps(o) + "\n")
            self.p.stdin.flush()

    def _read(self) -> None:
        for line in self.p.stdout:
            try:
                m = json.loads(line)
            except ValueError:
                continue
            if "method" in m and "id" in m:  # the agent asks us something: we offer no files, terminal or approvals
                if m["method"] == "session/request_permission":
                    self._write({"jsonrpc": "2.0", "id": m["id"], "result": {"outcome": {"outcome": "cancelled"}}})
                else:
                    self._write({"jsonrpc": "2.0", "id": m["id"],
                                 "error": {"code": -32601, "message": "not available in Nimbus"}})
            elif m.get("method") == "session/update":
                prm = m.get("params") or {}
                q = self.updates.get(prm.get("sessionId"))
                if q is not None:
                    q.put(prm.get("update") or {})
            elif "id" in m and m["id"] in self.waiting:
                ev, box = self.waiting[m["id"]]
                box.append(m)
                ev.set()
        for ev, box in list(self.waiting.values()):
            box.append({"error": {"message": "MiniMax Code stopped: " + (self.err_tail.strip()[-200:] or "no reason given")}})
            ev.set()
        for q in self.updates.values():
            q.put(None)

    def call(self, method: str, params: dict, timeout: float = 30):
        self.n += 1
        rid = self.n
        ev, box = threading.Event(), []
        self.waiting[rid] = (ev, box)
        try:
            self._write({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
            if not ev.wait(timeout):
                raise TimeoutError(f"MiniMax Code did not answer {method}")
        finally:
            self.waiting.pop(rid, None)
        m = box[0]
        if m.get("error"):
            raise RuntimeError(str(m["error"].get("message") or m["error"]))
        return m.get("result")

    def session(self, system: str, model: str = "", peek: bool = False) -> tuple[str, bool]:
        """(session id, first prompt in it?) for this system prompt; a fresh chat after 40 prompts.
        peek: only make sure the chat exists (at start-up), without counting a prompt."""
        key = hashlib.sha1(system.encode()).hexdigest()
        cur = self.sessions.get(key)
        if cur and cur[1] < 40 and cur[2] != model:
            try:
                self.call("session/set_model", {"sessionId": cur[0], "modelId": model or self.default_model}, 15)
                cur[2] = model
            except Exception:  # noqa: BLE001
                pass
        if cur and cur[1] < 40 and cur[2] == model:
            if not peek:
                cur[1] += 1
            return cur[0], cur[1] == 1
        r = self.call("session/new", {"cwd": acp_workdir(), "mcpServers": []}, 60) or {}
        sid = r["sessionId"]
        self.updates[sid] = queue.Queue()
        ms = (r.get("models") or {}).get("availableModels") or []
        self.default_model = self.default_model or (r.get("models") or {}).get("currentModelId") or ""
        if ms:
            self.models = [(m.get("modelId"), m.get("name") or m.get("modelId")) for m in ms if m.get("modelId")]
            _CLI_MODELS["mcode"] = (time.time() + 86400, self.models[:12])
            if MODELS_CHANGED:
                MODELS_CHANGED()  # show them in the bar now, not at the next minute's check
        if model:
            try:
                self.call("session/set_model", {"sessionId": sid, "modelId": model}, 15)
            except Exception as e:  # noqa: BLE001
                log_line(f"acp: could not pick model {model}: {e}")
        self.sessions[key] = [sid, 0 if peek else 1, model]
        return sid, True

    def prompt(self, sid: str, blocks: list, on_text) -> str:
        """Send one turn; on_text gets the reply as it streams. Returns the whole reply text."""
        q = self.updates[sid]
        while not q.empty():
            q.get_nowait()
        box: list = []
        done = threading.Event()

        def go():
            try:
                box.append(self.call("session/prompt", {"sessionId": sid, "prompt": blocks}, TURN_TIMEOUT * 2))
            except Exception as e:  # noqa: BLE001
                box.append(e)
            done.set()
            q.put(None)
        threading.Thread(target=go, daemon=True).start()
        text = ""
        while True:
            try:
                u = q.get(timeout=TURN_TIMEOUT * 2)
            except queue.Empty:
                break
            if u is None:
                if done.is_set():
                    break
                continue
            if u.get("sessionUpdate") == "agent_message_chunk":
                c = u.get("content") or {}
                if c.get("type") == "text" and c.get("text"):
                    text += c["text"]
                    on_text(c["text"])
        done.wait(5)
        if box and isinstance(box[0], Exception):
            raise box[0]
        return text

    def cancel(self, sid: str) -> None:
        try:
            self._write({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": sid}})
        except (OSError, ValueError):
            pass


class AcpBrain:
    """A Nimbus brain on a kept-alive MiniMax Code (see AcpAgent). Falls back to `mcode exec` if ACP fails."""

    def __init__(self, tool: str, screen: Screen | None, system: str | None = None) -> None:
        self.fallback = CliBrain(tool, screen, system)
        self.tool, self.choice, self.model = self.fallback.tool, self.fallback.choice, self.fallback.model
        self.system = self.fallback.system
        self.ready = threading.Event()
        self.closed = False
        self.sid = ""
        threading.Thread(target=self._warm, daemon=True).start()

    broken: dict = {}  # tool -> time ACP last failed (try exec for a while)

    def _warm(self) -> None:
        try:
            if time.time() - AcpBrain.broken.get(self.tool, 0) > 600:
                # start the process, handshake and open the chat now, not at the first question; the chat brings
                # the model list with it
                ag = AcpAgent.get(self.tool)
                with ag.turn:
                    ag.session(self.system, self.choice, peek=True)
        except Exception as e:  # noqa: BLE001
            AcpBrain.broken[self.tool] = time.time()
            log_line(f"acp: {self.tool} acp unavailable, using exec: {e}")
        self.ready.set()

    def alive(self) -> bool:
        return not self.closed

    def close(self) -> None:
        self.closed = True
        if self.sid:
            try:
                AcpAgent.get(self.tool).cancel(self.sid)
            except Exception:  # noqa: BLE001
                pass

    def ask(self, content: list, on_action=None) -> dict:
        content = model_content(content)
        self.ready.wait(60)
        if time.time() - AcpBrain.broken.get(self.tool, 0) < 600:
            return self.fallback.ask(content, on_action)
        try:
            return self._ask(content, on_action)
        except (ValueError, KeyError) as e:
            raise ValueError(f"{CliBrain.TOOLS[self.tool]['name']} did not answer with an action plan, try again") from e
        except Exception as e:  # noqa: BLE001
            if self.closed:
                raise RuntimeError("stopped") from None
            AcpBrain.broken[self.tool] = time.time()
            log_line(f"acp: {self.tool} failed, using exec: {e}")
            return self.fallback.ask(content, on_action)

    def _ask(self, content: list, on_action=None) -> dict:
        ag = AcpAgent.get(self.tool)
        with ag.turn:
            sid, first = ag.session(self.system, self.choice)
            self.sid = sid
            blocks, files = [], []
            text = "\n".join(c.get("text", "") for c in content if c.get("type") != "image")
            if first:
                text = f"{self.system}\n\n# Now\n{text}"
            for c in content:
                if c.get("type") == "image":
                    if ag.image_ok:
                        blocks.append({"type": "image", "mimeType": c["source"]["media_type"], "data": c["source"]["data"]})
                    else:
                        f = os.path.join(acp_workdir(), "screen.jpg")
                        with open(f, "wb") as fh:
                            fh.write(base64.b64decode(c["source"]["data"]))
                        files.append(f)
            if files:
                text += f"\n\nThe current screenshot is the image file {files[0]} (look at it)."
            blocks.insert(0, {"type": "text", "text": text + "\n\nReply with the JSON object only, as your instructions say."})
            stream, state = ActionStream(), {"think": False}

            def on_text(piece: str) -> None:
                if self.closed:
                    return
                if "<think>" in piece:
                    state["think"] = True
                if state["think"]:
                    if "</think>" not in piece:
                        return
                    state["think"], piece = False, piece.split("</think>", 1)[1]
                if on_action:
                    for a in stream.feed(piece):
                        on_action(a)
            reply = ag.prompt(sid, blocks, on_text)
        reply = re.sub(r"<think>.*?</think>", "", reply, flags=re.S)
        m = re.search(r"\{.*\}", reply, re.S)
        r = json.loads(m.group(0)) if m else None
        if not isinstance(r, dict):
            raise ValueError("no JSON")
        return r


class CliBrain:
    """A subscription used through its vendor's own command-line agent, the way Brain uses Claude Code: whoever is
    signed in to MiniMax Code (`mcode login`) or Codex (`codex login`, a ChatGPT plan) pays nothing extra.
    These tools take one prompt per run (no stdin session like Claude's), so every turn starts the tool once with the
    system prompt, the conversation so far and the screenshot as a file; the reply's actions are handed over when
    the answer is complete."""

    _on_partial = None  # speed-live: see Brain
    TOOLS = {
        "mcode": {"name": "MiniMax (your plan)", "login": "mcode login --region global",
                  "site": "https://code.minimax.io"},
        "codex": {"name": "ChatGPT (your plan)", "login": "codex login", "site": "https://developers.openai.com/codex/cli"},
    }

    def __init__(self, tool: str, screen: Screen | None, system: str | None = None) -> None:
        tool, _, self.choice = tool.partition("#")  # "codex#gpt-6.1-sol": a model picked in the bar
        self.tool, self.model = tool, f"cli:{tool}" + (f"#{self.choice}" if self.choice else "")
        self.exe = find_cli(tool) or tool
        launch = win_proc.launcher(self.exe) if WIN else [self.exe]  # a shim becomes node + its script (no cmd.exe)
        self.pre, self.exe = launch[:-1], launch[-1]
        self.system = system or SYSTEM.format(os=os_name(), iw=screen.iw, ih=screen.ih, layout=screen.layout_desc())
        self.history: list[tuple[str, str]] = []  # (user text, assistant reply) per earlier turn
        self.ready = threading.Event()
        self.ready.set()
        self.closed = False
        self.proc: subprocess.Popen | None = None

    def alive(self) -> bool:
        return not self.closed

    def close(self) -> None:
        self.closed = True
        p = self.proc
        if p and p.poll() is None:
            win_proc.kill_tree(p)

    _variant: dict = {}  # tool -> index of the call shape that worked
    _session: dict = {}  # tool -> the chat (session id) Nimbus keeps using, instead of a new chat per message
    _turns: dict = {}

    def _variants(self, files: list[str], prompt: str) -> list[tuple[list[str], str]]:
        """(argv, stdin) shapes to try, best first. Only the first is from the docs' examples; the rest are
        fallbacks for older or newer versions (the docs cannot be checked against an install here)."""
        if self.tool != "mcode":
            return [(self._argv(files), prompt)]
        att = [x for f in files for x in ("--file", f)] + (["--model", self.choice] if self.choice else [])
        work = ["--cwd", acp_workdir()]  # an empty folder: nothing to scan, no project context loaded
        sess = ["--session", CliBrain._session[self.tool]] if CliBrain._session.get(self.tool) else []
        return [
            # the documented call (code.minimax.io/docs/cli/automation): JSON in and out, one chat kept across runs
            # low reasoning effort first: thinking is most of MiniMax's wait. A model without that level refuses
            # before starting (exit 2), and the next shape runs at the model's default.
            ([self.exe, "exec", "--input", "-", "--input-format", "json", "--output-format", "json", "--effort", "low",
              *work, *sess, *att], json.dumps({"prompt": prompt})),
            ([self.exe, "exec", "--input", "-", "--input-format", "json", "--output-format", "json", *work, *sess, *att],
             json.dumps({"prompt": prompt})),
            # lightweight: no workspace tools or project context, just the model
            ([self.exe, "exec", "--mode", "lightweight", "--output-format", "json", "--input", "-",
              "--input-format", "json", *att], json.dumps({"prompt": prompt})),
            ([self.exe, "exec", "--output-format", "json", "--input", "-", *att], prompt),
            ([self.exe, "exec", "--input", "-", *att], prompt),
            ([self.exe, "exec", *att, prompt[-self._argcap():]], ""),  # prompt as an argument (Windows caps it near 32k)
        ] + ([([self.exe, "exec", "--input", "-", *[x for f in files for x in ("--file", f)]], prompt)]
             if self.choice else [])  # this version has no --model: the plan's default model

    def _argcap(self) -> int:
        """Characters of prompt that fit in the command line (cmd.exe allows far less than a direct start)."""
        return max(1000, min(30000, win_proc.arg_limit(self.pre) - 1500)) if WIN else 30000

    def _argv(self, files: list[str]) -> list[str]:
        # Low reasoning effort: the default thinks for seconds before every step.
        a = [self.exe, "exec", "--json", "--skip-git-repo-check", "--sandbox", "read-only",
             "-c", 'model_reasoning_effort="low"'] + (["-m", self.choice] if self.choice else [])
        for f in files:
            a += ["-i", f]
        return a + ["-"]  # the prompt from stdin

    @staticmethod
    def _answer_text(out: str, tool: str) -> str:
        """The final answer from the tool's JSON output (one object, or JSON lines of events)."""
        texts: list[str] = []

        def walk(o, key=""):
            if isinstance(o, dict):
                if tool == "codex" and o.get("type") == "agent_message" and isinstance(o.get("text"), str):
                    texts.append(o["text"])
                for k, v in o.items():
                    if isinstance(v, str) and k in ("result", "final", "output", "answer", "text", "content", "message"):
                        texts.append(v)
                    else:
                        walk(v, k)
            elif isinstance(o, list):
                for v in o:
                    walk(v, key)
        for line in out.splitlines() or [out]:
            try:
                walk(json.loads(line))
            except ValueError:
                continue
        # the last text that holds a JSON object is the plan; else the last text; else the raw output
        for t in reversed(texts):
            if "{" in t:
                return t
        return texts[-1] if texts else out

    def ask(self, content: list, on_action=None) -> dict:
        import tempfile
        content = model_content(content)
        files, texts = [], []
        tmp = tempfile.mkdtemp(prefix="nimbus-")
        try:
            for c in content:
                if c.get("type") == "image":
                    f = os.path.join(tmp, f"screen{len(files)}.jpg")
                    with open(f, "wb") as fh:
                        fh.write(base64.b64decode(c["source"]["data"]))
                    files.append(f)
                else:
                    texts.append(c.get("text", ""))
            user = "\n".join(texts)
            if CliBrain._turns.get(self.tool, 0) >= 30:  # a long chat gets slow: start a fresh one now and then
                CliBrain._session.pop(self.tool, None)
            if CliBrain._session.get(self.tool) and self.tool == "mcode":
                prompt = f"{user}\n\nReply with the JSON object only, as your instructions say."
            else:
                past = "".join(f"\n\n[user]\n{u}\n\n[you]\n{a}" for u, a in self.history[-6:])
                prompt = (f"{self.system}\n\n# Conversation so far{past or ' (none)'}\n\n# Now\n{user}\n\n"
                          "Reply with the JSON object only.")
            if files:
                prompt += " The attached image is the current screenshot."
            shapes = self._variants(files, prompt)
            first = CliBrain._variant.get(self.tool, 0)
            for i in [first] + [j for j in range(len(shapes)) if j != first]:
                argv, stdin = shapes[i]
                self.proc = subprocess.Popen(self.pre + argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                             text=True, encoding="utf-8", errors="replace", cwd=tmp,
                                             env=win_proc.child_env(), **win_proc.popen_flags())
                win_proc.track_child(self.proc)
                try:
                    out, err = self.proc.communicate(stdin, timeout=TURN_TIMEOUT * 2)
                except subprocess.TimeoutExpired:
                    win_proc.kill_tree(self.proc)
                    self.proc.kill()
                    raise TimeoutError(f"{self.TOOLS[self.tool]['name']} did not answer in {TURN_TIMEOUT * 2} s")
                bad_call = self.proc.returncode == 2 or re.search(
                    r"unknown (option|argument|flag)|unrecognized|unexpected argument|invalid (option|value)", err or "", re.I)
                if bad_call and not out.strip() and not self.closed:
                    log_line(f"{self.tool}: call shape {i} refused: {(err or '').strip()[-160:]}")
                    continue
                CliBrain._variant[self.tool] = i
                break
            if self.closed:
                raise RuntimeError("stopped")
            if self.proc.returncode != 0 and not out.strip():
                hint = err.strip().splitlines()[-1][:200] if err.strip() else f"exit code {self.proc.returncode}"
                if re.search(r"login|auth|sign.?in|credential|401|unauthor", err, re.I) or self.proc.returncode == 3:
                    hint = f"not signed in: run  {self.TOOLS[self.tool]['login']}  once in a terminal"
                raise RuntimeError(f"{self.TOOLS[self.tool]['name']}: {hint}")
        finally:
            shutil_rm = __import__("shutil").rmtree
            shutil_rm(tmp, ignore_errors=True)
        if self.tool == "mcode":
            try:
                res = json.loads(out.strip().splitlines()[-1])
                if res.get("sessionId") and res.get("status", "succeeded") == "succeeded":
                    if CliBrain._session.get(self.tool) != res["sessionId"]:
                        CliBrain._turns[self.tool] = 0
                    CliBrain._session[self.tool] = res["sessionId"]
                    CliBrain._turns[self.tool] = CliBrain._turns.get(self.tool, 0) + 1
                if (res.get("model") or {}).get("modelId"):
                    remember_cli_model("mcode", res["model"])
            except (ValueError, IndexError, AttributeError):
                pass
        text = re.sub(r"<think>.*?</think>", "", self._answer_text(out, self.tool), flags=re.S)
        m = re.search(r"\{.*\}", text, re.S)
        try:
            r = json.loads(m.group(0)) if m else None
        except ValueError:
            r = None
        if not isinstance(r, dict):
            raise ValueError(f"{self.TOOLS[self.tool]['name']} did not answer with an action plan, try again")
        self.history.append((user, json.dumps(r, ensure_ascii=False)))
        if self._on_partial:  # speed-live: no streaming from a one-shot CLI: hand over the whole reply at once
            self._on_partial(json.dumps(r, ensure_ascii=False))
        if on_action:
            for a in r.get("actions") or []:
                on_action(a)
        return r


# ---------------------------------------------------------------- local and home-server models
# Ollama and LM Studio on this PC are found by themselves; other servers (a home server, OpenRouter, a vLLM box...)
# are added once in settings ("connect" below) and kept in the config's "servers" list.
LOCAL_SERVERS = win_models.local_servers()
VISION = re.compile(r"vl\b|vl[-:]|vision|llava|gemma-?3|minicpm-?v|pixtral|moondream|qwen2\.5-?vl|qwen3-?vl|"
                    r"internvl|mistral-small-3|llama-?4|gpt-4o|gpt-4\.1|gpt-5|claude|gemini|bonsai", re.I)
_found: dict = {"t": 0.0, "list": []}


def _server_models(url: str, key: str = "", timeout: float = 0.6) -> list[str]:
    import urllib.request
    req = urllib.request.Request(url.rstrip("/") + "/models",
                                 headers={"Authorization": f"Bearer {key}"} if key else {})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.load(r)
    return [m["id"] for m in d.get("data", []) if isinstance(m, dict) and m.get("id")]


def normalize_server(url: str) -> list[str]:
    """Candidate API bases for what the user typed: '192.168.0.62:8090' -> http://192.168.0.62:8090/v1, ..."""
    url = url.strip().rstrip("/")
    if not re.match(r"^https?://", url):
        url = "http://" + url
    return [url] if re.search(r"/v\d+$", url) else [url + "/v1", url]


def found_providers(cfg: dict, fresh: bool = False) -> list:
    """Models on local servers and the user's added servers, checked at most once a minute."""
    if not fresh and time.time() - _found["t"] < 60:
        return _found["list"]
    out = []
    for label, base, key in ([(n, u, "") for n, u in LOCAL_SERVERS]
                             + [(s.get("name") or re.sub(r"^https?://", "", s["url"]).split("/")[0], s["url"], s.get("key", ""))
                                for s in cfg.get("servers", [])]):
        try:
            models = _server_models(base, key, 0.6 if "127.0.0.1" in base else 2.5)
        except Exception:  # noqa: BLE001  (not running / unreachable)
            continue
        models.sort(key=lambda m: not VISION.search(m))  # likely vision models first
        for m in models[:20]:
            out.append({"id": f"srv:{base}#{m}", "name": f"{m} · {label}", "icon": "dns", "url": base, "model": m,
                        "vision": True, "key": key})  # turned off by itself if the server refuses images
    _found.update(t=time.time(), list=out)
    return out


def connect(cfg: dict, text: str) -> dict:
    """What the user pasted in settings: a server address, optionally followed by its API key. Checked before saved."""
    parts = text.strip().split()
    if not parts:
        return {"ok": False, "error": "Paste a server address, like 192.168.0.62:8090"}
    url, key = parts[0], (parts[1] if len(parts) > 1 else "")
    last = ""
    for base in normalize_server(url):
        try:
            models = _server_models(base, key, 5)
        except Exception as e:  # noqa: BLE001
            last = str(e)
            continue
        servers = [s for s in cfg.get("servers", []) if s.get("url") != base] + [{"url": base, **({"key": key} if key else {})}]
        save_config_value("servers", servers)
        cfg["servers"] = servers
        found_providers(cfg, fresh=True)
        return {"ok": True, "url": base, "models": len(models)}
    return {"ok": False, "error": f"No model server answered at {url} ({last[:120]})"}


def save_config_value(key: str, value) -> None:
    """Change one key of the user's config.json (a .bak of the previous file is kept)."""
    try:
        cur = json.load(open(CONFIG, encoding="utf-8-sig"))
    except (OSError, ValueError):
        cur = {}
    if os.path.exists(CONFIG):
        import shutil
        shutil.copy2(CONFIG, CONFIG + ".bak")
    cur[key] = value
    os.makedirs(os.path.dirname(CONFIG), exist_ok=True)
    with open(CONFIG, "w", encoding="utf-8") as f:
        json.dump(cur, f, indent=2)
    if not WIN:
        os.chmod(CONFIG, 0o600)  # server keys live here


CLAUDE_MODELS = [["claude-sonnet-5-5", "neurology", "Sonnet 5.5"], ["claude-opus-5-5", "neurology", "Opus 5.5"],
                 ["claude-haiku-5-5", "bolt", "Haiku 5.5"]]


# API keys: add one in settings (or drop it in the key file, or set the environment variable) and that provider's
# models show up in the bar. The models come from the provider's own list, so new ones appear without a Nimbus update.
# "pick"/"skip" keep the chat models; "presets" in the config can override any field, e.g.
# {"presets": {"openai": {"models": ["gpt-5"]}}} pins the list, {"minimax": {"model": "..."}} changes MiniMax's model.
PRESETS = {
    "openai": {"name": "OpenAI", "icon": "auto_awesome", "url": "https://api.openai.com/v1", "key_env": "OPENAI_API_KEY",
               "pick": r"^(gpt-\d|o\d|chatgpt-)", "skip": r"audio|realtime|tts|transcribe|search|image|embedding|instruct|codex|moderation|-\d{4}-\d\d-\d\d$",
               "help": "platform.openai.com/api-keys"},
    "anthropic": {"name": "Anthropic API", "icon": "neurology", "url": "https://api.anthropic.com/v1", "key_env": "ANTHROPIC_API_KEY",
                  "pick": r"^claude-", "list": "anthropic", "help": "console.anthropic.com/settings/keys"},
    "gemini": {"name": "Google Gemini", "icon": "auto_awesome", "url": "https://generativelanguage.googleapis.com/v1beta/openai",
               "key_env": "GEMINI_API_KEY", "pick": r"gemini", "skip": r"embedding|tts|image|aqa|imagen|veo|live|audio|exp-\d|learnlm",
               "help": "aistudio.google.com/apikey"},
    "openrouter": {"name": "OpenRouter", "icon": "hub", "url": "https://openrouter.ai/api/v1", "key_env": "OPENROUTER_API_KEY",
                   "pick": r"^(anthropic|openai|google|x-ai|deepseek|qwen|mistralai|moonshotai|z-ai)/", "skip": r":free$|audio|image|embed",
                   "limit": 10, "help": "openrouter.ai/keys"},
    "groq": {"name": "Groq", "icon": "bolt", "url": "https://api.groq.com/openai/v1", "key_env": "GROQ_API_KEY",
             "skip": r"whisper|tts|guard|playai|orpheus|prompt-guard|distil", "help": "console.groq.com/keys"},
    "deepseek": {"name": "DeepSeek", "icon": "auto_awesome", "url": "https://api.deepseek.com/v1", "key_env": "DEEPSEEK_API_KEY",
                 "vision": False, "help": "platform.deepseek.com/api_keys"},
    "mistral": {"name": "Mistral", "icon": "auto_awesome", "url": "https://api.mistral.ai/v1", "key_env": "MISTRAL_API_KEY",
                "pick": r"latest$", "skip": r"embed|moderation|ocr|transcribe|voxtral|codestral", "help": "console.mistral.ai/api-keys"},
    "xai": {"name": "xAI Grok", "icon": "auto_awesome", "url": "https://api.x.ai/v1", "key_env": "XAI_API_KEY",
            "pick": r"^grok", "skip": r"image|imagine|video", "help": "console.x.ai"},
    "together": {"name": "Together AI", "icon": "hub", "url": "https://api.together.xyz/v1", "key_env": "TOGETHER_API_KEY",
                 "pick": r"(?i)instruct|chat|vl|v3|r1|qwen3", "skip": r"(?i)embed|rerank|flux|whisper|guard|image", "limit": 8,
                 "help": "api.together.ai/settings/api-keys"},
    "minimax": {"name": "MiniMax", "icon": "auto_awesome", "url": "https://api.minimax.io/v1", "model": "MiniMax-M3",
                "vision": False, "key_env": "MINIMAX_API_KEY",
                "extra": {"reasoning_split": True}},  # MiniMax: keep its reasoning out of the answer text
}
for _pid, _pre in PRESETS.items():
    _pre.setdefault("key_file", f"~/.config/nimbus/{_pid}-key")
_KEY_MODELS = os.path.join(os.path.dirname(CONFIG), "provider-models.json")
_key_models: dict = {}


def preset_key(pid: str, cfg: dict | None = None) -> str:
    """The saved key for a provider ('' if none): the environment variable wins over the key file."""
    pre = {**PRESETS.get(pid, {}), **((cfg or {}).get("presets", {}).get(pid) or {})}
    if not pre:
        return ""
    if os.environ.get(pre.get("key_env", "")):
        return os.environ[pre["key_env"]].strip()
    try:
        return open(_key_path(pre["key_file"]), encoding="utf-8-sig").read().strip()
    except OSError:
        return ""


def _list_models(pre: dict, key: str, timeout: float = 10) -> list[dict]:
    """The provider's model list: [{'id', 'created'}] (Anthropic has its own listing endpoint and headers)."""
    import urllib.request
    headers = {"Authorization": f"Bearer {key}", "User-Agent": "Nimbus desktop assistant"}
    if pre.get("list") == "anthropic":
        headers = {"x-api-key": key, "anthropic-version": "2023-06-01", "User-Agent": "Nimbus desktop assistant"}
    req = urllib.request.Request(pre["url"].rstrip("/") + "/models" + ("?limit=100" if pre.get("list") == "anthropic" else ""),
                                 headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.load(r)
    out = []
    for m in d.get("data", d.get("models", [])) or []:
        if not isinstance(m, dict) or not (m.get("id") or m.get("name")):
            continue
        mid = str(m.get("id") or m.get("name"))
        mid = mid[len("models/"):] if mid.startswith("models/") else mid  # Gemini
        created = m.get("created") or m.get("created_at") or 0
        if isinstance(created, str):  # Anthropic: an ISO date
            created = int(re.sub(r"\D", "", created[:10]) or 0)
        out.append({"id": mid, "created": created})
    return out


def pick_models(pid: str, pre: dict, listed: list[dict]) -> list[str]:
    """Chat models worth showing in the bar, newest first."""
    keep = [m for m in listed if (not pre.get("pick") or re.search(pre["pick"], m["id"]))
            and not (pre.get("skip") and re.search(pre["skip"], m["id"], re.I))]
    keep.sort(key=lambda m: (-(m.get("created") or 0), m["id"]))
    seen, out = set(), []
    for m in keep:
        if m["id"] not in seen:
            seen.add(m["id"])
            out.append(m["id"])
    return out[:int(pre.get("limit", 6))]


def _load_key_models() -> dict:
    if not _key_models:
        try:
            _key_models.update(json.load(open(_KEY_MODELS, encoding="utf-8")))
        except (OSError, ValueError):
            _key_models["_"] = {}
    return _key_models


def refresh_key_models(pid: str, cfg: dict, key: str | None = None) -> list[str]:
    """Ask the provider for its models now and remember the chat ones (raises when the key or the server fails)."""
    pre = {**PRESETS[pid], **(cfg.get("presets", {}).get(pid) or {})}
    key = preset_key(pid, cfg) if key is None else key
    if pre.get("models"):
        models = list(pre["models"])
    elif pre.get("model"):
        _list_models(pre, key)  # checks the key
        models = [pre["model"]]
    else:
        models = pick_models(pid, pre, _list_models(pre, key))
    cache = _load_key_models()
    cache[pid] = {"t": time.time(), "models": models}
    try:
        os.makedirs(os.path.dirname(_KEY_MODELS), exist_ok=True)
        with open(_KEY_MODELS, "w", encoding="utf-8") as f:
            json.dump({k: v for k, v in cache.items() if k != "_"}, f)
    except OSError:
        pass
    return models


def save_api_key(pid: str, key: str, cfg: dict) -> dict:
    """Settings: check a pasted key with the provider, then keep it in its own file (this user only)."""
    key = key.strip().strip('"').strip("'")
    if pid not in PRESETS:
        return {"ok": False, "error": "Pick a provider first"}
    if len(key) < 8 or re.search(r"\s", key):
        return {"ok": False, "error": "That doesn't look like an API key"}
    import urllib.error
    try:
        models = refresh_key_models(pid, cfg, key)
    except urllib.error.HTTPError as e:
        why = "the key was refused" if e.code in (401, 403) else f"{PRESETS[pid]['name']} answered {e.code}"
        return {"ok": False, "error": f"Not saved: {why}"}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"Not saved: could not reach {PRESETS[pid]['name']} ({str(e)[:80]})"}
    path = _key_path(PRESETS[pid]["key_file"])
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(key + "\n")
    if not WIN:
        os.chmod(path, 0o600)
    return {"ok": True, "provider": pid, "name": PRESETS[pid]["name"], "models": len(models)}


def remove_api_key(pid: str) -> dict:
    if pid not in PRESETS:
        return {"ok": False, "error": "Unknown provider"}
    try:
        os.remove(_key_path(PRESETS[pid]["key_file"]))
    except OSError:
        pass
    _load_key_models().pop(pid, None)
    left = " (still set in the environment variable " + PRESETS[pid]["key_env"] + ")" if os.environ.get(PRESETS[pid]["key_env"]) else ""
    return {"ok": True, "provider": pid, "removed": True, "note": left}


def api_keys(cfg: dict) -> list:
    """For settings: every provider, whether a key is saved, and a hint of it (never the key itself)."""
    out = []
    for pid, pre in PRESETS.items():
        k = preset_key(pid, cfg)
        out.append({"id": pid, "name": pre["name"], "has": bool(k), "hint": ("…" + k[-4:]) if len(k) > 12 else "",
                    "help": pre.get("help", ""), "env": bool(os.environ.get(pre["key_env"]))})
    return out


def providers(cfg: dict) -> list:
    """The configured providers, one entry per model of every provider with an API key, and the found servers."""
    out = list(cfg.get("providers", []))
    have = {p["id"] for p in out}
    cache = _load_key_models()
    for pid, pre in PRESETS.items():
        if pid in have:
            continue
        key = preset_key(pid, cfg)
        if not key:
            continue
        p = {**pre, **(cfg.get("presets", {}).get(pid) or {})}
        base = {k: v for k, v in p.items() if k not in ("key_file", "key_env", "pick", "skip", "limit", "list", "help", "models")}
        base["key"] = key
        if p.get("model") and not p.get("models"):  # one fixed model (MiniMax): keeps its old id
            out.append({**base, "id": pid})
            continue
        got = cache.get(pid) or {}
        if time.time() - got.get("t", 0) > 86400:  # once a day, in the background (marked first: one try at a time)
            cache[pid] = {**got, "t": time.time()}
            threading.Thread(target=lambda pid=pid: _try(refresh_key_models, pid, cfg), daemon=True).start()
        for m in (p.get("models") or got.get("models") or []):
            out.append({**base, "id": f"key:{pid}#{m}", "model": m, "name": f"{m} · {p['name']}",
                        "vision": p.get("vision", True)})
    return out + found_providers(cfg)


def _try(fn, *args):
    try:
        return fn(*args)
    except Exception:  # noqa: BLE001
        return None


_CLI_MODELS: dict = {}
_SEEN_MODELS = os.path.join(os.path.dirname(CONFIG), "cli-models.json")


def remember_cli_model(tool: str, model: dict) -> None:
    """A model a run reported ({providerId, modelId}): keep it so the bar can offer it."""
    try:
        seen = json.load(open(_SEEN_MODELS, encoding="utf-8"))
    except (OSError, ValueError):
        seen = {}
    mid = f"{model.get('providerId')}/{model['modelId']}" if model.get("providerId") else model["modelId"]
    if mid not in seen.get(tool, []):
        seen.setdefault(tool, []).append(mid)
        try:
            os.makedirs(os.path.dirname(_SEEN_MODELS), exist_ok=True)
            json.dump(seen, open(_SEEN_MODELS, "w", encoding="utf-8"))
        except OSError:
            pass


def cli_models(tool: str) -> list[tuple[str, str]]:
    """(model id, shown name) the tool offers, for the bar's model menu. Codex keeps its list in
    ~/.codex/models_cache.json; MiniMax Code's names are read from its help text (cached for 10 minutes)."""
    hit = _CLI_MODELS.get(tool)
    if hit and time.time() - hit[0] < 600:
        return hit[1]
    if tool == "mcode" and not hit:  # running the tool takes seconds: look in the background, show it next time
        _CLI_MODELS[tool] = (time.time() - 590, [])
        threading.Thread(target=lambda: (_CLI_MODELS.pop(tool, None), cli_models.__wrapped__(tool)), daemon=True).start()
        return []
    return cli_models.__wrapped__(tool)


def _cli_models(tool: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    try:
        if tool == "codex":
            home = os.environ.get("CODEX_HOME") or os.path.join(os.path.expanduser("~"), ".codex")
            ms = json.load(open(os.path.join(home, "models_cache.json"), encoding="utf-8")).get("models", [])
            out = [(m["slug"], m.get("display_name") or m["slug"]) for m in sorted(ms, key=lambda m: m.get("priority", 99))
                   if m.get("visibility", "list") == "list" and m.get("slug")][:8]
        elif tool == "mcode":
            exe = find_cli(tool)
            pre = win_proc.launcher(exe)[:-1] if WIN and exe else []
            exe = win_proc.launcher(exe)[-1] if WIN and exe else exe
            text = ""
            for args in (["provider", "list", "--json"], ["exec", "--help"]):
                try:
                    r = subprocess.run(pre + [exe, *args], capture_output=True, text=True, timeout=6, encoding="utf-8",
                                       errors="replace", env=win_proc.child_env(), **win_proc.popen_flags())
                    text += r.stdout + r.stderr
                except (OSError, subprocess.SubprocessError):
                    pass
            names = dict.fromkeys(re.findall(r"\bMiniMax-[A-Za-z0-9][\w.-]*", text))
            out = [(n, n) for n in names if not n.endswith(("-", "."))][:8]
            try:
                seen = json.load(open(_SEEN_MODELS, encoding="utf-8")).get("mcode", [])
            except (OSError, ValueError):
                seen = []
            out = [(m, m.split("/")[-1]) for m in seen] + [x for x in out if x[0] not in seen]
            try:  # its default model, from ~/.minimax/config.yaml
                data = os.environ.get("MINIMAX_DATA_DIR") or os.path.join(os.path.expanduser("~"), ".minimax")
                dm = re.search(r"^defaultModel:\s*[\"']?([^\"'\s]+)", open(os.path.join(data, "config.yaml"),
                                                                       encoding="utf-8").read(), re.M)
                if dm and all(dm.group(1) != x[0] for x in out):
                    out.insert(0, (dm.group(1), dm.group(1).split("/")[-1]))
            except OSError:
                pass
    except (OSError, ValueError, KeyError, TypeError):
        out = []
    _CLI_MODELS[tool] = (time.time(), out)
    return out


cli_models.__wrapped__ = _cli_models


def model_list(cfg: dict) -> list:
    """[id, icon, name] for the bar: Claude (through the claude CLI) plus every configured provider."""
    import shutil
    out = CLAUDE_MODELS[:] if find_cli("claude") else []
    for tool, t in CliBrain.TOOLS.items():  # MiniMax Code / Codex, when installed: the user's own plan
        if find_cli(tool):
            out.append([f"cli:{tool}", "account_circle", t["name"]])
            plan = t["name"].split(" (")[0]
            for mid, shown in cli_models(tool):
                out.append([f"cli:{tool}#{mid}", "account_circle", f"{shown} · {plan} plan"])
    for p in providers(cfg):
        out.append([p["id"], p.get("icon", "dns"), p.get("name", p["id"])])
    return out


def make_brain(cfg: dict, model: str, screen: Screen | None, system: str | None = None):
    if model.startswith("cli:mcode"):
        return AcpBrain(model[4:], screen, system)
    if model.startswith("cli:"):
        return CliBrain(model[4:], screen, system)
    prov = next((p for p in providers(cfg) if p["id"] == model), None)
    if prov:
        return ApiBrain(prov, screen, system)
    return Brain(model, screen, system)


# Questions that can be answered without looking at the screen.
QUESTION = re.compile(r"^\W*(?:(?:hey\s+)?nimbus\W+)?(?:what|who|whom|whose|when|why|which|how (?!do i\b|can i\b|to\b)|"
                      r"is|are|was|were|does|did|can (?!you (?:open|close|click|play|pause|go|move|type|scroll|show))|"
                      r"should|define|explain|translate|tell me (?:about|a|how|why|what|who)|"
                      r"summari[sz]e (?:what i copied|my clipboard|the clipboard)|give me (?:a|an|some|ideas)|"
                      r"write (?:me )?(?:a|an) (?:short )?(?:poem|joke|haiku|story|reply|caption)|"
                      r"what(?:'s| is) the (?:meaning|definition|difference))\b", re.I)
SCREENISH = re.compile(r"\b(this|that|these|those|here|it|he|she|they|them|one|ones|first|second|third|left|right|same|"
                       r"screen|page|site|website|window|tab|video|picture|image|photo|popup|pop-up|button|menu|error|"
                       r"article|email|mail|thread|message|chat|comment|post|text|code|file|document|chart|table|"
                       r"price|cheaper|playing|selected|highlighted|word|sentence|line|open|it says|on my)\b", re.I)
_QWORDS = set("what whats what's who whom whose when why which how is are was were does did do can should a an the of in on "
              "to for and or me you i my your tell about give define explain translate mean means meaning there be it's "
              "nimbus hey please mean much many long far old big soon".split())


def text_only_question(text: str, context: bool) -> bool:
    """A question to answer from knowledge alone, without a screenshot. Anything that points at what is on screen
    (it, she, this article, the first one, which is cheaper) goes the screen route. While a browser or a focused window
    is there, a bare question is screen-related unless it names its own subject (quoted, the clipboard, or at least one
    content word: "what is the capital of France")."""
    if not QUESTION.match(text) or SCREENISH.search(text) or instant_cmds.is_device_state(text):  # speed-live: the machine's own state is no knowledge question
        return False
    if not context:
        return True
    if re.search(r"\b(?:you|your|yourself)\b", text, re.I):  # "how are you", "what can you do": about Nimbus, not the page
        return True
    if re.search(r"[\"“”']\S.*?[\"“”']|\b(clipboard|copied)\b", text):
        return True
    return len([w for w in re.findall(r"[\w'-]+", text.lower()) if w not in _QWORDS]) >= 1
ANSWER_PROMPT = """You are Nimbus, a voice assistant on the user's desktop. You get a question as JSON (maybe with \
the clipboard text, the current time and the recent conversation). Answer it directly and briefly: one to three short \
sentences, plain text, no markdown, no preamble. Longer only when they ask for something long (a poem, a list, a \
summary). Answer in the language the question is in. If the question could refer to something the user is looking \
at (it, this, she, the first one, "is it safe"), or answering needs the screen or doing something on the computer, do not \
answer: set needs_screen. Use what you know about the user when it helps. When the user tells you \
a lasting fact or preference about themselves, add "remember": "one short line in third person".
Reply with ONE JSON object: {"answer": "...", "needs_screen": false}"""


def primary_selection() -> str:
    """The text highlighted anywhere on screen (Wayland primary selection); empty when unavailable."""
    if WIN or not quick.have("wl-paste"):
        return ""
    return quick.sh("wl-paste", "-p", "-n", timeout=1.5)[:2000]


# ================================================================ one task

ICONS = {"ui_click": "ads_click", "ui_type": "keyboard", "click": "ads_click", "web_click": "ads_click", "web_click_selector": "ads_click", "type": "keyboard",
         "web_type": "keyboard", "key": "keyboard_command_key", "scroll": "swap_vert", "web_scroll": "swap_vert",
         "drag": "drag_pan", "stroke": "gesture", "open": "open_in_new", "web_go": "open_in_new", "focus": "select_window",
         "web_tab": "tab", "web_back": "arrow_back", "wait": "hourglass_top", "volume": "volume_up",
         "media": "play_pause", "web_media": "play_pause", "video": "smart_display", "wheel": "swap_vert", "close_window": "close",
         "note": "edit_note", "run": "terminal", "workspace": "space_dashboard", "move": "arrow_selector_tool", "hover": "arrow_selector_tool", "spotify": "music_note", "type_in": "keyboard", "discord": "forum", "whatsapp": "chat", "open_chat": "chat", "quick": "bolt", "remember": "neurology", "draw": "draw", "clear_drawing": "ink_eraser", "quiet": "pause",
         "premiere": "movie_edit", "premiere_find": "manage_search", "premiere_quick": "movie_edit", "edit_video": "movie",
         "premiere_cmd": "movie_edit", "premiere_skill": "movie_edit",
         "script": "terminal", "script_list": "terminal", "script_new": "terminal", "universal": "bolt"}


def page_element_line(e: dict) -> str:
    """One page-list line for the model; the box lets it count first/second/left/top in visual order."""
    box = e.get("box")
    val = "••••" if e.get("value") and sensitive_element(e) else e.get("value")  # never read a secret back to the model
    return (f"{e['n']} {e['role']} “{e['name']}”" + (f" value=“{val}”" if e.get("value") else "") +
            (f" result#{e['result']}" if e.get("result") else "") +
            (" (focused)" if e.get("focused") else "") +
            (f" [{','.join(str(int(v)) for v in box)}]" if box and len(box) == 4 else ""))


# ================================================================ wallet and shop (daemon side)
# nimbusd is the broker: it holds no plaintext secrets. Everything here is a thin client of the wallet service and
# the shop package, plus the checks that must hold even if those are missing, wrong or attacked:
#   * the model has no tool that returns a secret and no tool that pays;
#   * a click the browser extension classifies as pay or place-order is never made on the model's say-so: it goes
#     through purchase_review() (cart read by extension code, user card, single-use cart-hash approval, re-read);
#   * typed text for password, card and one-time-code fields never reaches events, logs or the model.

_SENS_AC = re.compile(r"(?:^|\s)(?:current-password|new-password|one-time-code|cc-[a-z-]+)(?:\s|$)", re.I)
_SENS_NAME = re.compile(r"(?i)\bpass(?:word|code|wd)\b|\bpin\b|\bcvv\b|\bcvc\b|\bcsc\b|security code|card.?(?:number|no\b)|"
                        r"\botp\b|one.?time|verification code|\bupi\b|\bvpa\b|\bsecret\b|\baadhaar\b")
# Controls and pages that mean money moves. Used only to ESCALATE: the extension's classification is the primary
# signal, a label can never make a control safe (a page controls its own labels).
_PAY_WORDS = re.compile(r"(?i)\b(?:pay(?:\s*now)?|place\s*(?:my\s*)?order|buy\s*now|confirm\s*(?:order|payment)|"
                        r"complete\s*(?:order|purchase)|proceed\s*to\s*pay|make\s*payment|submit\s*order)\b")
_PAY_URL = re.compile(r"(?i)/(?:checkout|payment|pay|order[-_]?review|cart/confirm|place[-_]?order)(?:[/?#.]|$)")
REMOTE_SOURCES = frozenset({"phone", "remote", "mcp", "api", "model"})
LOCAL_SOURCES = frozenset({"local", "bar", "voice"})


def sensitive_element(e: dict | None) -> bool:
    """A page element that holds (or will hold) a secret: password, card, CVV, OTP, UPI id."""
    if not e:
        return False
    if str(e.get("type") or "").lower() == "password":
        return True
    if _SENS_AC.search(str(e.get("autocomplete") or "")):
        return True
    return bool(_SENS_NAME.search(" ".join(str(e.get(k) or "") for k in ("name", "id", "placeholder", "label", "ariaLabel"))))


def mask_typed(text: object) -> str:
    return f"•••• ({len(str(text))} characters)"


def answer_allowed(action: str, source: str, remote_pay_yes: bool = False) -> bool:
    """May `source` give this answer? Deny and cancel are fine from anywhere; a yes that spends money or releases a
    secret must come from this computer. A phone yes counts only for Pay and only when the user turned it on.
    MCP, API and model answers never count. Same rules as shop.handoff.answer_allowed."""
    if action in ("cancel", "deny", "no"):
        return True
    if source in LOCAL_SOURCES:
        return action in ("pay", "confirm_extra", "approve_item", "allow_once", "allow_task", "continue") or action == "yes"
    return action == "pay" and source in ("phone", "remote") and bool(remote_pay_yes)


# Commands that never run when they come from the phone, MCP or any other remote path.
WALLET_LOCAL_ONLY = ("wallet.unlock", "wallet.create", "wallet.put", "wallet.delete", "wallet.forget_all",
                     "wallet.settings", "wallet.lock_off", "wallet.reveal", "shop.cvv", "bridge_pair", "bridge_forget")


def remote_blocked(cmd: object, source: object) -> bool:
    """True when `cmd` must be refused because of where it came from. Phone, MCP and API callers can start an order
    or read its status, and can lock the wallet; they cannot unlock, fill, store, reveal, pair or pay."""
    c, s = str(cmd or ""), str(source or "local")
    if s in LOCAL_SOURCES:
        return False
    if c in WALLET_LOCAL_ONLY or c in ("wallet_fill", "shop.pay", "shop.press_pay"):
        return True
    return c.startswith("wallet.") and c not in ("wallet.lock", "wallet.status")


def optional_module(name: str):
    """A module that may not be installed (the risk gate, the action guard). Names are unique top-level modules:
    the two old `guard.py` files are now `action_guard.py` (confirmation rules) and `sec_guard.py` (shell and URL
    checks), so neither shadows the other."""
    import importlib
    try:
        return importlib.import_module(name)
    except ImportError:
        return None


class PayApprovals:
    """Single-use approvals bound to (cart hash, origin, tab, frame). Only purchase_review() and the shop flow's
    confirmation handler mint one, only after a local yes. Consuming it checks every binding and burns it either
    way, so a replayed, expired, stolen or mismatched token never presses anything."""

    def __init__(self, clock=time.monotonic, ttl: float = 120.0) -> None:
        self._clock, self.ttl = clock, ttl
        self._t: dict[str, tuple] = {}
        self._mu = threading.Lock()

    def mint(self, cart_hash: str, origin: str, tab=None, frame=None, total=None) -> str:
        tok = secrets.token_urlsafe(24)
        with self._mu:
            now = self._clock()
            self._t = {k: v for k, v in self._t.items() if v[0] > now}
            self._t[tok] = (now + self.ttl, str(cart_hash), str(origin), tab, frame, total)
        return tok

    def consume(self, token: object, cart_hash: str, origin: str, tab=None, frame=None) -> bool:
        with self._mu:
            rec = self._t.pop(token, None) if isinstance(token, str) else None
        if rec is None or rec[0] <= self._clock():
            return False
        return (hmac.compare_digest(rec[1], str(cart_hash)) and rec[2] == str(origin)
                and rec[3] in (None, tab) and rec[4] in (None, frame))

    def revoke_all(self) -> None:
        with self._mu:
            self._t.clear()


def cart_digest(snap: dict) -> str:
    """A stable hash of what the user is agreeing to: merchant origin, lines, fees, discounts, total, address,
    payment method and slot. Not the time and not any page text outside those fields."""
    def money(x):
        try:
            return round(float(x), 2)
        except (TypeError, ValueError):
            return None
    norm = {
        "origin": str(snap.get("origin") or "").lower(),
        "lines": sorted([re.sub(r"\s+", " ", str(l.get("name", ""))).strip().lower(), money(l.get("qty")),
                         money(l.get("unit_price")), money(l.get("line_total"))] for l in snap.get("lines", []) if isinstance(l, dict)),
        "fees": sorted([str(f.get("label", "")).strip().lower(), money(f.get("amount"))] for f in snap.get("fees", []) if isinstance(f, dict)),
        "discounts": sorted([str(f.get("label", "")).strip().lower(), money(f.get("amount"))] for f in snap.get("discounts", []) if isinstance(f, dict)),
        "total": money(snap.get("total")),
        "address": hashlib.sha256(str(snap.get("address_text") or snap.get("address_display") or "").strip().lower().encode()).hexdigest()[:16],
        "payment": str(snap.get("payment_hint") or ""),
        "slot": re.sub(r"\s+", " ", str(snap.get("slot_or_eta") or "")).strip().lower(),
    }
    return "sha256:" + hashlib.sha256(json.dumps(norm, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def origin_of_url(url: object) -> str:
    try:
        u = urllib.parse.urlsplit(str(url))
        if u.scheme != "https" or not u.hostname:
            return ""
        return f"https://{u.hostname.lower()}" + (f":{u.port}" if u.port and u.port != 443 else "")
    except ValueError:
        return ""


class WalletLink:
    """The daemon's two views of the wallet service. `daemon` can list hints, authorise fills and audit; it never
    gets a secret value. `ui` (unlock, store, forget) is used only by commands that come from the bar itself."""

    def __init__(self) -> None:
        self._c: dict = {}

    def _client(self, role: str):
        if role in self._c:
            return self._c[role]
        from wallet import service as ws
        from wallet.config import runtime_dir
        with open(os.path.join(runtime_dir(), f"{role}.token"), encoding="ascii") as f:
            tok = f.read().strip()
        self._c[role] = ws.WalletClient(tok)
        return self._c[role]

    def call(self, method: str, *, _as: str = "daemon", **params):
        """Returns the result, or raises RuntimeError with a short safe message. `_as` picks the service role
        (a field role such as "password" is an ordinary keyword and goes through to the service)."""
        try:
            return self._client(_as).call(method, **params)
        except FileNotFoundError as e:
            raise RuntimeError("the wallet is not running") from e
        except Exception as e:  # noqa: BLE001
            text = getattr(e, "reason", None) or getattr(e, "code", None) or e.__class__.__name__
            raise RuntimeError(f"wallet: {text}") from None

    def audit(self, action: str, **fields) -> None:
        try:
            self.call("audit_append", action=action, **fields)
        except RuntimeError:
            pass  # the audit lives in the wallet service; if it is down the order flow stops elsewhere


class DayLedger:
    """Placed orders (merchant origin, total, time; no items, no secrets) for the per-day limit and first-time
    merchant checks. shop.history is the long-term record; this one the daemon can always rely on."""

    def __init__(self, path: str, clock=time.time) -> None:
        self.path, self._clock = path, clock

    def _rows(self) -> list:
        try:
            return json.load(open(self.path, encoding="utf-8"))
        except (OSError, ValueError):
            return []

    def record(self, origin: str, total: float) -> None:
        rows = [r for r in self._rows() if isinstance(r, dict)][-500:] + [{"at": self._clock(), "origin": origin, "total": float(total)}]
        d = os.path.dirname(self.path)
        os.makedirs(d, exist_ok=True)
        tmp = self.path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(rows, f)
        os.replace(tmp, self.path)

    def today(self) -> float:
        t0 = self._clock() - 86400
        return sum(float(r.get("total", 0)) for r in self._rows() if isinstance(r, dict) and r.get("at", 0) >= t0)

    def seen(self, origin: str) -> bool:
        return any(isinstance(r, dict) and r.get("origin") == origin for r in self._rows())

    def origins(self) -> set:
        return {r["origin"] for r in self._rows() if isinstance(r, dict) and isinstance(r.get("origin"), str)}


def lookalike_of(origin: str, known) -> str:
    """The known origin this one imitates, 'punycode' for xn-- and non-ASCII hosts, or ''. A look-alike is refused,
    not asked about: nobody can tell sh0p.com from shop.com on a card."""
    host = urllib.parse.urlsplit(origin).hostname or ""
    if host.startswith("xn--") or ".xn--" in host or not host.isascii():
        return "punycode"
    try:
        from wallet.origin import skeleton
    except ImportError:
        return ""
    sk = skeleton(host)
    for k in known:
        kh = urllib.parse.urlsplit(k).hostname or ""
        if kh and kh != host and skeleton(kh) == sk:
            return kh
    return ""


def wallet_settings():
    try:
        from wallet.config import load_settings
        return load_settings()
    except Exception:  # noqa: BLE001
        return None


class _ShopAudit:
    """The audit sink the shop flow and its pay gate use. Unlike WalletLink.audit it raises when the audit log is
    unavailable, so the money step stops (shop.confirm treats an audit failure as fatal)."""

    def __init__(self, wallet: "WalletLink") -> None:
        self.w = wallet

    def append(self, action: str, **fields) -> dict:
        keep = ("handle", "origin", "outcome", "reason", "task", "cart_hash", "total", "merchant", "order_id", "tab", "frame")
        return self.w.call("audit_append", action=action, **{k: v for k, v in fields.items() if k in keep})


class _ShopUi:
    """The shop flow's ShopUi on the daemon: cards go out as events, answers come back through ShopLink.answer from
    the bar. A card is answered only by an answer carrying that card's id and cart hash."""

    def __init__(self, link: "ShopLink", task_id: str, source: str) -> None:
        self.link, self.task, self.source = link, task_id, source

    def _say(self, state: str, message: str = "", **kw) -> None:
        emit("shop_state", {"task": self.task, "state": state, "message": str(message)[:200], "at": round(time.time(), 1), **kw})

    def _ask(self, cid: str, cart_hash: str, timeout: float) -> "dict | None":
        return self.link.wait_answer(cid, cart_hash, timeout)

    def show_intent(self, intent) -> None:
        self._say("intent", f"Order: {', '.join(i.query for i in intent.items)[:150]}", merchant=intent.merchant_name[:80],
                  origin=intent.merchant_origin, items=len(intent.items))

    def approve_item(self, handle: str, host: str) -> bool:
        """Use this saved login on the page the order opened: needs the user's local yes on a card, as wallet_fill does."""
        cid = f"a{time.time_ns()}"
        emit("confirm_card", {"id": cid, "task": self.task, "merchant": str(host)[:80], "origin": "", "lines": [], "fees": [],
                              "discounts": [], "total": 0, "currency": "", "address_display": "", "payment_hint": str(handle)[:80],
                              "slot_or_eta": "", "cart_hash": "", "needs_extra_confirm": False,
                              "reasons": [f"Nimbus wants to use {handle} on {host}"], "findings": [],
                              "expires_at": round(time.time() + 60, 1), "first_time_merchant": False})
        a = self._ask(cid, "", 60)
        return bool(a and a["yes"] and a["local"])

    def merchant_notice(self, origin: str, name: str, text: str) -> bool:
        cid = f"m{time.time_ns()}"
        emit("confirm_card", {"id": cid, "task": self.task, "merchant": name[:80], "origin": origin, "lines": [], "fees": [],
                              "discounts": [], "total": 0, "currency": "", "address_display": "", "payment_hint": "",
                              "slot_or_eta": "", "cart_hash": "", "needs_extra_confirm": False, "reasons": [str(text)[:200]],
                              "findings": [], "expires_at": round(time.time() + 120, 1), "first_time_merchant": True})
        a = self._ask(cid, "", 120)
        return bool(a and a["yes"] and a["local"])

    def show_pick(self, item, chosen) -> None:
        self._say("pick", f"{chosen.title[:100]} for {chosen.unit_price_paise / 100:g} each")

    def ask_pick(self, item, ranked):
        """Ambiguous product: offer the best match on a card. Only the user's local yes picks it; no answer, no pick."""
        c = ranked[0][0] if ranked and isinstance(ranked[0], (tuple, list)) else (ranked[0] if ranked else None)
        if c is None:
            return None
        cid = f"k{time.time_ns()}"
        emit("confirm_card", {"id": cid, "task": self.task, "merchant": "", "origin": "", "lines": [
            {"name": c.title[:120], "qty": item.quantity, "unit_price": c.unit_price_paise / 100, "line_total": item.quantity * c.unit_price_paise / 100}],
            "fees": [], "discounts": [], "total": item.quantity * c.unit_price_paise / 100, "currency": "INR", "address_display": "",
            "payment_hint": "", "slot_or_eta": "", "cart_hash": "", "needs_extra_confirm": False,
            "reasons": ["Is this the right product?"], "findings": [], "expires_at": round(time.time() + 120, 1), "first_time_merchant": False})
        a = self._ask(cid, "", 120)
        return c if a and a["yes"] and a["local"] else None

    def confirm(self, card):
        from shop.flow import UserAnswer
        a = self._ask(card.card_id, card.cart_hash, 125)
        if not a:
            return UserAnswer(False)
        ack = a.get("acknowledged")  # True = "I read the extra warnings on the card"; or the ids the bar echoes back
        return UserAnswer(bool(a["yes"]), a["source"], tuple(card.extra_confirms) if ack is True else tuple(ack or ()))

    def cart_changed(self, findings, reasons) -> None:
        self._say("cart_changed", "The cart changed or broke a rule, so nothing was bought: " + ", ".join(str(r) for r in reasons)[:120])

    def handoff(self, kind: str, merchant: str) -> bool:
        """The user's step (phone OTP, UPI, 3-DS). Nimbus shows a card and waits for 'continue' from this computer;
        it never reads the code and never presses anything while waiting."""
        emit("handoff", {"task": self.task, "state": kind if kind in ("waiting_user_otp", "waiting_user_upi", "waiting_user_3ds", "waiting_user_cvv") else "confirming_result",
                         "merchant": merchant[:80], "message": "Finish this in the browser, then press Continue.", "cancellable": True,
                         "at": round(time.time(), 1)})
        cid = f"h{self.task}"
        a = self._ask(cid, "", 600)
        return bool(a and a["yes"] and a["local"])

    def show_result(self, res) -> None:
        self._say(res.status, res.reason, **({"total": res.total_paise / 100} if res.total_paise is not None else {}))
        if res.status == "placed":
            emit("say", f"Order placed{(' ' + res.order_id) if res.order_id else ''}{(', arriving ' + res.eta) if res.eta else ''}.")


class ShopLink:
    """Thin client of the shop package (shop.intent, shop.flow, shop.confirm, shop.policy, shop.history). Optional:
    without it every shop.* op answers 'ordering is not installed'. The merchant driver (the extension side of
    shop.flow.Driver) comes from shop.driver.make_driver(adapter, bridge_call, task_id, wallet, ...); without it
    ordering reports that the merchant is not supported yet. Nothing here can press Pay: that is OrderFlow._pay,
    reachable only with a PayPermit from PayGate.redeem after a local yes."""

    def __init__(self, daemon: "Daemon") -> None:
        self.d = daemon
        self.flows: dict[str, dict] = {}
        self.cv = threading.Condition()
        self.waiting: dict[str, str] = {}       # card id -> cart hash it was shown with
        self.answers: dict[str, dict] = {}
        self._start_lock = threading.Lock()
        self._starting = False

    # ---- answers from the bar
    def wait_answer(self, cid: str, cart_hash: str, timeout: float) -> "dict | None":
        with self.cv:
            self.waiting[cid] = cart_hash
            self.cv.wait_for(lambda: cid in self.answers, timeout=timeout)
            self.waiting.pop(cid, None)
            return self.answers.pop(cid, None)

    def answer(self, cid: str, action: str, cart_hash, source: str, acknowledged=()) -> dict:
        st = wallet_settings()
        yes = action not in ("deny", "no", "cancel")
        with self.cv:
            if cid not in self.waiting:
                raise RuntimeError("no such card is waiting")
            if yes and (str(cart_hash or "") != self.waiting[cid]):
                yes = False  # the yes must carry the cart hash the card showed
            local = str(source or "local") in LOCAL_SOURCES
            if yes and not local and not answer_allowed(action if action in ("pay", "continue") else "continue", source, bool(getattr(st, "remote_pay_yes", False))):
                yes = False
            self.answers[cid] = {"yes": yes, "local": local, "source": "local_ui" if local else str(source),
                                 "acknowledged": acknowledged if acknowledged is True else tuple(acknowledged or ())}
            self.cv.notify_all()
        return {"answered": True}

    # ---- ordering
    def _modules(self):
        import importlib
        return tuple(importlib.import_module(f"shop.{m}") for m in ("intent", "flow", "confirm", "policy", "history"))

    def _resolve_merchant(self, hint: str):
        from shop.merchants import all_adapters
        h = re.sub(r"[^a-z0-9]", "", str(hint).lower())
        for ad in all_adapters():
            if h and h in (re.sub(r"[^a-z0-9]", "", ad.id.lower()), re.sub(r"[^a-z0-9]", "", ad.name.lower())):
                return ad
        raise RuntimeError("which shop? say it like 'from Blinkit'" if not h else f"I don't know a shop called {str(hint)[:30]}")

    def _handles(self) -> list[dict]:
        return self.d.wallet.call("list_hints")

    def start(self, text: str, task_id: str, source: str = "local") -> dict:
        """One order at a time: a second request (a repeated click, a model calling the tool in a loop, a phone and the
        bar at once) is refused until the first has a result, so two flows never share the browser tab or the budget."""
        with self._start_lock:
            if self._starting or any(r.get("result") is None for r in self.flows.values()):
                raise RuntimeError("an order is already in progress: finish or cancel it first")
            self._starting = True
        try:
            r = self._start(text, task_id, source)
            while len(self.flows) > 20:                          # keep the last few results, not every order ever
                done = next((k for k, v in self.flows.items() if v.get("result") is not None), None)
                if done is None:
                    break
                del self.flows[done]
            return r
        finally:
            self._starting = False

    def _start(self, text: str, task_id: str, source: str = "local") -> dict:
        try:
            si, sf, sc, sp, sh = self._modules()
        except ImportError:
            raise RuntimeError("ordering is not installed") from None
        st = wallet_settings()
        if st is None:
            raise RuntimeError("the wallet settings are unavailable")
        parsed = si.parse_order_text(text)
        if not parsed.items:
            raise RuntimeError("what should I order?")
        adapter = self._resolve_merchant(parsed.merchant_hint)
        hints = self._handles()
        slug = re.sub(r"[^a-z0-9._-]", "-", (parsed.address_hint or "home").lower())
        addr = next((h for h in hints if h.get("handle") == f"addr:{slug}"), None)
        if addr is None:
            raise RuntimeError(f"no saved address called {slug}: add it in the wallet first")
        login = next((h["handle"] for h in hints if str(h.get("handle", "")).startswith("login:") and adapter.id in str(h.get("handle", ""))), None)
        intent = si.build_intent(parsed, merchant_name=adapter.name, merchant_origin=adapter.origins[0], address_handle=addr["handle"],
                                 max_total_paise=int(round(st.per_order_limit * 100)), task_id=task_id, login_handle=login)
        frozen = si.freeze(intent)
        ui = _ShopUi(self, task_id, source)
        try:
            import importlib
            env = self.d.shop_env()
            driver = importlib.import_module("shop.driver").make_driver(adapter, env["bridge_call"], task_id, self.d.wallet,
                                                                       mint_pay_token=env["mint_pay_token"], approve_item=ui.approve_item)
        except ImportError:
            raise RuntimeError(f"{adapter.name} is not supported yet (no browser driver installed)") from None
        audit = _ShopAudit(self.d.wallet)
        gate = sc.PayGate(audit=audit, allow_remote_yes=bool(st.remote_pay_yes))
        from shop.cart import AddressExpectation

        def address_for(handle):
            h = next((x for x in self._handles() if x.get("handle") == handle), None)
            return AddressExpectation(handle, text=str(h.get("text", "")), hint=str(h.get("text", ""))) if h else None

        def payment_hint(handle):
            h = next((x for x in self._handles() if x.get("handle") == handle), None) if handle else None
            return str(h.get("text", "")) if h else ""
        flow = sf.OrderFlow(frozen, driver=driver, ui=ui, policy=sp.Policy.from_settings(st), history=sh.OrderHistory(), gate=gate,
                            audit=audit, address_for=address_for, payment_hint=payment_hint, emit=emit)
        rec = {"flow": flow, "ui": ui, "result": None}
        self.flows[task_id] = rec

        def run():
            rec["result"] = flow.run()
        threading.Thread(target=run, name=f"shop-{task_id}", daemon=True).start()
        return {"task": task_id, "state": "started", "merchant": adapter.name}

    def _rec(self, task: str | None) -> dict:
        rec = self.flows.get(task) if task else (list(self.flows.values())[-1] if self.flows else None)
        if rec is None:
            raise RuntimeError("no order in progress")
        return rec

    def status(self, task: str | None = None) -> dict:
        rec = self._rec(task)
        r = rec["result"]
        out = {"state": getattr(rec["flow"].state, "value", str(rec["flow"].state))}
        if r is not None:
            out.update({"status": r.status, "reason": r.reason[:80], "order_id": r.order_id, "eta": r.eta})
        return out

    def cancel(self, task: str | None = None) -> dict:
        rec = self._rec(task)
        with self.cv:
            for cid in list(self.waiting):
                self.answers[cid] = {"yes": False, "local": True, "source": "local_ui", "acknowledged": ()}
            self.cv.notify_all()
        return {"cancelled": bool(rec["flow"].cancel())}

    def provide_cvv(self, task: str | None, buf) -> dict:
        raise RuntimeError("no CVV request is waiting")  # the flow asks only through ui.handoff; CVV is typed in the page


class Task:
    def __init__(self, d: "Daemon", text: str, dry: bool, ask_deletes: bool = False, ask_before: str | None = None) -> None:
        self.d, self.text, self.dry = d, text, dry
        # How often to ask: "extreme" (default, the user asked not to be nagged) or "more". The old ask_deletes switch means "more".
        cfg = getattr(d, "cfg", None)
        self.cfg = dict(cfg) if isinstance(cfg, dict) else {}
        self.ask_before = safety_settings.normalize(ask_before) or ("more" if ask_deletes else safety_settings.get_mode(self.cfg))
        self.cfg["ask_before"] = self.ask_before
        self.undos: list[str] = []  # what the user could undo from this task
        self.said = ""  # the last thing said to the user (kept for follow-ups)
        self.probes: list[tuple[str, bytes]] = []
        self.screen = d.screen
        self.hands = Hands(dry)
        self.stopped = False
        self.why = ""
        self.escs: list[float] = []
        self.answers: dict[str, bool] = {}
        self.guarded: dict[str, tuple] = {}  # card id -> (cart hash or None, action): yes answers must match
        self.source = "local"                # where the task came from: local, phone, mcp, api
        self.task_id = f"t{time.time_ns()}"
        self.page_url = ""                   # the active tab's URL (the guard and the pay checks need it)
        self.tab_id: int | None = None
        self.cv = threading.Condition()
        self.page: dict | None = None   # last page state from the extension
        self.premiere_seen = False      # Premiere's guide was sent this task
        self.queued_media = False
        self.video_seen = False         # the video tools' guide was sent this task
        self.win: dict | None = None    # the browser window it belongs to
        self.n = 0
        self.paused: list[str] = []     # players the quiet step paused (resumed if the request was about them)
        self.focus_dirty = False        # an action since the window list was read may have moved the focus
        self.instant = review_pause.parse_instant(text).instant  # "just send it": no review pause this request
        self.pause = None               # the live review pause (review_pause.Pause), if any
        self.url = ""                   # the page's address, for the review detector

    # ---- control from the bar
    def stop(self, why: str) -> None:
        with self.cv:
            if not self.stopped:
                self.stopped, self.why = True, why
            self.cv.notify_all()
        b = getattr(self, "brain", None)
        if b is not None:  # a Claude turn in progress: end it now instead of waiting it out
            try:
                b.close()
            except Exception:  # noqa: BLE001
                pass

    def esc(self) -> None:
        if time.time() - self.hands.esc_at < 0.6:
            return  # our own Escape key
        review_pause.on_esc(self)  # one Esc ends a review pause; a second one inside a second still stops the task
        now = time.time()
        self.escs = [t for t in self.escs if now - t < 1.0] + [now]
        if len(self.escs) >= 2:
            self.stop("Esc pressed twice")

    def answer_confirm(self, cid: str, ok: bool, source: str = "local", cart_hash: str | None = None) -> None:
        """A yes to a purchase or a wallet item must come from this computer and, for Pay, carry the cart hash the
        card showed. Anything else counts as a no, and the refusal is audited."""
        want = self.guarded.get(cid)
        if want is not None and ok:
            st = wallet_settings()
            allowed = answer_allowed(want[1], str(source or "local"), bool(getattr(st, "remote_pay_yes", False)))
            if not allowed or (want[0] is not None and cart_hash != want[0]):
                self.d.wallet.audit("confirm_yes", outcome="refused", reason="bad_answer_source" if not allowed else "cart_hash_mismatch", task=self.task_id)
                ok = False
        with self.cv:
            self.answers[cid] = ok
            self.cv.notify_all()

    def answer_review(self, cid: str, what: str) -> None:
        review_pause.answer(self, cid, what)

    def hear(self, text: str, typed: bool = False) -> bool:
        """Words said while this task runs: True when a live review pause took them ("wait", "send now")."""
        return review_pause.hear(self, text, typed)

    def confirm(self, summary: str, destructive: bool = False) -> bool:
        cid = f"c{time.time_ns()}"
        self.open_cid = cid  # a spoken yes or no while this is open answers it (see Daemon.start)
        # Hand gestures may answer this prompt, but never confirm one that deletes or spends money (see camera/gesture_logic).
        self.d.pending_confirm = {"id": cid, "summary": summary, "destructive": destructive}
        emit("confirm", {"id": cid, "summary": summary, "countdown_s": 60})
        try:
            with self.cv:
                self.cv.wait_for(lambda: cid in self.answers or self.stopped, timeout=60)
                return self.answers.get(cid, False) and not self.stopped
        finally:
            self.open_cid = ""
            if (self.d.pending_confirm or {}).get("id") == cid:
                self.d.pending_confirm = None

    # ---- wallet, shop and purchases (module-level helpers above)
    def local_only(self) -> bool:
        return str(getattr(self, "source", "local")) in LOCAL_SOURCES

    def confirm_guarded(self, cid: str, action: str, cart_hash: str | None, card: dict | None, timeout: float = 120) -> bool:
        """Wait for a yes that must come from this computer (and, for Pay, carry the cart hash it was shown)."""
        self.guarded[cid] = (cart_hash, action)
        try:
            if card is not None:
                emit("confirm_card", card)
            with self.cv:
                self.cv.wait_for(lambda: cid in self.answers or self.stopped, timeout=timeout)
                return self.answers.get(cid, False) and not self.stopped
        finally:
            self.guarded.pop(cid, None)

    def ext(self, op: str, client=None, timeout: float = 10, **kw) -> dict:
        """A wallet or shop op on the extension. It answers {ok: false, refused: true, reason} instead of raising when
        it refuses (no navigation ticket, look-alike frame, bad token...): that becomes a PermissionError here."""
        r = self.d.bridge.call(op, timeout=timeout, client=client, **kw)
        if not isinstance(r, dict) or r.get("ok") is False:
            raise PermissionError(f"{op.split('.')[-1].replace('_', ' ')} refused: {str((r or {}).get('reason') or 'unreadable')[:60]}")
        return r

    @staticmethod
    def normalise_cart(raw: dict) -> dict:
        """The extension's cart (paise, its own field names) as the rupee dict the card, the hash and the policy use."""
        def rs(p):
            return None if not isinstance(p, (int, float)) or isinstance(p, bool) else round(p / 100.0, 2)
        lines = [{"name": str(l.get("title", ""))[:120], "qty": l.get("qty"), "unit_price": rs(l.get("unit_paise")),
                  "line_total": rs(l.get("total_paise"))} for l in raw.get("lines", []) if isinstance(l, dict)]
        fees = [{"label": str(f.get("label", ""))[:80], "amount": rs(f.get("paise"))} for f in raw.get("fees", []) if isinstance(f, dict)]
        disc = [{"label": str(f.get("label", ""))[:80], "amount": rs(f.get("paise"))} for f in raw.get("discounts", []) if isinstance(f, dict)]
        return {"origin": raw.get("origin"), "url": raw.get("url"), "merchant": "", "lines": lines, "fees": fees, "discounts": disc,
                "addons": [str(a.get("label", ""))[:80] for a in raw.get("addons", []) if isinstance(a, dict)],
                "total": rs(raw.get("total_paise")), "total_paise": raw.get("total_paise"), "currency": raw.get("currency") or "INR",
                "address_display": str(raw.get("address_text") or "")[:200], "payment_hint": str(raw.get("payment_hint") or "")[:80],
                "slot_or_eta": str(raw.get("slot") or "")[:80], "missing": list(raw.get("missing") or []),
                "total_conflict": bool(raw.get("total_conflict")), "injection_hidden": int(raw.get("injection_hidden") or 0),
                "injection_visible": int(raw.get("injection_visible") or 0)}

    def read_cart(self, client=None) -> dict:
        """The cart as the browser extension reads it (deterministic page code, never the model). Raises when it
        cannot: no cart, no total, conflicting totals, or a page that is not a secure shop page."""
        r = self.ext("shop.read_cart", client=client, tab=self.tab_id, frame=0)
        cart = self.normalise_cart(r.get("cart") or {})
        if cart["total"] is None or cart["missing"] or cart["total_conflict"] or not cart["lines"] or any(
                l["qty"] is None or l["line_total"] is None for l in cart["lines"]):
            raise PermissionError("couldn't read the cart properly, so not buying")
        origin = origin_of_url(cart.get("url") or cart.get("origin"))
        if not origin or (cart.get("origin") and cart["origin"] != origin):
            raise PermissionError("this page is not a secure shop page, so not buying")
        return {**cart, "origin": origin}

    def classify_control(self, n, el: dict | None) -> str | None:
        """'pay' when pressing this control can move money. The extension classifies the page's controls (form
        action, button type, wording and an aria-label that disagrees with it); we match the model's element to one
        of them by its label. Wording the page controls can only make us MORE careful, never less."""
        name = re.sub(r"\s+", " ", str((el or {}).get("name", ""))).strip().lower()
        try:
            r = self.ext("shop.find_pay_control", tab=self.tab_id, frame=0, timeout=6)
        except (PermissionError, RuntimeError, TimeoutError):
            r = None                               # no ticket, old extension, unreadable: fall back to escalation only
        if r is not None:
            for c in r.get("controls", []):
                same = name and name == re.sub(r"\s+", " ", str(c.get("label", ""))).strip().lower()
                if same and c.get("kind") in ("final_pay", "buy_now"):
                    return "pay"
            if r.get("suspicious") or r.get("ambiguous"):
                if _PAY_WORDS.search(name):
                    return "pay"
            if (not name or _PAY_WORDS.search(name)) and _PAY_URL.search(self.page_url or "") and el is None:
                return "pay"
            if name and _PAY_WORDS.search(name) and not any(
                    name == re.sub(r"\s+", " ", str(c.get("label", ""))).strip().lower() and c.get("kind") == "proceed" for c in r.get("controls", [])):
                return "pay"
            return None
        if _PAY_WORDS.search(name) or (_PAY_URL.search(self.page_url or "") and (el is None or el.get("role") in ("button", "link", "submit"))):
            return "pay"   # the extension could not say (no ticket, older extension) or the element is unknown: be careful
        return None

    def purchase_review(self, a: dict, el: dict | None) -> str:
        """Everything between 'the model wants to press a pay control' and the press: cart read by extension code,
        limits, a card with the exact total, a local yes, a single-use approval bound to the cart hash, a re-read,
        a pay token signed for this browser connection, and only then the click. Any difference after the yes means
        nothing is bought."""
        if self.dry:
            return "would ask you first (this places an order)"
        st = wallet_settings()
        if st is None:
            raise PermissionError("the wallet settings are unavailable, so not buying")
        client = self.d.bridge.sock          # the same browser connection reads the cart, receives the token and clicks
        cart = self.read_cart(client)
        origin, total = cart["origin"], float(cart["total"])
        led = self.d.ledger
        reasons: list[str] = []
        imitates = lookalike_of(origin, self.d.known_origins())
        if imitates:
            self.d.wallet.audit("confirm_yes", outcome="refused", reason="lookalike_site", origin=origin, task=self.task_id)
            emit("shop_state", {"task": self.task_id, "state": "blocked", "origin": origin[:120],
                                "message": f"Look-alike site ({imitates[:60]}): nothing was bought"[:200]})
            raise PermissionError(f"this site imitates {imitates} (a look-alike address), so nothing was bought")
        if total > st.per_order_limit:
            reasons.append(f"over your per-order limit of {st.per_order_limit:g}")
        if self.d.spent_today() + total > st.per_day_limit:
            raise PermissionError(f"this would pass your daily limit of {st.per_day_limit:g}; nothing was bought")
        first = not self.d.ordered_before(origin)
        if first:
            reasons.append("first order from this shop")
        if st.merchant_allowlist and origin not in st.merchant_allowlist:
            reasons.append("this shop is not on your allow-list")
        if cart["addons"]:
            reasons.append("pre-ticked extras: " + ", ".join(cart["addons"][:3]))
        if cart["injection_hidden"] or cart["injection_visible"]:
            reasons.append("the page contains text that tries to instruct an assistant (ignored)")
        h = cart_digest(cart)
        cid = f"p{time.time_ns()}"
        card = {"id": cid, "task": self.task_id, "merchant": str(cart.get("merchant") or origin)[:80], "origin": origin,
                "lines": cart["lines"][:50], "fees": cart["fees"], "discounts": cart["discounts"],
                "total": total, "currency": str(cart.get("currency") or "INR")[:8],
                "address_display": cart["address_display"], "payment_hint": cart["payment_hint"],
                "slot_or_eta": cart["slot_or_eta"], "cart_hash": h, "needs_extra_confirm": bool(reasons),
                "reasons": reasons, "findings": [], "expires_at": round(time.time() + 120, 1), "first_time_merchant": first}
        self.d.wallet.audit("confirm_shown", origin=origin, cart_hash=h, total=total, task=self.task_id)
        if not self.confirm_guarded(cid, "pay", h, card):
            self.d.wallet.audit("confirm_yes", outcome="no", origin=origin, cart_hash=h, task=self.task_id)
            raise PermissionError("you said no; nothing was bought")
        if reasons:
            xid = f"x{time.time_ns()}"
            if not self.confirm_guarded(xid, "confirm_extra", h, {**card, "id": xid, "reasons": reasons}):
                raise PermissionError("you did not confirm the extra check; nothing was bought")
        self.d.wallet.audit("confirm_yes", outcome="yes", origin=origin, cart_hash=h, task=self.task_id)
        self.risk_review(a, el, cart, h)
        tab = self.tab_id
        tok = self.d.pay_approvals.mint(h, origin, tab, None, total)
        fresh = self.read_cart(client)  # whatever the page did while the card was open
        if not self.d.pay_approvals.consume(tok, cart_digest(fresh), fresh["origin"], tab, None):
            self.d.wallet.audit("confirm_yes", outcome="refused", reason="cart_changed", origin=origin, cart_hash=h, task=self.task_id)
            raise PermissionError("the cart changed after you confirmed; nothing was bought")
        ctl = self.ext("shop.find_pay_control", client=client, tab=tab, frame=0)
        if not ctl.get("pay_id") or ctl.get("ambiguous") or ctl.get("suspicious"):
            raise PermissionError("the page has no single clear pay button, so nothing was bought")
        paise = int(fresh["total_paise"])
        token = self.d.bridge.pay_token(client, cart_hash=h, total_paise=paise, origin=origin, tab=tab, frame=0)
        if not token:
            raise PermissionError("the browser connection changed, so nothing was bought")
        self.ext("shop.click_classified", client=client, tab=tab, frame=0, control_id=ctl["pay_id"], pay_token=token, total_paise=paise)
        self.d.wallet.audit("pay_clicked", origin=origin, cart_hash=h, total=total, task=self.task_id)
        try:
            led.record(origin, total)
        except OSError:
            pass
        emit("shop_state", {"task": self.task_id, "state": "pay_pressed", "origin": origin, "total": total,
                            "message": "Pay pressed. Finish any OTP or UPI approval yourself."})
        return f"pay pressed for {total:g}; the user completes OTP or UPI approval; do not press anything else"

    def risk_review(self, a: dict, el: dict | None, cart: dict, h: str) -> None:
        """The risk gate (caps, ledger, price and slot moved) gets what it used to lack: the snapshot of the cart the
        user just approved and a re-read. The user's yes is already given, so its own confirm is a pass-through."""
        rg = optional_module("risk_gate")
        if rg is None:
            return
        names = ", ".join(str(l.get("name", ""))[:40] for l in cart["lines"][:3])
        def snap(c: dict):
            return rg.Snapshot.make(item=names, total=c.get("total"), slot=c.get("slot_or_eta", ""))
        v = rg.shared().before_action(str((el or {}).get("name", "Place order")), confirm=lambda _card: True,
                                      snapshot=lambda: snap(cart), reread=lambda: snap(self.read_cart()))
        if not v.allow:
            raise PermissionError(f"{v.reason or 'the risk check said no'}; nothing was bought")

    def guard_context(self, a: dict, windows: list | None = None) -> dict:
        """What the action guard's rules read and used to be starved of: the tab's top-level URL, and the target
        element's href, form action, input type and autocomplete (the extension reports them in the page state)."""
        el = self.element(a.get("n")) if a.get("do") in ("web_click", "web_type") else None
        el = dict(el or {})
        el.setdefault("href", el.get("href") or "")
        el["form_action"] = el.get("form_action") or el.get("formAction") or ""
        el["type"], el["autocomplete"] = el.get("type") or "", el.get("autocomplete") or ""
        page = self.page or {}
        return {"request": self.text, "url": self.page_url, "element": el,
                "focused_element": next((e for e in page.get("elements", []) if e.get("focused")), None),
                "window": next((w for w in (windows or []) if w.get("focused")), None) or {}, "config": self.d.cfg,
                "allowed": set()}  # a purchase is never 'allowed once': its approval is the cart hash

    def guard_gate(self, a: dict, windows: list | None = None) -> None:
        g = optional_module("action_guard")
        if g is None or not hasattr(g, "evaluate"):
            return
        dec = g.evaluate(a, self.guard_context(a, windows))
        if dec.verdict == "deny":
            raise PermissionError(f"blocked: {dec.why}")
        if dec.verdict == "confirm" and not self.dry:
            if not self.confirm(f"{self.label(a)}\n{str(dec.why)[:200]}"):
                raise PermissionError("you said no")

    def security_gate(self, a: dict, windows: list | None = None) -> None:
        """Checks that run before every action: secrets never typed by the model, pay controls never pressed by
        it, and no blind clicks on a checkout page."""
        do = a.get("do")
        if do == "web_type":
            el = self.element(a.get("n"))
            sel = str(a.get("selector") or "")
            if sensitive_element(el) or _SENS_NAME.search(sel) or re.search(r"password|type=.?password|cc-|card", sel, re.I):
                raise PermissionError("that field holds a secret: use wallet_fill with a saved item, or type it yourself")
        if do in ("click", "key", "type_in") and _PAY_URL.search(self.page_url or "") and self.d.bridge.up:
            if do != "key" or re.search(r"enter|return|space", str(a.get("keys", "")), re.I):
                raise PermissionError("this is a checkout page: use the order flow, Nimbus does not click by position here")

    def ticket_for(self, url: str) -> dict:
        """A navigation ticket (the wallet may fill on this origin) only for a site the user named in their own
        request, or a shop they have ordered from. The model's own detours, redirects and popups get none."""
        u = url if re.match(r"^[a-z]+://", url) else "https://" + url
        origin = origin_of_url(u)
        host = urllib.parse.urlsplit(u).hostname or ""
        if not origin:
            return {}
        bare = re.sub(r"^www\.", "", host)
        named = bare and bare in re.sub(r"https?://(?:www\.)?", "", self.text.lower())
        try:
            known = origin in self.d.known_origins()
        except (TypeError, AttributeError, OSError):
            known = False
        if named or known:
            return {"ticket_origins": [origin], "ticket_ttl_s": 600}
        return {}

    def wallet_list(self, a: dict) -> str:
        hints = self.d.wallet.call("list_hints")
        return "; ".join(f"{h.get('handle')} = {h.get('text')}" for h in hints[:40]) or "the wallet is empty"

    def wallet_fill(self, a: dict) -> str:
        """Ask the wallet to fill one field of the page by handle and role. The model never sees the value: the
        wallet service releases it to the extension through Native Messaging, bound to the page's real origin."""
        if str(getattr(self, "source", "local")) in ("mcp", "api", "model"):
            raise PermissionError("the wallet cannot be used from here")
        handle, role = str(a.get("handle", "")), str(a.get("role", ""))
        w = self.d.wallet
        try:
            from wallet.models import FillRole, Handle
            Handle.parse(handle)
            FillRole(role)
        except Exception:  # noqa: BLE001
            raise ValueError("wallet_fill needs a handle like login:blinkit and a field role like username") from None
        if self.dry:
            return "would fill from the wallet (dry run)"
        tab, frame = getattr(self, "tab_id", None), int(a.get("frame") or 0)
        if not isinstance(tab, int):
            raise RuntimeError("no browser tab to fill")
        for attempt in (0, 1):
            try:
                nonce = w.call("authorize_fill", handle=handle, role=role, tab=tab, frame=frame, task=self.task_id)["nonce"]
                break
            except RuntimeError as e:
                if attempt == 0 and "not_approved" in str(e):
                    host = urllib.parse.urlsplit(self.page_url or "").hostname or "this page"
                    cid = f"a{time.time_ns()}"
                    if not self.local_only() or not self.confirm_guarded(
                            cid, "approve_item", None, {"id": cid, "task": self.task_id, "merchant": host[:80], "origin": origin_of_url(self.page_url),
                                                          "lines": [], "fees": [], "discounts": [], "total": 0, "currency": "",
                                                          "address_display": "", "payment_hint": handle, "slot_or_eta": "",
                                                          "cart_hash": "", "needs_extra_confirm": False,
                                                          "reasons": [f"Nimbus wants to use {handle} on {host}"], "findings": [],
                                                          "expires_at": round(time.time() + 60, 1), "first_time_merchant": False}, 60):
                        raise PermissionError("you did not allow that item") from None
                    w.call("approve_items", task=self.task_id, handles=[handle])
                    continue
                if "locked" in str(e):
                    return "the wallet is locked: ask the user to unlock it (the model cannot)"
                raise
        r = self.d.bridge.call("wallet.fill", nonce=nonce, role=role, frame=frame, tab=tab, timeout=20) or {}
        if r.get("ok") is not True:   # the extension chooses the field itself and refuses on any doubt
            raise RuntimeError(f"fill refused: {str(r.get('reason') or 'the page was not safe to fill')[:60]}")
        return "filled (the value is hidden from you)"

    def shop_order(self, a: dict) -> str:
        text = str(a.get("text") or a.get("intent") or "").strip()[:500]
        if not text:
            raise ValueError("shop_order needs the user's order request in text")
        if self.dry:
            return "would start an order (dry run)"
        return json.dumps(self.d.shop.start(text, f"o{time.time_ns()}", getattr(self, "source", "local")), ensure_ascii=False)[:600]

    def shop_status(self, a: dict) -> str:
        return json.dumps(self.d.shop.status(), ensure_ascii=False)[:600]

    def gate(self, action: "safety_risk.Action", label: str = "") -> "safety_risk.Verdict":
        """The one permission check. Features build an Action; only an extreme one puts up a yes/no card.

        Returns the Verdict. A "no" raises PermissionError. In a dry run an `ask` verdict is returned without asking,
        so the caller can say what it would have asked."""
        if label and not action.label:
            action.label = label
        v = safety_risk.classify(action, self.text, self.cfg)
        if v.level == safety_risk.ASK and not self.dry:
            if not self.confirm(v.reason or action.label or action.target):
                raise PermissionError("you said no")
        elif v.level == safety_risk.UNDO and v.undo:
            self.undos.append(v.undo)
        return v

    def install(self, what: str, mode: str = "") -> str:
        """Install, uninstall or undo through installer.api; it asks through self.gate only for tier C sources."""
        api = installer_api()
        if api is None:
            said = "The installer is not part of this build yet."
        else:
            try:
                if mode == "undo":
                    said = api.undo_last(self.d, self, emit)
                elif mode == "remove":
                    said = api.run_uninstall(self.d, self, what, emit)
                else:
                    said = api.run_install(self.d, self, what, emit)
            except PermissionError:
                raise
            except Exception as e:  # noqa: BLE001
                log_error("install")
                said = f"Couldn't finish that install: {e}"
        emit("say", said)
        self.said = said
        return said

    # ---- labels and pointer targets
    def element(self, n) -> dict | None:
        for e in (self.page or {}).get("elements", []):
            if e["n"] == n:
                return e
        return None

    def ui_elem(self, a: dict):
        """The UI Automation control an action names (by number from this turn's list, else by name), or None."""
        snap = win_uia.current()   # only the list shown this turn, for the window still in front
        if not snap:
            return None
        return snap.get(a.get("n")) or snap.find(a.get("name") or a.get("label") or "")

    def act_ui(self, a: dict) -> str:
        e = self.ui_elem(a)
        if not e:
            return "FAILED: no such control in this turn's list; look at the screenshot and use x,y instead"
        h = self.hands
        typing = a.get("do") == "ui_type"
        mouse = a.get("do") == "ui_click" and (a.get("button", "left") != "left" or int(a.get("count", 1)) > 1)
        if mouse:
            how = "point" if win_uia.alive(e) else "stale"
        else:
            how = win_uia.act(e, "type" if typing else "press", str(a.get("text", "")))
        if how == "stale":   # never click the old coordinates of a control that is gone or has moved
            return "FAILED: that control is gone or moved; look at the new screenshot and use x,y instead"
        if how == "point" or (how == "focused" and typing):
            cx, cy = e.center
            h.move(cx, cy)
            time.sleep(0.06)
            if how == "point":
                self.probe(f"{max(self.screen.x, cx - 160)},{max(self.screen.y, cy - 100)} 320x200")
                h.click(a.get("button", "left"), int(a.get("count", 1)))
            if typing:
                if how == "point":
                    time.sleep(0.1)
                h.keys("ctrl+a")   # replace what is there, as SetValue would
                h.type(str(a.get("text", "")))
        if typing and a.get("enter"):
            h.keys("Return")   # the field has the focus: SetValue is preceded by SetFocus, the others click or focus it
        return "ok" if how != "busy" else "ok (sent; the app is still busy, maybe a dialog opened)"

    def label(self, a: dict) -> str:
        do = a.get("do")
        if do in ("type", "web_type"):
            sens = do == "web_type" and sensitive_element(self.element(a.get("n")))
            return f"Type “{mask_typed(a.get('text', '')) if sens else a.get('text', '')}”" + (" ↵" if a.get("enter") else "")
        if do == "script":
            return f"Run script {a.get('name', '')}"
        if do == "script_new":
            return "Write a script"
        if do in ("move", "hover"):
            return f"Point at {a.get('label', '')}".strip()
        if do == "key":
            return "Press " + "+".join(k.capitalize() if len(k) > 1 else k.upper() for k in a.get("keys", "").split("+"))
        if do == "open":
            return f"Open {a.get('target', '')}"
        if do == "web_go":
            return f"Open {re.sub(r'^https?://(www\\.)?', '', a.get('url', ''))[:60]}"
        if do == "wheel":
            return "Scroll " + ("up" if a.get("notches", 1) < 0 else "down")
        if do in ("scroll", "web_scroll"):
            return "Scroll " + ("up" if (a.get("notches") or a.get("dy") or 1) < 0 else "down")
        if do == "web_click":
            e = self.element(a.get("n"))
            return f"Click {e['name'] if e else '#' + str(a.get('n'))}"
        if do in ("ui_click", "ui_type"):
            u = self.ui_elem(a)
            what = a.get("label") or (u.name if u else "") or f"#{a.get('n')}"
            return f"Type in {what}" if do == "ui_type" else f"Click {what}"
        if do == "volume":
            return "Volume " + ("level" if a.get("get") else f"{a['set']}%" if "set" in a else "mute" if "mute" in a else
                                ("+" if a.get("change", 0) > 0 else "") + f"{a.get('change', 0)}%")
        if do == "media":
            return {"pause": "Pause", "play": "Play", "next": "Next", "previous": "Previous"}.get(a.get("action"), "Play / pause") + \
                (f" {a['hint']}" if a.get("hint") else "")
        if do == "video":
            return {"skip_ad": "Skip ad", "next_chapter": "Next section", "prev_chapter": "Previous section",
                    "chapter": f"Go to section {a.get('value') or ''}".strip(),
                    "track": f"Play {a.get('value') or ''}".strip(), "next": "Next video"}.get(a.get("action"), "Video: " + str(a.get("action")))
        if do == "web_media":
            return "Play / pause"
        if do == "draw":
            return screen_gate.draw_label(a)  # speed-live: never `Draw “”`
        if do == "quiet":
            return "Pause what's playing"
        if do == "clear_drawing":
            return "Clear drawing"
        if do == "draw_edit":
            return "Change drawing"
        if do == "draw_step":
            return "Next step" if a.get("dir", 1) > 0 else "Previous step"
        if do == "note":
            return "Remember for next time"
        if do == "remember":
            return "Learned: " + str(a.get("fact", ""))[:70]
        if do == "run":
            return "Run " + str(a.get("cmd", ""))[:60]
        if do == "install":
            return {"remove": "Uninstall ", "undo": "Undo install "}.get(str(a.get("mode", "")), "Install ") + str(a.get("what", ""))[:60]
        if do == "repo_setup":
            return self.d.setup.label(a)
        if do == "workspace":
            return f"Workspace {a.get('n') or a.get('rel')}"
        if do == "spotify":
            return f"Spotify: {a.get('query', '')}"
        if do == "quick":
            return quick.LABELS.get(a["args"]["do"], a["args"]["do"])
        if do == "vgit":
            return vgit.label(a["args"])
        if do == "premiere":
            return "Premiere: " + re.sub(r"([a-z])([A-Z])", r"\1 \2", str(a.get("fn", ""))).lower()
        if do == "premiere_find":
            return f"Look up Premiere: {a.get('query', '')}"
        if do in ("premiere_cmd", "premiere_skill"):
            return "Premiere: " + str(a.get("name", "")).replace("_", " ")
        if do == "edit_video":
            extra = {"trim": f" {a.get('start', '')}–{a.get('end', '')}", "cut": f" {a.get('start', '')}–{a.get('end', '')}",
                     "target": f" for {a.get('platform', '')}", "reframe": f" to {a.get('aspect', '')}",
                     "cut_words": f": “{a.get('phrase', '')}”"}.get(a.get("op"), "")
            return video.LABELS.get(a.get("op"), "Edit video") + extra + (f" · {os.path.basename(a['file'])}" if a.get("file") else "")
        if do == "premiere_quick":
            return {"marker": "Add a marker", "cut": "Cut all tracks at the playhead", "save": "Save the project",
                    "health": "Check Premiere connection", "navigate": "Move Premiere playhead", "proxy_status": "Check proxy links",
                    "proxy": "Turn proxy playback " + a.get("arg",""), "undo": "Undo", "goto": f"Go to {a.get('arg', '')}"}.get(a.get("what"), "Premiere")
        if do == "open_chat":
            return f"Open “{a.get('name', '')}” in {a.get('app', '')}"
        if do == "discord":
            return f"Discord → {a.get('to', '')}: “{str(a.get('text', ''))[:50]}”"
        if do == "whatsapp":
            return f"WhatsApp → {a.get('to', '')}: “{str(a.get('text', ''))[:50]}”"
        if do == "type_in":
            return f"Type in {a.get('app', '')}: “{str(a.get('text', ''))[:60]}”"
        if do == "close_window":
            return "Close window"
        simple = {"wait": "Wait", "web_back": "Back", "web_tab": "Switch tab", "focus": "Switch to"}
        if do in simple:
            return f"{simple[do]} {a.get('label', '')}".strip()
        base = {"click": "Click", "drag": "Drag", "stroke": "Draw", "web_click_selector": "Click"}.get(do, do or "?")
        if do == "click" and a.get("count", 1) == 2:
            base = "Double-click"
        if do == "click" and a.get("button") == "right":
            base = "Right-click"
        return f"{base} {a.get('label', '')}".strip()

    def point(self, a: dict) -> list | None:
        do = a.get("do")
        try:
            if do in ("click", "scroll", "drag", "move", "hover"):
                return list(self.screen.to_layout(a["x"], a["y"]))
            if do == "stroke" and a.get("points"):
                return list(self.screen.to_layout(*a["points"][0]))
            if do in ("ui_click", "ui_type"):
                u = self.ui_elem(a)
                return list(u.center) if u else None
            if do in ("web_click", "web_type") and self.win and self.page:
                e = self.element(a.get("n"))
                if not e:
                    return None
                # CSS px -> layout points: the window's width over the viewport's CSS width.
                w = self.win
                vw, vh = self.page["viewport"]
                # outerWidth covers the whole window, side panel included; innerWidth only the page, so the
                # window's width over the page's made the pointer drift right whenever a side panel was open.
                side = max(0, (self.page.get("chrome") or [0, 0])[0])
                f = w["lsize"][0] / max(1, vw + side)
                top = w["lat"][1] + w["lsize"][1] - vh * f
                return [round(w["lat"][0] + (e["box"][0] + e["box"][2] / 2) * f),
                        round(top + (e["box"][1] + e["box"][3] / 2) * f)]
        except (KeyError, ValueError, TypeError):
            return None
        return None

    # ---- doing
    def script_action(self, a: dict) -> str:
        """Drop-in scripts (script_commands.py): run one, list them, or have the model write a new one behind a confirm card."""
        do = a.get("do")
        try:
            if do == "script_list":
                said, card = script_commands.list_card()
                emit("card", card)
                emit("say", said)
                self.said = said
                return said
            if do == "script":
                if self.dry:
                    return f"would run script {a.get('name')}"
                r = script_commands.execute(str(a.get("name", "")), a.get("args"), emit, confirm=self.confirm)
                self.said = r
                return "ok: " + r[:2000]

            def ask(prompt: str) -> str:
                brain = self.d.take_answerer(self.d.model)
                try:
                    return str(brain.ask([{"type": "text", "text": json.dumps({"question": prompt})}]).get("answer") or "")
                finally:
                    brain.close()
            emit("status", "Writing the script…")
            made = script_commands.create_from_request(str(a.get("request", "")), ask, self.confirm)
            said = made[1] if made else "Okay, I did not install it"
            emit("say", said)
            self.said = said
            return said
        except PermissionError:
            raise
        except script_commands.ScriptError as e:
            said = str(e)
        except Exception as e:  # noqa: BLE001
            log_error("script")
            said = f"The script did not work: {e}"
        emit("say", said)
        self.said = said
        return "SCRIPT: " + said

    def act(self, a: dict, windows: list[dict]) -> str:
        do = a.get("do")
        h, br = self.hands, self.d.bridge
        name = (self.element(a.get("n")) or {}).get("name", "") if do in ("web_click", "web_type") else ""
        words = " ".join(str(a.get(k, "")) for k in ("label", "text", "keys", "target", "fn")) + " " + name
        if do == "wallet_list":
            return self.wallet_list(a)
        if do == "wallet_fill":
            return self.wallet_fill(a)
        if do == "shop_order":
            return self.shop_order(a)
        if do == "shop_status":
            return self.shop_status(a)
        self.security_gate(a, windows)
        self.guard_gate(a, windows)
        if do == "web_click" and self.d.bridge.up and not self.dry and self.classify_control(a.get("n"), self.element(a.get("n"))) == "pay":
            return self.purchase_review(a, self.element(a.get("n")))
        if do == "web_click_selector" and self.d.bridge.up and re.search(
                r"(?i)pay|place[-_ ]?order|buy[-_ ]?now|confirm[-_ ]?order", str(a.get("selector", ""))):
            raise PermissionError("that selector looks like a pay control: only the order flow presses those")
        if do not in ("install", "wait", "quiet", "note", "remember", "draw", "draw_edit", "draw_step", "clear_drawing"):
            verdict = self.gate(safety_risk.action_from_act(a, words, self.text), self.label(a))
            if verdict.level == safety_risk.ASK:  # only reachable in a dry run: nothing was asked
                return f"would ask you first ({verdict.reason})"
        if do == "install":
            if self.dry:
                return f"would install {a.get('what', '')}"
            return self.install(str(a.get("what", "")), str(a.get("mode", "")))
        rp = review_pause.before(self, a, windows)  # the short hold before a send / post / submit
        if rp is not None and getattr(rp, "note", ""):
            return rp.note  # dry run: say what it would do
        if do in ("draw", "draw_edit", "draw_step", "clear_drawing"):   # drawing v2 (drawing/engine.py)
            return drawing_host.act(self, a)
        if self.dry and do not in ("wait",):
            if do in ("open",):
                return f"would run {open_command(str(a.get('target', '')))}"
            return "ok (dry run)"

        if do in ("move", "hover"):
            lx, ly = self.screen.to_layout(a["x"], a["y"])
            h.move(lx, ly)
            return "ok"
        if do in ("ui_click", "ui_type"):
            return self.act_ui(a)
        if do in ("click", "scroll", "drag"):
            lx, ly = self.screen.to_layout(a["x"], a["y"])
            h.move(lx, ly)
            if do == "click":
                time.sleep(0.06)
                self.probe(f"{max(self.screen.x, lx - 160)},{max(self.screen.y, ly - 100)} 320x200")
                h.click(a.get("button", "left"), int(a.get("count", 1)))
            elif do == "scroll":
                h.scroll(int(a.get("notches", 3)))
            else:
                h.button(True)
                x2, y2 = self.screen.to_layout(a["x2"], a["y2"])
                time.sleep(0.06)
                h.move(x2, y2)
                time.sleep(0.06)
                h.button(False)
            return "ok"
        if do == "workspace":
            if a.get("rel"):
                return desktop.switch_workspace_rel(str(a["rel"]))
            return desktop.switch_workspace(int(a.get("n", 1)))
        if do == "quiet":
            self.paused += quiet_others()
            return "ok"
        if do == "premiere":
            fn, args = str(a.get("fn", "")), a.get("args")
            if fn == "nimbusSyncCopy":
                return "FAILED: Use edit_video premiere_sync and wait for review."
            if fn == "nimbusAttachGenerated":
                return "FAILED: Use edit_video premiere_proxies and wait for the user to approve the batch."
            if fn in ("nimbusGradeCopy", "nimbusGradeFrames"):
                return "FAILED: Use edit_video sequence_grade and wait for the user to approve the preview."
            try:
                r = premiere.call(fn, args if isinstance(args, (dict, list)) else {},
                                  timeout=900 if re.search(r"(?i)export|render|encode", fn) else 60)
            except premiere.PremiereError as e:
                return f"FAILED: {e}"
            return "ok: " + json.dumps(r, ensure_ascii=False, default=str)[:3000]
        if do == "premiere_find":
            q = str(a.get("query", ""))
            skills = [f"skill {k['name']}{json.dumps(k['args'])}: {k['does']}" for k in editing.find_tools(q, 5)]
            hits = skills + premiere.find(q)
            return "\n".join(hits) if hits else "no Premiere function matches those words; try other words"
        if do == "edit_video":
            focus = media_window() or {}
            op = str(a.get("op", ""))
            needs_result = (op == "info" or (op == "transcript" and not a.get("save")) or
                            (a.get("dry_run") and op in ("remove_silence", "remove_retakes")))
            if not needs_result:
                args = {k:v for k,v in a.items() if k not in ("do", "op", "premiere", "ai_review")}
                if op == "grade" and not (args.get("photo") or video.is_photo(args.get("file"))) and premiere_front(focus):
                    args["premiere"] = True
                job = self.d.jobs.submit(op, args, self.text, str(focus.get("title", "")))
                self.queued_media = True
                self.said = job.data["label"] + " queued"
                return "queued in background"
            try:
                r = video.run(str(a.get("op", "")), {k: v for k, v in a.items() if k not in ("do", "op")},
                              progress=lambda t: emit("status", t), stopped=lambda: self.stopped,
                              window_title=str(focus.get("title", "")), text=self.text)
            except video.VideoError as e:
                said = f"Couldn't edit the video: {e}"
                emit("say", said)
                self.said = said
                return ("FAILED: " if "which video" in str(e) else "VIDEO: ") + said
            if r.get("out"):
                folder = os.path.dirname(r["out"])
                text = f"{r['name']} · {video.fmt_time(r['seconds'])} · {r['mb']} MB\n{folder}"
                if r.get("warning"):
                    text += "\n" + r["warning"]
                emit("card", {"type": "info", "icon": "movie", "title": r["what"], "text": text})
                said = f"{r['what']}. Saved as {r['name']}." + (" " + r["warning"] if r.get("warning") else "")
            else:
                said = r.get("what", "Done")
                if r.get("pauses") or r.get("takes"):
                    emit("card", {"type": "info", "icon": "movie", "title": said,
                                  "text": "; ".join(f"{p[0]:.1f}–{p[1]:.1f} s" for p in r.get("pauses", [])[:12])
                                  or "\n".join(f"{t['at']} {t['text']}" for t in r.get("takes", [])[:8])})
            emit("say", said)
            self.said = said
            return "ok: " + json.dumps({k: v for k, v in r.items() if k != "ok"}, ensure_ascii=False)[:6000]
        if do in ("premiere_cmd", "premiere_skill"):
            def go(approved=False):
                ctx = editing.Context(progress=lambda t: emit("status", t), stopped=lambda: self.stopped,
                                      approved=approved, text=self.text)
                if do == "premiere_cmd":
                    cmd = next((c for c in editing.COMMANDS if c.name == a.get("name")), None)
                    if not cmd:
                        raise editing.SkillError(f"no instant command {a.get('name')!r}")
                    return editing.run_command(cmd, dict(a.get("slots") or {}), ctx)
                return editing.run_tool(str(a.get("name", "")), a.get("args") or {}, ctx)
            try:
                try:
                    r = go()
                except editing.NeedsApproval as q:
                    detail = q.summary + ("\n" + "\n".join(q.details[:8]) if q.details else "")
                    try:  # reversible edits just run; only a change Premiere cannot undo, or "ask more" mode, asks
                        self.gate(safety_risk.Action("premiere_edit", target=q.summary,
                                                     permanent=bool(safety_risk.PERMANENT_WORDS.search(detail)), label=detail))
                    except PermissionError as no:
                        raise editing.SkillError("you said no") from no
                    r = go(approved=True)
            except (editing.SkillError, premiere.PremiereError) as e:
                said = f"Couldn't do that in Premiere: {e}"
                emit("say", said)
                self.said = said
                return "PREMIERE: " + said
            if isinstance(r, dict):  # a tool's data for the model; it may carry what to say
                said = str(r.get("say") or "")
                if r.get("card"):
                    emit("card", r["card"])
                if said:
                    emit("say", said)
                    self.said = said
                return "ok: " + json.dumps({k: v for k, v in r.items() if k not in ("card",)}, ensure_ascii=False, default=str)[:6000]
            emit("say", str(r))
            self.said = str(r)
            return str(r)
        if do == "premiere_quick":
            try:
                said = premiere.quick(str(a.get("what", "")), str(a.get("arg", "")))
            except premiere.PremiereError as e:
                said = f"Couldn't do that in Premiere: {e}"
                emit("say", said)
                self.said = said
                return "PREMIERE: " + said
            emit("say", said)
            self.said = said
            return said
        if do == "universal":
            said = actions_menu.voice_run(str(a.get("name", "")), emit, ask=self.d.ask_ai)
            self.said = said
            return said
        if do == "spotify":
            return spotify_play(str(a.get("query", "")), bool(a.get("launch", True)))
        if do == "vgit":
            cfg = load_config()
            ctx = vgit.Ctx(window=desktop.active_window(), confirm=self.confirm, config=cfg.get("vgit") or {},
                           notify=quick.notify,
                           draft=lambda p: vgit.model_draft(p, cfg, claude_command()))
            try:
                said = vgit.run(a["args"], emit, ctx)
            except vgit.VGitError as e:
                said = str(e)
                emit("say", said)
                self.said = said
                return "GIT: " + said
            self.said = said
            return said
        if do == "repo_setup":  # all the work happens in repo_setup; the model only supplies the words
            said = self.d.setup.act(a)
            emit("say", said)
            self.said = said
            return said
        if do == "quick":
            try:
                return quick.run(a["args"], emit)
            except quick.NeedInfo as q:
                self.d.pending = {"question": q.question, "slot": q.slot, "then": q.then, "hint": q.hint,
                                  "until": time.time() + 90}
                head, sep, rest = re.split(r"(?<=[?.])\s", q.question, maxsplit=1)[0], "", ""
                rest = q.question[len(head):].strip()
                emit("card", {"type": "info", "icon": "help", "title": head, "text": rest or "Say or type it"})
                emit("say", q.question)
                self.said = q.question
                return "asked: " + q.question
        if do in ("script", "script_list", "script_new"):
            return self.script_action(a)
        if do == "remember":
            saved = memory.remember(str(a.get("fact", "")), "learned")
            return ("remembered: " + saved) if saved else "not saved: it contains a password, card number or code, and those are never remembered"
        if do == "debug_report":
            path = debug_report(self.d)
            emit("debug", {"path": path})
            return f"saved {path}"
        if do == "open_chat":
            return self.open_chat(str(a.get("app", "")), str(a.get("name", "")))
        if do == "discord":
            return self.discord_message(str(a.get("to", "")), str(a.get("text", "")))
        if do == "whatsapp":
            return self.whatsapp_message(str(a.get("to", "")), str(a.get("text", "")))
        if do == "type_in":
            return self.type_in(str(a.get("app", "")), str(a.get("text", "")), a.get("send", True))
        if do == "run":
            cmd = str(a.get("cmd", "")).strip()
            shell = win_proc.powershell_argv(cmd) if WIN else ["bash", "-lc", cmd]
            p = subprocess.run(shell, capture_output=True, text=True, timeout=20, encoding="utf-8", errors="replace",
                               cwd=HOME, stdin=subprocess.DEVNULL, **win_proc.popen_flags())
            out = (p.stdout + ("\n[stderr] " + p.stderr if p.stderr.strip() else "")).strip()
            if p.returncode != 0:
                return f"FAILED (exit {p.returncode}): {out[:1500] or '(no output)'}"
            return f"exit 0: {out[:1500] or '(no output)'}"
        if do == "wheel":  # scroll the window the user is working in, not whatever is under the mouse
            w = self.scroll_target()
            if w:
                h.move(round(w["at"][0] + w["size"][0] / 2), round(w["at"][1] + w["size"][1] / 2))
                time.sleep(0.04)
            h.scroll(int(a.get("notches", 5)))
            return f"scrolled {w['class'] if w else 'under the pointer'}"
        if do == "close_window":
            desktop.focus_target_window()  # not Nimbus's own bar, which may hold the keyboard
            dispatch("hl.dsp.window.close()")
            return "ok"
        if do == "note":
            save_note(str(a.get("app", "")), str(a.get("text", "")))
            return "noted"
        if do == "stroke":
            pts = [self.screen.to_layout(x, y) for x, y in a.get("points", [])]
            h.stroke(pts, {"left": 0, "right": 1}.get(a.get("button", "left"), 0))
            return f"ok ({len(pts)} points)"
        if do == "type":
            self.probe_window()
            h.type(str(a.get("text", "")))
            return "ok"
        if do == "key":
            desktop.focus_target_window()  # keys meant for the app on screen must not land in Nimbus's own bar
            in_browser = any(w["focused"] and BROWSERS.search(w["app"]) for w in windows)  # ctrl+n is "new file" elsewhere
            if in_browser and {k.strip() for k in str(a.get("keys", "")).lower().split("+")} in NEW_TAB_KEYS and not NEW_TAB_ASKED.search(self.text):
                return "skipped: that opens a new tab or window and none was asked for"
            self.probe_window()
            h.keys(str(a.get("keys", "")))
            return "ok"
        if do == "open":
            target = str(a.get("target", ""))
            cmd = open_command(target)
            if cmd.startswith("xdg-open 'http") and ((br.up and br.has_window) or not NEW_TAB_ASKED.search(self.text)):
                url = re.search(r"'(.+)'", cmd).group(1)
                return self.act({"do": "web_go", "url": url, "new_tab": bool(NEW_TAB_ASKED.search(self.text))}, windows)
            folder = self.folder_target(cmd)
            if folder and self.open_folder_here(folder):
                return f"showed {folder} in the file manager on this workspace"
            if cmd.startswith("gtk-launch"):
                # Already running? Bring its window here (even from a hidden scratchpad) instead of launching again.
                w = self.app_window(target, cmd)
                if w:
                    return self.bring_here(w)
                hypr_exec(cmd)  # a new window opens on the workspace the user is on, which also puts it in front
                for _ in range(40):  # wait for its window, then make sure it is in front
                    time.sleep(0.2)
                    w = self.app_window(target, cmd)
                    if w:
                        self.bring_here(w)
                        return f"opened {w['class']}"
                return f"launched {target}, but no window appeared yet"
            if WIN and cmd.startswith("start"):
                w = find_app_window(target, strict=True)
                if w:
                    desktop.focus_window(w["address"])
                    return f"brought {w['class']} to the front"
            hypr_exec(cmd)
            time.sleep(0.8)
            return f"ok ({cmd})"
        if do == "focus":
            wid = str(a.get("window", ""))
            if not any(w["id"] == wid for w in windows):
                raise ValueError(f"no window {wid}")
            dispatch(f'hl.dsp.focus({{window="address:{wid}"}})')
            self.wait_window(wid)
            return "ok"
        if do == "wait":
            time.sleep(min(300, int(a.get("ms", 300))) / 1000)  # the screen-settle after each turn does the real waiting
            return "ok"
        if do == "volume":
            if a.get("get"):  # speed-live: read it back (no step noise: the answer is the say)
                v = instant_cmds.read_volume()
                if not v:
                    raise RuntimeError("could not read the volume")
                emit("say", instant_cmds.volume_say(v))
                self.said = instant_cmds.volume_say(v)
                return instant_cmds.volume_say(v)
            if WIN:
                if "set" in a:
                    winsys.volume_set(int(a["set"]))
                elif "mute" in a:
                    winsys.volume_mute({"on": True, "off": False}.get(str(a["mute"]).lower()))  # "toggle" or anything else flips it
                else:
                    winsys.volume_change(int(a.get("change", 10)))
                return "ok"
            sink = "@DEFAULT_AUDIO_SINK@"
            if "set" in a:
                run("wpctl", "set-volume", sink, f"{max(0, min(150, int(a['set'])))}%")
            elif "mute" in a:
                run("wpctl", "set-mute", sink, {"on": "1", "off": "0"}.get(str(a["mute"]).lower(), "toggle"))
            else:
                c = int(a.get("change", 10))
                run("wpctl", "set-volume", "-l", "1.0", sink, f"{abs(c)}%{'+' if c > 0 else '-'}")
            return "ok"
        if do == "media":
            act, hint = str(a.get("action", "toggle")), str(a.get("hint", "") or a.get("player", ""))
            return media_control(act, hint, br if br.up else None)

        # ---- browser, by element
        if not do.startswith("web_") and do != "video":
            raise ValueError(f"unknown action {do!r}")
        if do == "web_go" and a.get("new_tab") and not NEW_TAB_ASKED.search(self.text):
            a = {**a, "new_tab": False}  # a model plan asked for a tab the user did not
        if do == "web_go" and br.up and not a.get("new_tab") and not HOME_PAGE_ASKED.search(self.text):
            done = self.reuse_site_tab(str(a.get("url", "")), windows)
            if done:
                return done
        if do == "web_go" and not a.get("new_tab"):
            # Same tab unless the user asked for a new one: the page they are looking at is the one to change.
            return self.go_same_tab(a, windows)
        here = self.browser_window_here() if do == "web_go" and a.get("new_tab") and br.up else None
        if here == "" and br.up and br.has_window:
            # Hyprland: no browser window on this workspace. Do not pull the user over to the one elsewhere:
            # load the page there in the background and say where it is.
            far = browser_window(windows)
            if far:
                br.call("navigate", url=a["url"], newTab=True, focus=False, timeout=15, **self.window_arg(far["id"], windows))
                return f"ok (page is on workspace {far['workspace']})"
        if here == "":
            # No browser anywhere: open one here and load the page in it.
            exe = next((x for x in ("google-chrome-stable", "google-chrome", "chromium", "brave-browser", "brave")
                        if shutil.which(x)), None)
            if exe:
                hypr_exec(f"{exe} --new-window about:blank")
                for _ in range(40):
                    time.sleep(0.1)
                    if self.browser_window_here():
                        break
                time.sleep(0.3)  # the extension hears the new window's focus
                br.call("navigate", url=a["url"], newTab=False, focus=False, timeout=15)
                return "ok"
        if do == "web_go" and a.get("new_tab") and not br.has_window:
            # The extension's Chrome profile has no window: a tab there would open a new window in a profile the user
            # is not using. Let the system open the link in the browser window they used last.
            hypr_exec(open_command(str(a["url"])))
            time.sleep(0.8)
            return "ok"
        if do == "web_go":
            br.call("navigate", url=a["url"], newTab=bool(a.get("new_tab")), focus=False, timeout=15,
                    **self.ticket_for(str(a["url"])), **self.window_arg(here or self.browser_window_here() or None, windows))
            return "ok"
        if do == "web_click":
            r = br.call("click", n=a["n"])
            return f"clicked {r.get('clicked', '')!r}"
        if do == "web_click_selector":
            r = br.call("click_selector", selector=a["selector"], nth=int(a.get("nth") or 1))
            if not r:
                raise RuntimeError(f"nothing on the page matches {a['selector']}")
            return f"clicked {r.get('clicked', '')!r}"
        if do == "web_type":
            br.call("type", n=a.get("n"), selector=a.get("selector"), text=str(a.get("text", "")), enter=bool(a.get("enter")))
            if a.get("selector") and a.get("enter"):
                time.sleep(1.0)  # a single-page site swaps its results in after Enter: let the old ones go
            return "ok"
        if do == "web_scroll":
            br.call("scroll", dy=int(a.get("dy", 700)))
            return "ok"
        if do == "web_back":
            br.call("back")
            return "ok"
        if do == "web_tab":
            br.call("switch_tab", tab=int(a["tab"]))  # the tab changes in place; its window is not raised
            return "ok"
        if do == "web_media":
            r = br.call("media", action=a.get("action", "toggle"))
            return "paused" if r.get("paused") else "playing"
        if do == "video":
            act = str(a.get("action", ""))
            if act == "fullscreen":  # needs a real key press: the page may not go fullscreen by itself
                note = self.raise_browser(windows)
                if note:  # the video is on another workspace: do not send the key to whatever is in front
                    return note
                time.sleep(0.15)
                self.hands.keys("f")
                return "ok"
            for _ in range(12 if act == "track" else 1):  # a playlist's panel shows a moment after the page
                r = br.call("video", action=act, value=a.get("value")) or {"error": "the page did not answer"}
                if not r.get("error"):
                    break
                time.sleep(0.4)
            if r.get("error"):
                raise RuntimeError(r["error"])
            if act in ("next_chapter", "prev_chapter", "chapter"):
                said = f"Section {r['index']} of {r['of']}" + (f": {r['title']}" if r.get("title") else f", at {r['at']}")
                emit("say", said)
                self.said = said
                return said
            if act == "chapters":
                ch = r.get("chapters") or []
                emit("card", {"type": "notes", "title": "Sections", "items": ch[:12]})
                emit("say", f"{len(ch)} sections" if ch else "This video has no sections")
                return "; ".join(ch) or "no sections"
            if act == "speed":
                emit("say", f"Speed {r['speed']}x")
            return json.dumps(r)
        raise ValueError(f"unknown action {do!r}")

    def scroll_target(self) -> dict | None:
        """The window Nimbus last worked in (if that was within a minute), else the active window."""
        clients = {c["address"]: c for c in hypr("clients") if c.get("mapped")}
        last = self.d.last_window
        if last and time.time() - self.d.last_task_end < 60 and last in clients:
            return clients[last]
        try:
            a = hypr("activewindow")
            return clients.get(a.get("address")) or None
        except Exception:  # noqa: BLE001
            return None

    @staticmethod
    def app_window(target: str, cmd: str) -> dict | None:
        """A mapped window that belongs to the app `target` (launched by `cmd`, a gtk-launch line)."""
        stem = re.search(r"gtk-launch '([^']+)'", cmd)
        keys = {target.lower().strip()}
        if stem:
            keys |= {stem.group(1).lower(), stem.group(1).split(".")[-1].lower()}
        keys = {k for k in keys if len(k) >= 3}
        view = hypr_view()
        best, best_rank = None, None
        for c in hypr("clients"):
            if not c.get("mapped"):
                continue
            names = {c.get("class", "").lower(), c.get("initialClass", "").lower()}
            names |= {n.split(".")[-1] for n in names}
            if keys & names or any(k in n for k in keys for n in names if n):
                wid = (c.get("workspace") or {}).get("id")
                # on the workspace the user is on first, then one shown on another monitor, then anywhere else
                tier = 0 if view is None or wid == view[0] else 1 if wid in view[2] else 2
                rank = (tier, c.get("focusHistoryID", 99))
                if best_rank is None or rank < best_rank:
                    best, best_rank = c, rank
        return best

    def follow_monitor(self, turn: int) -> str:
        """With several monitors: if the window in front is now on another monitor (the user moved, or an action
        focused or opened something there), look at that one from now on. Returns a note for the model, or ""."""
        try:
            s = Screen()
        except Exception:  # noqa: BLE001
            return ""
        if s.name == self.screen.name and (s.w, s.h) == (self.screen.w, self.screen.h):
            return ""
        self.screen = self.d.screen = s
        if turn == 0:
            return ""
        return (f"Now showing monitor {s.name}, where the active window is. This screenshot is {s.iw}x{s.ih} px; "
                f"use its coordinates. {s.layout_desc() if s.split else ''}").strip()

    def other_monitors(self) -> list[str]:
        """One line per monitor not in the screenshot, with the windows on it (they can be focused by id)."""
        try:
            if WIN:
                mons = [(*m[:5], "") for m in desktop._win_monitors()]
            else:
                mons = [(m["name"], m["x"], m["y"], round(m["width"] / m["scale"]), round(m["height"] / m["scale"]),
                         m.get("activeWorkspace", {}).get("name", "")) for m in hypr("monitors")]
        except Exception:  # noqa: BLE001
            return []
        if len(mons) < 2:
            return []
        out = []
        try:
            wins = desktop.list_windows()
        except Exception:  # noqa: BLE001
            wins = []
        for name, x, y, w, h, ws in mons:
            if name == self.screen.name:
                continue
            on = [f"{v['class']}: {v['title'][:50]} (id {v['address']})" for v in wins
                  if (not ws or str(v.get("workspace")) == ws)  # Hyprland: only the workspace shown there
                  and x <= v["at"][0] + v["size"][0] // 2 < x + w and y <= v["at"][1] + v["size"][1] // 2 < y + h][:6]
            out.append(f"{name} ({w}x{h}): " + ("; ".join(on) if on else "no windows") +
                       ". Not in the screenshot; focus a window there to see and use it.")
        return out

    def go_same_tab(self, a: dict, windows: list[dict]) -> str:
        """Load a URL in the tab the user already has: never a new tab, a new window or another workspace.
        Order: the browser here; a browser elsewhere (navigated where it is, not focused); no bridge but a focused
        browser (its address bar); only with no browser window at all, let the system open one."""
        br, url = self.d.bridge, str(a["url"])
        bw = browser_window(windows)
        if br.up and br.has_window:
            try:
                st = br.call("state", timeout=2, max=1) or {}  # (page.typed: unsaved text)
            except Exception:  # noqa: BLE001
                st = {}
            if st.get("url") and norm_url(st["url"]) == norm_url(url):
                return "already there"
            near = self.browser_window_here()
            wa = self.window_arg(near or (bw["id"] if bw else None), windows)  # that window's tab, without focusing it
            typed = bool((st.get("page") or {}).get("typed"))  # text typed into this page: leaving would lose it
            br.call("navigate", url=url, newTab=typed, focus=False, timeout=15, **wa)
            if typed:
                return "ok (new tab: the page you are on has text typed into it)"
            if near is None:
                self.raise_browser(windows)
            elif near == "" and bw:
                return f"ok (in the browser on workspace {bw.get('workspace')}, not switched)"
            return "ok"
        if bw and bw["focused"]:  # no bridge, but the browser is what the user is in: use its address bar
            self.hands.keys("ctrl+l")
            self.hands.type(url)
            self.hands.keys("enter")
            return "ok"
        hypr_exec(open_command(url))  # no browser window to reuse
        time.sleep(0.8)
        return "ok"

    def reuse_site_tab(self, url: str, windows: list[dict]) -> str | None:
        """"open youtube" with YouTube already in the window: stay on it (a playing video keeps playing), or switch to
        its tab. Only for a bare site address; a search or a video link still loads where the user is."""
        br = self.d.bridge
        if not url or not bare_site(url):
            return None
        key = site_key(url)
        try:
            st = br.call("state", timeout=4, max=0) or {}
        except Exception:
            return None
        if site_key(str(st.get("url", ""))) == key:
            return f"already on {key}"
        tab = next((t for t in st.get("tabs", []) if site_key(str(t.get("url", ""))) == key), None)
        if not tab:
            return None
        br.call("switch_tab", tab=int(tab["id"]))
        if self.browser_window_here():  # only bring it up if it is on this workspace; never move the user
            self.raise_browser(windows)
        return f"switched to the open {key} tab"

    def raise_browser(self, windows: list[dict], named: bool | None = None) -> str | None:
        """Bring the browser forward, but never move the user. Does nothing unless the browser is on the workspace
        they are on, or they named a browser (or a site, via named=True) as the place to go. Returns a note
        ("page is on workspace N") when the browser is elsewhere and was left alone."""
        windows = windows or self.windows()
        w = browser_window(windows)
        if not w or w["focused"]:
            return None
        if named is None:
            named = bool(BROWSERS.search(self.text or ""))
        cur = next((x["workspace"] for x in windows if x["focused"]), None)
        if not named and cur not in (None, "") and w.get("workspace") not in (None, "") and w["workspace"] != cur:
            return f"page is on workspace {w['workspace']}"
        try:
            dispatch(f'hl.dsp.focus({{window="address:{w["id"]}"}})')
        except RuntimeError:
            pass
        return None

    def window_arg(self, address: str | None, windows: list[dict]) -> dict:
        """The extension's id of the browser window with this Hyprland address ({} when it cannot be told, and the
        extension then uses the window the user was last in)."""
        w = next((x for x in windows if x["id"] == address), None) if address else None
        if not w:
            return {}
        try:
            for ew in self.d.bridge.call("windows", timeout=3) or []:
                if w["title"] and w["title"].startswith((ew.get("title") or "\0")[:40]):
                    return {"windowId": ew["id"]}
        except Exception:  # noqa: BLE001
            pass
        return {}

    def windows(self) -> list[dict]:
        out = []
        for c in hypr("clients"):
            if not c.get("mapped") or c.get("hidden"):
                continue
            bx = self.screen.boxes(*c["at"], *c["size"])
            out.append({"id": c["address"], "app": c["class"], "title": c["title"][:80],
                        "box": bx[0] if bx else None, **({"box2": bx[1]} if len(bx) > 1 else {}),
                        "workspace": c["workspace"]["name"], "focused": c.get("focusHistoryID") == 0,
                        "recent": c.get("focusHistoryID", 99), "lat": c["at"], "lsize": c["size"]})
        return out

    @staticmethod
    def grab(geo: str, factor: int = 4) -> bytes:
        """A small copy of a screen area as raw pixels. Capturing at full size and shrinking here takes ~30 ms;
        grim's own scaling takes ~105."""
        if WIN:
            return desktop.grab_region(geo).reduce(factor).tobytes()
        raw = subprocess.run(["grim", "-g", geo, "-t", "ppm", "-"], capture_output=True).stdout
        try:
            return Image.open(io.BytesIO(raw)).convert("RGB").reduce(factor).tobytes()
        except Exception:  # noqa: BLE001
            return raw

    def probe(self, geo: str) -> None:
        """Remember how a spot looked just before acting on it, to tell later whether the action did anything."""
        try:
            self.probes.append((geo, self.grab(geo)))
        except Exception:  # noqa: BLE001
            pass

    def probe_window(self) -> None:
        try:
            w = hypr("activewindow")
            self.probe(f"{w['at'][0]},{w['at'][1]} {w['size'][0]}x{w['size'][1]}")
        except Exception:  # noqa: BLE001
            pass

    def probes_all_changed(self) -> bool:
        """True when every probed spot looks different now: the clicks and keys visibly did something."""
        if not self.probes:
            return False
        for geo, before in self.probes:
            after = self.grab(geo)
            if len(after) != len(before):
                continue
            n = len(after)
            diff = sum(1 for i in range(64, n, 5) if abs(after[i] - before[i]) > 30)
            if diff <= max(6, n // 5 // 200):  # under ~0.5% changed: nothing happened there
                return False
        return True

    def ensure_app(self, app: str) -> dict | None:
        """The app's window, opened if it is not running, brought to the front and settled."""
        w = find_app_window(app)
        if not w:
            target = {"chatgpt": "https://chatgpt.com"}.get(app.lower(), app)
            self.act({"do": "open", "target": target}, [])
            for _ in range(60):
                time.sleep(0.25)
                w = find_app_window(app)
                if w:
                    break
            if not w:
                return None
            time.sleep(1.5)  # apps finish loading after their window appears
        desktop.focus_window(w["address"])
        self.wait_window(w["address"])
        return w

    def open_chat(self, app: str, name: str) -> str:
        """Jump to a chat / conversation / channel by name with the app's own search (Ctrl+K in Claude, ChatGPT,
        Discord, Slack)."""
        if not self.ensure_app(app):
            return f"FAILED: could not open {app}"
        h = self.hands
        h.keys("ctrl+k")
        time.sleep(0.4)
        h.type(name)
        time.sleep(0.9)  # results filter as you type
        h.keys("enter")
        time.sleep(0.5)
        return "ok"

    def discord_message(self, to: str, text: str) -> str:
        """Send a Discord message with its quick switcher (Ctrl+K): no hunting through the channel list."""
        w = find_app_window("discord")
        if not w:
            hypr_exec(open_command("discord") if WIN else "discord")
            for _ in range(60):
                time.sleep(0.25)
                w = find_app_window("discord")
                if w:
                    break
            if not w:
                return "FAILED: Discord did not open"
            time.sleep(2.5)  # it loads after the window appears
        desktop.focus_window(w["address"])
        self.wait_window(w["address"])
        h = self.hands
        h.keys("ctrl+k")
        time.sleep(0.35)
        h.type(to)
        time.sleep(0.7)  # the switcher searches as you type
        h.keys("enter")
        time.sleep(0.6)
        h.type(text)
        time.sleep(0.1)
        review_pause.keyboard_pause(self, "message", f"Sending to {to}\u2026", w["address"])
        h.keys("enter")
        return "ok (check the screenshot that it went to the right chat)"

    def whatsapp_message(self, to: str, text: str) -> str:
        """Send a WhatsApp message: the desktop app if one is open (ZapZap, WasIstLos...), else WhatsApp Web in the
        browser (its tab, or a new one). Both search chats with Ctrl+Alt+/ and open the first match on Enter."""
        h = self.hands
        w = find_app_window("whatsapp") or find_app_window("zapzap") or find_app_window("wasistlos")
        if w and not re.search(r"chrome|chromium|firefox|brave|edge|vivaldi", w["class"], re.I):
            desktop.focus_window(w["address"])
            self.wait_window(w["address"])
        else:
            br = self.d.bridge
            if not br.up:
                return "FAILED: no WhatsApp app is open and the browser extension is not connected"
            st = br.call("state", timeout=4, max=0)
            tab = next((t for t in st.get("tabs", []) if "whatsapp" in t.get("title", "").lower()
                        or "web.whatsapp.com" in t.get("url", "")), None)
            if tab:
                br.call("switch_tab", tab=int(tab["id"]))
            else:
                br.call("navigate", url="https://web.whatsapp.com", newTab=bool(NEW_TAB_ASKED.search(self.text)), focus=True, timeout=20)
                time.sleep(5)  # WhatsApp Web loads its chats after the page itself
            self.raise_browser(self.windows(), named=True)  # the user asked for WhatsApp
            time.sleep(0.3)
        h.keys("ctrl+alt+slash")
        time.sleep(0.4)
        h.type(to)
        time.sleep(1.0)  # results come in as you type
        h.keys("enter")
        time.sleep(0.7)
        h.type(text)
        time.sleep(0.1)
        review_pause.keyboard_pause(self, "message", f"Sending to {to}\u2026", w["address"] if w else "")
        h.keys("enter")
        return "ok (check the screenshot that it went to the right chat)"

    @staticmethod
    def browser_window_here() -> str | None:
        """The address of a browser window on the active Hyprland workspace ("" if none; None where that cannot be
        told). Read-only: it never toggles a special workspace (a scratchpad like Spotify's), so a lookup leaves the
        screen as it is. Windows of a special workspace are not on the workspace under it."""
        if WIN or not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
            return None
        try:
            ws = active_workspace()
        except (OSError, ValueError, KeyError, StopIteration, subprocess.SubprocessError):
            return None
        here = [w for w in desktop.list_windows()
                if w.get("workspace") == ws and not str(w.get("workspace", "")).startswith("special:")
                and re.search(r"chrom|brave|vivaldi|edge", w.get("class", ""), re.I)]
        return min(here, key=lambda w: w.get("recent", 99))["address"] if here else ""

    @staticmethod
    def reveal_special() -> None:
        """Put away a special workspace shown on top of the focused monitor, for an action that needs the workspace
        under it. Separate from the lookups, which must not change what the user sees."""
        try:
            mon = next(m for m in hypr("monitors") if m.get("focused"))
            sp = (mon.get("specialWorkspace") or {}).get("name", "")
            if sp.startswith("special:"):
                dispatch(f'hl.dsp.workspace.toggle_special("{sp[8:]}")')
                time.sleep(0.15)
        except (OSError, ValueError, KeyError, StopIteration, subprocess.SubprocessError, RuntimeError):
            pass

    def bring_here(self, w: dict) -> str:
        """Put an app's window in front of the user without taking them anywhere: a window on this workspace (or on
        another monitor in view) is just focused; one on a hidden workspace comes to this one first."""
        view = hypr_view()
        ws = w.get("workspace")
        wsid = ws.get("id") if isinstance(ws, dict) else None
        if view and wsid is not None and wsid not in view[2] and wsid >= 0:  # (special workspaces are negative: left alone)
            dispatch(f'hl.dsp.window.move({{workspace="{view[1]}", follow=false, window="address:{w["address"]}"}})')
        dispatch(f'hl.dsp.focus({{window="address:{w["address"]}"}})')
        self.wait_window(w["address"])
        return f"brought {w['class']} to the front"

    @staticmethod
    def folder_target(cmd: str) -> str:
        """The folder an `xdg-open` line points at ("" for links, apps and Windows)."""
        if WIN or not cmd.startswith("xdg-open"):
            return ""
        m = re.match(r'xdg-open "\$\(xdg-user-dir (\w+)\)"$', cmd)
        if m:
            try:
                return subprocess.run(["xdg-user-dir", m.group(1)], capture_output=True, text=True, timeout=3, encoding="utf-8", errors="replace").stdout.strip()
            except (OSError, subprocess.SubprocessError):
                return ""
        m = re.match(r"xdg-open '(/[^']*)'$", cmd)
        return m.group(1) if m and os.path.isdir(m.group(1)) else ""

    def open_folder_here(self, path: str) -> bool:
        """Show a folder in a file manager the user can already see (Ctrl+L, path, Enter); False if none is on this
        workspace, and the caller opens one."""
        view = hypr_view()
        if not view:
            return False
        fm = [w for w in desktop.list_windows() if str(w.get("workspace")) == view[1] and FILE_MANAGERS.search(w.get("class", ""))]
        if not fm:
            return False
        w = min(fm, key=lambda w: w.get("recent", 99))
        desktop.focus_window(w["address"])
        self.wait_window(w["address"])
        h = self.hands
        h.keys("ctrl+l")
        time.sleep(0.15)
        h.type(path)
        h.keys("enter")
        return True

    def save_home(self) -> dict | None:
        """Where the user is (window and workspace), to put them back after working in another app."""
        try:
            addr = hypr("activewindow").get("address") or ""
        except Exception:  # noqa: BLE001
            try:
                addr = (desktop.active_window() or {}).get("address", "")
            except Exception:  # noqa: BLE001
                addr = ""
        view = hypr_view()
        return {"address": addr, "ws": view[1] if view else None, "wsid": view[0] if view else None} if addr or view else None

    def go_home(self, home: dict) -> None:
        view = hypr_view()
        if home.get("ws") is not None and view and view[0] != home["wsid"] and home["wsid"] >= 0:
            dispatch(f'hl.dsp.focus({{workspace="{home["ws"]}"}})')
        if home.get("address"):
            desktop.focus_window(home["address"])

    def type_in(self, app: str, text: str, send=True) -> str:
        """Type into an app's message box: bring its window up, click the box (chat apps keep it at the bottom
        centre), type, send. Checks that the text showed up; if not, the model takes over."""
        w = find_app_window(app)
        if not w:
            return f"FAILED: no open {app} window"
        desktop.focus_window(w["address"])
        self.wait_window(w["address"])
        w = find_app_window(app) or w
        x0, y0 = w["at"]
        ww, wh = w["size"]
        chat = re.search(CHAT_APPS, w["class"] + " " + w["title"], re.I)
        h = self.hands
        if chat:  # chat apps keep their message box at the bottom centre
            lx, ly = round(x0 + ww / 2), round(y0 + wh - 62)
            geo = f"{round(x0 + ww * 0.2)},{ly - 40} {round(ww * 0.6)}x80"
            h.move(lx, ly)
            time.sleep(0.05)
            h.click("left", 1)
            time.sleep(0.12)
        else:  # anything else: type where its cursor already is
            geo = f"{x0},{y0} {ww}x{wh}"
        before = self.grab(geo)
        h.type(text)
        time.sleep(0.15)
        after = self.grab(geo)
        n = len(after)
        changed = len(before) != n or sum(1 for i in range(64, n, 5) if abs(after[i] - before[i]) > 30) > 8
        if not changed:
            return (f"FAILED: typed into {w['class']} but the text did not show up at the bottom: find its message "
                    f"box and type it there (it may already be partly typed)")
        if send:
            review_pause.keyboard_pause(self, "message", f"Sending in {w['class']}\u2026", w["address"])
            h.keys("enter")
        return "ok"

    def wait_window(self, addr: str, cap: float = 1.5) -> None:
        """After focusing a window, wait until it is really in front and has stopped moving (special workspaces
        slide in), so the next click lands on it and not on the animation."""
        end, last = time.time() + cap, None
        while time.time() < end:
            try:
                w = desktop.active_window() or {}
            except Exception:  # noqa: BLE001
                break
            cur = (w.get("address"), tuple(w.get("at", ())), tuple(w.get("size", ())))
            if cur[0] == addr and cur == last:
                if str(w.get("workspace", "")).startswith("special"):
                    time.sleep(0.3)  # the slide-in animation runs after the geometry is final
                return
            last = cur
            time.sleep(0.06)

    def settle(self, cap: float = 2.5) -> None:
        """Wait until the active window stops changing (a page loading, a menu opening), at most cap seconds.
        Only the window is watched: the bar's own animations would otherwise never let it settle."""
        try:
            w = hypr("activewindow")
            geo = f"{w['at'][0]},{w['at'][1]} {w['size'][0]}x{w['size'][1]}"
        except Exception:  # noqa: BLE001
            time.sleep(0.4)
            return

        def tiny() -> bytes:
            return self.grab(geo, 12)

        end = time.time() + cap
        prev, still = tiny(), 0
        while time.time() < end and not self.stopped:
            time.sleep(0.08)
            cur = tiny()
            n = min(len(cur), len(prev))
            diff = sum(1 for i in range(64, n, 7) if abs(cur[i] - prev[i]) > 24) if len(cur) == len(prev) else n
            if diff <= max(3, n // 7 // 300):  # under ~0.3% of the window changed
                still += 1
                if still >= 2:
                    return
            else:
                still = 0
            prev = cur

    def run_actions(self, actions: list[dict], windows: list[dict]) -> list[str]:
        # Messaging work in another app leaves the user where they were, unless they asked to be taken there.
        visit = [a for a in actions if a.get("do") in ("type_in", "open_chat", "discord", "whatsapp")]
        home = self.save_home() if visit and len(visit) == len(actions) and not self.dry and not GO_THERE.search(self.text) else None
        try:
            return self._run_actions(actions, windows)
        finally:
            if home:
                try:
                    self.go_home(home)
                except Exception:  # noqa: BLE001
                    log_error("go_home")

    def _run_actions(self, actions: list[dict], windows: list[dict]) -> list[str]:
        results = []
        last_nav = ""
        for a in actions:
            if self.stopped:
                break
            nav = norm_url(a.get("url") or a.get("target") or "") if a.get("do") in ("web_go", "open") else ""
            if nav and nav == last_nav:  # "open it" after "go to it": one navigation, not two
                continue
            last_nav = nav
            if a.get("do") == "focus" and not self.focus_dirty and any(
                    w["id"] == str(a.get("window", "")) and w.get("focused") for w in windows):
                continue  # already the focused window: switching to it is a no-op the user would just watch
            if a.get("do") in ("focus", "open", "workspace", "close_window", "type_in", "spotify"):
                self.focus_dirty = True
            self.n += 1
            sid = f"s{self.n}"
            pts = self.point(a)
            emit("step", {"id": sid, "label": self.label(a), "icon": ICONS.get(a.get("do"), "bolt"),
                          "points": [pts] if pts else []})
            if pts:
                time.sleep(FLY)
            try:
                r = self.act(a, windows)
                emit("result", {"id": sid, "ok": True})
                results.append(f"{self.label(a)}: {r}")
            except review_pause.ReviewCancelled as e:  # stopped in the review pause: the batch ends, the model is told
                emit("result", {"id": sid, "ok": False, "error": e.user_text})
                results.append(f"{self.label(a)}: {e.model_note()}")
                break
            except PermissionError as e:
                emit("result", {"id": sid, "ok": False, "error": str(e)})
                results.append(f"{self.label(a)}: the user said no")
                break
            except Exception as e:  # noqa: BLE001
                log_error(f"action {a.get('do')}")
                emit("result", {"id": sid, "ok": False, "error": str(e)})
                results.append(f"{self.label(a)}: FAILED {e}")
                break
        return results

    def page_note(self, windows: list[dict]) -> dict | None:
        self.page, self.win, self.url = None, None, ""
        if not self.d.bridge.up:
            return None
        foc = next((w for w in windows if w.get("focused")), None)
        win = visible_browser_window(windows)
        focus_note: dict = {}
        if not win or not foc or foc["id"] != win["id"]:
            # The user is not in a browser: say where they are, so the model uses keyboard_focus and does not act on
            # a page they cannot see.
            focus_note = {"focus": f"focused window: {foc['app'] if foc else 'none'}"}
            try:
                c = hypr("cursorpos")
                focus_note["pointer position"] = f"{c['x']},{c['y']}"
            except Exception:  # noqa: BLE001
                pass
        if not win:
            return focus_note or None
        try:
            st = self.d.bridge.call("state", timeout=4, max=150)
        except Exception as e:  # noqa: BLE001
            return {**focus_note, "browser": f"unreadable ({e})"}
        page = st.get("page") or {}
        self.page, self.win = page, win
        self.url = str(st.get("url") or "")
        self.page_url = self.url  # the guard and the pay checks need the top-level URL
        self.tab_id = next((t.get("id") for t in st.get("tabs", []) if t.get("active")), None)
        els = [page_element_line(e) for e in page.get("elements", [])]
        note = {**focus_note, "browser_window": win["id"], "url": st.get("url"), "title": st.get("title"),
                "tabs": [f"{t['id']}{' (active)' if t['active'] else ''} {t['title']}" for t in st.get("tabs", [])][:15],
                "page_error": page.get("error"),
                "scroll": f"{page.get('scrollY', 0)}/{page.get('height', 0)}",
                "elements": els}
        if focus_note:
            note["browser_state"] = "browser (not focused, on this workspace)"
        if page.get("selection"):
            note["selection"] = _guard_copied(page["selection"])
        if page.get("visible_text"):
            note["visible_text"] = page["visible_text"]
        if page.get("video"):
            note["video"] = page["video"]
        return note

    def go(self, model: str) -> None:
        t0 = time.time()
        if self.answer_pending(t0):
            return
        if where_is.handle(self, t0, emit, lambda: drawing_host.ShotMap.of(self.screen)):  # speed-live: "show me where X is"
            return
        fp = fast_path(self.text, self.d.bridge, time.time() < self.d.overlay_until,
                       self.d.last_app if time.time() - self.d.last_task_end < 600 else "",
                       ctx=screen_ctx(self.d.bridge))
        if not fp and self.d.overlay_until and not re.search(r"\b(?:it|that|there|this|here|them|those)\b", self.text, re.I):
            self.d.draw.clear({})  # a new request that does not point at the highlight: it is done with
            self.d.overlay_until, self.d.overlay = 0.0, []
        if fp:
            say, actions = fp
            if not actions:  # nothing to do: what is on screen already is the answer ("open YouTube" on YouTube)
                emit("say", say)
                self.said = say
                emit("exit", {"ok": True, "ms": round((time.time() - t0) * 1000)})
                return
            if any(x.get("do") in ("spotify", "web_go", "open", "workspace", "open_chat", "type_in") for x in actions):
                screen_gate.silent_clear(self.d)  # speed-live: a highlight belongs to the view it was drawn on; no visible step
            if actions[0].get("do") not in ("quick", "premiere_quick", "edit_video", "premiere_cmd", "install", "script", "script_list", "script_new"):  # these say their own result
                emit("say", say)
            self.said = say
            res = self.run_actions(actions, self.windows())
            if self.stopped:
                emit("exit", {"ok": False, "error": self.why})
            elif any(r.startswith(("PREMIERE: ", "VIDEO: ")) for r in res):  # its own answer; clicking around would not help
                emit("exit", {"ok": False, "error": next(r for r in res if r.startswith(("PREMIERE: ", "VIDEO: "))).split(": ", 1)[1]})
            elif any("FAILED" in r for r in res):
                emit("status", "Asking Claude…")
                self.n = 0
                if self.paused and DEICTIC_REF.search(self.text):  # "pause it / this video" meant what was playing: put it back
                    resume_players(self.paused)
                    self.paused = []
                return self.claude(model, f"{self.text}\n(A quick attempt failed: {'; '.join(res)})", prior=res)
            else:
                emit("exit", {"ok": True, "ms": round((time.time() - t0) * 1000)})
            return
        windows = self.windows()
        context = bool(self.d.bridge.up or any(w["focused"] for w in windows))
        if text_only_question(self.text, context):
            if self.answer(model, t0):
                return
        if vision_answer.describe_only(self.text) and self.describe(model, t0):  # speed-live: "what's on my screen"
            return
        self.claude(model, self.text + (NO_LAUNCH_NOTE if DEICTIC_OPEN.match(self.text.strip().rstrip(".!?").strip()) else ""))

    def answer_pending(self, t0: float) -> bool:
        """The last instant command asked something ("Which city are you in?"): this request may be the answer."""
        p = self.d.pending
        if not p or time.time() > p["until"]:
            self.d.pending = None
            return False
        if looks_like_command(self.text, self.d.bridge):  # a new request instead of an answer
            self.d.pending = None
            return False
        try:
            value = quick.answer_slot(p["slot"], self.text, p.get("hint", ""))
        except ValueError as e:
            if len(self.text.split()) >= 3:  # not a name it knows, and a whole phrase: treat it as a new request
                self.d.pending = None
                return False
            emit("say", f"{e}. {p['question']}")
            emit("exit", {"ok": True, "ms": round((time.time() - t0) * 1000)})
            return True
        self.d.pending = None
        shown = "connected" if value.startswith(("http", "webcal")) else f"is {value}"   # never show secret addresses
        emit("step", {"id": "learn", "label": f"Learned: {memory.SLOT_NAMES.get(p['slot'], p['slot'])} {shown}",
                      "icon": "neurology", "points": []})
        emit("result", {"id": "learn", "ok": True})
        try:
            self.said = quick.run(p["then"], emit)
        except Exception as e:  # noqa: BLE001
            emit("say", f"Saved {value}, but that failed: {e}")
        emit("exit", {"ok": True, "ms": round((time.time() - t0) * 1000)})
        return True

    def answer(self, model: str, t0: float) -> bool:
        """A general question (facts, maths in words, translation, writing): answered with text only, no screenshot.
        Returns False when the model says it needs to see the screen or act, and the normal route takes over."""
        emit("status", "Thinking…")
        note = {"question": self.text, "time": time.strftime("%A %d %B %Y, %H:%M")}
        mem = memory.for_model()
        if mem:
            note["what_you_know_about_the_user"] = mem
        if re.search(r"\b(clipboard|copied|i copied|what i copied)\b", self.text, re.I):
            note["clipboard"] = _guard_copied(quick.clipboard()[:6000])
        recent = [h for h in self.d.history if time.time() - h["at"] < 900][-4:]
        if recent:
            note["recent_conversation"] = [{"user": h["request"], "you": h["said"]} for h in recent]
        brain = self.d.take_answerer(model)
        try:
            r = brain.ask([{"type": "text", "text": model_json(note)}])
        except Exception:  # noqa: BLE001
            log_error("answer")
            return False
        finally:
            brain.close()
        if r.get("remember"):
            memory.remember(str(r["remember"]), "learned")
        if r.get("needs_screen") or not r.get("answer"):
            return False
        self.said = r["answer"]
        emit("card", {"type": "answer", "q": self.text, "text": r["answer"]})
        emit("say", r["answer"])
        emit("exit", {"ok": True, "ms": round((time.time() - t0) * 1000)})
        return True

    def describe(self, model: str, t0: float) -> bool:
        """speed-live: a describe-only request (one look, one short answer) on the light route; False = not done here."""
        return vision_answer.describe(self, model, t0, sys.modules[__name__])

    def claude(self, model: str, text: str, prior: list[str] | None = None) -> None:
        t0 = time.time()
        brain = self.brain = self.d.take_brain(model)
        results: list[str] = []
        verified = False
        try:
            for turn in range(self.d.cfg["max_turns"]):
                if self.stopped:
                    break
                moved = self.follow_monitor(turn)
                t_look = time.time()
                shot_box: list = []   # the screenshot is taken while the windows and the page are read
                want_shot = screen_gate.needs_screen(text, turn, results)  # speed-live: no picture for volume, battery, ...
                if want_shot:
                    emit("screenshot", {})   # hint for the bar's arc animation
                shooter = threading.Thread(target=lambda: shot_box.append(self.screen.shot()), daemon=True)
                if want_shot:
                    shooter.start()
                windows = self.windows()
                self.focus_dirty = False
                cur = hypr("cursorpos")
                kf = next((w for w in windows if w["focused"]), None)
                note: dict = {"keyboard_focus": f"{kf['app']}: {kf['title']}" if kf else "nothing",
                              "windows": [{k: w[k] for k in ("id", "app", "title", "box", "workspace", "focused")}
                                          for w in windows],
                              "pointer": self.screen.to_image(cur["x"], cur["y"])}
                if moved:
                    note["screen_changed"] = moved
                others = self.other_monitors()
                if others:
                    note["other_monitors"] = others
                focused = next((w for w in windows if w["focused"]), None)
                if focused and load_notes(focused["app"]):
                    note["app_notes"] = load_notes(focused["app"])
                if not self.video_seen and VIDEO_WORDS.search(text):
                    note["video_tools"] = {"how": video.GUIDE, "recent_videos": video.recent_media(),
                                           "last_edited": video.state["last"] or None}
                    self.video_seen = True
                if not self.premiere_seen and (
                        premiere_front(focused) or premiere.is_premiere(text)):
                    note["premiere"] = premiere.context()  # once per task: the conversation keeps it
                    note["premiere"]["editing_skills"] = {"how": editing.GUIDE, "skills": editing.find_tools(text)}
                    self.premiere_seen = True
                packs = skillpacks.find(text)
                if packs:
                    note["installed_skills"] = {"how": "Read a skill's SKILL.md and follow it; its scripts are not run for you.",
                                                "skills": packs}
                web = self.page_note(windows)
                win_uia.forget()   # last turn's control numbers must never resolve against this turn
                if web:
                    note["browser"] = web
                elif WIN:  # the page list covers a browser with the extension; otherwise list the window's own controls
                    ui = win_uia.turn_note(lambda x, y: self.screen.to_image(x, y))
                    if ui:
                        note["ui"] = ui
                if isinstance(self.d.draw, drawing_host.DrawEngine) and self.d.draw.open():
                    note["your_drawings"] = self.d.draw.context() + [
                        "(an overlay only you made: edit it with draw_edit, remove it with clear_drawing, never by clicking)"]
                if turn == 0:
                    note["task"] = text
                    if getattr(self, "where_hint", ""):  # speed-live: the local lookup missed; one turn
                        note["hint"] = self.where_hint
                    if SCREENISH.search(text):
                        sel = primary_selection()
                        if sel:
                            note["primary_selection"] = _guard_copied(sel)
                    if prior:  # a quick attempt already acted: the screen shows where it got to
                        note["last_actions"] = prior
                        note["continuing"] = ("You are continuing: the screen now shows the result of these steps; "
                                              "do not redo them. Carry on from what is on screen.")
                    recent = [h for h in self.d.history if time.time() - h["at"] < 900][-6:]
                    if recent:
                        note["recent_conversation"] = [
                            {"user": h["request"], "you": h["said"], "result": h["result"]} for h in recent] + [
                            "(The task may continue one of these: \"then the wallpapers\", \"the second one\", \"do it again\".)"]
                    if DESKTOP_NOTES:
                        note["desktop_notes"] = DESKTOP_NOTES
                    user_scripts = script_commands.catalog()
                    if user_scripts:
                        note["user_scripts"] = user_scripts
                        note["user_scripts_how"] = ('Scripts the user installed. Prefer one over improvising when it fits: '
                                                    '{"do":"script","name":NAME,"args":{ARG:VALUE}}. "asks_user_first" ones show a confirm card.')
                    mem = memory.for_model()
                    if mem:
                        note["what_you_know_about_the_user"] = mem
                    if self.dry:
                        note["mode"] = "dry run: nothing really happens; plan as if each action worked, then finish"
                else:
                    note["last_actions"] = results
                ts = time.time()
                look_ms = round((ts - t_look) * 1000)
                emit("status", "Thinking…")
                results = []
                self.probes = []
                first: list[float] = []

                def on_action(a: dict, windows=windows, results=results, first=first) -> None:
                    if self.queued_media or self.stopped or any("FAILED" in r or "said no" in r for r in results):
                        return  # a step failed: skip the rest of this reply
                    if not first:
                        first.append(time.time())
                        emit("status", "Working…")
                    results.extend(self.run_actions([a], windows))

                content = [{"type": "text", "text": model_json(note)}]
                if want_shot:  # speed-live: a gated turn sends the note alone
                    content.insert(0, {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                                   "data": shooter.join(5) or (shot_box[0] if shot_box else self.screen.shot())}})
                else:
                    note["screen"] = "not attached: this request is about system state, not what is on screen"
                    content[0]["text"] = model_json(note)
                reply = brain.ask(content, on_action)
                emit("think", {"ms": round((time.time() - ts) * 1000), "first_ms": round(((first or [time.time()])[0] - ts) * 1000),
                               "look_ms": look_ms, "brain": type(brain).__name__, "see": reply.get("see", ""),
                               "shot": "taken" if want_shot else "skipped"})
                if self.stopped:
                    break
                if self.queued_media:
                    emit("exit", {"ok": True, "ms": round((time.time() - t0) * 1000)})
                    return
                if reply.get("say"):
                    emit("say", reply["say"])
                    self.said = reply["say"]
                failed = any("FAILED" in r or "said no" in r for r in results)
                # Clicks, typing and drags can silently miss: take one more look before calling it done.
                unsure = any(r.split(": ", 1)[0].startswith(("Click", "Double-click", "Right-click", "Type", "Drag", "Press"))
                             for r in results)
                if reply.get("done") and unsure and not failed and not verified:
                    self.settle()
                    if self.probes_all_changed():  # the screen visibly reacted to every step: trust "done"
                        emit("exit", {"ok": True, "ms": round((time.time() - t0) * 1000)})
                        return
                    verified = True
                    results = results + ["(Check the screenshot: did that really work? If yes, reply done with no "
                                         "actions; if not, try another way.)"]
                    continue
                if reply.get("done") and not failed:
                    emit("exit", {"ok": True, "ms": round((time.time() - t0) * 1000)})
                    return
                if results:
                    self.settle()
            emit("exit", {"ok": False, "error": self.why or f"gave up after {self.d.cfg['max_turns']} turns"})
        except Exception as e:  # noqa: BLE001
            log_error("task")
            emit("exit", {"ok": False, "error": self.why or str(e)})
        finally:
            brain.close()


# ================================================================ always-on: is the user talking to Nimbus?

WAKE = re.compile(r"^\W*(?:(?:hey|ok(?:ay)?|hi|yo)[,!.\s]+)?(?:nimbus|निम्बस|निंबस)\b[\s,.:!?-]*", re.I)
HINT_WORDS = {"nimbus", "claude", "chatgpt", "chat", "gpt", "discord", "spotify"}  # voice/listen.py's hotwords
STOP_WORDS = re.compile(r"^\W*(?:nimbus\W+)?(?:stop|cancel|wait|hold on|never ?mind|ruko|bas)\W*$", re.I)
# Sentences that start like a computer command: no need to ask a model.
# Speech recognition hears app names wrong; fix them where they follow "in", "ask", "tell", "to", "open".
_MISHEARD = [(r"clod|clawed?|claud|cloud|lord|clued|claw", "Claude"), (r"chat ?g ?p ?t|chad gpt|chat gbt|chatty pt", "ChatGPT"),
             (r"this cord|discourd|dis cord", "Discord"), (r"spotty fly|spot if i", "Spotify")]


def fix_names(t: str) -> str:
    t = re.sub(r"\btel\b|\btel(?=-)", "tell", t, flags=re.I)
    t = re.sub(r"(?<=[A-Za-z])-(?=[A-Za-z])", " ", t)  # "Tel-Claude", "Shift-Chrome"
    for wrong, right in _MISHEARD:
        t = re.sub(rf"\b(in|into|ask|tell|to|open|on|message|type in)\s+(?:the\s+)?(?:{wrong})\b", rf"\1 {right}", t, flags=re.I)
        if right != "Claude":
            t = re.sub(rf"\b(?:{wrong})\b", right, t, flags=re.I)
    try:
        t = vocab.snap(t)  # proper nouns the recogniser got nearly right: installed apps, open windows, corrected words
    except Exception:  # noqa: BLE001
        pass
    return t


COMMAND = re.compile(r"^\W*(?:also\s+|and\s+|now\s+|then\s+)?(?:(?:can|could|would|will) you\b|what(?:'s| is) (?:on|this|that)\b|"
                     r"tell (?:me|claude|chatgpt|gpt|it|him|her|them)\b|ask (?:claude|chatgpt|gpt|it)\b|message\b|text\b|dm\b|"
                     r"(?:please\s+)?(?:make|set|change|move|put|hide|show|open|close|launch|start|quit|minimi[sz]e|maximi[sz]e|"
                     r"scroll|click|double.click|type|search|google|find|look up|go (?:to|back|forward)|navigate|play|pause|"
                     r"resume|skip|mute|unmute|volume|turn (?:up|down|on|off)|switch to|show me|take a screenshot|zoom|"
                     r"refresh|reload|draw|write|select|copy|paste|undo|redo|save|download|upload|delete|remove|send|"
                     r"reply|new tab|next tab|full ?screen|stop|shift|bring|take|back to|minimi[sz]e|maximi[sz]e|clear|erase|"
                     r"increase|decrease|lower|raise|enable|disable|install|uninstall|rename|create|add|run|check|"
                     r"read|explain|summari[sz]e|translate|answer|reply|call|join|leave)\b)", re.I)
CALL_APPS = re.compile(r"zoom|meet\.google|google meet|teams|discord|slack.*huddle|whatsapp.*call|skype|webex", re.I)

INTENT_PROMPT = """The microphone of a voice assistant called Nimbus picked up a sentence. The user sits alone at \
their computer most of the time and talks to Nimbus without saying its name. Sometimes they talk to someone in the room \
or on a call, sing along, or a video is playing.
Is this sentence CLEARLY not meant for the assistant? That means: obviously talking to another person ("mom I'm \
coming", "I'll be there by eight"), a reaction or filler ("haha no way", "okay okay"), song lyrics, or lines that sound \
like a video, a stream or a call. Requests, commands and questions of any kind are meant for the assistant, and so \
are short answers or fragments said right after the assistant acted (a number, "the second one", "yes do it"). \
When unsure, answer assistant: being ignored annoys the user much more than an occasional wrong guess.
Answer with one word: other (clearly not for the assistant) or assistant."""


def looks_like_command(text: str, bridge) -> bool:
    """Is this a request of its own ("open YouTube in Chrome"), not the answer to a question Nimbus asked?"""
    t = text.strip()
    if len(t.split()) > 8 or quick.match(t) or COMMAND.match(t) or site_url(t.lower().rstrip(".!?")):
        return True
    try:
        return bool(fast_path(t, bridge))
    except Exception:  # noqa: BLE001
        return False


HEADSET = re.compile(r"headset|headphone|arctis|hyperx|cloud|corsair|razer|astro|jabra|airpods|buds|bluez|"
                     r"logitech[ _]g|g pro|steelseries|sennheiser|epos|plantronics|poly|beyerdynamic", re.I)
_mic: dict = {"t": 0.0, "v": False}


def mic_is_headset() -> bool:
    """Is the default microphone part of a headset (by its name)? Checked at most every 20 s."""
    if time.time() - _mic["t"] < 20:
        return _mic["v"]
    v = False
    if WIN:
        try:
            v = bool(HEADSET.search(winsys.default_mic_name()))
        except Exception:  # noqa: BLE001
            v = False
    else:
        try:
            name = subprocess.run(["pactl", "get-default-source"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=2).stdout.strip()
            info = subprocess.run(["pactl", "list", "sources"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=2).stdout
            block = next((b for b in info.split("\n\n") if f"Name: {name}" in b), "")
            v = bool(HEADSET.search(name + " " + "\n".join(l for l in block.splitlines()
                                                            if re.search(r"Description|form_factor|bus =", l))))
        except Exception:  # noqa: BLE001
            v = False
    _mic.update(t=time.time(), v=v)
    return v


class Presence:
    """What is open and whether something plays, refreshed in the background every 1.5 s, so judging a sentence
    never waits for a window listing or a media-player query (each costs tens of milliseconds)."""

    def __init__(self) -> None:
        self.windows: list[dict] = []
        self.playing = False
        self.headset = False  # the microphone is a headset's: media from the speakers hardly reaches it
        self.running = False

    _track = ""

    def _music(self, was_playing: bool) -> None:
        """Music started, or the next song began: put the music widget in the island (quietly, no card popping up)."""
        try:
            c = quick.now_playing()["card"]
        except Exception:  # noqa: BLE001
            return
        track = f"{c.get('title', '')}|{c.get('artist', '')}"
        if was_playing and track == self._track:
            return
        self._track = track
        c["quiet"] = True
        emit("card", c)

    def start(self, daemon: "Daemon") -> None:
        if self.running:
            return
        self.running = True

        def watch():
            while True:
                try:
                    self.windows = Task(daemon, "", True).windows()
                except Exception:  # noqa: BLE001
                    pass
                try:
                    players = mpris_players()
                    was, self.playing = self.playing, any(p["status"] == "Playing" for p in players)
                    if self.playing:
                        self._music(was)
                except Exception:  # noqa: BLE001
                    pass
                try:
                    self.headset = mic_is_headset()
                except Exception:  # noqa: BLE001
                    pass
                time.sleep(1.5)
        threading.Thread(target=watch, daemon=True).start()


PRESENCE = Presence()


class _NoBridge:
    up = False


class Intent:
    def __init__(self, cfg: dict) -> None:
        self.cfg = cfg.get("intent") or {}
        self.recent: list[str] = []
        self.gate: Brain | None = None
        self.lock = threading.Lock()

    def _ask_http(self, msg: str) -> str:
        import urllib.request
        msg = model_content([{"type": "text", "text": msg}])[0]["text"]
        c = self.cfg
        key = ""
        if c.get("key_file"):
            try:
                key = open(_key_path(c["key_file"]), encoding="utf-8-sig").read().strip()
            except OSError:
                pass
        body = json.dumps({"model": c.get("model", ""), "max_tokens": 3, "temperature": 0,
                           "chat_template_kwargs": {"enable_thinking": False},
                           "messages": [{"role": "system", "content": INTENT_PROMPT},
                                        {"role": "user", "content": msg}]}).encode()
        req = urllib.request.Request(c["url"].rstrip("/") + "/chat/completions", body,
                                     {"Content-Type": "application/json", **({"Authorization": f"Bearer {key}"} if key else {})})
        with urllib.request.urlopen(req, timeout=3) as r:
            return json.load(r)["choices"][0]["message"]["content"]

    def _ask_claude(self, msg: str) -> str:
        with self.lock:
            if not self.gate or not self.gate.alive():
                self.gate = Brain("claude-haiku-5-5", None, system=INTENT_PROMPT + "\nReply as JSON {\"to_nimbus\": true|false}.")
            return json.dumps(self.gate.ask([{"type": "text", "text": msg}]))

    def check(self, text: str, windows: list[dict], since_task: float) -> tuple[bool, str, str]:
        """(addressed, the request without the wake word, why)"""
        t = fix_names(text.strip())
        self.recent = (self.recent + [t])[-4:]
        m = WAKE.match(t)
        if m:
            rest = t[m.end():].strip()
            return bool(rest), rest, "wake word"
        # Something Nimbus can do instantly ("workspace 1", "pause", "next song"): clearly a command.
        try:
            if fast_path(t, _NoBridge()):
                return True, t, "instant command"
        except Exception:  # noqa: BLE001
            pass
        # "..., ask Claude" / "... tell Claude": the words before it are meant for Claude.
        m = re.match(r"^(.+?)[\s,.;:-]+(?:ask|tell|type (?:it )?in(?:to)?|send (?:it )?to)\s+(claude|chatgpt)\W*$", t, re.I)
        if m and len(m.group(1).split()) >= 1:
            return True, f"type in {m.group(2)}: {m.group(1).strip()}", "for " + m.group(2)
        # With music or a video playing, the mic hears singing and dialogue: only the wake word or a short, clear
        # command counts then (no follow-up window, no guessing).
        if PRESENCE.playing and not PRESENCE.headset:  # a headset mic barely hears the speakers: judge normally
            if COMMAND.match(t) and len(t.split()) <= 25:
                return True, t, "command"
            if True:  # the model decides, warned that lyrics are likely
                ok = self.ask(json.dumps({"sentence": t, "said_before": self.recent[:-1], "music_or_video_playing": True,
                                          "seconds_since_nimbus_last_acted": round(since_task) if since_task < 1e8 else None,
                                          "note": "song lyrics and video dialogue are picked up too; only say "
                                                  "assistant when it sounds like the user giving an instruction or a "
                                                  "question to a computer assistant"}))
                return ok, t, "media playing, " + self.how
            return False, t, "media playing"
        if COMMAND.match(t):
            return True, t, "command"
        if since_task < 25:  # a follow-up right after Nimbus did something
            return True, t, "follow-up"
        calls = [w["title"] for w in windows if CALL_APPS.search(w["app"] + " " + w["title"])]
        return self.ask(json.dumps({"sentence": t, "said_before": self.recent[:-1],
                                    "seconds_since_nimbus_last_acted": round(since_task) if since_task < 1e8 else None,
                                    "call_or_chat_apps_open": calls[:3]}, ensure_ascii=False)), t, self.how

    def ask(self, msg: str) -> bool:
        """The model's verdict on one sentence (JSON in msg): is it for the assistant?"""
        try:
            ans = self._ask_http(msg) if self.cfg.get("url") else self._ask_claude(msg)
            self.how = "local model" if self.cfg.get("url") else "claude"
        except Exception:  # noqa: BLE001
            ans, self.how = self._ask_claude(msg), "claude"
        return not re.search(r"\bother\b|false", ans, re.I)


# ================================================================ debug report

SECRET = re.compile(r"(?i)(\b(?:key|secret|token|password|passwd|api[_-]?key|client_secret)\b[\"':= ]+)([^\s\"',}]+)"
                    r"|\b[A-Za-z0-9_\-]{28,}\b")


def redact(text: str) -> str:
    text = SECRET.sub(lambda m: (m.group(1) + "***") if m.group(1) else "***", text)
    if _wallet_events is not None:  # wallet secrets in every encoding, plus card numbers, UPI ids and tokens
        text = _wallet_events.safe_line(text)
    return text


def debug_report(d: "Daemon", screenshot: bool = False) -> str:
    """A zip with what is needed to fix a problem someone else has: system info, the recent log, the config and
    app notes. Secrets (keys, tokens, long random strings) are blanked. Returns its path."""
    import platform
    import shutil
    import zipfile

    def cmd(*a: str) -> str:
        try:
            argv = list(a)
            if WIN and argv:  # claude/node may be .cmd shims, which CreateProcess cannot start by bare name
                exe = shutil.which(argv[0]) or argv[0]
                argv = win_proc.launcher(exe) + argv[1:]
            r = subprocess.run(argv, capture_output=True, text=True, timeout=5, encoding="utf-8", errors="replace",
                               **win_proc.popen_flags())
            return r.stdout.strip()[:300]
        except Exception as e:  # noqa: BLE001
            return f"({e.__class__.__name__})"
    here = os.path.dirname(os.path.abspath(__file__))
    sc = d.screen
    info = {
        "nimbus_commit": cmd("git", "-C", here, "rev-parse", "--short", "HEAD"),
        "os": os_name(), "kernel": platform.release(), "python": platform.python_version(),
        "session": desktop.SESSION, "desktop": os.environ.get("XDG_CURRENT_DESKTOP", ""),
        "session_type": "windows" if WIN else os.environ.get("XDG_SESSION_TYPE", ""),
        "screen": {"w": sc.w, "h": sc.h, "split": sc.split, "image": [sc.iw, sc.ih]},
        "model": d.model, "providers": [p.get("name", p["id"]) for p in providers(d.cfg)],
        "browser_extension_connected": d.bridge.up,
        "versions": {t: cmd(t, "--version") for t in (("claude", "node", "git") if WIN else ("claude", "qs", "grim", "ydotool"))
                     if shutil.which(t)},
        **({"windows_build": platform.version(), "media_api": winsys.media_available()} if WIN else {
            "hyprland": cmd("hyprctl", "version", "-j")[:200] if shutil.which("hyprctl") else None,
            "ydotoold_running": bool(cmd("pgrep", "-x", "ydotoold")),
            "uinput_writable": os.access("/dev/uinput", os.W_OK)}),
        "gpu": cmd(win_models.nvidia_smi(), "--query-gpu=name,driver_version", "--format=csv,noheader") if win_models.nvidia_smi() else None,
        "desktop_notes": DESKTOP_NOTES,
        "windows": [{"class": w["class"], "size": w["size"]} for w in desktop.list_windows()][:20],
    }
    out = os.path.join(HOME, f"nimbus-debug-{time.strftime('%Y%m%d-%H%M%S')}.zip")
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("system.json", redact(json.dumps(info, indent=2, ensure_ascii=False)))
        try:
            lines = []
            for f in (LOG + ".1", LOG):
                if os.path.exists(f):
                    lines += open(f, errors="replace", encoding="utf-8").read().splitlines()
            z.writestr("nimbus.log", redact("\n".join(lines[-4000:])))
        except OSError:
            pass
        try:
            z.writestr("config.json", redact(open(CONFIG, encoding="utf-8").read()))
        except OSError:
            pass
        notes = os.path.join(os.path.dirname(CONFIG), "app-notes")
        if os.path.isdir(notes):
            for f in os.listdir(notes):
                try:
                    z.writestr(f"app-notes/{f}", redact(open(os.path.join(notes, f), errors="replace", encoding="utf-8").read()))
                except OSError:
                    pass
        vl = os.path.join(os.path.dirname(LOG), "nimbus-voice.log")
        if os.path.exists(vl):
            z.writestr("voice.log", redact("\n".join(open(vl, errors="replace", encoding="utf-8").read().splitlines()[-1500:])))
        if not WIN:
            qslog = cmd("sh", "-c", "qs -p " + os.path.join(here, "shell") + " log 2>&1 | tail -200")
            z.writestr("shell.log", redact(qslog))
        if screenshot:
            z.writestr("screen.jpg", base64.b64decode(sc.shot()))
        z.writestr("README.txt", "Nimbus debug report. Secrets were blanked, but the log holds what you asked Nimbus "
                                 "and what it typed: look through nimbus.log before sharing it.\n")
    return out


# ================================================================ the daemon

def _onboarding_snapshot() -> dict | None:
    try:
        return onboarding.snapshot()
    except Exception:  # noqa: BLE001
        log_error("onboarding snapshot")
        return None


class Daemon:
    def emit(self, ev: str, data) -> None:  # the onboarding package's cmd_*.py modules emit through the daemon
        emit(ev, data)

    def __init__(self) -> None:
        self.cfg = load_config()
        self.jobs = media_jobs.Jobs(emit, self.review_grade)
        global REPO_SETUP
        self.setup = REPO_SETUP = repo_setup.Service(
            emit, lambda: {k: v for k, v in self.cfg.items() if k.startswith("repo_setup.")})
        self.screen = Screen()
        self.bridge = Bridge(int(self.cfg["port"]))
        self.task: Task | None = None
        self.tutor = None  # the open 'show me how' walkthrough (tutor.Walkthrough)
        self.spare: Brain | None = None
        self.spare_lock = threading.Lock()
        self.model = self.cfg["model"]
        self.intent = Intent(self.cfg)
        self.last_task_end = 0.0
        self.history: list[dict] = []  # recent requests and what came of them, so follow-ups make sense
        self.armed_until = 0.0    # after a bare "Nimbus", the next thing said is for Nimbus until then
        self.overlay_until = 0.0  # Nimbus's own drawings stay on screen until then
        self.overlay: list[str] = []
        self.overlay_win = ""   # (kept for old callers; drawings now follow and hide with their window: drawing/follow.py)
        self.draw = drawing_host.make(self, emit, hypr, active_window_address)
        self.last_app = ""      # its app (class), for "ask it to ..."
        self.pending: dict | None = None   # a question an instant command asked, waiting for the answer
        self.pending_confirm: dict | None = None  # the permission prompt waiting for a yes or no (gestures read this)
        if camera:  # opens nothing: the camera only opens when the user has turned a feature on and asks for it
            try:
                def camera_emit(ev, data):   # Air draw still speaks the old 'draw' event; the overlay speaks draw2
                    try:
                        from camera import airdraw_v2  # noqa: PLC0415
                        out = airdraw_v2.convert(ev, data, self.draw.monitors())
                    except Exception:  # noqa: BLE001
                        out = [(ev, data)]
                    for e, dd in out:
                        emit(e, dd)
                camera.configure(emit=camera_emit)
                from camera.features import gesture_keys  # noqa: PLC0415
                gesture_keys.set_actions(gesture_keys.daemon_actions(self, emit, media_control, toggle_sink_mute))
                camera_router.boot()
            except Exception:  # noqa: BLE001
                log_error("camera boot")
        self.last_window = ""   # the window the last task ended in (where "scroll down" should go next)
        self.wallet = WalletLink()
        self.pay_approvals = PayApprovals()
        self.ledger = DayLedger(os.path.join(os.path.dirname(CONFIG), "direct-orders.json"))
        self.shop = ShopLink(self)
        self.warm(self.model)
        onboarding.register(self, {
            "config_dir": os.path.dirname(CONFIG), "log": log_line, "log_path": LOG, "signin": open_signin,
            "api_keys": lambda: [k["name"] for k in api_keys(self.cfg) if k["has"]],
            "servers": lambda: len(self.cfg.get("servers", [])) + len(self.cfg.get("providers", []))})
        if WIN:
            win_uia.warm()   # load the UI Automation type library now, not inside the first turn's deadline

    def start_webwatch(self) -> None:
        """Page / price / restock watchers: poll in the background; pages come through the browser extension's hidden
        fetch when it is connected, a model judges whether a page change matters, "this page" is the active tab."""
        import webwatch

        def judge(prompt: str) -> str | None:
            brain = self.take_answerer(self.model)
            try:
                return str(brain.ask([{"type": "text", "text": json.dumps({"question": prompt}, ensure_ascii=False)}]).get("answer") or "")
            finally:
                brain.close()

        def current_url() -> str:
            try:
                return str(self.bridge.call("state", timeout=4, max=1).get("url") or "")
            except Exception:  # noqa: BLE001
                return ""
        webwatch.attach(emit, fetcher=webwatch.extension_fetcher(self.bridge), judge=judge, current_url=current_url)

    def spent_today(self) -> float:
        """Rupees spent in the last day: orders pressed by purchase_review plus the shop flow's placed orders."""
        total = self.ledger.today()
        try:
            from shop.history import OrderHistory
            total += OrderHistory().spent_today() / 100.0
        except Exception:  # noqa: BLE001  (the shop package is optional)
            pass
        return total

    def known_origins(self) -> set:
        """Shops the user has ordered from or listed: what a look-alike is compared against."""
        out = set(self.ledger.origins())
        st = wallet_settings()
        out |= set(getattr(st, "merchant_allowlist", []) or [])
        try:
            from shop.history import OrderHistory
            out |= {r.merchant_origin for r in OrderHistory().all()}
        except Exception:  # noqa: BLE001
            pass
        return out

    def ordered_before(self, origin: str) -> bool:
        if self.ledger.seen(origin):
            return True
        try:
            from shop.history import OrderHistory
            return OrderHistory().has_ordered_from(origin)
        except Exception:  # noqa: BLE001
            return False

    def shop_env(self) -> dict:
        """What the shop package gets from the daemon. No secret is in it, and no way to press Pay: the flow asks
        for a confirmation card through confirm_card and presses only with an approval minted after a local yes."""
        return {"bridge_call": lambda op, **kw: self.bridge.call(op, **kw), "wallet": self.wallet, "emit": emit,
                "approvals": self.pay_approvals, "ledger": self.ledger, "settings": wallet_settings,
                "answer_allowed": answer_allowed, "cart_digest": cart_digest, "origin_of_url": origin_of_url,
                "mint_pay_token": lambda **kw: self.bridge.pay_token(self.bridge.sock, **kw),
                "task": lambda: self.task}

    def wallet_cmd(self, o: dict) -> None:
        """wallet.* from the bar. Thin: every call goes to the wallet service, which does the work and the audit."""
        cmd, src = str(o.get("cmd")), str(o.get("source") or "local")
        if remote_blocked(cmd, src):
            self.wallet.audit("confirm_yes", outcome="refused", reason="remote_blocked")
            emit("wallet", {"cmd": cmd, "ok": False, "error": "not allowed from here"})
            return
        w, name = self.wallet, cmd.split(".", 1)[1]
        pw = None
        try:
            if name == "unlock":
                from wallet.backends.base import SecretBuf
                pw = SecretBuf(str(o.pop("password", "") or ""), "master")  # registered with the redactor at once
                r = w.call("unlock", _as="ui", password=pw.expose_str(), mode=str(o.get("mode") or "password"))
            elif name == "create":
                from wallet.backends.base import SecretBuf
                pw = SecretBuf(str(o.pop("password", "") or ""), "master")
                r = w.call("create_vault", _as="ui", password=pw.expose_str())
            elif name == "lock":
                self.pay_approvals.revoke_all()
                r = w.call("lock")
            elif name == "forget_all":
                r = w.call("forget_all", _as="ui", confirm=str(o.get("confirm", "")))
                self.pay_approvals.revoke_all()
                self.bridge.forget_pairing()  # the extension must pair again
            elif name == "put":
                fields = o.pop("fields", {})
                r = w.call("put_item", _as="ui", handle=str(o.get("handle", "")), fields=fields, origins=o.get("origins"),
                           payment_iframe_origins=o.get("payment_iframe_origins"), label=str(o.get("label", "")))
            elif name == "delete":
                r = w.call("delete_item", _as="ui", handle=str(o.get("handle", "")))
            elif name == "settings":
                r = w.call("set_settings", _as="ui", **(o.get("changes") or {}))
            elif name == "hints":
                r = w.call("list_hints")
            elif name == "audit":
                r = w.call("audit_tail", n=int(o.get("n") or 50))
            elif name == "status":
                r = w.call("status")
            else:
                raise RuntimeError("unknown wallet command")
            emit("wallet", {"cmd": cmd, "ok": True, "result": r})
        except RuntimeError as e:
            emit("wallet", {"cmd": cmd, "ok": False, "error": str(e)})
        finally:
            if pw is not None:
                pw.wipe()

    def shop_cmd(self, o: dict) -> None:
        """shop.* from the bar (or the phone, for order and status only). Pay is not a command: it exists only
        inside purchase_review and the shop flow, after a local yes bound to the cart hash."""
        cmd, src, t = str(o.get("cmd")), str(o.get("source") or "local"), self.task
        if remote_blocked(cmd, src):
            self.wallet.audit("confirm_yes", outcome="refused", reason="remote_blocked")
            emit("shop", {"cmd": cmd, "ok": False, "error": "not allowed from here"})
            return
        try:
            if cmd == "shop.order":
                r = self.shop.start(str(o.get("text", ""))[:500], f"o{time.time_ns()}", src)
            elif cmd == "shop.status":
                r = self.shop.status(o.get("task"))
            elif cmd == "shop.cancel":
                r = self.shop.cancel(o.get("task"))
                self.pay_approvals.revoke_all()
            elif cmd == "shop.confirm":
                cid, ok = str(o.get("id", "")), o.get("ok") is True
                action = str(o.get("action") or ("pay" if ok else "deny"))
                if t is not None and cid in t.guarded:
                    t.answer_confirm(cid, ok, src, o.get("cart_hash"))
                    r = {"answered": True}
                else:
                    st = wallet_settings()
                    if ok and not answer_allowed(action, src, bool(getattr(st, "remote_pay_yes", False))):
                        self.wallet.audit("confirm_yes", outcome="refused", reason="bad_answer_source")
                        raise RuntimeError("that answer must come from this computer")
                    r = self.shop.answer(cid, action if ok else "deny", o.get("cart_hash"), src, o.get("acknowledged"))
            elif cmd == "shop.cvv":  # the bar's secure field: straight to the flow's secret sink, then wiped
                from wallet.backends.base import SecretBuf
                buf = SecretBuf(str(o.pop("value", "") or ""), "cvv")
                r = self.shop.provide_cvv(o.get("task"), buf)
                buf.wipe()
            else:
                raise RuntimeError("unknown shop command")
            emit("shop", {"cmd": cmd, "ok": True, "result": r})
        except RuntimeError as e:
            emit("shop", {"cmd": cmd, "ok": False, "error": str(e)})

    def premiere_setup(self) -> None:
        """Premiere Pro installed: put the Nimbus panel in it (like the browser extension, but no clicks needed), then
        tell the checklist once the panel answers. Premiere reads new panels when it starts."""
        if not premiere.app_path():
            return
        try:
            r = premiere.install()
        except Exception as e:  # noqa: BLE001
            r = f"failed: {e}"
        setup_checks.panel_result = r
        log_line(json.dumps({"ev": "premiere_install", "data": r}))
        if r == "installed" and premiere.premiere_running():
            emit("say", "Premiere Pro is set up for Nimbus: restart Premiere once to use it.")
        emit("setup", setup_state(self.cfg, self.bridge.up))
        was = None
        while True:  # Premiere opened or closed: refresh the checklist
            up = premiere.ping()
            if up != was:
                if was is not None:
                    emit("setup", setup_state(self.cfg, self.bridge.up))
                was = up
            time.sleep(20)

    def warm(self, model: str) -> None:
        def go():
            b = make_brain(self.cfg, model, self.screen)
            if isinstance(b, (ApiBrain, CliBrain, AcpBrain)):  # an HTTP call, a CLI per turn, or ACP (warms itself)
                with self.spare_lock:
                    old, self.spare = self.spare, b
                if old:
                    old.close()
                return
            try:  # one tiny turn: loads the model and caches the system prompt, so the real first turn is quick
                b.ask([{"type": "text", "text": '{"warmup": true, "task": "nothing yet: answer {\\"see\\":\\"ready\\",\\"actions\\":[],\\"done\\":true}"}'}])
            except Exception:  # noqa: BLE001
                pass
            b.ready.set()
            with self.spare_lock:
                old, self.spare = self.spare, b
            if old:
                old.close()
        threading.Thread(target=go, daemon=True).start()

    def take_answerer(self, model: str):
        """A brain for quick text answers (its own system prompt); a warm one is kept ready like the task brain."""
        with self.spare_lock:
            b, self.spare_answer = getattr(self, "spare_answer", None), None
        if not b or b.model != model or not b.alive():
            if b:
                b.close()
            b = make_brain(self.cfg, model, None, ANSWER_PROMPT)
        threading.Thread(target=self._warm_answerer, args=(model,), daemon=True).start()
        return b

    def _warm_answerer(self, model: str) -> None:
        b = make_brain(self.cfg, model, None, ANSWER_PROMPT)
        if isinstance(b, Brain):
            try:
                b.ask([{"type": "text", "text": '{"question": "warmup: reply {\\"answer\\": \\"ok\\"}"}'}])
            except Exception:  # noqa: BLE001
                pass
        with self.spare_lock:
            old, self.spare_answer = getattr(self, "spare_answer", None), b
        if old:
            old.close()

    def take_brain(self, model: str) -> Brain:
        with self.spare_lock:
            b, self.spare = self.spare, None
        if not b or b.model != model or not b.alive():
            if b:
                b.close()
            b = make_brain(self.cfg, model, self.screen)
        self.warm(model)  # the next task's
        return b

    def setup_browser(self, o: dict) -> dict | None:
        """'Install your browser extension': open the browser's extensions page and let Nimbus do the clicks itself
        (Developer mode, Load unpacked, its own folder). Returns the task to run, or None when nothing is left to do."""
        if self.bridge.up:
            emit("say", "The browser extension is already connected.")
            emit("exit", {"ok": True, "ms": 0})
            return None
        folder = os.path.join(os.path.dirname(os.path.abspath(__file__)), "extension")
        exe = browser_exe()
        if not exe:
            emit("exit", {"ok": False, "error": "No Chrome, Edge or Chromium found. Install Chrome, then ask again."})
            return None
        page = "edge://extensions" if "edge" in os.path.basename(exe).lower() else "chrome://extensions"
        dev_hint = "If the 'Developer mode' switch (top right) is off, turn it on."
        if WIN:
            import win_browser_ext
            b = win_browser_ext.pick()
            if b:
                page, dev_hint = b["page"], win_browser_ext.picker_hint(b)
        try:
            subprocess.Popen([exe, "--new-window", page], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=win_proc.NO_WINDOW if WIN else 0)
        except OSError as e:
            emit("exit", {"ok": False, "error": f"Could not open the browser: {e}"})
            return None
        try:  # the path on the clipboard too, in case the user finishes by hand
            if WIN:
                import winsys
                winsys.clipboard_set(folder)
            else:
                subprocess.run(["wl-copy", folder], timeout=3)
        except Exception:  # noqa: BLE001
            pass
        time.sleep(2.5)  # let the page open
        picker = ("In the Select Folder dialog, click the Folder box at the bottom, type the folder path, press Enter "
                  "and then click Select Folder." if WIN else
                  "In the folder dialog press Ctrl+L, type the folder path, press Enter, then confirm the folder "
                  "(the Select / Open button).")
        text = (f"Install your own browser extension. The {page} page has just been opened in a new browser window. "
                f"1) {dev_hint} "
                "2) Click 'Load unpacked'. "
                f"3) {picker} The folder path is: {folder} "
                "4) If the browser asks to confirm, accept. You are done when a 'Nimbus' card shows on the page. "
                "Do nothing else.")
        emit("status", "Installing the browser extension…")

        def watch():  # tell the user the moment the extension connects
            for _ in range(240):
                if self.bridge.up:
                    emit("say", "Browser extension connected. Web pages are now faster and more exact.")
                    return
                time.sleep(0.5)
        threading.Thread(target=watch, daemon=True).start()
        return {**o, "text": text}

    def review_grade(self, before, after, stats, output, request):
        import color_grade
        brain = make_brain(self.cfg, self.model, None, color_grade.GUIDE)
        try:
            content = [{"type":"image","source":{"type":"base64","media_type":"image/png",
                        "data":base64.b64encode(p.read_bytes()).decode()}} for p in (before, after)]
            content.append({"type":"text","text":json.dumps(dict(request=request, before=stats, after=output))})
            return brain.ask(content) or {}
        finally:
            brain.close()

    def start(self, o: dict) -> None:
        if tutor.route(self, o, emit, Task):  # 'show me how to...' or next/back/repeat/do it for me/stop
            return

        if camera_router:  # camera off / status / consent / camera features: before any model, even while busy
            try:
                if camera_router.route(str(o.get("text", "")), done=lambda ok: emit("exit", {"ok": ok, "ms": 0})):
                    return
            except Exception:  # noqa: BLE001
                log_error("camera route")
        phrase = str(o.get("text","")).lower().strip(" .!")
        export = phrase in ("export grade as lut","export grade as a cube","export grade as cube")
        if o.get("mode") != "dry-run" and (export or phrase in ("go","render it","render grade")):
            if self.jobs.approve_only("export" if export else "render"):
                emit("exit", {"ok": True, "ms": 0})
                return
            if self.jobs.waiting():
                emit("say", "Choose an action on the preview you want.")
                emit("exit", {"ok": True, "ms": 0})
                return
        if self.task and getattr(self.task, "open_cid", "") and o.get("mode") != "dry-run":
            yn = re.match(r"^(yes|yeah|yep|confirm|do it|go ahead|commit it|push it|merge it|ok(?:ay)?)$|^(no|nope|cancel|don'?t|never mind)$", phrase)
            if yn:  # "yes" / "no" said while a confirm card waits
                self.task.answer(self.task.open_cid, bool(yn.group(1)))
                emit("exit", {"ok": True, "ms": 0})
                return
        if self.task and not self.task.stopped and getattr(self.task, "_running", False):
            if self.task.hear(str(o.get("text", "")), typed=True):  # "wait" / "send now" typed while a review pause is up
                emit("exit", {"ok": True, "ms": 0})
                return
            emit("exit", {"ok": False, "error": "already busy"})
            return
        if wants_own_extension(str(o.get("text", ""))) and o.get("mode") != "dry-run":
            o = self.setup_browser(o)
            if o is None:
                return
        try:
            self.screen = Screen()  # monitors may have changed
        except Exception:  # noqa: BLE001
            pass
        model = o.get("model") or self.model
        if model != self.model:
            self.model = model
        picked = safety_settings.normalize(o.get("ask_before"))
        if picked and picked != safety_settings.get_mode(self.cfg):  # the settings selector changed: keep it
            try:
                safety_settings.set_mode(self.cfg, picked, save_config_value)
            except OSError:
                log_error("save ask_before")
        t = Task(self, str(o.get("text", "")), o.get("mode") == "dry-run", o.get("ask_deletes") is True and not picked, picked)
        t.source = str(o.get("source") or "local")  # phone and MCP tasks cannot use the wallet or answer pay cards
        t._running = True
        self.task = t

        def go():
            listen_cmd("task running")
            try:
                t.go(model)
            finally:
                listen_cmd("task idle")
                self.history = (self.history + [{"at": time.time(), "request": t.text, "said": t.said,
                                                 "result": t.why or ("done" if not t.stopped else "stopped")}])[-12:]
                t._running = False
                t.hands.release()
                self.last_task_end = time.time()
                try:
                    aw = desktop.active_window() or {}
                    self.last_window = aw.get("address", "") or self.last_window
                    self.last_app = aw.get("class", "") or self.last_app
                except Exception:  # noqa: BLE001
                    pass
        threading.Thread(target=go, daemon=True).start()

    def listener_command(self, o: dict, request: str) -> bool:
        """Spoken commands about the listener: stop listening for N minutes, why did you ignore that, listen to me
        only. True when `request` was one (and was handled)."""
        c = listen_commands.parse(request)
        if not c:
            return False
        cmd = c["cmd"]
        if cmd == "mute":
            listen_cmd(f"mute {c['secs']:.0f}")
        elif cmd == "unmute":
            listen_cmd("unmute")
        elif cmd == "why":
            listen_cmd(f"why {c.get('n', 1)}")     # the listener answers with a `why` line the bar shows
        elif cmd == "listen_only":
            listen_cmd("listen_only on" if c.get("on") else "listen_only off")
        if c.get("say"):
            emit("say", c["say"])
        emit("heard", {"text": str(o.get("text", "")), "addressed": True, "running": False, "request": request,
                       "how": "listener command", "ms": 0, "listener": cmd})
        return True

    def heard(self, o: dict) -> None:
        """Always-on listening: run what was said if it was said to Nimbus. The listener (voice/listen.py) has
        already weighed the audio (TV, own voice, other people, speaker, follow-up window): o["pre"] means it is
        sure this was for Nimbus; o["maybe"] means it is not, and the text check below decides."""
        text = str(o.get("text", "")).strip()
        t = self.task
        running = bool(t and getattr(t, "_running", False))
        if not running and self.jobs.waiting() and text.lower().strip(" .!") in ("go","render it","render grade"):
            emit("heard", {"text": text, "addressed": True, "running": running, "request": text,
                           "how": "grade approval", "ms": 0})
            return
        if running and t.hear(text):  # a review pause is up: "wait" cancels it, "send now" / "haan" skips the rest
            emit("heard", {"text": text, "addressed": True, "running": running, "request": text,
                           "how": "review pause", "ms": 0})
            return
        if STOP_WORDS.match(text) and quick.cancel_power():
            emit("say", "Cancelled")
            return
        if running and STOP_WORDS.match(text):
            t.stop("you said stop")
            return
        if o.get("barge") and STOP_WORDS.match(text):  # an interruption of Nimbus's own speech: nothing else to do
            emit("say", "Okay")
            return
        if self.tutor and self.tutor.active and tutor.match_command(text):  # a walkthrough is open: this steers it
            emit("heard", {"text": text, "addressed": True, "running": running, "request": text,
                           "how": "walkthrough", "ms": 0})
            return
        # Whisper sometimes "hears" its own hint words in silence ("Nimbus Claude ChatGPT Discord Spotify")
        words = re.findall(r"[a-z]+", text.lower())
        if words and len(words) >= 2 and (all(w in HINT_WORDS for w in words) or vocab.is_hint_echo(text)):
            return
        t0 = time.time()
        PRESENCE.start(self)
        windows = PRESENCE.windows
        since = time.time() - self.last_task_end if self.last_task_end else 1e9
        sure = o.get("pre") is True and not o.get("maybe")
        if o.get("verdict") == "wake_only" or (sure and not re.sub(r"^\W*(?:(?:hey|ok(?:ay)?|hi|yo)[,!.\s]+)?nimbus\W*", "", text, flags=re.I).strip()):
            yes, request, how = True, "", "wake word"
        elif sure:  # the listener's own decision (wake word, open follow-up window, speaker match...)
            yes, request, how = True, WAKE.sub("", text) or text, "listener"
        elif time.time() < self.armed_until:  # they said just "Nimbus" a moment ago: this is the request
            yes, request, how = True, text, "after wake word"
        elif self.pending and time.time() < self.pending["until"] and len(text.split()) <= 8 \
                and not looks_like_command(text, self.bridge):
            yes, request, how = True, re.sub(r"^\W*nimbus\W*", "", text, flags=re.I), "answer"
        else:
            yes, request, how = self.intent.check(text, windows, since)
        self.armed_until = 0.0
        if yes and request and self.listener_command(o, request):
            return
        if how == "wake word" and not request:  # "Nimbus" alone: listen for what comes next
            self.armed_until = time.time() + 10
            how = "wake"
        emit("heard", {"text": text, "addressed": yes, "running": running, "request": request,
                       "how": how, "ms": round((time.time() - t0) * 1000)})

    def _checkout_tab(self, o: dict):
        """The tab the run drives: the one the command names, else the browser's active tab (the wallet nonce is bound to it)."""
        t = o.get("tab_id", o.get("tab"))
        if isinstance(t, (int, str)) and str(t).isdigit():
            return int(t)
        try:
            st = self.bridge.call("state", timeout=10)
            return next((x.get("id") for x in (st.get("tabs") or []) if x.get("active")), None)
        except Exception:  # noqa: BLE001
            return None

    def _checkout_wallet(self, o: dict):
        """The wallet side of one checkout run: fill nonces from the wallet service, pay tokens from the connected browser. The handles
        the user named in their own command are approved for this run (local sources only); the page and the model cannot add any."""
        from checkout.wallet_service_adapter import build_real_bridge
        local = str(o.get("source") or "local") in LOCAL_SOURCES
        handles = [h for h in (o.get("handles") or []) if isinstance(h, str)][:20] if local else []
        return build_real_bridge(self.wallet, self.bridge, f"checkout-{time.time_ns()}", tab=o.get("tab_id"), handles=handles)

    def _checkout(self, o: dict) -> None:
        """checkout.* ops. Nothing here returns a secret or can click a pay button on its own: the only road to Pay is
        `checkout.confirm`, which needs the yes of the person at this computer on the card the run showed."""
        try:
            if o.get("cmd") == "checkout.confirm":
                return self._checkout_confirm(o)
            if getattr(self, "_checkout_sink", None) is None:
                from checkout.metrics import JsonlMetricsSink
                self._checkout_sink = JsonlMetricsSink(os.path.join(os.path.dirname(LOG), "checkout-metrics.jsonl"))
            from checkout.engine import CheckoutOps
            if o.get("cmd") == "checkout.start":
                tab = self._checkout_tab(o)
                o = {**o, "tab_id": tab, "tab": "" if tab is None else str(tab)}
            CheckoutOps(self.bridge, self._checkout_emit, wallet_factory=lambda: self._checkout_wallet(o), metrics=self._checkout_sink,
                        log=log_line).handle(o)
        except Exception:  # noqa: BLE001
            log_error("checkout")
            emit("checkout", {"ok": False, "error": "checkout_unavailable"})

    def _checkout_emit(self, ev: str, data) -> None:
        """Events of the checkout engine. A confirmation card also goes out as the shop's `confirm_card` event, so the one card UI shows
        both, and the answer comes back as {"cmd":"confirm","id":<card id>} (see the dispatcher) and ends in _checkout_confirm."""
        emit(ev, data)
        try:
            c = data.get("card") if ev == "checkout" and isinstance(data, dict) and data.get("kind") == "stop_confirm" else None
            if not isinstance(c, dict) or not c.get("card_id") or c.get("blocked"):
                return
            cid = str(c["card_id"])
            cards = self.__dict__.setdefault("_checkout_cards", {})
            cards[cid] = str(data.get("run_id", ""))
            while len(cards) > 20:
                cards.pop(next(iter(cards)))
            texts = [f"{x}" for x in list(c.get("lines") or [])[:12]] + [f"Fee: {x}" for x in list(c.get("fees") or [])[:6]]
            warn = [f"{x}" for x in list(c.get("warnings") or [])[:6]] + [f"Needs your OK: {x}" for x in list(c.get("extra_confirms") or [])[:4]]
            try:
                total = float(c.get("total") or 0)
            except (TypeError, ValueError):
                total = 0
            emit("confirm_card", {"id": cid, "task": str(data.get("run_id", ""))[:64], "merchant": str(c.get("host", ""))[:80],
                                  "origin": str(c.get("origin", ""))[:120], "lines": [], "fees": [], "discounts": [], "total": total,
                                  "currency": str(c.get("currency", ""))[:8], "address_display": "", "payment_hint": "",
                                  "slot_or_eta": "", "cart_hash": cid, "needs_extra_confirm": bool(c.get("extra_confirms")),
                                  "reasons": [t[:200] for t in texts + warn][:12], "findings": [], "expires_at": round(time.time() + 300, 1),
                                  "first_time_merchant": False})
        except Exception:  # noqa: BLE001  (a card that cannot be shown is never answered, so nothing is paid)
            log_error("checkout card")

    def _checkout_confirm(self, o: dict) -> None:
        """The user's answer on a checkout confirmation card: {"cmd":"checkout.confirm","run_id","card_id","ok":bool,"source"}.
        A yes counts only from this computer (or the phone when the user turned that on) and builds the UI-sourced Confirmation the
        wallet bridge needs to mint a pay token; anything else is a no and nothing is paid."""
        from checkout.engine import get_run
        from checkout.wallet_bridge import Confirmation
        rid, cid = str(o.get("run_id", "")), str(o.get("card_id", ""))
        run = get_run(rid)
        terms = run.card_terms(cid) if run else None
        if run is None or terms is None:
            return emit("checkout", {"op": "confirm", "ok": False, "error": "no_such_card", "run_id": rid})
        yes = o.get("ok") is True
        source = str(o.get("source") or "local")
        if yes and not answer_allowed("pay", source, bool(getattr(wallet_settings(), "remote_pay_yes", False))):
            log_line(f"checkout: a yes from source {source[:20]!r} refused")
            yes = False
        total, origin = terms
        conf = Confirmation.from_ui(cid, total, origin) if yes else None
        res = run.confirm_pay(cid, user_confirmed=yes, acknowledged=[str(x)[:80] for x in (o.get("acknowledged") or [])][:20],
                              terms_accepted=o.get("terms_accepted") is True, confirmation=conf)
        emit("checkout", {"op": "confirm", "ok": True, **res.to_public()})

    def ask_ai(self, prompt: str, title: str = "") -> None:
        """A text-only question to the user's AI, shown as an answer card (the actions menu's Summarise, Explain...)."""
        emit("status", "Thinking…")
        brain = self.take_answerer(self.model)
        try:
            r = brain.ask([{"type": "text", "text": json.dumps({"question": prompt[:12000], "time": time.strftime("%A %d %B %Y, %H:%M")},
                                                                  ensure_ascii=False)}])
        except Exception:  # noqa: BLE001
            log_error("actions ask")
            emit("say", "The AI did not answer, try again")
            return
        finally:
            brain.close()
        if not r.get("answer"):
            emit("say", "The AI had nothing to say about that")
            return
        emit("card", {"type": "answer", "q": title or "Answer", "text": r["answer"]})
        emit("say", r["answer"])

    MAKER_ACTIONS = {"maker_check": "is this done", "maker_next": "next step", "maker_end": "end session"}

    def _card_action(self, o: dict) -> None:
        phrase = self.MAKER_ACTIONS.get(str(o.get("what", "")))
        if phrase and camera_router:  # the maker helper card's buttons say the same phrases (consent, kill switch and all)
            try:
                camera_router.route(phrase)
            except Exception:  # noqa: BLE001
                log_error("maker card action")
            return
        try:
            if o.get("what") == "act":  # a chip on the actions card
                actions_menu.card_action(o.get("arg"), emit, ask=self.ask_ai)
                return
            if str(o.get("what", "")).startswith("posture_") and camera:  # the posture coach's break card buttons
                from camera.features import posture_coach  # noqa: PLC0415
                posture_coach.card_action(str(o["what"]))
                return
            if camera_router and camera_router.card_action(str(o.get("what", "")), o.get("arg")):
                return  # a button on a camera feature's card
            quick.card_action(str(o.get("what", "")), o.get("arg"), emit)
        except Exception:  # noqa: BLE001
            log_error("card action")

    def _announce_version(self) -> None:
        """After an update, say so once the new code runs: a card with the version that is now installed."""
        try:
            import updater
            cur = updater.version()
        except Exception:  # noqa: BLE001
            return
        if not cur:
            return
        seen = os.path.join(os.path.dirname(LOG), "nimbus-last-version")
        try:
            old = open(seen, encoding="utf-8").read().strip()
        except OSError:
            old = ""
        if old == cur:
            return
        try:
            open(seen, "w", encoding="utf-8").write(cur)
        except OSError:
            pass
        if old:
            def show():
                time.sleep(3)  # after the bar has started
                emit("card", {"type": "info", "icon": "new_releases", "title": "Nimbus updated",
                              "text": f"Now running version {cur[:7]}."})
            threading.Thread(target=show, daemon=True).start()

    def _updates(self) -> None:
        """Installed copies follow the GitHub repository (see updater.py): check 2 min after start, then hourly;
        after an update, restart once idle so the new code runs (the bar restarts the daemon when it exits)."""
        import updater
        time.sleep(float(os.environ.get("NIMBUS_UPDATE_DELAY", 120)))
        while True:
            try:
                new = updater.check_and_apply(self.cfg)
            except Exception:  # noqa: BLE001  (offline, GitHub rate limit...: try again next time)
                new = ""
            if new:
                emit("updated", {"version": new})
                emit("card", {"type": "info", "icon": "system_update", "title": "Update downloaded",
                              "text": f"Version {new[:7]}. Nimbus restarts by itself when it is idle."})
                while self.jobs.active() or (self.task and not self.task.stopped and getattr(self.task, "_running", False)):
                    time.sleep(5)
                time.sleep(2)
                _end_children()  # os._exit skips atexit: end the Claude children first
                os._exit(0)
            time.sleep(3600)

    def _overlay_watch(self) -> None:
        """Drawings follow their window / page and hide with it (drawing/follow.py)."""
        drawing_host.start_follow(self, hypr, active_window_address)

    def loop(self) -> None:
        threading.Thread(target=self._warm_answerer, args=(self.model,), daemon=True).start()
        threading.Thread(target=self._updates, daemon=True).start()
        threading.Thread(target=self._overlay_watch, daemon=True).start()
        quick.prefetch_weather()  # speed-live: forecast cached on disk, refreshed hourly
        instant_cmds.warm()  # speed-live: flatpak/snap names, for "X is not installed"
        self._announce_version()
        PRESENCE.start(self)  # also shows the music widget when music starts
        vocab.start()  # app/window names for speech recognition, refreshed in the background
        threading.Thread(target=spotify_token_keeper, daemon=True).start()
        if find_cli("mcode") and not self.model.startswith("cli:mcode"):
            # MiniMax Code installed but not chosen: start it in the background anyway, so its models are in the
            # menu to choose from (the chat it opens is the one the first MiniMax task then uses)
            threading.Timer(8, lambda: setattr(self, "_mcode_lister", make_brain(self.cfg, "cli:mcode", self.screen))).start()
        global MODELS_CHANGED
        MODELS_CHANGED = lambda: emit("models", {"models": model_list(self.cfg), "model": self.model})  # noqa: E731
        quick.TIMERS.emit = emit
        try:
            import breaks  # eye, stretch and water nudges while you are active
            breaks.start(emit)
        except Exception as e:  # never let a nudge problem stop the assistant
            print(f"breaks: {e}", file=sys.stderr)
        self.start_webwatch()
        quick.ON_SOUND = lambda name: SPEAKING.begin("", 2.5)   # noqa: E731  (a chime is not speech, but it is sound the mic hears)
        threading.Thread(target=self.premiere_setup, daemon=True).start()
        emit("ready", {"bridge": self.bridge.up, "model": self.model, "models": model_list(self.cfg),
                               "setup": setup_state(self.cfg, self.bridge.up), "keys": api_keys(self.cfg),
                               "onboarding": _onboarding_snapshot()})
        emit("review_settings", review_pause.Settings.load(self.cfg).ui_dict())
        threading.Thread(target=self.jobs.maintenance, daemon=True).start()
        for t in list(quick.TIMERS.items):  # timers that survived a restart go back into the island
            emit("card", {"type": t["kind"], "id": t["id"], "label": t["label"], "ends": t["at"], "at": t["at"],
                          "total": t["at"] - t["start"], "quiet": True})
        def models_watch():  # a tool or server installed while Nimbus runs shows up without a restart
            last = model_list(self.cfg)
            while True:
                time.sleep(60)
                try:
                    now = model_list(self.cfg)
                except Exception:  # noqa: BLE001
                    continue
                if now != last:
                    last = now
                    emit("models", {"models": now, "model": self.model})
                    emit("setup", setup_state(self.cfg, self.bridge.up))
        threading.Thread(target=models_watch, daemon=True).start()
        for line in sys.stdin:
            try:
                o = json.loads(line)
            except ValueError:
                continue
            cmd, t = o.get("cmd"), self.task
            if cmd in ("repo_plan", "repo_pick", "secret", "elevate_done", "app", "confirm") and self.setup.handle_cmd(o):
                continue  # an answer to repo setup's plan card, repo pick, secret field or admin handoff
            if cmd == "run":
                self.start(o)
            elif cmd == "stop" and self.tutor and self.tutor.active and not (t and getattr(t, "_running", False)):
                self.tutor.stop()
            elif cmd == "stop" and t:
                t.stop("stopped")
            elif cmd == "esc" and quick.cancel_power():
                emit("say", "Cancelled")
            elif cmd == "esc" and t and getattr(t, "_running", False):
                t.esc()
            elif cmd == "confirm" and str(o.get("id", "")) in self.__dict__.get("_checkout_cards", {}):   # a checkout run's Pay card
                cards = self.__dict__["_checkout_cards"]
                cid = str(o.get("id", ""))
                threading.Thread(target=self._checkout, daemon=True, args=({"cmd": "checkout.confirm", "card_id": cid, "run_id": cards.pop(cid),
                                 "ok": o.get("ok") is True, "source": str(o.get("source") or "local"),
                                 "acknowledged": o.get("acknowledged") or [], "terms_accepted": o.get("terms_accepted") is True},)).start()
            elif cmd == "confirm" and t:
                t.answer_confirm(str(o.get("id", "")), o.get("ok") is True, str(o.get("source") or "local"))
            elif cmd == "review" and t:  # the review pill's Cancel / Send now
                t.answer_review(str(o.get("id", "")), str(o.get("do", "")))
            elif cmd == "review_settings":  # settings: a partial update (or none: just report the current ones)
                review_pause.apply_settings(self.cfg, o.get("settings"), save_config_value, emit)
            elif cmd == "review_suggest_answer":  # "You usually skip the pause for emails. Shorten to 2 s?"
                review_pause.answer_suggestion(self.cfg, str(o.get("id", "")), o.get("accept") is True,
                                               save_config_value, emit)
            elif isinstance(cmd, str) and cmd.startswith("wallet."):
                threading.Thread(target=self.wallet_cmd, args=(o,), daemon=True).start()
            elif isinstance(cmd, str) and cmd.startswith("shop."):
                threading.Thread(target=self.shop_cmd, args=(o,), daemon=True).start()
            elif cmd == "bridge_pair" and not remote_blocked(cmd, o.get("source")):
                emit("bridge_pair", {"code": self.bridge.start_pairing(), "ttl_s": int(bridge_auth.PAIR_TTL_S)})
            elif cmd == "bridge_forget" and not remote_blocked(cmd, o.get("source")):
                self.bridge.forget_pairing()
                emit("bridge", {"connected": False, "forgotten": True})
            elif cmd == "ext_reload":  # after the extension's files changed on disk
                for c in list(self.bridge.clients):  # every Chrome profile that runs it
                    try:
                        self.bridge.send_obj(c, {"id": 0, "op": "reload"})
                    except Exception:  # noqa: BLE001
                        pass
            elif cmd == "job":
                self.setup.jobs.action(str(o.get("what","")),str(o.get("id","")))
            elif cmd == "rewrite":  # {"cmd":"rewrite","preset":"proofread"} or {"cmd":"rewrite","undo":true}
                import rewrite
                threading.Thread(target=rewrite.handle, args=(o, emit), daemon=True).start()
            elif cmd == "actions_menu":  # the hotkey: read the selection, show the chips
                threading.Thread(target=lambda: actions_menu.show_menu(emit), daemon=True).start()
            elif cmd == "card":
                threading.Thread(target=self._card_action, args=(o,), daemon=True).start()
            elif cmd == "bar":
                desktop.OWN_RECTS = [r for r in o.get("rects", []) if r.get("w", 0) > 0 and r.get("h", 0) > 0]
            elif cmd == "debug":
                try:
                    emit("debug", {"path": debug_report(self, bool(o.get("screenshot")))})
                except Exception as e:  # noqa: BLE001
                    log_error("debug report")
                    emit("debug", {"error": str(e)})
            elif cmd == "snap":  # debug: save what the model would see
                img = base64.b64decode(self.screen.shot())
                open(os.path.join(os.path.dirname(LOG), "nimbus-snap.jpg"), "wb").write(img)
                emit("snap", {"rects": desktop.OWN_RECTS})
            elif cmd == "heard":
                threading.Thread(target=self.heard, args=(o,), daemon=True).start()
            elif cmd == "model":
                self.model = o.get("model") or self.model
                self.warm(self.model)
            elif cmd == "setup":  # first-run checklist: current state
                emit("setup", setup_state(self.cfg, self.bridge.up))
            elif cmd == "setup_fix":  # first-run checklist: a fix button (Premiere panel, microphone settings)
                def go_fix(what=str(o.get("what", ""))):
                    msg = setup_checks.fix(what)
                    if msg:
                        emit("say", msg)
                    emit("setup", setup_state(self.cfg, self.bridge.up))
                threading.Thread(target=go_fix, daemon=True).start()
            elif cmd == "signin":  # first-run checklist: open Claude's sign-in, report when it is done
                def signin():
                    r = open_signin()
                    if r != "ok":
                        emit("say", r)
                        return
                    for _ in range(600):  # up to 10 minutes
                        time.sleep(1)
                        if claude_signed_in():
                            _FIND_CACHE.clear()
                            emit("models", {"models": model_list(self.cfg), "model": self.model})
                            emit("setup", setup_state(self.cfg, self.bridge.up))
                            return
                threading.Thread(target=signin, daemon=True).start()
            elif cmd in ("apikey", "apikey_remove"):  # settings: add (checked first) or remove a provider's API key
                def go_key(o=o, cmd=cmd):
                    pid = str(o.get("provider", ""))
                    r = save_api_key(pid, str(o.get("key", "")), self.cfg) if cmd == "apikey" else remove_api_key(pid)
                    emit("apikey", r)
                    emit("keys", api_keys(self.cfg))
                    emit("models", {"models": model_list(self.cfg), "model": self.model})
                    emit("setup", setup_state(self.cfg, self.bridge.up))
                threading.Thread(target=go_key, daemon=True).start()
            elif cmd in ("draw_cleared", "draw_click", "draw_step", "draw_expired", "ink_done", "pen_cancel"):
                drawing_host.cmd(self, o)   # the overlay reports a click, step, expiry or finished pen stroke
            elif cmd == "keys":
                emit("keys", api_keys(self.cfg))
            elif cmd == "connect":  # settings: a server address (and key) to add
                def go(o=o):
                    r = connect(self.cfg, str(o.get("text", "")))
                    emit("connected", r)
                    emit("models", {"models": model_list(self.cfg), "model": self.model})
                    emit("setup", setup_state(self.cfg, self.bridge.up))
                threading.Thread(target=go, daemon=True).start()
            elif cmd == "camera" and camera_settings:  # settings: a camera toggle, "Camera off", ...
                emit("camera_settings", camera_settings.handle(o))
            elif cmd == "status":
                if camera_settings:
                    emit("camera_settings", camera_settings.state())
                emit("ready", {"bridge": self.bridge.up, "model": self.model, "models": model_list(self.cfg),
                               "setup": setup_state(self.cfg, self.bridge.up), "keys": api_keys(self.cfg),
                               "onboarding": _onboarding_snapshot()})
            elif isinstance(cmd, str) and cmd.startswith("checkout."):  # universal checkout: start/status/resume/answer/cancel (no pay op)
                threading.Thread(target=self._checkout, args=(o,), daemon=True).start()
            elif onboarding.handles(cmd):  # setup detection and the onboarding parts' commands
                onboarding.dispatch(self, o)
            elif cmd == "quit":
                break
        if self.task:
            self.task.stop("the bar closed")
        if self.spare:
            self.spare.close()
        if camera:
            camera.shutdown()


if __name__ == "__main__":
    if sys.argv[1:2] == ["scripts"]:  # python3 nimbusd.py scripts new|list|path|run
        sys.exit(script_commands.main(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] == "skill":  # nimbusd.py skill add|list|update|remove|enable|disable ...
        import skillpacks
        sys.exit(skillpacks.main(sys.argv[2:]))
    if "--once" in sys.argv:  # terminal test: nimbusd.py --once [--dry] "text"
        args = [a for a in sys.argv[1:] if not a.startswith("--")]
        d = Daemon()
        time.sleep(1.5)
        d.start({"cmd": "run", "text": " ".join(args), "mode": "dry-run" if "--dry" in sys.argv else "drive"})
        while d.task and getattr(d.task, "_running", False):
            time.sleep(0.1)
        sys.exit(0)
    if not win_proc.acquire_single_instance():  # a second daemon would fight the first over the bar's pipe and the mic
        log_line("another nimbusd is already running; exiting")
        sys.exit(0)
    Daemon().loop()
