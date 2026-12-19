"""Starting and stopping command-line brains (Claude Code, codex, mcode...) on Windows.

The pieces that differ from Linux:
 * npm installs a `name.cmd` shim, and running it through cmd.exe mangles quotes, caps the command line at 8191
   characters and leaves node running when only cmd.exe is killed. `launcher()` reads the shim and starts the real
   node script (or .exe) directly.
 * Killing a process only ends that process: `kill_tree()` ends its children too (taskkill /T).
 * A Job Object with "kill on close" ends every brain even when Nimbus is killed or crashes (`adopt()`).
 * Children inherit UTF-8 settings so their output is not cp1252.
Everything takes `win=` so the Linux test run can exercise the Windows branches.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys

WIN = sys.platform.startswith("win")
CREATE_NO_WINDOW = 0x08000000
CMD_LIMIT = 7000     # cmd.exe refuses lines over 8191 characters; leave room for the wrapper
EXEC_LIMIT = 30000   # CreateProcess refuses over 32767

_SHIM_JS = re.compile(r'"?(?:%~?dp0%?|%~?dp0)\\+([^"%\r\n]+?\.(?:c|m)?js)"?', re.I)
_SHIM_EXE = re.compile(r'"?(?:%~?dp0%?|%~?dp0)\\+([^"%\r\n]+?\.exe)"?', re.I)


def _read(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read(8192)
    except OSError:
        return ""


def shim_target(shim: str) -> list[str] | None:
    """For an npm/pnpm `.cmd` shim, the command that does the same without cmd.exe: [node, script.js] or [x.exe].
    None if the shim is not that kind."""
    text = _read(shim)
    base = os.path.dirname(os.path.abspath(shim))
    for m in _SHIM_JS.finditer(text):
        rel = m.group(1)
        if rel.lower().endswith("node.exe"):
            continue
        f = os.path.normpath(os.path.join(base, *re.split(r"[\\/]+", rel)))
        if os.path.exists(f):
            node = os.path.join(base, "node.exe")
            node = node if os.path.isfile(node) else (shutil.which("node") or "node")
            return [node, f]
    for m in _SHIM_EXE.finditer(text):
        rel = m.group(1)
        if rel.lower().endswith("node.exe"):
            continue
        f = os.path.normpath(os.path.join(base, *re.split(r"[\\/]+", rel)))
        if os.path.exists(f):
            return [f]
    return None


def launcher(exe: str, win: bool | None = None) -> list[str]:
    """The argv prefix that runs `exe`. Plain on Linux and for .exe; for a .cmd/.bat the real target if the shim can
    be read, else `cmd.exe /c exe`."""
    win = WIN if win is None else win
    if not win or not exe or not exe.lower().endswith((".cmd", ".bat")):
        return [exe]
    return shim_target(exe) or ["cmd.exe", "/c", exe]


def via_cmd(prefix: list[str]) -> bool:
    return bool(prefix) and os.path.basename(prefix[0]).lower() == "cmd.exe"


def arg_limit(prefix: list[str], win: bool | None = None) -> int:
    """How many characters a command line may hold with this launcher (a very large number off Windows)."""
    win = WIN if win is None else win
    if not win:
        return 1 << 30
    return CMD_LIMIT if via_cmd(prefix) else EXEC_LIMIT


def child_env(extra: dict | None = None) -> dict:
    """The environment for a brain: UTF-8 in and out whatever the Windows code page is."""
    env = {**os.environ, **(extra or {})}
    if WIN:
        env.setdefault("PYTHONUTF8", "1")
        env.setdefault("PYTHONIOENCODING", "utf-8")
        env.setdefault("LC_ALL", "C.UTF-8")  # Git-for-Windows tools under node honour it
    return env


def popen_flags(win: bool | None = None) -> dict:
    """creationflags for a hidden brain process (empty off Windows)."""
    return {"creationflags": CREATE_NO_WINDOW} if (WIN if win is None else win) else {}


def kill_tree(p, win: bool | None = None, run=subprocess.run) -> None:
    """End a process and everything it started. Falls back to a plain kill."""
    win = WIN if win is None else win
    try:
        if p is None or p.poll() is not None:
            return
    except Exception:  # noqa: BLE001
        return
    if win:
        try:
            run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True, timeout=5,
                creationflags=CREATE_NO_WINDOW)
        except Exception:  # noqa: BLE001
            pass
    try:
        if p.poll() is None:
            p.kill()
    except Exception:  # noqa: BLE001
        pass


_JOB = None


def _job():
    """One Job Object for the whole daemon, set to kill its processes when Nimbus's last handle to it closes
    (which Windows does when Nimbus exits for any reason, including a kill or a crash)."""
    global _JOB
    if _JOB is not None:
        return _JOB or None
    _JOB = False
    if not WIN:
        return None
    try:
        import ctypes
        from ctypes import wintypes as w
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateJobObjectW.restype = w.HANDLE
        k.CreateJobObjectW.argtypes = [w.LPVOID, w.LPCWSTR]
        k.SetInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD]

        class _Basic(ctypes.Structure):
            _fields_ = [("a", ctypes.c_int64), ("b", ctypes.c_int64), ("LimitFlags", w.DWORD), ("c", ctypes.c_size_t),
                        ("d", ctypes.c_size_t), ("e", w.DWORD), ("f", ctypes.c_size_t), ("g", w.DWORD), ("h", w.DWORD)]

        class _IO(ctypes.Structure):
            _fields_ = [(n, ctypes.c_uint64) for n in "abcdef"]

        class _Ext(ctypes.Structure):
            _fields_ = [("Basic", _Basic), ("IO", _IO), ("p", ctypes.c_size_t), ("j", ctypes.c_size_t),
                        ("pm", ctypes.c_size_t), ("jm", ctypes.c_size_t)]

        h = k.CreateJobObjectW(None, None)
        if not h:
            return None
        info = _Ext()
        info.Basic.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not k.SetInformationJobObject(h, 9, ctypes.byref(info), ctypes.sizeof(info)):
            return None
        _JOB = (k, h)
    except Exception:  # noqa: BLE001
        _JOB = False
    return _JOB or None


def adopt(p) -> bool:
    """Put a started brain into the kill-on-close job. Best effort; False if not possible."""
    j = _job()
    if not j:
        return False
    try:
        import ctypes
        from ctypes import wintypes as w
        k, h = j
        k.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
        return bool(k.AssignProcessToJobObject(h, w.HANDLE(int(p._handle))))
    except Exception:  # noqa: BLE001
        return False
