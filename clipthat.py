"""Clip that: say "clip that" and the last minute of gameplay is saved, named and filed.

Backends, tried in order:
  1. OBS Studio's replay buffer through obs-websocket 5 (any OS; Nimbus asks OBS to save, then reads the file path).
  2. gpu-screen-recorder in replay mode (Linux; Nimbus starts it and sends SIGUSR1 to save).
  3. ffmpeg rolling segments (Linux X11 and Windows; the newest segments are joined on save).
macOS has OBS only; without it Nimbus says what to install instead of failing.

The clip is renamed "<date> <time> - <AI title>.<ext>" from the last seconds of what was said, filed in a folder
per game (Steam app id or the game's process), and gets a chapters file beside it. Delete moves to a trash folder
and only when the card says it was confirmed. The pure helpers (naming, filing, game detection, chapters) take plain
arguments so tests can run them without OBS, a GPU or a display.

Config (config.json, key "clipthat"): {"dir": "~/Videos/Nimbus Clips", "seconds": 60, "backend": "auto",
"obs": {"host": "127.0.0.1", "port": 4455, "key_file": "~/.config/nimbus/obs-websocket-key"}}.
The OBS password lives only in that key file (chmod 600); it is never logged or put in a card.
"""
from __future__ import annotations

import base64
import collections
import hashlib
import json
import os
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
import uuid

import quick

WIN = sys.platform.startswith("win")
MAC = sys.platform == "darwin"
DEFAULTS = {"dir": "", "seconds": 60, "backend": "auto",
            "obs": {"host": "127.0.0.1", "port": 4455, "key_file": ""}}
VIDEO_EXT = (".mkv", ".mp4", ".mov", ".flv", ".ts", ".webm")
_LOCK = threading.Lock()


class ClipError(Exception):
    pass


# ================================================================ config and paths

def config() -> dict:
    cfg = json.loads(json.dumps(DEFAULTS))
    mine = quick._config().get("clipthat")
    if isinstance(mine, dict):
        for k, v in mine.items():
            if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                cfg[k].update(v)
            else:
                cfg[k] = v
    return cfg


def clips_dir(cfg: dict | None = None) -> str:
    d = (cfg or config()).get("dir") or ""
    if d:
        return os.path.abspath(os.path.expanduser(d))
    return os.path.join(os.path.expanduser("~"), "Videos", "Nimbus Clips")


def state_dir() -> str:
    return os.path.join(quick.STATE, "clipthat")


def key_file(cfg: dict) -> str:
    p = (cfg.get("obs") or {}).get("key_file") or os.path.join(quick.CONFIG_DIR, "obs-websocket-key")
    return os.path.expanduser(p)


def save_obs_key(password: str, cfg: dict | None = None) -> str:
    """Store the OBS websocket password where only this user can read it; returns the path (never the value)."""
    path = key_file(cfg or config())
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(password)
    if not WIN:
        os.chmod(path, 0o600)
    return path


def _obs_password(cfg: dict) -> str:
    try:
        return open(key_file(cfg), encoding="utf-8").read().strip()
    except OSError:
        return ""


# ================================================================ spoken transcript (rolling)

class Transcript:
    """What was said recently, with timestamps, so a clip can be titled from the last N seconds."""

    def __init__(self, keep: float = 600.0) -> None:
        self.keep = keep
        self.lines: collections.deque = collections.deque()
        self.lock = threading.Lock()

    def note(self, text: str, at: float | None = None) -> None:
        text = re.sub(r"\s+", " ", str(text or "")).strip()
        if not text:
            return
        at = time.time() if at is None else at
        with self.lock:
            self.lines.append((at, text))
            while self.lines and at - self.lines[0][0] > self.keep:
                self.lines.popleft()

    def recent(self, seconds: float, now: float | None = None) -> list[tuple[float, str]]:
        now = time.time() if now is None else now
        with self.lock:
            return [(t, s) for t, s in self.lines if now - seconds <= t <= now + 1]


TRANSCRIPT = Transcript()
_CLIP_WORDS = re.compile(r"^(?:hey\s+)?(?:nimbus[, ]+)?(?:please\s+)?(?:clip|save)\s+(?:that|it|this)\b", re.I)


def note_speech(text: str, at: float | None = None) -> None:
    """Called for every heard line. The command that triggers a clip is not part of its story."""
    if not _CLIP_WORDS.match(str(text or "").strip()):
        TRANSCRIPT.note(text, at)


# ================================================================ naming and filing (pure)

