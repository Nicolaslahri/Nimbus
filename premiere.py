"""Adobe Premiere Pro, edited by voice.

A small panel runs inside Premiere (integrations/premiere/panel, based on Ayush Ojha's MIT-licensed PremierPro MCP
Bridge). It listens on 127.0.0.1:9811 (another address only when ~/.nimbus/premiere.json says so) for WebSocket messages that carry a bearer token and runs ExtendScript
functions from its host library (about 1,000 of them: timeline, clips, markers, effects, captions, export...).
Nimbus talks to it directly; none of the original project's Go, Rust or TypeScript services are needed.

Setup is automatic, like the browser extension: when Premiere is installed, Nimbus copies the panel into Adobe's
per-user CEP extensions folder, allows unsigned panels (PlayerDebugMode, per user) and writes the shared token.
Premiere picks the panel up on its next start.
"""
from __future__ import annotations

import base64
from collections import Counter, defaultdict
from functools import lru_cache
import math
import glob
import hashlib
import json
import os
import queue
import time
import re
import secrets
import shutil
import socket
import struct
import sys
import threading
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
PANEL_SRC = os.path.join(HERE, "integrations", "premiere", "panel")
CATALOG_PATH = os.path.join(HERE, "integrations", "premiere", "catalog.json")
EXT_ID = "com.nimbus.premiere"
CONFIG_PATH = os.path.join(os.path.expanduser("~"), ".nimbus", "premiere.json")  # optional; the panel reads it too
DEFAULT_HOST, DEFAULT_PORT = "127.0.0.1", 9811
WIN = sys.platform.startswith("win")
MAC = sys.platform == "darwin"
CSXS_VERSIONS = range(9, 17)  # CEP 9 (Premiere 2019) .. 16; keys for versions Adobe has not shipped are harmless
PREMIERE_EXE = "Adobe Premiere Pro.exe"


def _data_root() -> str:
    v = os.environ.get("NIMBUS_DATA", "").strip()
    return os.path.abspath(os.path.expanduser(v)) if v else ""


def _isolated() -> bool:
    """A second, separate install (NIMBUS_DATA) or a redirected CEP folder: never touch the real user's Adobe settings."""
    return bool(_data_root() or os.environ.get("NIMBUS_CEP_DIR", "").strip())


def token_path() -> str:
    """The shared token file; the panel reads the same one (panel.js). Under NIMBUS_DATA when that is set."""  # winfix-r2:tests-premiere
    if _data_root():
        return os.path.join(_data_root(), "premiere", "premiere-token")
    return os.path.join(os.path.expanduser("~"), ".nimbus", "premiere-token")


def __getattr__(name):  # premiere.TOKEN_PATH stays available (windows/premiere_smoke.py), always current
    if name == "TOKEN_PATH":
        return token_path()
    raise AttributeError(name)


# ================================================================ where Premiere is

def load_config() -> dict:
    """~/.nimbus/premiere.json, or {} when it is missing or broken. Keys:
      host   where Nimbus connects (this side). Default 127.0.0.1; set it when Premiere runs on another machine.
      port   the panel's port, both sides. Default 9811.
      bind   the address the panel listens on (the Premiere side). Default 127.0.0.1.
      paths  [[prefix here, prefix on the Premiere machine], ...] for map_path, e.g. [["/mnt/DriveD/", "D:\\"]]."""
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _port(value) -> int:
    try:
        n = int(str(value).strip())
    except (TypeError, ValueError):
        return 0
    return n if 0 < n <= 65535 else 0


def resolve_config(env=None, cfg: dict | None = None) -> tuple[str, int, list]:
    """(host, port, path pairs). Each value: environment first, then the config file, then the default."""
    env = os.environ if env is None else env
    cfg = load_config() if cfg is None else cfg
    host = str(env.get("NIMBUS_PREMIERE_HOST") or "").strip() or str(cfg.get("host") or "").strip() or DEFAULT_HOST
    port = _port(env.get("NIMBUS_PREMIERE_PORT")) or _port(cfg.get("port")) or DEFAULT_PORT
    pairs = [(str(a), str(b)) for a, b in (x for x in cfg.get("paths") or []
                                             if isinstance(x, (list, tuple)) and len(x) == 2) if a and b]
    return host, port, pairs


HOST, PORT, PATHS = resolve_config()


def reload_config() -> tuple[str, int]:
    """Read the environment and the config file again (the settings changed) and drop the kept connection."""
    global HOST, PORT, PATHS
    HOST, PORT, PATHS = resolve_config()
    ws, _conn["ws"] = _conn.get("ws"), None
    if ws is not None:
        try:
            ws.close()
        except Exception:  # noqa: BLE001
            pass
    return HOST, PORT


def is_remote(host: str | None = None) -> bool:
    """True when Premiere is on another machine: nothing about it can be installed or inspected from here."""
    h = (HOST if host is None else host).strip().lower().strip("[]")
    return not (h in ("localhost", "::1", "") or re.fullmatch(r"127(?:\.\d{1,3}){3}", h))


def address() -> str:
    return f"[{HOST}]:{PORT}" if ":" in HOST else f"{HOST}:{PORT}"


def _remote_note(what: str) -> str:
    return f"Premiere runs on {HOST}, not on this machine: {what}"


def _winlike(path: str) -> bool:
    return bool(re.match(r"^[A-Za-z]:|^\\\\", path)) or ("\\" in path and "/" not in path)


def _swap_prefix(path: str, pairs) -> str | None:
    """path with the longest matching prefix replaced; None when no pair matches. A prefix matches whole path
    components only ("/mnt/D" does not cover "/mnt/DriveD/x"). Windows-style prefixes match without regard to case
    or slash direction, and the rest of the path takes the target's separator."""
    best = None
    for src, dst in pairs:
        core = src.rstrip("/\\") or src            # "/mnt/DriveD/" -> "/mnt/DriveD"; a bare root stays
        if core in ("/", "\\"):
            core = ""
        if _winlike(src):
            head, want = path.replace("/", "\\")[:len(core)].lower(), core.replace("/", "\\").lower()
        else:
            head, want = path[:len(core)], core
        if head != want or (path[len(core):len(core) + 1] not in ("", "/", "\\") and core):
            continue
        if best is None or len(core) > len(best[0]):
            best = (core, dst)
    if best is None:
        return None
    core, dst = best
    rest = path[len(core):]
    if not rest.strip("/\\"):
        return dst                                # the prefix itself: its mapped form exactly as configured
    rest = rest.replace("/", "\\") if _winlike(dst) else rest.replace("\\", "/")
    if not rest.startswith(("/", "\\")):
        rest = ("\\" if _winlike(dst) else "/") + rest
    return (dst.rstrip("/\\") or dst) + rest


def map_path(path) -> str:
    """A file path as the machine running Premiere sees it. Local Premiere: unchanged. Remote Premiere: the first
    matching pair from "paths" in ~/.nimbus/premiere.json is applied; with no match this raises instead of
    guessing, because a wrong path makes Premiere import nothing or the wrong file."""
    p = os.fspath(path)
    if not p or not is_remote():
        return p
    out = _swap_prefix(p, PATHS)
    if out is None:
        raise PremiereError(f"Premiere on {HOST} cannot see {p}: add a pair to \"paths\" in {CONFIG_PATH}, "
                            'for example {"paths": [["/mnt/DriveD/", "D:\\\\"]]}')
    return out


