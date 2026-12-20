#!/usr/bin/env python3
"""The `nimbus` command line: talk to the running Nimbus daemon from a terminal, a Hyprland bind or a status bar.

    nimbus do "close chrome"          run a request (instant commands first, then the AI if needed)
    nimbus ask "summarize" < file     ask the AI, with stdin as the material
    nimbus status                     is the daemon up, which model, busy or idle
    --json     print the whole reply as one JSON object
    --no-ai    instant commands only (never wakes the model); exit 4 when no instant command matches

Exit codes: 0 ok, 1 the task failed, 2 bad usage, 3 Nimbus is not running, 4 no instant command matched (--no-ai),
5 Nimbus is busy with another task, 6 timed out, 7 refused (bad token).

Transport. Linux/macOS: a unix socket `$XDG_RUNTIME_DIR/nimbus.sock`, mode 600, in a runtime dir only you can use
(falls back to `$TMPDIR/nimbus-<uid>/`). Windows: a TCP port on 127.0.0.1 only, guarded by a random token kept in
`%APPDATA%\\nimbus\\cli.json` (the daemon rewrites both each start). The wire format is one JSON line each way:

    request  {"v": 1, "verb": "do" | "ask" | "status", "text": str, "stdin": str, "no_ai": bool, "timeout": float,
              "token": str (TCP only)}
    reply    {"v": 1, "ok": bool, "code": int, "how": "instant" | "ai" | "status", "say": str, "cards": [...],
              "error": str, "ms": int, ...}

The AI is told to ask before deleting (the daemon's confirm prompt appears in the bar); the CLI never answers it.
"""
from __future__ import annotations

import argparse
import hmac
import json
import os
import secrets
import socket
import stat
import sys
import threading
import time

WIN = sys.platform.startswith("win")
PROTOCOL = 1
MAX_LINE = 1_000_000          # bytes in one request or reply
MAX_STDIN = 60_000            # characters of stdin handed to the AI
DEFAULT_TIMEOUT = 120.0

OK, FAILED, USAGE, NOT_RUNNING, NO_MATCH, BUSY, TIMEOUT, DENIED = 0, 1, 2, 3, 4, 5, 6, 7


# ================================================================ where the daemon listens

def config_dir() -> str:
    home = os.path.expanduser("~")
    if WIN:
        return os.path.join(os.environ.get("APPDATA") or os.path.join(home, "AppData", "Roaming"), "nimbus")
    return os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(home, ".config")), "nimbus")


def socket_path() -> str:
    """The unix socket: in XDG_RUNTIME_DIR when there is one, else a private per-user folder in the temp dir."""
    run = os.environ.get("XDG_RUNTIME_DIR")
    if run and os.path.isdir(run):
        return os.path.join(run, "nimbus.sock")
    import tempfile
    uid = os.getuid() if hasattr(os, "getuid") else 0
    return os.path.join(tempfile.gettempdir(), f"nimbus-{uid}", "nimbus.sock")


def tcp_info_path() -> str:
    return os.path.join(config_dir(), "cli.json")


def _private_dir(path: str) -> None:
    """Make the folder, and when it is ours alone (the fallback one) make it mode 700."""
    os.makedirs(path, mode=0o700, exist_ok=True)
    if os.path.basename(path).startswith("nimbus-") and hasattr(os, "chmod"):
        os.chmod(path, 0o700)


# ================================================================ one line of JSON each way