_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = re.compile(r"^(?:con|prn|aux|nul|com\d|lpt\d)$", re.I)
_STOP = set("""a an and are as at be but by for from had has have he her his i if in is it its me my of on or our so
that the their them then there they this to too up us was we were what when which who will with would you your yeah
okay ok um uh like just gonna wanna nimbus""".split())


def safe_name(text: str, limit: int = 60, fallback: str = "Clip") -> str:
    """A file or folder name that is valid on Windows, macOS and Linux."""
    s = _BAD.sub(" ", str(text or ""))
    s = re.sub(r"\s+", " ", s).strip(" .")
    if len(s) > limit:
        s = s[:limit].rsplit(" ", 1)[0] if " " in s[:limit] else s[:limit]
        s = s.strip(" .")
    if not s or _RESERVED.match(s):
        return fallback
    return s


def clip_basename(when: float, title: str = "", ext: str = ".mkv") -> str:
    stamp = time.strftime("%Y-%m-%d %H-%M-%S", time.localtime(when))
    title = safe_name(title, 60, "") if title else ""
    return f"{stamp} - {title}{ext}" if title else f"{stamp}{ext}"


def unique_path(path: str) -> str:
    if not os.path.exists(path):
        return path
    base, ext = os.path.splitext(path)
    n = 2
    while os.path.exists(f"{base} ({n}){ext}"):
        n += 1
    return f"{base} ({n}){ext}"


def heuristic_title(lines: list[tuple[float, str]] | list[str], limit: int = 5) -> str:
    """No model available: the few most frequent meaningful words said, in the order they first came up."""
    text = " ".join(s if isinstance(s, str) else s[1] for s in lines)
    words = [w for w in re.findall(r"[A-Za-z][A-Za-z'-]{2,}", text) if w.lower() not in _STOP]
    if not words:
        return ""
    count = collections.Counter(w.lower() for w in words)
    first: dict[str, int] = {}
    for i, w in enumerate(words):
        first.setdefault(w.lower(), i)
    top = sorted(count, key=lambda w: (-count[w], first[w]))[:limit]
    return " ".join(w.capitalize() for w in sorted(top, key=first.get))


def clean_title(raw: str) -> str:
    s = str(raw or "").strip().strip("\"'`“”").strip()
    s = re.sub(r"^title\s*:\s*", "", s, flags=re.I).strip().strip("\"'`“”")
    return safe_name(s.splitlines()[0] if s else "", 60, "")


def make_title(lines: list[tuple[float, str]], ask=None, game: str = "") -> str:
    """AI title from the last N seconds of speech; the heuristic when there is no model or it fails."""
    texts = [s for _, s in lines]
    if not texts:
        return ""
    if ask:
        prompt = ("Give a short title (3 to 6 words, no quotes, no punctuation at the end) for a gameplay clip"
                  + (f" from {game}" if game else "") + ". It was just recorded; this is what the player said "
                  "during it:\n" + "\n".join(texts[-30:])[:1500])
        try:
            t = clean_title(ask(prompt))
            if t:
                return t
        except Exception:  # noqa: BLE001
            pass
    return heuristic_title(texts)


# ================================================================ which game is running (pure parsing + adapters)

def game_from_cmdline(cmdline: str, steam_names: dict[str, str] | None = None) -> tuple[str, str] | None:
    """(name, steam app id or "") from one process command line, or None when it is not clearly a game."""
    c = str(cmdline or "")
    m = re.search(r"(?:SteamAppId|STEAM_COMPAT_APP_ID|AppId)[=\s]+(\d{2,9})", c) or re.search(r"steam_app_(\d{2,9})", c) \
        or re.search(r"-applaunch\s+(\d{2,9})", c)
    if m:
        appid = m.group(1)
        name = (steam_names or {}).get(appid)
        if not name:
            g = re.search(r"steamapps[/\\]common[/\\]([^/\\]+)", c)
            name = g.group(1) if g else f"Steam {appid}"
        return name, appid
    g = re.search(r"steamapps[/\\]common[/\\]([^/\\]+)", c)
    if g:
        return g.group(1), ""
    return None


def game_from_window(app: str, title: str = "") -> tuple[str, str] | None:
    app = str(app or "")
    m = re.match(r"steam_app_(\d+)$", app)
    if m:
        return f"Steam {m.group(1)}", m.group(1)
    return None