def unmap_path(path) -> str:
    """The reverse of map_path, for paths Premiere reports. "" when a remote path has no pair (not readable here)."""
    p = os.fspath(path or "")
    if not p or not is_remote():
        return p
    return _swap_prefix(p, [(b, a) for a, b in PATHS]) or ""


# ================================================================ setup

def app_path() -> str:
    """Premiere's executable, or "" when it is not installed here (or this OS cannot run it, or Premiere is on
    another machine: see is_remote)."""
    if is_remote():
        return ""
    if WIN:
        roots = [os.environ.get(v, "") for v in ("ProgramFiles", "ProgramW6432")] + [r"C:\Program Files"]
        for root in dict.fromkeys(r for r in roots if r):
            hits = sorted(glob.glob(os.path.join(root, "Adobe", "Adobe Premiere Pro*", "Adobe Premiere Pro.exe")))
            if hits:
                return hits[-1]
        return _registered_app_path()  # a non-default install folder
    elif MAC:
        hits = sorted(glob.glob("/Applications/Adobe Premiere Pro*/Adobe Premiere Pro*.app"))
        if hits:
            return hits[-1]
    return ""


def _registered_app_path() -> str:
    """Windows 'App Paths' entry for Premiere (covers installs outside Program Files)."""
    try:
        import winreg
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                with winreg.OpenKey(hive, r"Software\Microsoft\Windows\CurrentVersion\App Paths" "\\" + PREMIERE_EXE) as k:
                    path = str(winreg.QueryValueEx(k, "")[0] or "").strip().strip('"').strip()  # winfix-r2:tests-premiere: value may be quoted
                    if path and os.path.isfile(path):
                        return path
            except OSError:
                continue
    except Exception:  # noqa: BLE001
        pass
    return ""


def ext_dir() -> str:
    cep = os.environ.get("NIMBUS_CEP_DIR", "").strip()  # winfix-r2:tests-premiere: redirect for tests / a second install
    if cep:
        return os.path.join(os.path.abspath(os.path.expanduser(cep)), EXT_ID)
    if _data_root():  # winfix-r3:isolation  a test/second install never touches the real Adobe CEP folder
        return os.path.join(_data_root(), "premiere", "cep", EXT_ID)
    if WIN:
        return os.path.join(os.environ.get("APPDATA", os.path.expanduser(r"~\AppData\Roaming")),
                            "Adobe", "CEP", "extensions", EXT_ID)
    return os.path.expanduser(f"~/Library/Application Support/Adobe/CEP/extensions/{EXT_ID}")


def _panel_stamp(root: str) -> str:
    """A hash of the panel's files, to tell whether the installed copy is current."""
    h = hashlib.sha256()
    for dirpath, dirs, files in os.walk(root):
        dirs.sort()
        for name in sorted(files):
            if name == ".nimbus-stamp":
                continue
            p = os.path.join(dirpath, name)
            h.update(os.path.relpath(p, root).replace("\\", "/").encode())
            with open(p, "rb") as f:
                h.update(f.read())
    return h.hexdigest()[:16]


def token() -> str:
    """The shared secret; created on first use (64 hex characters, readable by this user only)."""
    tp = token_path()
    try:
        t = open(tp, encoding="utf-8").read().strip()
        if len(t) >= 32:
            return t
    except OSError:
        pass
    folder = os.path.dirname(tp)
    os.makedirs(folder, exist_ok=True)
    if WIN:
        _harden_windows_acl(folder)  # before the secret exists, so it is never readable by others
    t = secrets.token_hex(32)
    with open(tp, "w", encoding="utf-8") as f:
        f.write(t + "\n")
    if not WIN:
        os.chmod(tp, 0o600)
    return t


def _user_sid() -> str:
    """The current account's SID ('S-1-5-21-...'), which icacls accepts as '*SID' whatever the account is called."""
    import subprocess
    r = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True, text=True, timeout=10,
                       creationflags=0x08000000, encoding="utf-8", errors="replace")
    m = re.search(r'"(S-1-[0-9-]+)"\s*$', (r.stdout or "").strip())
    return m.group(1) if r.returncode == 0 and m else ""


def _harden_windows_acl(path: str) -> bool:
    """Best effort: only this user (plus SYSTEM) may read the token folder. Never raises; True when applied.
    The account is named by SID (names break on domain and unusual accounts), and the inherited permissions are
    removed only after the grant succeeded, so the folder can never be left with nobody allowed in."""
    try:
        import subprocess
        sid = _user_sid()
        if not sid:
            return False
        run = lambda *a: subprocess.run(["icacls", path, *a], capture_output=True, timeout=10, creationflags=0x08000000)
        if run("/grant:r", f"*{sid}:(OI)(CI)F", "*S-1-5-18:(OI)(CI)F").returncode != 0:
            return False
        return run("/inheritance:r").returncode == 0
    except Exception:  # noqa: BLE001
        return False


def _allow_unsigned_panels() -> list:
    """CEP only loads panels that are not signed by Adobe's store when PlayerDebugMode is 1 (per user, per CEP version)."""
    if _isolated():  # winfix-r2:tests-premiere: an isolated install must not write the real HKCU / defaults
        return []
    if WIN:
        import winreg
        failed = []
        for v in CSXS_VERSIONS:
            try:  # a locked-down policy must not abort the install
                with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"Software\Adobe\CSXS.{v}") as k:
                    winreg.SetValueEx(k, "PlayerDebugMode", 0, winreg.REG_SZ, "1")
            except OSError:
                failed.append(v)
        return failed
    elif MAC:
        import subprocess
        for v in CSXS_VERSIONS:
            subprocess.run(["defaults", "write", f"com.adobe.CSXS.{v}", "PlayerDebugMode", "1"],
                           capture_output=True, timeout=10)
    return []


HOST_EXTRAS = os.path.join(PANEL_SRC, "src", "host", "nimbus")


def host_source() -> str:
    """premiere.jsx plus every editing skill's ExtendScript (src/host/nimbus/*.jsx, in name order)."""
    with open(os.path.join(PANEL_SRC, "src", "host", "premiere.jsx"), encoding="utf-8") as f:
        parts = [f.read()]
    for name in sorted(os.listdir(HOST_EXTRAS)) if os.path.isdir(HOST_EXTRAS) else []:
        if name.endswith(".jsx"):
            with open(os.path.join(HOST_EXTRAS, name), encoding="utf-8") as f:
                parts.append(f"\n// ---- nimbus/{name}\n" + f.read())
    return "\n".join(parts)


def _retry(fn, tries: int = 5, delay: float = 0.3):
    """Windows scanners and indexers briefly lock freshly written files; retry a rename a few times."""
    for i in range(tries):
        try:
            return fn()
        except PermissionError:
            if not WIN or i == tries - 1:
                raise
            time.sleep(delay)


