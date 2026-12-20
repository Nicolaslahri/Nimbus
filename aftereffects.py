"""Adobe After Effects, edited by voice: the transport to its panel.

A small CEP panel runs inside After Effects (integrations/aftereffects/panel, adapted from the Premiere panel, which
is based on Ayush Ojha's MIT-licensed PremierPro MCP Bridge). It listens on 127.0.0.1:9812 (another address only when
~/.nimbus/aftereffects.json says so) for WebSocket messages that carry the shared bearer token and runs ExtendScript
functions from its host library through aeDispatch(name, argsJson). This module is the other end: it installs the panel
(like premiere.py), keeps one connection, and gives the skills call(fn, args).

The WebSocket client is premiere._WS, imported. Nothing here edits premiere.py.
"""
from __future__ import annotations

import glob
import hashlib
import inspect
import json
import os
import re
import shutil
import socket
import sys
import threading
import time
import uuid

import premiere

HERE = os.path.dirname(os.path.abspath(__file__))
PANEL_SRC = os.path.join(HERE, "integrations", "aftereffects", "panel")
HOST_EXTRAS = os.path.join(PANEL_SRC, "src", "host", "nimbus")
EXT_ID = "com.nimbus.aftereffects"
CONFIG_PATH = os.environ.get("NIMBUS_AE_CONFIG") or os.path.join(os.path.expanduser("~"), ".nimbus", "aftereffects.json")
DEFAULT_HOST, DEFAULT_PORT = "127.0.0.1", 9812
WIN = sys.platform.startswith("win")
MAC = sys.platform == "darwin"
CSXS_VERSIONS = range(9, 17)  # CEP 9 .. 16; keys for versions Adobe has not shipped are harmless
AE_EXE = "AfterFX.exe"
AERENDER_EXE = "aerender.exe"
TIMEOUT_TEXT = "After Effects did not answer: a dialog may be open"

Closed = premiere.Closed


class AEError(Exception):
    pass


# ================================================================ configuration

def load_config() -> dict:
    """~/.nimbus/aftereffects.json (or $NIMBUS_AE_CONFIG), or {} when missing or broken. Keys:
      host  where Nimbus connects (this side). Default 127.0.0.1; set it when After Effects runs on another machine.
      port  the panel's port, both sides. Default 9812.
      bind  the address the panel listens on (the After Effects side). Default 127.0.0.1."""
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


def resolve_config(env=None, cfg: dict | None = None) -> tuple[str, int]:
    """(host, port): environment first (NIMBUS_AE_HOST, NIMBUS_AE_PORT), then the config file, then the default."""
    env = os.environ if env is None else env
    cfg = load_config() if cfg is None else cfg
    host = str(env.get("NIMBUS_AE_HOST") or "").strip() or str(cfg.get("host") or "").strip() or DEFAULT_HOST
    port = _port(env.get("NIMBUS_AE_PORT")) or _port(cfg.get("port")) or DEFAULT_PORT
    return host, port


HOST, PORT = resolve_config()
_conn: dict = {"ws": None}


def reload_config() -> tuple[str, int]:
    """Read the environment and the config file again and drop the kept connection."""
    global HOST, PORT
    HOST, PORT = resolve_config()
    ws, _conn["ws"] = _conn.get("ws"), None
    if ws is not None:
        try:
            ws.close()
        except Exception:  # noqa: BLE001
            pass
    return HOST, PORT


def is_remote(host: str | None = None) -> bool:
    h = (HOST if host is None else host).strip().lower().strip("[]")
    return not (h in ("localhost", "::1", "") or re.fullmatch(r"127(?:\.\d{1,3}){3}", h))


def address() -> str:
    return f"[{HOST}]:{PORT}" if ":" in HOST else f"{HOST}:{PORT}"


def token() -> str:
    """The shared secret: the same file Premiere uses (premiere.token creates it)."""
    return premiere.token()


# ================================================================ where After Effects is

def _version_key(path: str) -> tuple:
    """Sort 'Adobe After Effects 2026' after '... 2025'; a Beta build sorts before any release."""
    m = re.search(r"(\d{4})", path)
    return (int(m.group(1)) if m else 0, path)