def read_steam_names(roots: list[str] | None = None) -> dict[str, str]:
    """app id -> game name from the local appmanifest_*.acf files."""
    if roots is None:
        h = os.path.expanduser("~")
        roots = [os.path.join(h, ".local/share/Steam/steamapps"), os.path.join(h, ".steam/steam/steamapps"),
                 os.path.join(h, ".var/app/com.valvesoftware.Steam/.local/share/Steam/steamapps"),
                 r"C:\Program Files (x86)\Steam\steamapps"]
    out: dict[str, str] = {}
    for root in roots:
        try:
            names = os.listdir(root)
        except OSError:
            continue
        for n in names:
            m = re.match(r"appmanifest_(\d+)\.acf$", n)
            if not m:
                continue
            try:
                txt = open(os.path.join(root, n), encoding="utf-8", errors="replace").read()
            except OSError:
                continue
            nm = re.search(r'"name"\s+"([^"]+)"', txt)
            if nm:
                out[m.group(1)] = nm.group(1)
    return out


def _processes() -> list[str]:
    """Command lines of running processes (best effort, no extra packages)."""
    if WIN:
        out = quick.sh("powershell", "-NoProfile", "-Command",
                       "Get-CimInstance Win32_Process | ForEach-Object { $_.CommandLine }", timeout=8)
        return [l for l in out.splitlines() if l.strip()]
    lines = []
    try:
        for pid in os.listdir("/proc"):
            if pid.isdigit():
                try:
                    raw = open(f"/proc/{pid}/cmdline", "rb").read().replace(b"\0", b" ").decode(errors="replace")
                except OSError:
                    continue
                if raw.strip():
                    lines.append(raw.strip())
    except OSError:
        pass
    return lines


def detect_game(processes: list[str] | None = None, window: dict | None = None,
                steam_names: dict[str, str] | None = None) -> str:
    """Folder name for the clip: the Steam game when one runs, else the focused window's app, else "Unsorted"."""
    names = read_steam_names() if steam_names is None else steam_names
    procs = _processes() if processes is None else processes
    if window and (g := game_from_window(window.get("app") or window.get("class") or "", window.get("title", ""))):
        appid = g[1]
        return safe_name(names.get(appid) or g[0], 50, "Unsorted")
    for p in procs:
        if re.search(r"steamapps[/\\]common|SteamAppId|steam_app_|-applaunch|STEAM_COMPAT_APP_ID", p):
            g = game_from_cmdline(p, names)
            if g and not re.search(r"steamwebhelper|reaper|srt-bwrap|pressure-vessel|proton\b.*waitforexitandrun|"
                                    r"Steam\s+Linux\s+Runtime", p, re.I):
                return safe_name(g[0], 50, "Unsorted")
    if window:
        app = str(window.get("app") or window.get("class") or "").strip()
        bad = re.compile(r"^(?:nimbus|quickshell|python3?|code|konsole|kitty|alacritty|foot|wezterm|explorer|"
                         r"firefox|chrome|chromium|brave|discord|obs|steam|spotify)", re.I)
        if app and not bad.match(app):
            return safe_name(app, 50, "Unsorted")
    return "Unsorted"


# ================================================================ filing, chapters, index

def chapters_for(title: str, lines: list[tuple[float, str]], clip_end: float, length: float,
                 gap: float = 10.0, limit: int = 6) -> list[tuple[float, str]]:
    """[(seconds into the clip, label)]. The first chapter is the clip itself; later ones are things said, 10 s apart."""
    start = clip_end - length
    out = [(0.0, title or "Clip start")]
    last = 0.0
    for at, text in lines:
        t = at - start
        if t < 0 or t > length or t - last < gap or len(out) >= limit:
            continue
        out.append((round(t, 1), text[:48].strip()))
        last = t
    return out


def _stamp(sec: float) -> str:
    sec = int(max(0, sec))
    return f"{sec // 60:02d}:{sec % 60:02d}" if sec < 3600 else f"{sec // 3600}:{sec % 3600 // 60:02d}:{sec % 60:02d}"


def write_markers(clip_path: str, chapters: list[tuple[float, str]]) -> str:
    """<clip>.chapters.txt in the format YouTube reads, plus <clip>.markers.json for tools. Returns the txt path."""
    base = os.path.splitext(clip_path)[0]
    txt = base + ".chapters.txt"
    with open(txt, "w", encoding="utf-8") as f:
        f.write("\n".join(f"{_stamp(t)} {label}" for t, label in chapters) + "\n")
    with open(base + ".markers.json", "w", encoding="utf-8") as f:
        json.dump([{"seconds": t, "label": label} for t, label in chapters], f, ensure_ascii=False, indent=1)
    return txt


