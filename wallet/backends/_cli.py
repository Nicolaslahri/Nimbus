# SPDX-License-Identifier: MIT
# Copyright (c) Nimbus contributors. See LICENSE.
"""Shared plumbing for the password-manager CLI adapters (bw, keepassxc-cli, op).

Rules every adapter inherits from here:
  * the binary is found once, by absolute path, and pinned by SHA-256 on first use (trust on first use);
  * it runs with shell=False and a scrubbed environment (a short allow-list, nothing inherited by accident);
  * secrets go to the child by stdin or by a private environment variable, NEVER in argv. run_cli() refuses to start
    when a value the caller declared secret appears in any argv element;
  * stderr text is never copied into exceptions or logs (it can echo input); failures are classified into fixed
    messages by the adapter;
  * nothing is bundled or imported from these tools: they are separate processes (bw is GPL-3.0)."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from typing import Callable, Iterable, Mapping, Optional, Sequence

from ..config import atomic_write, wallet_dir
from ..models import WalletError
from .base import BackendUnavailable, Locked

MAX_OUTPUT = 64 * 1024 * 1024
_ENV_ALLOW = ("PATH", "HOME", "USERPROFILE", "SYSTEMROOT", "SystemRoot", "COMSPEC", "TEMP", "TMP", "TMPDIR", "LANG",
              "LC_ALL", "LC_CTYPE", "APPDATA", "LOCALAPPDATA", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS",
              "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "DISPLAY", "WAYLAND_DISPLAY")
# Never let these through, even if a caller asks: they weaken TLS or enable debug output that can echo secrets.
_ENV_NEVER = frozenset({"NODE_TLS_REJECT_UNAUTHORIZED", "BITWARDENCLI_DEBUG", "NODE_OPTIONS", "NODE_DEBUG", "DEBUG",
                        "OP_DEBUG", "LD_PRELOAD", "LD_LIBRARY_PATH", "DYLD_INSERT_LIBRARIES", "PYTHONPATH"})


class BinaryChanged(BackendUnavailable):
    """The pinned CLI binary has a different hash or path than the one the user approved."""


class SecretInArgv(WalletError):
    """A value declared secret was about to be placed on a command line. Programming error; nothing was run."""


class CliTimeout(BackendUnavailable):
    pass


@dataclass
class CliResult:
    returncode: int
    stdout: bytes
    stderr: str       # lower-cased, truncated; for classification only, never shown or logged

    @property
    def ok(self) -> bool:
        return self.returncode == 0


# ---------------------------------------------------------------- binary pinning

def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _check_binary_file(path: str) -> None:
    if not os.path.isabs(path):
        raise BackendUnavailable("the CLI path must be absolute")
    try:
        st = os.stat(path)
    except OSError:
        raise BackendUnavailable("the CLI binary is not readable") from None
    if not stat.S_ISREG(st.st_mode) or not os.access(path, os.X_OK):
        raise BackendUnavailable("the CLI path is not an executable file")
    if sys.platform != "win32":
        if st.st_mode & 0o022:
            raise BackendUnavailable("the CLI binary is writable by other users; refusing to run it")
        if st.st_uid not in (0, os.getuid()):
            raise BackendUnavailable("the CLI binary belongs to another user; refusing to run it")
        parent = os.stat(os.path.dirname(path))
        if parent.st_mode & 0o022 and not parent.st_mode & stat.S_ISVTX:
            raise BackendUnavailable("the CLI binary sits in a directory other users can write to; refusing to run it")


class BinaryPins:
    """Trust-on-first-use pins: {name: {path, sha256}} in a small JSON file (no secrets). A changed binary (an update,
    or a swap by malware) is refused until the user re-approves it with approve()."""

    def __init__(self, path: Optional[str] = None) -> None:
        self.path = path or os.path.join(wallet_dir(), "binary-pins.json")
        self._lock = threading.RLock()
        self._sig: dict[str, tuple] = {}

    def _load(self) -> dict:
        try:
            with open(self.path, encoding="utf-8") as f:
                d = json.load(f)
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self, d: dict) -> None:
        atomic_write(self.path, json.dumps(d, indent=2).encode())

    def _hash(self, path: str) -> str:
        st = os.stat(path)
        sig = (path, st.st_ino, st.st_size, st.st_mtime_ns)
        with self._lock:
            cached = self._sig.get(path)
        if cached and cached[0] == sig:
            return cached[1]
        digest = _sha256_file(path)
        with self._lock:
            self._sig[path] = (sig, digest)
        return digest

    def resolve(self, name: str, configured: Optional[str] = None) -> str:
        """Absolute real path of the binary, verified against the pin (pinned on first use)."""
        found = configured or shutil.which(name)
        if not found:
            raise BackendUnavailable(f"{name} was not found; install it or set its path in the wallet settings")
        path = os.path.realpath(found)
        _check_binary_file(path)
        digest = self._hash(path)
        with self._lock:
            pins = self._load()
            pin = pins.get(name)
            if pin is None:
                pins[name] = {"path": path, "sha256": digest, "pinned": int(time.time())}
                self._save(pins)
                return path
        if pin.get("path") != path or pin.get("sha256") != digest:
            raise BinaryChanged(f"{name} is not the program you approved (path or contents changed). "
                                f"If you just updated it, approve it again in the wallet settings.")
        return path

    def approve(self, name: str, configured: Optional[str] = None) -> str:
        """User action: trust the binary as it is now."""
        found = configured or shutil.which(name)
        if not found:
            raise BackendUnavailable(f"{name} was not found")
        path = os.path.realpath(found)
        _check_binary_file(path)
        with self._lock:
            pins = self._load()
            pins[name] = {"path": path, "sha256": self._hash(path), "pinned": int(time.time())}
            self._save(pins)
        return path

    def forget(self, name: Optional[str] = None) -> None:
        with self._lock:
            pins = self._load()
            if name is None:
                pins = {}
            else:
                pins.pop(name, None)
            self._save(pins)


# ---------------------------------------------------------------- running

def clean_env(extra: Optional[Mapping[str, str]] = None, passthrough: Iterable[str] = ()) -> dict:
    env = {k: os.environ[k] for k in _ENV_ALLOW if k in os.environ}
    for k in passthrough:
        if k in os.environ:
            env[k] = os.environ[k]
    for k, v in (extra or {}).items():
        env[k] = v
    for k in list(env):
        if k in _ENV_NEVER:
            del env[k]
    return env


def _kill_tree(p: "subprocess.Popen") -> None:
    try:
        if sys.platform != "win32":
            os.killpg(p.pid, signal.SIGKILL)
        else:
            p.kill()
    except (OSError, ProcessLookupError):
        pass


def run_cli(binary: str, args: Sequence[str], *, env: Mapping[str, str], stdin: "bytes | None" = None,
            timeout: float = 30.0, forbidden: Sequence["bytes | str"] = (), cwd: Optional[str] = None) -> CliResult:
    """Run `binary args` with shell=False and exactly `env`. `forbidden` lists secret values that must not appear in
    argv; if one does, nothing is started."""
    argv = [binary, *args]
    blob = "\0".join(argv).encode("utf-8", "surrogateescape")
    for s in forbidden:
        raw = s.encode() if isinstance(s, str) else bytes(s)
        if len(raw) >= 4 and raw in blob:
            raise SecretInArgv("a secret value was about to be passed on a command line")
    kw: dict = {}
    if sys.platform != "win32":
        kw["start_new_session"] = True   # own process group so a timeout kills helpers too
    try:
        p = subprocess.Popen(argv, stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=dict(env), shell=False,
                             cwd=cwd or None, close_fds=True, **kw)
    except FileNotFoundError:
        raise BackendUnavailable("the CLI could not be started (not found)") from None
    except OSError:
        raise BackendUnavailable("the CLI could not be started") from None
    try:
        out, err = p.communicate(stdin, timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_tree(p)
        try:
            p.communicate(timeout=5)
        except Exception:  # noqa: BLE001
            pass
        raise CliTimeout("the CLI did not answer in time") from None
    if len(out) > MAX_OUTPUT:
        raise BackendUnavailable("the CLI returned an unexpectedly large answer")
    return CliResult(p.returncode, out, err[:2000].decode("utf-8", "replace").lower())


# ---------------------------------------------------------------- misc helpers

class Throttle:
    """After 5 wrong unlocks wait 1, 2, 4 ... s (max 300 s). The server enforces its own limits too."""

    def __init__(self, monotonic: Callable[[], float] = time.monotonic) -> None:
        self._mono = monotonic
        self.fails, self.until = 0, 0.0

    def check(self) -> None:
        now = self._mono()
        if now < self.until:
            raise Locked(f"too many wrong attempts; try again in {int(self.until - now) + 1} s")

    def failed(self) -> None:
        self.fails += 1
        if self.fails >= 5:
            self.until = self._mono() + min(300, 2 ** (self.fails - 5))

    def ok(self) -> None:
        self.fails, self.until = 0, 0.0


def private_dir(path: str) -> str:
    """Create (or verify) a directory only this user can enter."""
    os.makedirs(path, mode=0o700, exist_ok=True)
    if sys.platform != "win32":
        st = os.stat(path)
        if st.st_uid != os.getuid():
            raise BackendUnavailable("the private CLI data directory belongs to another user")
        if st.st_mode & 0o077:
            os.chmod(path, 0o700)
    return path


def load_options(name: str, path: Optional[str] = None) -> dict:
    """Non-secret per-backend options from wallet_dir()/backend-<name>.json. Missing or invalid means defaults."""
    path = path or os.path.join(wallet_dir(), f"backend-{name}.json")
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def opt_str(o: Mapping, key: str, default: Optional[str] = None, maxlen: int = 512) -> Optional[str]:
    v = o.get(key)
    return v if isinstance(v, str) and 0 < len(v) <= maxlen and "\0" not in v else default


def parse_json(b: bytes) -> object:
    try:
        return json.loads(b.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise BackendUnavailable("the CLI answered with something that is not JSON") from None


def parse_json_stream(b: bytes) -> list:
    """Concatenated JSON values (one per item), as `op item get -` prints them."""
    dec, s, i, out = json.JSONDecoder(), b.decode("utf-8", "replace"), 0, []
    while True:
        while i < len(s) and s[i].isspace():
            i += 1
        if i >= len(s):
            return out
        try:
            v, i = dec.raw_decode(s, i)
        except ValueError:
            raise BackendUnavailable("the CLI answered with something that is not JSON") from None
        out.append(v)


_ORIGIN_SPLIT = re.compile(r"[\s,;]+")


def split_origins(text: str) -> list:
    return [x for x in _ORIGIN_SPLIT.split(text.strip().lower()) if x]