def _write_port_config(root: str) -> None:  # winfix-r3:isolation
    r"""panel.js reads <ext>\config.json {"port"}: written when NIMBUS_PREMIERE_PORT overrides the default (removed otherwise)."""
    p = os.path.join(root, "config.json")
    try:
        if PORT != 9811:
            body = json.dumps({"port": PORT})
            try:
                if open(p, encoding="utf-8").read() == body:
                    return
            except OSError:
                pass
            with open(p, "w", encoding="utf-8") as f:
                f.write(body)
        elif os.path.isfile(p):
            os.remove(p)
    except OSError:
        pass


def install(force: bool = False) -> str:
    """Put the panel where Premiere finds it. 'installed' (Premiere must restart), 'current', or why it could not."""
    if is_remote():
        return _remote_note("install the Nimbus panel on that machine (start Nimbus there once), then copy its "
                            f"token file to {token_path()} here")
    if not (WIN or MAC):
        return "Premiere Pro runs on Windows and macOS only"
    if not os.path.isdir(PANEL_SRC):
        return "the Premiere panel is missing from this Nimbus install"
    want = _panel_stamp(PANEL_SRC)
    dest = ext_dir()
    stamp = os.path.join(dest, ".nimbus-stamp")
    try:
        have = open(stamp, encoding="utf-8").read().strip()
    except OSError:
        have = ""
    token()
    if have == want and not force:
        _write_port_config(dest)  # winfix-r3:isolation
        _allow_unsigned_panels()  # cheap, and survives a reset of Adobe's settings
        return "current"
    tmp = dest + ".new"
    shutil.rmtree(tmp, ignore_errors=True)
    shutil.copytree(PANEL_SRC, tmp)
    with open(os.path.join(tmp, "src", "host", "premiere.jsx"), "w", encoding="utf-8") as f:
        f.write(host_source())  # the editing skills' ExtendScript rides in the one file the loader evaluates
    with open(os.path.join(tmp, ".nimbus-stamp"), "w", encoding="utf-8") as f:
        f.write(want)
    _write_port_config(tmp)  # winfix-r3:isolation
    old = dest + ".old"
    try:
        shutil.rmtree(old, ignore_errors=True)
        if os.path.isdir(dest):
            _retry(lambda: os.replace(dest, old))  # move aside first: a failed swap can be rolled back
        try:
            _retry(lambda: os.replace(tmp, dest))
        except OSError:
            if os.path.isdir(old) and not os.path.isdir(dest):
                os.replace(old, dest)
            raise
        shutil.rmtree(old, ignore_errors=True)
    except OSError as e:  # Windows: a running Premiere or a virus scanner can hold a file open; the next start retries
        shutil.rmtree(tmp, ignore_errors=True)
        return f"could not update the panel while Premiere is open ({e.__class__.__name__}); close Premiere and try again"
    _allow_unsigned_panels()
    return "installed"


def premiere_running() -> bool:
    """Is Premiere open on this machine. Never looks at local processes for a remote Premiere: the panel
    answering is the only evidence there is."""
    if is_remote():
        return False
    try:
        import psutil
        return any(re.match(r"(?i)adobe premiere pro", p.info["name"] or "")
                   for p in psutil.process_iter(["name"]))
    except Exception:  # noqa: BLE001
        return False


def state() -> dict:
    """For the setup checklist: is Premiere here, is the panel installed, is it answering."""
    if is_remote():  # nothing to inspect locally: the panel either answers at HOST:PORT or it does not
        up = ping()
        return {"premiere": True, "premiere_panel": up, "premiere_connected": up, "premiere_running": up,
                "premiere_host": HOST, "premiere_port": PORT,
                "premiere_note": "" if up else f"Premiere panel at {address()} did not answer"}
    if not app_path():
        return {"premiere": False}
    installed = os.path.isfile(os.path.join(ext_dir(), ".nimbus-stamp"))
    up = installed and ping()
    return {"premiere": True, "premiere_panel": installed, "premiere_connected": up,
            "premiere_running": premiere_running()}


# ================================================================ WebSocket client (no extra dependency)

class Closed(Exception):
    pass


class _WS:
    """Just enough RFC 6455 for one local text conversation: client masking, ping/pong, fragments, close."""

    def __init__(self, port: int, tok: str, timeout: float, host: str | None = None) -> None:
        self.host = host or HOST
        self.s = socket.create_connection((self.host, port), timeout=timeout)
        try:
            self.s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)  # small frames: do not wait for more
        except OSError:
            pass
        try:
            self._handshake(port, tok)
        except Exception:
            self.s.close()
            raise

    def _handshake(self, port, tok):
        key = base64.b64encode(os.urandom(16)).decode()
        name = f"[{self.host}]" if ":" in self.host else self.host
        req = (f"GET / HTTP/1.1\r\nHost: {name}:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
               f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\nAuthorization: Bearer {tok}\r\n\r\n")
        self.s.sendall(req.encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.s.recv(4096)
            if not chunk:
                raise Closed("the Premiere panel closed the connection")
            head += chunk
            if len(head) > 65536:
                raise Closed("bad handshake")
        head, self.buf = head.split(b"\r\n\r\n", 1)
        status = head.split(b"\r\n", 1)[0].decode(errors="replace")
        if " 101 " not in status + " ":
            if " 401" in status:
                if is_remote(self.host):
                    raise PermissionError(f"the Premiere panel at {self.host}:{port} refused Nimbus's token: copy "
                                          f"the token file from that machine to {token_path()}")
                raise PermissionError("the Premiere panel refused Nimbus's token (restart Premiere once)")
            raise Closed(f"handshake failed: {status}")
        accept = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest())
        if accept not in head:
            raise Closed("handshake failed: wrong accept key")

        # The panel sends control frames even when no command is running.
        # One reader owns the receive buffer. RPC deadlines are independent of pings.
        self.s.settimeout(None)
        self.write_lock = threading.Lock()
        self.replies = queue.Queue()
        self.disconnected = threading.Event()
        threading.Thread(target=self._listen, name="premiere-reader", daemon=True).start()

    def _listen(self):
        try:
            while True:
                self.replies.put(json.loads(self.recv_text()))
        except (OSError, Closed, ValueError) as exc:
            self.disconnected.set()
            self.replies.put(exc)
        finally:
            self.s.close()

    def response(self, rid, timeout, stopped=None):
        deadline = time.monotonic() + timeout
        while True:
            if stopped and stopped():
                raise InterruptedError("Reading the Premiere timeline was cancelled")
            left = deadline-time.monotonic()
            if left <= 0:
                raise socket.timeout("No response from Premiere")
            try:
                reply = self.replies.get(timeout=min(.15,left) if stopped else left)
            except queue.Empty:
                continue
            if isinstance(reply, Exception):
                raise reply
            if isinstance(reply, dict) and reply.get("requestId") == rid:
                return reply

    def _read(self, n: int) -> bytes:
        while len(self.buf) < n:
            chunk = self.s.recv(65536)
            if not chunk:
                raise Closed("the Premiere panel closed the connection")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def _send(self, op: int, payload: bytes) -> None:
        mask = os.urandom(4)
        n = len(payload)
        head = bytes([0x80 | op])
        if n < 126:
            head += bytes([0x80 | n])
        elif n < 65536:
            head += bytes([0x80 | 126]) + struct.pack(">H", n)
        else:
            head += bytes([0x80 | 127]) + struct.pack(">Q", n)
        body = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        with self.write_lock:
            self.s.sendall(head + mask + body)

    def send_text(self, text: str) -> None:
        self._send(0x1, text.encode("utf-8"))

    def recv_text(self) -> str:
        parts: list[bytes] = []
        while True:
            b1, b2 = self._read(2)
            fin, op, n = b1 & 0x80, b1 & 0x0F, b2 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._read(8))[0]
            mask = self._read(4) if b2 & 0x80 else b""
            data = self._read(n)
            if mask:
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            if op == 0x9:  # ping: the panel sends one every 15 s
                self._send(0xA, data)
                continue
            if op == 0xA:
                continue
            if op == 0x8:
                raise Closed("the Premiere panel closed the connection")
            parts.append(data)
            if fin:
                return b"".join(parts).decode("utf-8", errors="replace")

    def close(self) -> None:
        self.disconnected.set()
        try:
            self.s.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.s.close()