def app_path() -> str:
    """AfterFX.exe (Windows) or the .app (Mac), newest install; "" when not installed here, on a remote machine,
    or on an OS After Effects does not run on."""
    if is_remote():
        return ""
    if WIN:
        roots = [os.environ.get(v, "") for v in ("ProgramFiles", "ProgramW6432")] + [r"C:\Program Files"]
        hits: list[str] = []
        for root in dict.fromkeys(r for r in roots if r):
            hits += glob.glob(os.path.join(root, "Adobe", "Adobe After Effects*", "Support Files", AE_EXE))
        if hits:
            return sorted(hits, key=_version_key)[-1]
        return _registered_app_path()  # a non-default install folder
    if MAC:
        hits = glob.glob("/Applications/Adobe After Effects*/Adobe After Effects*.app")
        if hits:
            return sorted(hits, key=_version_key)[-1]
    return ""


def _registered_app_path() -> str:
    """Windows 'App Paths' entry for AfterFX.exe (covers installs outside Program Files)."""
    try:
        import winreg
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                with winreg.OpenKey(hive, r"Software\Microsoft\Windows\CurrentVersion\App Paths" "\\" + AE_EXE) as k:
                    path = winreg.QueryValueEx(k, "")[0]
                    if path and os.path.isfile(path):
                        return path
            except OSError:
                continue
    except Exception:  # noqa: BLE001
        pass
    return ""


def aerender_path() -> str:
    """aerender (command-line renderer), which sits beside AfterFX.exe on Windows and beside the .app on a Mac."""
    app = app_path()
    if not app:
        return ""
    if WIN:
        found = os.path.join(os.path.dirname(app), AERENDER_EXE)
    else:
        found = os.path.join(os.path.dirname(app.rstrip("/")), "aerender")
    return found if os.path.isfile(found) else ""


def ext_dir() -> str:
    if WIN:
        return os.path.join(os.environ.get("APPDATA", os.path.expanduser(r"~\AppData\Roaming")),
                            "Adobe", "CEP", "extensions", EXT_ID)
    return os.path.expanduser(f"~/Library/Application Support/Adobe/CEP/extensions/{EXT_ID}")


def ae_running() -> bool:
    """Is After Effects open on this machine. Never looks at local processes for a remote one."""
    if is_remote():
        return False
    try:
        import psutil
        return any(re.match(r"(?i)(afterfx|(adobe )?after effects)", p.info["name"] or "")
                   for p in psutil.process_iter(["name"]))
    except Exception:  # noqa: BLE001
        return False


def is_ae(app_title: str) -> bool:
    """Does this app name / window class / title look like After Effects."""
    return bool(re.search(r"(?i)after ?effects|afterfx", app_title or ""))


def window_is_ae(w: dict | None) -> bool:
    """Is this window After Effects' own. On Windows the owning executable decides (a Chrome tab titled 'After Effects
    tutorial' must not count); when it cannot be read, only the window class counts."""
    if not w:
        return False
    if WIN:
        exe = ""
        try:
            import winsys
            raw = w.get("address") or w.get("id")
            handle = int(raw) if isinstance(raw, int) else int(str(raw), 0)
            exe = winsys.window_exe(handle)
        except Exception:  # noqa: BLE001
            pass
        if exe:
            return exe.lower() == AE_EXE.lower()
        return is_ae(str(w.get("app") or w.get("class") or ""))
    return is_ae(str(w.get("app") or w.get("class") or "") + " " + str(w.get("title", "")))


# ================================================================ setup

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


def _allow_unsigned_panels() -> list:
    """CEP loads panels not signed by Adobe only when PlayerDebugMode is 1 (per user, per CEP version): CSXS 9..16.
    Returns the versions that could not be written."""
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
    if MAC:
        import subprocess
        for v in CSXS_VERSIONS:
            subprocess.run(["defaults", "write", f"com.adobe.CSXS.{v}", "PlayerDebugMode", "1"],
                           capture_output=True, timeout=10)
    return []


def host_source() -> str:
    """Every ExtendScript file in src/host/nimbus/*.jsx, in name order (00_core.jsx first), as one host file."""
    parts = []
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