def sidecars(path: str) -> list[str]:
    base = os.path.splitext(path)[0]
    return [p for p in (base + ".chapters.txt", base + ".markers.json") if os.path.exists(p)]


def file_clip(src: str, game: str, title: str, root: str, when: float | None = None) -> str:
    """Move the saved file to <root>/<game>/<stamp> - <title>.<ext> and return the new path."""
    if not os.path.isfile(src):
        raise ClipError("The saved clip file is missing: " + os.path.basename(src))
    when = os.path.getmtime(src) if when is None else when
    ext = os.path.splitext(src)[1].lower() or ".mkv"
    folder = os.path.join(root, safe_name(game, 50, "Unsorted"))
    os.makedirs(folder, exist_ok=True)
    dest = unique_path(os.path.join(folder, clip_basename(when, title, ext)))
    shutil.move(src, dest)
    return dest


def rename_with_title(path: str, title: str, when: float | None = None) -> str:
    """Give an already-filed clip (and its sidecars) a new title."""
    title = clean_title(title)
    if not title or not os.path.exists(path):
        return path
    ext = os.path.splitext(path)[1]
    when = os.path.getmtime(path) if when is None else when
    dest = unique_path(os.path.join(os.path.dirname(path), clip_basename(when, title, ext)))
    if dest == path:
        return path
    olds = sidecars(path)
    os.replace(path, dest)
    for old in olds:
        tail = old[len(os.path.splitext(path)[0]):]
        os.replace(old, os.path.splitext(dest)[0] + tail)
    return dest


def _index_path() -> str:
    return os.path.join(state_dir(), "clips.json")


def load_index() -> list[dict]:
    try:
        return json.load(open(_index_path(), encoding="utf-8"))
    except (OSError, ValueError):
        return []


def record(entry: dict) -> None:
    with _LOCK:
        items = [e for e in load_index() if e.get("path") != entry.get("old")] + [{k: v for k, v in entry.items() if k != "old"}]
        os.makedirs(state_dir(), exist_ok=True)
        with open(_index_path(), "w", encoding="utf-8") as f:
            json.dump(items[-200:], f, ensure_ascii=False)


def last_clip() -> dict | None:
    for e in reversed(load_index()):
        if os.path.exists(e.get("path", "")):
            return e
    return None


def inside(path: str, root: str) -> bool:
    p, r = os.path.realpath(path), os.path.realpath(root)
    return p != r and os.path.commonpath([p, r]) == r