class PremiereError(Exception):
    pass


_lock = threading.Lock()
_conn: dict = {"ws": None}


def _request(action: str, params: dict, timeout: float, stopped=None) -> object:
    rid = uuid.uuid4().hex
    msg = json.dumps({"action": action, "params": params, "requestId": rid})
    for attempt in (0, 1):  # a kept connection may have died with Premiere: reconnect once
        ws = _conn["ws"]
        sending = False
        try:
            if ws is None or ws.disconnected.is_set():
                ws = _conn["ws"] = _WS(PORT, token(), min(timeout, 3.0))
            sending = True
            ws.send_text(msg)
            reply = ws.response(rid, timeout, stopped)
        except PermissionError as e:  # the panel refused the token: reconnecting will not help
            _conn["ws"] = None
            raise PremiereError(str(e)) from e
        except (OSError, Closed, ValueError) as e:
            if _conn["ws"] is not None:
                _conn["ws"].close()
            _conn["ws"] = None
            if isinstance(e, InterruptedError):
                raise PremiereError(str(e)) from e
            if sending and params.get("function_name") == "nimbusSyncCopy":
                raise PremiereError("Connection lost. Check for a synced copy before retrying.") from e
            if params.get("function_name") == "nimbusAttachGenerated":
                raise PremiereError("Connection lost. Check proxy status before retrying.") from e
            if params.get("function_name") == "nimbusNavigate":
                raise PremiereError("Connection lost. Check the playhead before retrying.") from e
            if params.get("function_name") == "nimbusGradeCopy":
                raise PremiereError("Premiere disconnected. Check for a graded copy before retrying.") from e
            # A lost reply is not evidence that Premiere discarded the command.
            if sending and action == "evalCommand" and params.get("function_name") not in {
                    "nimbusReadiness", "nimbusSyncSelection", "nimbusGradeTimeline", "nimbusProxyInventory",
                    "getPlayheadPosition", "getTimelineState", "getSelectedClips", "getProjectState"}:
                raise PremiereError("No confirmation from Premiere. Check the result before retrying.") from e
            if attempt or isinstance(e, socket.timeout):
                raise PremiereError(_why_down(e, connected=sending)) from e
            continue
        if not reply.get("success"):
            raise PremiereError(str(reply.get("error") or "Premiere reported a failure"))
        return reply.get("result")
    raise PremiereError("unreachable")


def _why_down(e: Exception, connected: bool = True) -> str:
    if isinstance(e, socket.timeout) and connected:
        return "Premiere did not answer in time (a dialog may be open in Premiere, or it is busy)"
    if is_remote():  # nothing local to inspect: say where we tried
        return (f"Premiere panel at {address()} did not answer (is Premiere open on that machine, does its "
                f"{os.path.basename(CONFIG_PATH)} set \"bind\" to an address this machine can reach, and does "
                "its firewall allow the port?)")
    if isinstance(e, socket.timeout):
        return f"Premiere panel at {address()} did not answer"
    if not app_path():
        return "Adobe Premiere Pro is not installed on this PC"
    if not os.path.isfile(os.path.join(ext_dir(), ".nimbus-stamp")):
        return "the Nimbus panel is not installed in Premiere yet"
    if not premiere_running():
        return "Premiere Pro is not running"
    return (f"Premiere panel at {address()} did not answer. Premiere is running: restart it once after the panel "
            "is installed, or open the panel from Window > Extensions > Nimbus for Premiere Pro")


ON_CALL: list = []      # observers: fn(name, seconds, ok) after every call (editing/bridge.py keeps latency stats)
last_call: dict = {}    # {"fn", "ms", "ok", "at"} of the newest call or ping


def _note_call(name: str, started: float, ok: bool) -> None:
    took = time.perf_counter() - started
    last_call.update(fn=name, ms=took * 1000.0, ok=ok, at=time.time())
    for seen in list(ON_CALL):
        try:
            seen(name, took, ok)
        except Exception:  # noqa: BLE001  (statistics must never break an edit)
            pass


def call(fn: str, args: dict | None = None, timeout: float = 30.0, *, stopped=None) -> object:
    """Run one host function by name with named arguments, e.g. call("razorAllTracks", {"time": 12.5})."""
    if not re.fullmatch(r"[A-Za-z_$][\w$]*", fn or ""):
        raise PremiereError(f"not a Premiere function name: {fn!r}")
    deadline = time.monotonic()+timeout
    while not _lock.acquire(timeout=.15):
        if stopped and stopped():
            raise PremiereError("Cancelled")
        if time.monotonic() >= deadline:
            raise PremiereError("Premiere is still handling the previous command. Try again shortly.")
    started, ok = time.perf_counter(), False
    try:
        if stopped and stopped():
            raise PremiereError("Cancelled")
        out = _request("evalCommand", {"function_name": fn, "args_json": json.dumps(args or {})},
                       max(.1,deadline-time.monotonic()),stopped)
        ok = True
        return out
    finally:
        _lock.release()
        _note_call(fn, started, ok)


def ping() -> bool:
    try:
        if not _lock.acquire(blocking=False):
            ws = _conn["ws"]
            return bool(ws and not ws.disconnected.is_set())
        started, ok = time.perf_counter(), False
        try:
            _request("ping", {}, 1.5)
            ok = True
        finally:
            _lock.release()
            _note_call("ping", started, ok)
        return True
    except Exception:  # noqa: BLE001
        return False


def ping_ms(timeout: float = 1.5) -> float:
    """One round trip to the panel in milliseconds; raises PremiereError naming HOST:PORT when it does not answer."""
    if not _lock.acquire(timeout=timeout):
        raise PremiereError("Premiere is still handling the previous command. Try again shortly.")
    started, ok = time.perf_counter(), False
    try:
        _request("ping", {}, timeout)
        ok = True
        return (time.perf_counter() - started) * 1000.0
    finally:
        _lock.release()
        _note_call("ping", started, ok)


# ================================================================ what the model is told

_catalog: list = []


def catalog() -> list:
    if not _catalog:
        try:
            with open(CATALOG_PATH, encoding="utf-8") as source:
                _catalog.extend(json.load(source))
        except (OSError, ValueError):
            pass
    return _catalog