def install(force: bool = False) -> str:
    """Put the panel where After Effects finds it. 'installed' (restart After Effects), 'current', or why not."""
    if is_remote():
        return (f"After Effects runs on {HOST}, not on this machine: install the Nimbus panel on that machine (start "
                f"Nimbus there once), then copy its token file to {premiere.TOKEN_PATH} here")
    if not (WIN or MAC):
        return "After Effects runs on Windows and macOS only"
    if not os.path.isdir(PANEL_SRC):
        return "the After Effects panel is missing from this Nimbus install"
    want = _panel_stamp(PANEL_SRC)
    dest = ext_dir()
    try:
        with open(os.path.join(dest, ".nimbus-stamp"), encoding="utf-8") as f:
            have = f.read().strip()
    except OSError:
        have = ""
    token()
    if have == want and not force:
        _allow_unsigned_panels()  # cheap, and survives a reset of Adobe's settings
        return "current"
    tmp = dest + ".new"
    shutil.rmtree(tmp, ignore_errors=True)
    shutil.copytree(PANEL_SRC, tmp)
    with open(os.path.join(tmp, "src", "host", "aftereffects.jsx"), "w", encoding="utf-8") as f:
        f.write(host_source())  # the skills' ExtendScript rides in the one file the loader evaluates
    with open(os.path.join(tmp, ".nimbus-stamp"), "w", encoding="utf-8") as f:
        f.write(want)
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
    except OSError as e:  # Windows: a running After Effects or a virus scanner can hold a file open
        shutil.rmtree(tmp, ignore_errors=True)
        return f"could not update the panel while After Effects is open ({e.__class__.__name__}); close After Effects and try again"
    _allow_unsigned_panels()
    return "installed"


def state() -> dict:
    """For the setup checklist: is After Effects here, is the panel installed, is it answering."""
    if is_remote():  # nothing to inspect locally: the panel either answers at HOST:PORT or it does not
        up = ping()
        return {"ae": True, "ae_panel": up, "ae_connected": up, "ae_running": up, "ae_host": HOST, "ae_port": PORT,
                "ae_note": "" if up else f"After Effects panel at {address()} did not answer"}
    if not app_path():
        return {"ae": False}
    installed = os.path.isfile(os.path.join(ext_dir(), ".nimbus-stamp"))
    up = installed and ping()
    return {"ae": True, "ae_panel": installed, "ae_connected": up, "ae_running": ae_running()}


# ================================================================ calls

_lock = threading.Lock()
_WS_TAKES_HOST = "host" in inspect.signature(premiere._WS.__init__).parameters
ON_CALL: list = []      # observers: fn(name, seconds, ok) after every call
last_call: dict = {}    # {"fn", "ms", "ok", "at"} of the newest call or ping

# Safe to send again when the connection dropped after the command left: they only read.
_READ_ONLY = re.compile(r"^(?:ae(?:Get|List|Read|Find|Snapshot|SetupProbe|Ping|Probe|Query|Describe|Info|Check|Which|Resolve|Peek)"
                        r"|aeBatchRead)")


def _say(text: str) -> str:
    """premiere._WS speaks of Premiere; this panel is After Effects."""
    return re.sub(r"Premiere( Pro)?", "After Effects", text)


def _connect(timeout: float):
    if _WS_TAKES_HOST:
        return premiere._WS(PORT, token(), min(timeout, 3.0), host=HOST)
    if is_remote():
        raise AEError("this Nimbus build cannot reach After Effects on another machine (premiere.py is older)")
    return premiere._WS(PORT, token(), min(timeout, 3.0))


def _why_down(e: Exception, connected: bool = True) -> str:
    if isinstance(e, socket.timeout) and connected:
        return TIMEOUT_TEXT
    if is_remote():
        return (f"After Effects panel at {address()} did not answer (is After Effects open on that machine, does its "
                f"{os.path.basename(CONFIG_PATH)} set \"bind\" to an address this machine can reach, and does "
                "its firewall allow the port?)")
    if isinstance(e, socket.timeout):
        return f"After Effects panel at {address()} did not answer"
    if not app_path():
        return "Adobe After Effects is not installed on this PC"
    if not os.path.isfile(os.path.join(ext_dir(), ".nimbus-stamp")):
        return "the Nimbus panel is not installed in After Effects yet"
    if not ae_running():
        return "After Effects is not running"
    return (f"After Effects panel at {address()} did not answer. After Effects is running: restart it once after the "
            "panel is installed, or open the panel from Window > Extensions > Nimbus for After Effects")