def delete_clip(path: str, root: str, confirmed: bool = False) -> str:
    """Move a clip to <root>/.trash. Only after the card's confirm step, and only inside the clips folder."""
    if not confirmed:
        raise ClipError("Delete needs confirmation first")
    if not inside(path, root):
        raise ClipError("That file is not in the clips folder")
    if not os.path.exists(path):
        raise ClipError("That clip is already gone")
    trash = os.path.join(root, ".trash")
    os.makedirs(trash, exist_ok=True)
    dest = unique_path(os.path.join(trash, os.path.basename(path)))
    olds = sidecars(path)
    shutil.move(path, dest)
    for old in olds:
        shutil.move(old, unique_path(os.path.join(trash, os.path.basename(old))))
    items = [e for e in load_index() if e.get("path") != path]
    os.makedirs(state_dir(), exist_ok=True)
    with open(_index_path(), "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False)
    return dest


# ================================================================ backend 1: OBS replay buffer (obs-websocket 5)

class _Sock:
    """Just enough RFC 6455 for a short local conversation with OBS."""

    def __init__(self, host: str, port: int, timeout: float = 5.0) -> None:
        self.s = socket.create_connection((host, port), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        self.s.sendall((f"GET / HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                        f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n"
                        f"Sec-WebSocket-Protocol: obswebsocket.json\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.s.recv(4096)
            if not chunk:
                raise ClipError("OBS closed the connection")
            head += chunk
        head, self.buf = head.split(b"\r\n\r\n", 1)
        if b" 101 " not in head.split(b"\r\n", 1)[0] + b" ":
            raise ClipError("OBS did not accept the connection")

    def _need(self, n: int) -> bytes:
        while len(self.buf) < n:
            chunk = self.s.recv(65536)
            if not chunk:
                raise ClipError("OBS closed the connection")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def send(self, obj: dict) -> None:
        data = json.dumps(obj).encode()
        mask = os.urandom(4)
        n = len(data)
        head = b"\x81" + (bytes([0x80 | n]) if n < 126 else b"\xfe" + struct.pack(">H", n) if n < 65536
                          else b"\xff" + struct.pack(">Q", n))
        self.s.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def recv(self) -> dict:
        payload = b""
        while True:
            b0, b1 = self._need(2)
            n = b1 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._need(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._need(8))[0]
            data = self._need(n)
            op = b0 & 0x0F
            if op == 8:
                raise ClipError("OBS closed the connection")
            if op in (9, 10):
                continue
            payload += data
            if b0 & 0x80:
                return json.loads(payload.decode())

    def close(self) -> None:
        try:
            self.s.close()
        except OSError:
            pass


def obs_auth(password: str, salt: str, challenge: str) -> str:
    """obs-websocket 5 authentication string."""
    secret = base64.b64encode(hashlib.sha256((password + salt).encode()).digest()).decode()
    return base64.b64encode(hashlib.sha256((secret + challenge).encode()).digest()).decode()


class ObsClient:
    def __init__(self, host: str, port: int, password: str = "", timeout: float = 6.0, sock=None) -> None:
        self.ws = sock or _Sock(host, port, timeout)
        hello = self.ws.recv()
        ident = {"rpcVersion": 1}
        auth = (hello.get("d") or {}).get("authentication")
        if auth:
            if not password:
                raise ClipError("OBS needs its websocket password: save it with the clip key file")
            ident["authentication"] = obs_auth(password, auth["salt"], auth["challenge"])
        self.ws.send({"op": 1, "d": ident})
        reply = self.ws.recv()
        if reply.get("op") != 2:
            raise ClipError("OBS refused the login (wrong websocket password?)")

    def request(self, kind: str, data: dict | None = None) -> dict:
        rid = uuid.uuid4().hex
        self.ws.send({"op": 6, "d": {"requestType": kind, "requestId": rid, "requestData": data or {}}})
        for _ in range(50):
            m = self.ws.recv()
            d = m.get("d") or {}
            if m.get("op") == 7 and d.get("requestId") == rid:
                st = d.get("requestStatus") or {}
                if not st.get("result"):
                    raise ClipError(f"OBS: {st.get('comment') or kind + ' failed'}")
                return d.get("responseData") or {}
        raise ClipError("OBS did not answer")

    def close(self) -> None:
        self.ws.close()


def obs_save(cfg: dict, connect=ObsClient) -> str:
    """Ask OBS to save the replay buffer; return the file it wrote."""
    o = cfg.get("obs") or {}
    try:
        cl = connect(o.get("host", "127.0.0.1"), int(o.get("port", 4455)), _obs_password(cfg))
    except OSError as e:
        raise ClipError(f"OBS is not reachable ({e.__class__.__name__})") from e
    try:
        if not cl.request("GetReplayBufferStatus").get("outputActive"):
            raise ClipError("OBS's replay buffer is not running. Start it in OBS (Start Replay Buffer)")
        cl.request("SaveReplayBuffer")
        deadline = time.time() + 8
        while True:
            path = cl.request("GetLastReplayBufferReplay").get("savedReplayPath", "")
            if path and os.path.exists(path):
                return path
            if time.time() > deadline:
                raise ClipError("OBS saved the replay but I could not find the file")
            time.sleep(0.25)
    finally:
        cl.close()


def obs_available(cfg: dict, connect=ObsClient) -> bool:
    o = cfg.get("obs") or {}
    try:
        cl = connect(o.get("host", "127.0.0.1"), int(o.get("port", 4455)), _obs_password(cfg))
    except (OSError, ClipError):
        return False
    try:
        return bool(cl.request("GetReplayBufferStatus").get("outputActive"))
    except ClipError:
        return False
    finally:
        cl.close()


# ================================================================ backend 2 and 3: our own buffer (Linux, Windows)

def buffer_dir() -> str:
    return os.path.join(state_dir(), "buffer")


def _pid_file() -> str:
    return os.path.join(state_dir(), "buffer.json")


def gsr_command(seconds: int, out_dir: str, target: str = "screen") -> list[str]:
    return ["gpu-screen-recorder", "-w", target, "-c", "mkv", "-f", "60", "-a", "default_output",
            "-r", str(int(seconds)), "-o", out_dir]


def ffmpeg_command(seconds: int, out_dir: str, plat: str = "linux", segment: int = 10) -> list[str]:
    n = max(2, int(seconds) // segment + 2)
    if plat == "win":
        grab = ["-f", "gdigrab", "-framerate", "30", "-i", "desktop"]
    else:
        grab = ["-f", "x11grab", "-framerate", "30", "-i", os.environ.get("DISPLAY") or ":0"]
    return ["ffmpeg", "-hide_banner", "-loglevel", "error", *grab, "-c:v", "libx264", "-preset", "ultrafast",
            "-crf", "28", "-pix_fmt", "yuv420p", "-f", "segment", "-segment_time", str(segment),
            "-segment_wrap", str(n), "-reset_timestamps", "1",
            os.path.join(out_dir, "seg%03d.ts")]


def choose_backend(cfg: dict, have=quick.have, plat: str | None = None, obs_ok: bool | None = None) -> str:
    """"obs", "gsr", "ffmpeg", or "none". obs_ok is whether the replay buffer is running (checked once if None)."""
    plat = plat or ("win" if WIN else "mac" if MAC else "linux")
    want = str(cfg.get("backend") or "auto").lower()
    if want in ("obs", "gsr", "ffmpeg"):
        return want
    if obs_ok is None:
        obs_ok = obs_available(cfg)
    if obs_ok:
        return "obs"
    if plat == "linux" and have("gpu-screen-recorder"):
        return "gsr"
    wayland = bool(os.environ.get("WAYLAND_DISPLAY")) and plat == "linux"
    if have("ffmpeg") and (plat == "win" or (plat == "linux" and not wayland)):
        return "ffmpeg"
    return "none"


def no_backend_message(plat: str | None = None) -> str:
    plat = plat or ("win" if WIN else "mac" if MAC else "linux")
    if plat == "mac":
        return "Clip that needs OBS with its replay buffer on, and obs-websocket enabled"
    if plat == "win":
        return "Turn on OBS's replay buffer (and its websocket), or install ffmpeg"
    return "Turn on OBS's replay buffer, or install gpu-screen-recorder"


def _read_buffer_state() -> dict:
    try:
        return json.load(open(_pid_file(), encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except (OSError, ValueError):
        return False


def start_buffer(backend: str, seconds: int) -> int:
    """Start our own rolling recorder; returns its pid. Nothing is recorded to disk past the last `seconds`."""
    st = _read_buffer_state()
    if st.get("pid") and _alive(int(st["pid"])) and st.get("backend") == backend:
        return int(st["pid"])
    d = buffer_dir()
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(d, exist_ok=True)
    cmd = gsr_command(seconds, d) if backend == "gsr" else ffmpeg_command(seconds, d, "win" if WIN else "linux")
    p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                         **({"creationflags": 0x00000200} if WIN else {"start_new_session": True}))
    os.makedirs(state_dir(), exist_ok=True)
    with open(_pid_file(), "w", encoding="utf-8") as f:
        json.dump({"pid": p.pid, "backend": backend, "seconds": seconds, "since": time.time()}, f)
    return p.pid


def stop_buffer() -> bool:
    st = _read_buffer_state()
    pid = int(st.get("pid") or 0)
    if not pid or not _alive(pid):
        return False
    try:
        os.kill(pid, signal.SIGINT if not WIN else signal.SIGTERM)
    except OSError:
        return False
    try:
        os.remove(_pid_file())
    except OSError:
        pass
    return True


def gsr_save(seconds: int, timeout: float = 10.0) -> str:
    st = _read_buffer_state()
    pid = int(st.get("pid") or 0)
    if not pid or not _alive(pid) or st.get("backend") != "gsr":
        raise ClipError("The clip buffer is not running. Say 'start the clip buffer'")
    d = buffer_dir()
    before = set(os.listdir(d)) if os.path.isdir(d) else set()
    os.kill(pid, signal.SIGUSR1)
    end = time.time() + timeout
    while time.time() < end:
        new = [n for n in (os.listdir(d) if os.path.isdir(d) else []) if n not in before and n.lower().endswith(VIDEO_EXT)]
        if new:
            return os.path.join(d, sorted(new)[-1])
        time.sleep(0.25)
    raise ClipError("gpu-screen-recorder did not write a clip")


def newest_segments(files: list[tuple[str, float]], seconds: float, segment: float = 10.0) -> list[str]:
    """Segments (path, mtime) that cover the last `seconds`, oldest first. Ones older than that are skipped."""
    if not files:
        return []
    files = sorted(files, key=lambda f: f[1])
    newest = files[-1][1]
    keep = [p for p, t in files if newest - t <= seconds + segment * 0.5]
    return keep


def ffmpeg_save(seconds: int, out_dir: str | None = None, run=subprocess.run) -> str:
    d = buffer_dir()
    segs = [(os.path.join(d, n), os.path.getmtime(os.path.join(d, n))) for n in (os.listdir(d) if os.path.isdir(d) else [])
            if n.endswith(".ts")]
    keep = newest_segments(segs, seconds)
    if not keep:
        raise ClipError("The clip buffer has nothing yet. Say 'start the clip buffer' and give it a few seconds")
    out_dir = out_dir or os.path.join(state_dir(), "out")
    os.makedirs(out_dir, exist_ok=True)
    lst = os.path.join(out_dir, "concat.txt")
    with open(lst, "w", encoding="utf-8") as f:
        f.write("".join("file '" + p.replace("'", "'\\''") + "'\n" for p in keep))
    out = os.path.join(out_dir, f"clip-{int(time.time())}.mkv")
    r = run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0", "-i", lst,
             "-c", "copy", out], capture_output=True, timeout=120)
    if getattr(r, "returncode", 1) != 0 or not os.path.exists(out):
        raise ClipError("ffmpeg could not join the buffer into a clip")
    return out


# ================================================================ the whole thing

TITLER = None  # set by the daemon: callable(prompt: str) -> str using the user's own model


def set_titler(fn) -> None:
    global TITLER
    TITLER = fn


def clip_that(seconds: int | None = None, cfg: dict | None = None, *, window: dict | None = None, now: float | None = None,
              backend: str | None = None, transcript: Transcript | None = None, ask=None, save=None) -> dict:
    """Save, name and file one clip. Returns {"path", "title", "game", "chapters", "backend"}.
    save(backend, seconds, cfg) -> path is injectable for tests."""
    cfg = cfg or config()
    seconds = int(seconds or cfg.get("seconds") or 60)
    now = time.time() if now is None else now
    backend = backend or choose_backend(cfg)
    if backend == "none":
        raise ClipError(no_backend_message())
    if save:
        src = save(backend, seconds, cfg)
    elif backend == "obs":
        src = obs_save(cfg)
    elif backend == "gsr":
        src = gsr_save(seconds)
    else:
        src = ffmpeg_save(seconds)
    game = detect_game(window=window)
    lines = (transcript or TRANSCRIPT).recent(seconds, now)
    title = make_title(lines, ask, game) if ask else heuristic_title(lines)
    root = clips_dir(cfg)
    path = file_clip(src, game, title, root, now)
    chapters = chapters_for(title, lines, now, seconds)
    write_markers(path, chapters)
    entry = {"path": path, "title": title, "game": game, "at": now, "seconds": seconds, "backend": backend,
             "lines": [s for _, s in lines][-30:]}
    record(entry)
    return {**entry, "chapters": chapters}


def retitle(entry: dict, ask) -> dict:
    """Second pass in the background: the AI title replaces the quick one."""
    lines = [(0.0, s) for s in entry.get("lines") or []]
    title = make_title(lines, ask, entry.get("game", ""))
    if not title or title == entry.get("title"):
        return entry
    new = rename_with_title(entry["path"], title, entry["at"])
    if new == entry["path"]:
        return entry
    chap = [(0.0, title)] + [c for c in _read_chapters(new)[1:]]
    write_markers(new, chap)
    out = {**entry, "path": new, "title": title, "old": entry["path"]}
    record(out)
    return {k: v for k, v in out.items() if k != "old"}


def _read_chapters(path: str) -> list[tuple[float, str]]:
    try:
        data = json.load(open(os.path.splitext(path)[0] + ".markers.json", encoding="utf-8"))
        return [(float(d["seconds"]), str(d["label"])) for d in data]
    except (OSError, ValueError, KeyError):
        return [(0.0, "")]


def add_marker(label: str = "Marker", cfg: dict | None = None, at: float | None = None) -> str:
    """Add a chapter to the latest clip, `at` seconds in (default: the end of it)."""
    e = last_clip()
    if not e:
        raise ClipError("No clip yet")
    ch = _read_chapters(e["path"])
    ch.append((float(e.get("seconds", 0)) if at is None else float(at), label))
    ch.sort(key=lambda c: c[0])
    write_markers(e["path"], ch)
    return os.path.splitext(e["path"])[0] + ".chapters.txt"


def send_to_premiere(path: str | None = None, call=None) -> str:
    """Import a clip into the open Premiere project, in a "Nimbus Clips" bin, through the existing panel link."""
    e = None if path else last_clip()
    path = path or (e or {}).get("path")
    if not path or not os.path.exists(path):
        raise ClipError("No clip to send yet")
    if call is None:
        import premiere
        call = premiere.call
    try:
        call("importFiles", {"filePaths": [path], "targetBin": "Nimbus Clips"})
    except Exception as ex:  # noqa: BLE001
        raise ClipError(f"Premiere could not take it: {ex}") from ex
    return path


# ================================================================ voice and card glue (quick.py calls these)

def probe_height(path: str, run=subprocess.run) -> int:
    """The picture height of a clip in pixels (1080 for 1080p) from ffprobe; 0 when ffprobe is missing or cannot tell."""
    exe = shutil.which("ffprobe")
    if not exe:
        return 0
    try:
        r = run([exe, "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=height", "-of", "csv=p=0", path],
                capture_output=True, text=True, timeout=4)
        return int(str(r.stdout).strip().split(",")[0] or 0)
    except Exception:  # noqa: BLE001
        return 0


def card_for(res: dict) -> dict:
    try:
        size = os.path.getsize(res["path"])
    except OSError:
        size = 0
    return {"type": "clip", "id": "clip", "path": res["path"], "title": res.get("title") or "", "game": res.get("game", ""),
            "folder": os.path.dirname(res["path"]), "seconds": res.get("seconds", 0), "backend": res.get("backend", ""),
            "bytes": size, "height": probe_height(res["path"]) if size else 0}


def run(a: dict, emit) -> dict | str:
    """The quick.py action. do=clip_that; what = save | premiere | start | stop | marker."""
    what = a.get("what", "save")
    cfg = config()
    if what == "start":
        be = choose_backend({**cfg, "backend": cfg.get("backend") if cfg.get("backend") in ("gsr", "ffmpeg") else "auto"},
                            obs_ok=False)
        if be == "none":
            raise RuntimeError(no_backend_message())
        start_buffer(be, int(cfg.get("seconds") or 60))
        return {"say": "Clip buffer is on", "card": {"type": "info", "icon": "videocam", "title": "Clip buffer on",
                                                     "text": f"Keeping the last {int(cfg.get('seconds') or 60)} s"}}
    if what == "stop":
        return {"say": "Clip buffer off" if stop_buffer() else "The clip buffer was not running"}
    if what == "premiere":
        try:
            p = send_to_premiere()
        except ClipError as e:
            raise RuntimeError(str(e)) from None
        return {"say": "Sent the last clip to Premiere", "card": {"type": "info", "icon": "movie_edit",
                                                                   "title": "Sent to Premiere", "text": os.path.basename(p)}}
    if what == "marker":
        try:
            add_marker(a.get("label") or "Marker")
        except ClipError as e:
            raise RuntimeError(str(e)) from None
        return {"say": "Marked"}
    try:
        try:
            import desktop
            win = desktop.active_window()
        except Exception:  # noqa: BLE001
            win = None
        res = clip_that(a.get("secs"), cfg, window=win)
    except ClipError as e:
        raise RuntimeError(str(e)) from None
    if TITLER and res.get("lines"):  # the AI title arrives a moment later and replaces the quick one on the card
        def later():
            try:
                better = retitle(res, TITLER)
                if better["path"] != res["path"]:
                    emit("card", card_for({**res, **better}))
            except Exception:  # noqa: BLE001
                pass
        threading.Thread(target=later, daemon=True).start()
    say = "Clipped" + (f": {res['title']}" if res.get("title") else "") + (f" · {res['game']}" if res["game"] != "Unsorted" else "")
    return {"say": say, "card": card_for(res)}


def card_action(what: str, arg, emit) -> None:
    """Buttons on the clip card. Delete needs {"path": ..., "confirm": true}: the card asks first."""
    cfg = config()
    root = clips_dir(cfg)
    if what == "clip_delete":
        d = arg if isinstance(arg, dict) else {}
        try:
            delete_clip(str(d.get("path", "")), root, bool(d.get("confirm")))
        except ClipError as e:
            emit("say", str(e))
            return
        emit("card", {"type": "cancelled", "id": "clip"})
        emit("say", "Clip moved to the trash folder")
    elif what == "clip_premiere":
        try:
            send_to_premiere(str(arg))
            emit("say", "Sent to Premiere")
        except ClipError as e:
            emit("say", str(e))