# Adapted from hetpatel-11's src/tools/search.ts (MIT, integrations/premiere/NOTICE).
_ALIASES = {
    "razorClip": "cut split blade razor",
    "razorAllTracks": "cut split blade all tracks",
    "getTimelineState": "current active sequence timeline tracks",
    "goToNextEditPoint": "jump next cut",
    "goToPreviousEditPoint": "jump previous cut",
    "toggleProxies": "proxy playback switch enable disable originals",
    "getProxyPath": "proxy file location",
    "createVerticalVersion": "vertical portrait reels tiktok shorts",
    "applyVideoEffect": "lumetri exposure blur filter",
    "setClipSpeed": "slow motion faster reverse playback speed",
    "duckMusicUnderDialogue": "duck background music speech",
    "queueInMediaEncoder": "render export ame media encoder output",
    "relinkMedia": "missing offline media reconnect",
    "importMedia": "ingest bring files footage",
    "insertClip": "place insert put clip on sequence",
    "trimClipEnd": "shorten extend duration outpoint length",
    "trimClipStart": "shorten inpoint beginning",
    "lumetriAutoWhiteBalance": "remove color cast white balance",
}
_STOP = frozenset("a an the to of on for and please this my".split())


def _tokens(text):
    text = re.sub(r"([a-z0-9])([A-Z])",r"\1 \2",text)
    return [w for w in re.findall("[a-z0-9]+",text.lower()) if w not in _STOP]


@lru_cache(maxsize=1)
def _index():
    # Precompute BM25 contributions once, then visit only postings for matched terms.
    postings = defaultdict(list)
    lengths, labels, exact = [], [], {}
    for i,(fn,params,desc) in enumerate(catalog()):
        exact[fn.lower()] = i
        labels.append(f"{fn}({', '.join(params)}): {desc[:160]}")
        tokens = _tokens(fn)*3 + _tokens(desc+" "+" ".join(params)+" "+_ALIASES.get(fn,""))
        lengths.append(len(tokens))
        for word,freq in Counter(tokens).items():
            postings[word].append((i,freq))
    n = len(labels)
    avg = sum(lengths)/max(1,n) or 1
    for word,rows in postings.items():
        idf = math.log1p((n-len(rows)+.5)/(len(rows)+.5))
        postings[word] = [(i,idf*freq*2.2/(freq+1.2*(.25+.75*lengths[i]/avg))) for i,freq in rows]
    return postings,labels,exact


def find(query: str, limit: int = 14) -> list[str]:
    """Rank real bridge signatures. No model, file access or network on warm searches."""
    postings,labels,exact = _index()
    query = query.strip()[:500]
    scores = Counter()
    for word in dict.fromkeys(_tokens(query)):
        for i,weight in postings.get(word,()):
            scores[i] += weight
    if query.lower() in exact:
        scores[exact[query.lower()]] += 1000
    return [labels[i] for i,_ in scores.most_common(min(25,max(0,limit)))]


GUIDE = """Adobe Premiere Pro is controlled directly through the Nimbus panel inside it (exact, no clicking):
  For waveform sync use {"do":"edit_video","op":"premiere_sync"} with one selected camera clip and external audio.
  Wait for Sync copy. Never substitute syncAudioToVideo or syncAllAudioToVideo, which only align clip starts.
  For connection diagnostics use nimbusReadiness. Inspect status before editing. Do not repeat an uncertain edit.
  Navigation: nimbusNavigate with kind cut, clip, marker or frame and delta 1 or -1, or kind seconds with signed delta.
  Use kind offline, missing or broken to find the next or previous offline original, missing proxy or broken proxy link.
  Cuts default to video edits, track is 1-based (0 means all), audio true targets audio. kind named takes exact marker name.
  Use kind edge with scope timeline, selection or clip and end true/false. Never razor or select clips just to navigate.
  Proxies: nimbusProxyInventory with scope all, selected or one checks distinct timeline sources, offline originals and broken links.
  toggleProxies(enabled) changes playback only. It never makes new files. Prefer originals for grading and final quality checks.
  For requested proxy creation use {"do":"edit_video","op":"premiere_proxies","scope":"selected"} (one, selected or all).
  Proxy links affect every use of that source. Never replace a master, detach an existing link or relink by filename alone.
  For color correction of the whole timeline use {"do":"edit_video","op":"sequence_grade"}.
  Set scope to all, selected, selected_one, one, playhead or number. For number, pass number (1-based).
  Optional track is 1-based. Default to one grade per clip. Set detect_cuts true only for explicit internal scene detection.
  Never widen an ambiguous single or selected request to all. This previews the requested shots. The user chooses Grade copy. Never apply the batch via direct Premiere calls.
  {"do":"premiere","fn":"<function>","args":{...}}   run a Premiere function; its result comes back next turn
  {"do":"premiere_find","query":"speed reverse clip"}   look up more functions (about 1,000) by words; names and arguments come back next turn
Indexes start at 0 (track 0 = V1 / A1, clip 0 = the first clip on that track). Times are seconds. trackType is "video" or "audio".
Functions whose only parameter is paramsJson take the listed fields as named args.
Common functions:
  getProjectState()   getTimelineState(sequenceIndex)   getSequenceList()   getPlayheadPosition()   setPlayheadPosition(seconds)
  getClipsOnTrack(trackType, trackIndex)   getClipInfo(trackType, trackIndex, clipIndex)   getSelectedClips()
  razorClip(trackType, trackIndex, time)   razorAllTracks(time)   removeClipFromTrack(trackType, trackIndex, clipIndex, ripple)
  moveClip(trackType, trackIndex, clipIndex, newStartTime)   trimClipStart/trimClipEnd(trackType, trackIndex, clipIndex, newStartTime|newEndTime)
  rippleDeleteGap(trackType, trackIndex, startTime, endTime)   rippleDeleteAllGaps()   setClipSpeed(trackType, trackIndex, clipIndex, speed, ripple)
  addSequenceMarker{time, name, comment, color 0-7, duration}   getSequenceMarkers()
  importFiles{filePaths:[...], targetBin}   findProjectItems(searchQuery)   insertClip/overwriteClip(projectItemIndex, time, vTrackIndex, aTrackIndex)
  addVideoTransition(trackIndex, clipIndex, transitionName, duration, applyToEnd)   addAudioTransition(trackIndex, clipIndex, transitionName, duration)
  applyVideoEffect(trackIndex, clipIndex, effectName)   applyAudioEffect(trackIndex, clipIndex, effectName)   getInstalledEffects()   getInstalledTransitions()
  setAudioLevel(trackIndex, clipIndex, levelDb)   normalizeAudio(trackIndex, clipIndex, targetDb)   muteAudioTrack(trackIndex, muted)
  setScale(trackIndex, clipIndex, scale)   setPosition(trackIndex, clipIndex, x, y)   setOpacity(trackIndex, clipIndex, opacity)
  addSubtitlesFromSRT(srtPath, trackIndex)   createSequence{name, width, height, fps}   duplicateSequence(sequenceIndex)   setActiveSequence(sequenceIndex)
  createVerticalVersion(sequenceIndex, outputName)   exportFrame(outputPath, format)   exportDirect(sequenceIndex, outputPath, presetPath, workAreaType)
  saveProject()   undo()
Read the timeline (getTimelineState / getClipsOnTrack) before editing clips by index. Prefer these functions to clicking in Premiere's UI.
Exports and other long jobs can take minutes; tell the user when one starts. Never close or delete projects unless asked."""