def _request(action: str, params: dict, timeout: float, stopped=None, retry_sent: bool = False) -> object:
    rid = uuid.uuid4().hex
    msg = json.dumps({"action": action, "params": params, "requestId": rid})
    for attempt in (0, 1):  # a kept connection may have died with After Effects: reconnect once
        ws = _conn["ws"]
        delivered = False
        try:
            if ws is None or ws.disconnected.is_set():
                ws = _conn["ws"] = _connect(timeout)
            ws.send_text(msg)
            delivered = True
            reply = ws.response(rid, timeout, stopped)
        except PermissionError as e:  # the panel refused the token: reconnecting will not help
            _conn["ws"] = None
            raise AEError(_say(str(e))) from e
        except (OSError, Closed, ValueError) as e:
            if _conn["ws"] is not None:
                _conn["ws"].close()
            _conn["ws"] = None
            if isinstance(e, InterruptedError):
                raise AEError(_say(str(e))) from e
            if isinstance(e, socket.timeout):
                raise AEError(_why_down(e, connected=delivered)) from e
            # A lost reply is not evidence that After Effects discarded the command: never run an edit twice.
            if delivered and action == "evalCommand" and not retry_sent:
                raise AEError("No confirmation from After Effects. Check the result (Edit > Undo History) "
                              "before retrying.") from e
            if attempt:
                raise AEError(_why_down(e, connected=delivered)) from e
            continue
        if not reply.get("success"):
            raise AEError(str(reply.get("error") or "After Effects reported a failure"))
        return reply.get("result")
    raise AEError("unreachable")


def _note_call(name: str, started: float, ok: bool) -> None:
    took = time.perf_counter() - started
    last_call.update(fn=name, ms=took * 1000.0, ok=ok, at=time.time())
    for seen in list(ON_CALL):
        try:
            seen(name, took, ok)
        except Exception:  # noqa: BLE001  (statistics must never break an edit)
            pass


def call(fn: str, args: dict | None = None, timeout: float = 30.0, *, stopped=None, retry: bool | None = None) -> object:
    """Run one host function by name with named arguments, e.g. call("aeSetupProbe") or call("aeBatch", {...}).
    Raises AEError. A command whose reply was lost is run again only when it reads (retry=None decides by name)."""
    if not re.fullmatch(r"[A-Za-z_$][\w$]*", fn or ""):
        raise AEError(f"not an After Effects function name: {fn!r}")
    deadline = time.monotonic() + timeout
    while not _lock.acquire(timeout=.15):
        if stopped and stopped():
            raise AEError("Cancelled")
        if time.monotonic() >= deadline:
            raise AEError("After Effects is still handling the previous command. Try again shortly.")
    started, ok = time.perf_counter(), False
    try:
        if stopped and stopped():
            raise AEError("Cancelled")
        again = bool(_READ_ONLY.match(fn)) if retry is None else retry
        out = _request("evalCommand", {"function_name": fn, "args_json": json.dumps(args or {})},
                       max(.1, deadline - time.monotonic()), stopped, retry_sent=again)
        ok = True
        return out
    finally:
        _lock.release()
        _note_call(fn, started, ok)


def ping() -> bool:
    """Is the panel answering. Never blocks behind a running command: a held lock counts as alive when connected."""
    try:
        if not _lock.acquire(blocking=False):
            ws = _conn["ws"]
            return bool(ws and not ws.disconnected.is_set())
        started, ok = time.perf_counter(), False
        try:
            _request("ping", {}, 1.5, retry_sent=True)
            ok = True
        finally:
            _lock.release()
            _note_call("ping", started, ok)
        return True
    except Exception:  # noqa: BLE001
        return False


def ping_ms(timeout: float = 1.5) -> float:
    """One round trip to the panel in milliseconds; raises AEError naming HOST:PORT when it does not answer."""
    if not _lock.acquire(timeout=timeout):
        raise AEError("After Effects is still handling the previous command. Try again shortly.")
    started, ok = time.perf_counter(), False
    try:
        _request("ping", {}, timeout, retry_sent=True)
        ok = True
        return (time.perf_counter() - started) * 1000.0
    finally:
        _lock.release()
        _note_call("ping", started, ok)