def encode(obj: dict) -> bytes:
    return (json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")


def read_line(sock: socket.socket, limit: int = MAX_LINE) -> bytes:
    """Bytes up to the first newline; ValueError when the line is longer than `limit` or the peer sent nothing."""
    buf = b""
    while b"\n" not in buf:
        chunk = sock.recv(65536)
        if not chunk:
            break
        buf += chunk
        if len(buf) > limit:
            raise ValueError("message too long")
    line = buf.split(b"\n", 1)[0]
    if not line.strip():
        raise ValueError("empty message")
    return line


def reply(ok: bool, code: int = OK, **kw) -> dict:
    return {"v": PROTOCOL, "ok": ok, "code": code, **kw}


# ================================================================ server side: what a request does

def handle(req: object, backend, token: str | None = None) -> dict:
    """Pure request -> reply. `backend` has instant(text), ai(text, timeout) and status() (see DaemonBackend)."""
    if not isinstance(req, dict):
        return reply(False, USAGE, error="request must be a JSON object")
    if token is not None and not hmac.compare_digest(str(req.get("token", "")).encode(), token.encode()):
        return reply(False, DENIED, error="bad token")
    if req.get("v", PROTOCOL) != PROTOCOL:
        return reply(False, USAGE, error=f"protocol {req.get('v')} not supported (this is {PROTOCOL})")
    verb = req.get("verb")
    t0 = time.time()
    try:
        if verb == "status":
            return reply(True, how="status", **backend.status())
        text = str(req.get("text") or "").strip()
        if verb not in ("do", "ask"):
            return reply(False, USAGE, error=f"unknown verb {verb!r}")
        if not text:
            return reply(False, USAGE, error="nothing to do: give some text")
        no_ai = bool(req.get("no_ai"))
        if verb == "ask" and no_ai:
            return reply(False, USAGE, error="ask needs the AI: --no-ai only works with do")
        try:
            timeout = min(max(float(req.get("timeout") or DEFAULT_TIMEOUT), 1.0), 3600.0)
        except (TypeError, ValueError):
            return reply(False, USAGE, error="timeout must be a number")
        if verb == "do":
            r = backend.instant(text)
            if r is not None:
                r.setdefault("how", "instant")
                r["ms"] = round((time.time() - t0) * 1000)
                return {"v": PROTOCOL, **r}
            if no_ai:
                return reply(False, NO_MATCH, how="instant", error="no instant command matches", ms=round((time.time() - t0) * 1000))
        stdin = str(req.get("stdin") or "")
        if stdin:
            text = f"{text}\n\n--- input ---\n{stdin[:MAX_STDIN]}"
        r = backend.ai(text, timeout, ask=verb == "ask")
        r["ms"] = round((time.time() - t0) * 1000)
        return {"v": PROTOCOL, **r}
    except Exception as e:  # noqa: BLE001  one bad request must never take the daemon down
        return reply(False, FAILED, error=f"{type(e).__name__}: {e}")


class Server:
    """Listens on the unix socket (or a localhost TCP port with a token) and answers one request per connection."""

    def __init__(self, backend, path: str | None = None, tcp: bool | None = None) -> None:
        self.backend = backend
        self.tcp = WIN if tcp is None else tcp
        self.path = path or socket_path()
        self.token = secrets.token_hex(24) if self.tcp else None
        self.sock: socket.socket | None = None
        self.address: object = None
        self._stop = threading.Event()

    # -- lifecycle
    def start(self) -> object:
        if self.tcp:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.bind(("127.0.0.1", 0))
            self.address = s.getsockname()
            os.makedirs(os.path.dirname(tcp_info_path()), exist_ok=True)
            _write_private(tcp_info_path(), json.dumps({"host": "127.0.0.1", "port": self.address[1],
                                                         "token": self.token, "pid": os.getpid()}))
        else:
            _private_dir(os.path.dirname(self.path))
            if os.path.exists(self.path):
                if _alive(self.path):
                    raise OSError(f"another Nimbus already listens on {self.path}")
                os.unlink(self.path)  # left behind by a crash
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            old = os.umask(0o177)  # created 600 from the first instant, never briefly open
            try:
                s.bind(self.path)
            finally:
                os.umask(old)
            os.chmod(self.path, stat.S_IRUSR | stat.S_IWUSR)
            self.address = self.path
        s.listen(8)
        s.settimeout(0.5)
        self.sock = s
        threading.Thread(target=self._serve, daemon=True, name="nimbus-cli").start()
        return self.address

    def stop(self) -> None:
        self._stop.set()
        if self.sock:
            try:
                self.sock.close()
            except OSError:
                pass
        try:
            os.unlink(tcp_info_path() if self.tcp else self.path)
        except OSError:
            pass

    # -- connections
    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            threading.Thread(target=self._one, args=(conn,), daemon=True).start()

    def _one(self, conn: socket.socket) -> None:
        with conn:
            try:
                conn.settimeout(10)
                if not self.tcp and not _same_user(conn):
                    conn.sendall(encode(reply(False, DENIED, error="not your socket")))
                    return
                try:
                    req = json.loads(read_line(conn))
                except ValueError as e:
                    conn.sendall(encode(reply(False, USAGE, error=f"bad request: {e}")))
                    return
                conn.settimeout(None)
                conn.sendall(encode(handle(req, self.backend, self.token)))
            except OSError:
                pass


def _write_private(path: str, text: str) -> None:
    """Write a secret file that is 600 from the moment it exists."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    if hasattr(os, "chmod"):
        os.chmod(path, 0o600)


def _same_user(conn: socket.socket) -> bool:
    """On Linux the kernel tells us who connected; anyone but us is refused (the 600 mode already keeps them out)."""
    opt = getattr(socket, "SO_PEERCRED", None)
    if opt is None:
        return True  # macOS and others: the 600 socket in a 700 folder is the guard
    import struct
    try:
        pid, uid, gid = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, opt, struct.calcsize("3i")))
    except OSError:
        return False
    return uid == os.getuid()


def _alive(path: str) -> bool:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(1)
    try:
        s.connect(path)
        return True
    except OSError:
        return False
    finally:
        s.close()


# ================================================================ the daemon's side (the small hook in nimbusd.py)

class DaemonBackend:
    """Runs requests on the real daemon: instant commands through quick.py, everything else as a normal task."""

    def __init__(self, daemon, nimbusd) -> None:
        self.d, self.nd = daemon, nimbusd
        self.lock = threading.Lock()

    def status(self) -> dict:
        t = self.d.task
        busy = bool(t and getattr(t, "_running", False))
        return {"running": True, "pid": os.getpid(), "model": self.d.model, "busy": busy,
                "task": (getattr(t, "text", "") if busy else ""), "bridge": bool(self.d.bridge.up),
                "platform": sys.platform}

    def instant(self, text: str) -> dict | None:
        quick = self.nd.quick
        m = quick.match(self.nd.fix_names(text))
        if not m:
            return None
        cards: list[dict] = []
        says: list[str] = []

        def cap(ev, data):
            if ev == "card":
                cards.append(data)
            elif ev == "say":
                says.append(str(data))
        try:
            out = quick.run(m[1], cap)
        except quick.NeedInfo as q:  # asks something only the user knows: the bar's own flow handles the answer
            return reply(False, FAILED, how="instant", error=q.question, need_info=True)
        except Exception as e:  # noqa: BLE001
            return reply(False, FAILED, how="instant", error=str(e) or type(e).__name__)
        say = "\n".join(says) if says else str(out or m[0])
        return reply(True, how="instant", say=say, cards=cards, label=m[0])

    def ai(self, text: str, timeout: float, ask: bool = False) -> dict:
        if not self.lock.acquire(blocking=False):
            return reply(False, BUSY, how="ai", error="Nimbus is busy with another request")
        try:
            t = self.d.task
            if t and getattr(t, "_running", False):
                return reply(False, BUSY, how="ai", error="Nimbus is busy with another task")
            says: list[str] = []
            cards: list[dict] = []
            done = threading.Event()
            box: dict = {}

            def tap(ev, data):
                if ev == "say":
                    says.append(str(data))
                elif ev == "card":
                    cards.append(data)
                elif ev == "exit":
                    box.update(data if isinstance(data, dict) else {})
                    done.set()
            self.nd.add_tap(tap)
            try:
                self.d.start({"cmd": "run", "text": text, "mode": "drive", "ask_deletes": True})
                if not done.wait(timeout):
                    task = self.d.task
                    if task:
                        task.stop("nimbus CLI timed out")
                    return reply(False, TIMEOUT, how="ai", error=f"no answer after {timeout:g}s",
                                 say="\n".join(says), cards=cards)
            finally:
                self.nd.remove_tap(tap)
            ok = bool(box.get("ok"))
            out = reply(ok, OK if ok else FAILED, how="ai", say="\n".join(says), cards=cards)
            if not ok:
                out["error"] = str(box.get("error") or "failed")
            return out
        finally:
            self.lock.release()


def start_for_daemon(daemon, nimbusd) -> Server | None:
    """Called from Daemon.loop(): start listening, never raise (the bar must work even if the CLI cannot)."""
    try:
        srv = Server(DaemonBackend(daemon, nimbusd))
        srv.start()
        return srv
    except Exception:  # noqa: BLE001
        try:
            nimbusd.log_error("cli server")
        except Exception:  # noqa: BLE001
            pass
        return None


# ================================================================ client side

def connect(timeout: float | None = None) -> tuple[socket.socket, str | None]:
    """A connection to the daemon (and the token for TCP). Raises ConnectionError when it is not running."""
    try:
        if WIN or os.environ.get("NIMBUS_CLI_TCP"):
            with open(tcp_info_path(), encoding="utf-8") as f:
                info = json.load(f)
            s = socket.create_connection((info["host"], int(info["port"])), timeout=3)
            token = info.get("token")
        else:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(3)
            s.connect(os.environ.get("NIMBUS_SOCKET") or socket_path())
            token = None
    except (OSError, ValueError, KeyError) as e:
        raise ConnectionError("Nimbus is not running") from e
    s.settimeout(timeout)
    return s, token


def request(req: dict, wait: float = DEFAULT_TIMEOUT) -> dict:
    s, token = connect(wait + 15)
    with s:
        if token:
            req = {**req, "token": token}
        s.sendall(encode({"v": PROTOCOL, **req}))
        try:
            s.shutdown(socket.SHUT_WR)
        except OSError:
            pass
        try:
            return json.loads(read_line(s))
        except socket.timeout:
            return reply(False, TIMEOUT, error="timed out waiting for Nimbus")
        except ValueError as e:
            raise ConnectionError(f"bad reply from Nimbus: {e}") from e


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="nimbus", description="Talk to the running Nimbus assistant.",
                                epilog="Exit codes: 0 ok, 1 failed, 2 usage, 3 not running, 4 no instant match, "
                                       "5 busy, 6 timeout, 7 refused.")
    p.add_argument("--json", action="store_true", help="print the full reply as one JSON object")
    sub = p.add_subparsers(dest="verb", required=True)
    for name, hlp in (("do", "run a request (instant commands first, then the AI)"),
                      ("ask", "ask the AI; text on stdin is given to it as material")):
        s = sub.add_parser(name, help=hlp)
        s.add_argument("text", nargs="*", help="the request")
        s.add_argument("--json", action="store_true", dest="json_", help="print the full reply as one JSON object")
        s.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT, help="seconds to wait (default %(default)s)")
        if name == "do":
            s.add_argument("--no-ai", action="store_true", help="instant commands only; exit 4 if none matches")
    s = sub.add_parser("status", help="is Nimbus running, and what is it doing")
    s.add_argument("--json", action="store_true", dest="json_", help="print the full reply as one JSON object")
    return p


def main(argv: list[str] | None = None, stdin=None, out=None, err=None) -> int:
    out, err = out or sys.stdout, err or sys.stderr
    try:
        a = build_parser().parse_args(argv)
    except SystemExit as e:
        return USAGE if e.code not in (0, None) else OK
    want_json = a.json or getattr(a, "json_", False)
    req: dict = {"verb": a.verb}
    wait = DEFAULT_TIMEOUT
    if a.verb in ("do", "ask"):
        req["text"] = " ".join(a.text).strip()
        stdin = stdin if stdin is not None else sys.stdin
        if a.verb == "ask" and not stdin.isatty():
            req["stdin"] = stdin.read(MAX_STDIN + 1)[:MAX_STDIN]
        if not req["text"]:
            print("nimbus: give the request, e.g. nimbus do \"close chrome\"", file=err)
            return USAGE
        req["no_ai"] = bool(getattr(a, "no_ai", False))
        req["timeout"] = wait = a.timeout
    try:
        r = request(req, wait)
    except ConnectionError as e:
        if want_json:
            print(json.dumps(reply(False, NOT_RUNNING, error=str(e))), file=out)
        else:
            print(f"nimbus: {e}", file=err)
        return NOT_RUNNING
    code = int(r.get("code", OK if r.get("ok") else FAILED))
    if want_json:
        print(json.dumps(r, ensure_ascii=False), file=out)
    elif a.verb == "status":
        print(f"Nimbus is running ({r.get('model', '?')}), " + (f"busy: {r.get('task') or 'a task'}" if r.get("busy") else "idle"),
              file=out)
    elif r.get("ok"):
        if r.get("say"):
            print(r["say"], file=out)
    else:
        print(f"nimbus: {r.get('error') or 'failed'}", file=err)
        if r.get("say"):
            print(r["say"], file=out)
    return code


if __name__ == "__main__":
    sys.exit(main())