def readiness():
    """Read live host, project, sequence and CTI in one call. Never wait behind an export."""
    if not _lock.acquire(blocking=False):
        return {"status":"busy", "message":"Premiere is handling another command. Wait before retrying."}
    try:
        result = _request("evalCommand",{"function_name":"nimbusReadiness","args_json":"{}"},2.5)
        if not isinstance(result,dict) or not result.get("status"):
            return {"status":"unavailable","message":"Restart Premiere to load the updated Nimbus extension."}
        return result
    except PremiereError as exc:
        return {"status":"unavailable","message":str(exc)}
    finally:
        _lock.release()


def _health_text(data):
    if data.get("message"):
        return data["message"]
    status = data["status"]
    prefix = "Premiere " + str(data.get("version",""))
    if status == "no_project":
        return prefix + " is responding. Open a project."
    if status == "no_sequence":
        return prefix + " · " + data["project"] + " · Open a sequence."
    return (f"{prefix} · {data['project']} · {data['sequence']} · {data['playhead_seconds']:.2f} s"
            + (" · Project file is read-only" if data.get("readOnly") else ""))


def _connect_app(app: str = "premiere") -> str:
    """"connect to premiere / after effects": make sure the panel is installed, then report the real connection health."""
    ae = "after" in (app or "").lower()
    if ae:
        try:
            import aftereffects
        except Exception:  # noqa: BLE001
            return "After Effects is not set up here"
        if not aftereffects.app_path():
            return "After Effects is not installed on this PC"
        r = aftereffects.install()
        if aftereffects.ping():
            return "After Effects is connected to Nimbus"
        return ("Nimbus put its panel in After Effects: restart After Effects once, then say connect to After Effects again"
                if r == "installed" else "After Effects is installed but its Nimbus panel did not answer. Open it from Window > Extensions")
    if not app_path() and not is_remote():
        return "Premiere Pro is not installed on this PC"
    r = install()
    if r == "installed":
        return ("Nimbus put its panel in Premiere" + (": restart Premiere once, then say connect to Premiere again."
                if premiere_running() else ". Open Premiere and it connects by itself."))
    if r != "current":
        return r
    return _health_text(readiness())


def context() -> dict:
    data = readiness()
    return {"how": GUIDE, "panel":data["status"], **data}


def is_premiere(app: str) -> bool:
    return bool(re.search(r"(?i)premiere", app or ""))


def _window_handle(w: dict):
    """The window handle: 'address' from desktop.list_windows (decimal) or 'id' from Screen.windows (hex on Hyprland)."""
    raw = w.get("address") or w.get("id")
    if raw is None or raw == "":
        return None
    try:
        return int(raw) if isinstance(raw, int) else int(str(raw), 0)
    except ValueError:
        return None


def window_is_premiere(w: dict | None) -> bool:
    """Is this window Premiere Pro's own? On Windows a window's class says nothing about the program (and an Explorer
    window titled 'Premiere projects' must not count), so ask which executable owns it. When the owner cannot be read
    only the window class counts: a title is not proof (a browser tab can be titled 'Premiere ...')."""
    if not w:
        return False
    if WIN:
        exe = ""
        try:
            import winsys
            handle = _window_handle(w)
            exe = winsys.window_exe(handle) if handle is not None else ""
        except Exception:  # noqa: BLE001
            pass
        if exe:
            return exe.lower() == PREMIERE_EXE.lower()
        return is_premiere(str(w.get("app") or w.get("class") or ""))
    return is_premiere(str(w.get("app") or w.get("class") or "") + " " + str(w.get("title", "")))


# ================================================================ instant commands (no AI) while Premiere is in front

def _playhead() -> float:
    r = call("getPlayheadPosition", timeout=5)
    if isinstance(r, dict):
        for k in ("seconds", "position", "time", "playhead"):
            if isinstance(r.get(k), (int, float)):
                return float(r[k])
    if isinstance(r, (int, float)):
        return float(r)
    raise PremiereError(f"could not read the playhead ({str(r)[:80]})")


def _seconds(text: str) -> float | None:
    """'1:30' / '90 seconds' / '2 minutes' / '1 minute 5 seconds' -> seconds."""
    t = text.strip().lower()
    if re.fullmatch(r"\d+(?:\.\d+)?", t):  # a bare number: seconds
        return float(t)
    m = re.fullmatch(r"(?:(\d+):)?(\d{1,2}):(\d{2})(?:\.(\d+))?", t)
    if m:
        h, mi, s, frac = m.groups()
        return int(h or 0) * 3600 + int(mi) * 60 + int(s) + (float("0." + frac) if frac else 0)
    total, found = 0.0, False
    for n, unit in re.findall(r"(\d+(?:\.\d+)?)\s*(h|hours?|m|min|mins|minutes?|s|sec|secs|seconds?)\b", t):
        total += float(n) * {"h": 3600, "m": 60, "s": 1}[unit[0]]
        found = True
    return total if found else None


_NUMBERS = dict(zip("one two three four five six seven eight nine ten".split(), range(1,11)))


def _navigation(text):
    """Parse only explicit timeline commands. Resolve positions inside Premiere in one round trip."""
    target = re.sub(r"^(?:go|jump|skip|move(?: the playhead)?) to (?:the )?", "", text)
    target = re.sub(r" on (video|audio) track (\d+)$",lambda m:f" on {m[1][0]}{m[2]}",target)
    target = re.sub(r" of (?:this|the current|the) clip$", " of clip",target)
    m = re.fullmatch(r"(next|previous|prev) (offline clip|missing proxy|broken proxy|clip without a proxy|clip with a missing proxy)(?: on v([1-9]\d*))?",target)
    if m:
        return dict(kind="offline" if m[2]=="offline clip" else "broken" if m[2]=="broken proxy" else "missing",
                    delta=1 if m[1]=="next" else -1,track=int(m[3] or 0))
    m = re.fullmatch(r"(next|previous|prev) (cut|edit(?: point)?|marker|frame|clip)(?: on (?:track )?([va])\s*([1-9]\d*))?", target)
    if m:
        direction, kind, group, track = m.groups()
        if track and kind in ("frame","marker"):
            return None
        return dict(kind="cut" if kind.startswith("edit") else kind,
                    delta=1 if direction=="next" else -1, audio=group=="a", track=int(track or 0))
    m = re.fullmatch(r"(?:go |jump |skip |move(?: the playhead)? |step )?(forward|ahead|back|backward|backwards) (\d+(?:\.\d+)?|\w+) (frames?|seconds?|minutes?)", text)
    if not m:
        rev = re.fullmatch(r"(?:go |jump |step |move )?(\d+(?:\.\d+)?|\w+) (frames?|seconds?|minutes?) (forward|ahead|back|backward|backwards)",text)
        if rev:
            return _navigation(f"{rev[3]} {rev[1]} {rev[2]}")
    if m:
        value = str(_NUMBERS.get(m[2],m[2]))
        if not re.fullmatch(r"\d{1,6}(?:\.\d+)?",value):
            return None
        frames = m[3].startswith("frame")
        if frames and "." in value:
            return None
        return dict(kind="frame" if frames else "seconds",
                    delta=float(value)*(-1 if m[1].startswith("back") else 1)*(60 if m[3].startswith("minute") else 1))
    if target == text:
        return None
    m = re.fullmatch(r"(start|beginning|end)(?: of (?:the |this )?(sequence|timeline|selected clip|selection|clip))?",target)
    if m:
        return dict(kind="edge", end=m[1]=="end", scope=m[2] or "timeline")
    if target in ("in point","out point"):
        return dict(kind=target.split()[0])
    m = re.fullmatch(r"clip (?:number )?([1-9]\d*)(?: on ([va])\s*([1-9]\d*))?",target)
    if m:
        return dict(kind="number", number=int(m[1]), audio=m[2]=="a",track=int(m[3] or 0))
    m = re.fullmatch(r"marker (?:called |named )?(.+)",target)
    if m:
        return dict(kind="named",name=m[1])
    return None


def _proxy_summary(data):
    mode = {True:"on",False:"off"}.get(data.get("enabled"),"unknown")
    items = data["items"]
    issues = [row for row in items if row["status"] != "ready"]
    offline = sum(row["offline"] for row in items)
    message = f"Proxy playback {mode} · {len(items)-len(issues)}/{len(items)} sources ready"
    if offline:
        message += f" · {offline} originals offline"
    if issues:
        message += " · " + ", ".join(f"{r['name']} ({r['status']})" for r in issues[:3])
        if len(issues)>3:
            message += f" +{len(issues)-3} more"
    return message


def _record(label: str, steps: int, inverse: dict | None = None) -> None:
    """Put one Nimbus op on the operation stack (editing.core.HISTORY, saved to disk) so 'undo that' undoes exactly it."""
    try:
        from editing.core import HISTORY
        HISTORY.push(label, steps, inverse=inverse)
    except Exception:  # noqa: BLE001  (a failed note must never fail the edit)
        pass


def _undo_last() -> str:
    """'undo that': take back exactly the last Nimbus op, by its own inverse or by Premiere's undo once per step it made. With no
    Nimbus op on the stack (never made one, or the record is gone) it steps Premiere back ONCE and says that is all it did."""
    try:
        from editing import core as ecore, undo as eundo
    except Exception:  # noqa: BLE001
        ecore = eundo = None
    if ecore is not None and ecore.HISTORY.items:
        ctx = ecore.Context()
        try:
            return eundo.undo_ops(ctx, "last")
        except ecore.SkillError as e:
            raise PremiereError(str(e)) from e
    call("undo")
    return "Stepped Premiere back one action (I have no edit of my own to take back)"


def quick(what: str, arg: str = "") -> str:
    """The instant commands' work; returns what to tell the user."""
    if what == "health":
        return _health_text(readiness())
    if what == "connect":
        return _connect_app(arg)
    if what == "navigate":
        try:
            move = json.loads(arg)
        except ValueError as exc:
            raise PremiereError("Invalid navigation request") from exc
        result = call("nimbusNavigate",move,timeout=10)
        return f"Playhead at {result['seconds']:.3f} s · frame {result['frame']}"
    if what == "proxy_status":
        return _proxy_summary(call("nimbusProxyInventory",{"scope":arg},timeout=10))
    if what == "proxy":
        if arg not in ("on","off"):
            raise PremiereError("Choose proxy playback on or off")
        result = call("toggleProxies",{"enabled":arg=="on"},timeout=5)
        if not result.get("verified") or result.get("proxiesEnabled") != (arg=="on"):
            raise PremiereError("Premiere did not confirm proxy playback")
        return "Proxy playback on for linked media" if arg=="on" else "Proxy playback off"
    if what == "marker":
        t = _playhead()
        r = call("addSequenceMarker", {"time": t, "name": arg})
        # Premiere may not make a marker its own undo step: Ctrl+Z would then undo the edit BEFORE it. The marker has its own way back.
        _record("Add marker", 0, {"kind": "markers", "items": [{"time": float(r.get("time", t)) if isinstance(r, dict) else t, "name": arg}]})
        return f"Marker added at {t:.2f} s"
    if what == "cut":
        t = _playhead()
        r = call("razorAllTracks", {"time": t})
        n = int(r.get("tracksRazored") or 0) if isinstance(r, dict) else 0
        if n < 1:
            raise PremiereError("There is nothing to cut at the playhead: no unlocked track has a clip under it")
        _record("Cut all tracks", n)           # one Premiere undo step per track that was razored
        return f"Cut {n} track{'s' if n != 1 else ''} at {t:.2f} s"
    if what == "save":
        call("saveProject")
        return "Project saved"
    if what == "undo":
        return _undo_last()
    if what == "length":
        st = call("getProjectState", timeout=10)
        seqs, i = st.get("sequences") or [], st.get("activeSequenceIndex")
        seq = next((q for q in seqs if q.get("index") == i), None)
        if seq is None:
            raise PremiereError("no sequence is open")
        d = float(seq.get("durationSeconds") or 0)
        fps = float(seq.get("fps") or 0)
        h, m, sec = int(d // 3600), int(d % 3600 // 60), int(d % 60)
        tc = f"{h:02d}:{m:02d}:{sec:02d}" + (f":{int(round((d - int(d)) * fps)):02d}" if fps else "")
        return f"{seq.get('name') or 'The sequence'} is {d:g} s long ({tc})"
    if what == "goto":
        s = _seconds(arg)
        if s is None:
            raise PremiereError(f"not a time: {arg}")
        call("setPlayheadPosition", {"seconds": s})
        return f"Playhead at {s:g} s"
    raise PremiereError(f"unknown quick command {what}")


QUICK = [
    (re.compile(r"^(?:add|drop|put|place|set)\s+(?:a\s+)?marker(?:\s+here)?(?:\s+(?:called|named|saying)\s+(.+))?$"), "marker"),
    # "how long is this sequence": the bridge knows the active sequence's length; a screenshot guess named the wrong sequence
    (re.compile(r"^(?:how long is|what(?:'s| is) the (?:length|duration) of|(?:tell me |show )?(?:the )?(?:length|duration) of) (?:this|the|my)(?: current| active)? (?:sequence|timeline|edit)$"), "length"),
    (re.compile(r"^(?:cut|split|razor|slice)(?:\s+(?:it|this|everything|all tracks))?\s+(?:here|at the playhead|now)$"), "cut"),
    (re.compile(r"^(?:add an edit|add edit)(?:\s+here)?$"), "cut"),
    (re.compile(r"^save(?:\s+(?:the|my|this))?\s+project$"), "save"),
    (re.compile(r"^(?:undo|undo that|undo the last (?:edit|change|thing))$"), "undo"),
    (re.compile(r"^(?:go|jump|skip|move(?: the playhead)?)\s+to\s+((?:\d[\d:.]*\s*(?:(?:h|hours?|m|min|mins|minutes?|s|sec|secs|seconds?)\b)?\s*(?:and\s+)?)+)$"), "goto"),
]


def match_quick(text: str) -> tuple[str, str] | None:
    """(what, argument) for an instant Premiere command; the argument keeps the user's capitals."""
    t = text.strip().rstrip(".!?").strip()
    t = re.sub(r"^(?:please |can you |could you )","",t,flags=re.I)
    low = re.sub(r"\s+", " ", t.lower())
    m = re.fullmatch(r"(?:(?:connect|link|hook up|set ?up|reconnect)(?: nimbus)? (?:to|with) |reconnect )(?:adobe )?(premiere(?: pro)?|after effects|ae)(?: (?:panel|bridge|connection))?",low)
    if m:
        return "connect","after effects" if m.group(1) in ("ae","after effects") else "premiere"
    if re.fullmatch(r"(?:(?:check|verify|test|diagnose) (?:the )?premiere(?: pro)?(?: connection| bridge| status)?|is premiere(?: pro)? (?:connected|ready|responding)|premiere status)",low):
        return "health",""
    if re.fullmatch(r"(?:(?:turn|switch) on (?:the )?|enable |use |switch to )(?:proxies|proxy playback|proxy media)|(?:proxies|proxy playback) on|turn proxies on",low):
        return "proxy","on"
    if re.fullmatch(r"(?:(?:turn|switch) off (?:the )?|disable )(?:proxies|proxy playback)|(?:proxies|proxy playback) off|turn proxies off|(?:use|switch (?:back )?to) (?:the )?(?:originals|original media|full[ -]resolution media)",low):
        return "proxy","off"
    if re.fullmatch(r"(?:check |show |audit )?(?:missing proxies|proxy status|proxies)(?: (?:for|on) (?:the )?(?:selected clips|this clip|timeline|sequence))?|are proxies (?:on|enabled)|which clips (?:need|are missing) proxies",low):
        return "proxy_status", "selected" if "selected" in low else "one" if "this clip" in low else "all"
    move = _navigation(low)
    if move:
        return "navigate",json.dumps(move)
    for rx, what in QUICK:
        m = rx.match(t.lower())
        if m:
            return what, (t[m.start(1):m.end(1)].strip() if m.groups() and m.group(1) else "")
    return None


_CLIP_GRADE = re.compile(
    r"(?:auto[- ]?(?:grade|correct)|(?:colou?r[- ])?(?:grade|correct)) (?:just |only )?"
    r"(?P<target>(?:all (?:of )?(?:(?:the|these|my) )?(?:video )?clips|every (?:video )?clip|"
    r"(?:all )?(?:(?:the|my) )?selected (?:video )?clips?|these clips|"
    r"(?:this|the current|current|a single|one|the) (?:video )?clip|"
    r"(?:the )?clip (?:under|at) (?:the )?playhead|clip (?:number )?\d+|"
    r"(?:the )?(?:first|second|third|last) clip))"
    r"(?: on (?:video track |track |v)(?P<track>\d+))?"
    r"(?: (?:in|on|of) (?:(?:this|the|my) )?(?:sequence|timeline|premiere(?: pro)?))?"
    r"(?P<scan> scene by scene| shot by shot| individually| separately)?"
    r"(?: (?:with |using )?(?P<look>teal[- ]orange|warm|cool|film fade|bleach bypass|b&w|matte))?"
    r"(?: at (?P<strength>\d+)%?)?"
)


def clip_grade_request(text, in_premiere=False):
    """Recognize explicit timeline scopes before the generic local file commands."""
    text = re.sub(r"^(?:do |apply )?colou?r (?:correction|grading) (?:on |to |for )?", "color correct ", text)
    if in_premiere or re.search(r"\bin premiere(?: pro)?\b", text):
        text = re.sub(r"^((?:colou?r[- ])?(?:grade|correct)|auto[- ]?(?:correct|grade)) (?:this|the|my) video\b",
                      r"\1 this clip", text)
        text = re.sub(r"^(colou?r correct|(?:colou?r )?grade|auto[- ]?correct)(?: this(?: one)?| it)?$", r"\1 this clip", text)
        text = re.sub(r"^(colou?r correct|(?:colou?r )?grade) all (?:of )?them$", r"\1 all clips", text)
    match = _CLIP_GRADE.fullmatch(text)
    if not match:
        return None
    target = match["target"]
    number = None
    if "selected" in target or target == "these clips":
        scope = "selected" if target.endswith("clips") else "selected_one"
    elif "playhead" in target:
        scope = "playhead"
    elif target.startswith(("all ", "every ")):
        scope = "all"
    elif target.startswith("clip ") or target.endswith(("first clip","second clip","third clip","last clip")):
        scope = "number"
        number = (int(target.split()[-1]) if target.startswith("clip ") else
                  {"first":1,"second":2,"third":3,"last":-1}[target.split()[-2]])
    else:
        if not in_premiere and not match["track"] and not re.search(r"\b(premiere|timeline|sequence)\b",text):
            return None  # retain standalone file grading outside Premiere
        scope = "one"
    args = dict(op="sequence_grade", scope=scope, detect_cuts=match["scan"] in (" scene by scene"," shot by shot"),
                look=(match["look"] or "").replace("teal orange","teal-orange"),
                strength=int(match["strength"] or 100))
    if number is not None:
        args["number"] = number
    if match["track"]:
        args["track"] = int(match["track"])
    return args


def grade_targets(snapshot, args):
    """Resolve against one read of the timeline. Never broaden an empty selection."""
    clips = sorted(snapshot["clips"], key=lambda c:(c["start"],c["trackIndex"],c.get("index",0)))
    scope = args.get("scope","all")
    if "track" in args:
        track = int(args["track"])
        clips = [c for c in clips if c["trackIndex"] == track-1]
        if not clips:
            raise PremiereError(f"No clips on video track V{track}.")
    selected = set(snapshot.get("selected",[]))
    chosen = [c for c in clips if f"{c['trackIndex']}:{c.get('index')}" in selected]
    if scope == "all":
        return clips
    if scope == "number":
        n = int(args["number"])
        if not (1 <= n <= len(clips) or (n == -1 and clips)):
            raise PremiereError("That clip number is outside the timeline.")
        return [clips[n-1 if n > 0 else -1]]
    if scope == "selected":
        if not chosen:
            raise PremiereError("Select the video clips to grade in Premiere.")
        return chosen
    if scope not in ("selected_one","one","playhead"):
        raise PremiereError("Choose all clips, selected clips or one clip.")
    if scope == "playhead" or (scope == "one" and not chosen):
        if scope == "one" and len(clips) == 1:
            return clips
        head = snapshot.get("playhead")
        chosen = [c for c in clips if head is not None and c["start"] <= head < c["end"]]
    if len(chosen) != 1:
        raise PremiereError("Select exactly one video clip in Premiere, or say ‘grade all clips’.")
    return chosen


def selected_video():
    """Capture the selection so a later approval cannot silently target a different clip."""
    clips = [c for c in call("getSelectedClips").get("clips", []) if c.get("trackType") == "video"]
    if len(clips) != 1 or not os.path.isfile(unmap_path(clips[0].get("mediaPath") or "")):
        raise PremiereError("Select one video clip with online source media in Premiere.")
    return clips[0]


def apply_grade(clip, lut):
    if selected_video() != clip:
        raise PremiereError("Selection changed. Preview the selected clip again.")
    return call("lumetriApplyLUT", {"trackIndex": clip["trackIndex"], "clipIndex": clip["index"],
                                    "lutPath": map_path(str(lut))})
