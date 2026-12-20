"""Windows process model for the Nimbus daemon: hidden consoles, running npm .cmd shims without cmd.exe (launcher), killing whole process trees, a job object that ends every
child when the daemon dies, console-close handling and the one-daemon-at-a-time lock.

Everything here is safe to import anywhere: off Windows the helpers do the plain POSIX thing or nothing. The Win32 calls
are made lazily, so tests can swap `ctypes.windll` for a fake. Not exercised on a real Windows machine yet."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys

WIN = sys.platform.startswith("win")
NO_WINDOW = 0x08000000   # CREATE_NO_WINDOW: no console flashing up
NEW_CONSOLE = 0x00000010  # CREATE_NEW_CONSOLE
CREATE_NO_WINDOW = NO_WINDOW
CMD_LIMIT = 7000     # cmd.exe refuses lines over 8191 characters; leave room for the wrapper
EXEC_LIMIT = 30000   # CreateProcess refuses over 32767

_K = None            # kernel32 with argument types
_JOB = None          # handle of the kill-on-close job (kept alive for the whole run)
_MUTEX = None        # handle of the single-instance mutex
_HANDLER = None      # the console handler callback (must not be garbage collected)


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
    """Keyword arguments that keep a child's console hidden on Windows (empty elsewhere)."""
    return {"creationflags": NO_WINDOW} if (WIN if win is None else win) else {}


def kill_tree(proc, wait: float = 3.0, win: bool | None = None, run=None) -> None:
    """End a child and everything it started. On Windows terminate() only ends the process itself, so a
    `cmd.exe /c claude.cmd` wrapper dies and its grandchild keeps running: taskkill /T takes the whole tree.
    `win` and `run` exist so tests on Linux can exercise the Windows branch."""
    if proc is None:
        return
    win = WIN if win is None else win
    try:
        if proc.poll() is not None:
            return
    except Exception:  # noqa: BLE001
        return
    if win:
        try:
            r = (run or subprocess.run)(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, timeout=wait,
                                        creationflags=NO_WINDOW, stdin=subprocess.DEVNULL)
            rc = getattr(r, "returncode", 0)
            if not (isinstance(rc, int) and rc != 0):  # winfix-r2:bar-install  (a refused or failed taskkill is not a kill)
                return
        except Exception:  # noqa: BLE001  (taskkill missing or slow: fall back to the process itself)
            pass
    try:
        (getattr(proc, "terminate", None) or proc.kill)()
    except Exception:  # noqa: BLE001
        pass


def _k32():
    """kernel32 with explicit argument and result types (64-bit handles are truncated to 32 bits without them) and
    private last-error tracking (ctypes.get_last_error), built once. Windows only."""
    global _K
    if _K is not None:
        return _K
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    H, D, B = wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL
    k.CreateJobObjectW.restype, k.CreateJobObjectW.argtypes = H, [ctypes.c_void_p, wintypes.LPCWSTR]
    k.SetInformationJobObject.restype = B
    k.SetInformationJobObject.argtypes = [H, ctypes.c_int, ctypes.c_void_p, D]
    k.AssignProcessToJobObject.restype, k.AssignProcessToJobObject.argtypes = B, [H, H]
    k.OpenProcess.restype, k.OpenProcess.argtypes = H, [D, B, D]
    k.CloseHandle.restype, k.CloseHandle.argtypes = B, [H]
    k.CreateMutexW.restype, k.CreateMutexW.argtypes = H, [ctypes.c_void_p, B, wintypes.LPCWSTR]
    k.SetConsoleCtrlHandler.restype, k.SetConsoleCtrlHandler.argtypes = B, [ctypes.c_void_p, B]
    _K = k
    return k


def install_kill_job() -> bool:
    """Create a job object whose processes all die when this one does, even when it is killed hard (task manager, the
    bar crashing, logoff) and no atexit or signal handler can run. Claude children are put in it with track_child().
    The daemon itself stays out of the job on purpose: apps Nimbus launches must outlive it."""
    global _JOB
    if not WIN:
        return False
    if _JOB is not None:
        return True
    try:
        import ctypes
        from ctypes import wintypes
        k = _k32()
        job = k.CreateJobObjectW(None, None)
        if not job:
            return False

        class BASIC(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class IO(ctypes.Structure):
            _fields_ = [(n, ctypes.c_uint64) for n in ("ReadOps", "WriteOps", "OtherOps", "ReadBytes", "WriteBytes",
                                                        "OtherBytes")]

        class EXT(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", BASIC), ("IoInfo", IO), ("ProcessMemoryLimit", ctypes.c_size_t),
                        ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                        ("PeakJobMemoryUsed", ctypes.c_size_t)]

        info = EXT()
        info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not k.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):  # ExtendedLimitInformation
            k.CloseHandle(job)
            return False
        _JOB = job  # never closed: the last handle goes when the daemon exits, which ends the job's processes
        return True
    except Exception:  # noqa: BLE001
        return False


def track_child(proc) -> bool:
    """Put a child (and so everything it starts) in the kill-on-close job. Needs Windows 8+ when the daemon itself
    runs inside another job (an installer or scheduler may start the bar that way)."""
    if not WIN or _JOB is None or proc is None:
        return False
    try:
        k = _k32()
        h = k.OpenProcess(0x0001 | 0x0100, False, proc.pid)  # PROCESS_TERMINATE | PROCESS_SET_QUOTA
        if not h:
            return False
        try:
            return bool(k.AssignProcessToJobObject(_JOB, h))
        finally:
            k.CloseHandle(h)
    except Exception:  # noqa: BLE001
        return False


def install_console_handler(callback) -> bool:
    """Call `callback()` when the console is closed or the user logs off or shuts down (Windows sends those as control
    events, never as SIGTERM). The callback runs on a system thread and has a few seconds before the process is ended."""
    global _HANDLER
    if not WIN:
        return False
    try:
        import ctypes
        from ctypes import wintypes
        k = _k32()
        proto = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)

        def handler(event):
            if event in (2, 5, 6):  # CTRL_CLOSE_EVENT, CTRL_LOGOFF_EVENT, CTRL_SHUTDOWN_EVENT
                try:
                    callback()
                except Exception:  # noqa: BLE001
                    pass
                return True
            return False
        _HANDLER = proto(handler)
        return bool(k.SetConsoleCtrlHandler(ctypes.cast(_HANDLER, ctypes.c_void_p), True))
    except Exception:  # noqa: BLE001
        return False


def instance_suffix(data: str | None = None) -> str:  # winfix-r2:bar-install
    """Empty for the normal install; "-<8 hex>" of the data folder when NIMBUS_DATA makes this a separate install, so a
    test install's mutexes, sign-in task and shortcuts never touch the real one's. windows\\install.ps1 computes the
    same value: SHA-1 of the lower-case full path (backslashes, no trailing one), first 8 hex digits."""
    import hashlib
    d = os.environ.get("NIMBUS_DATA", "") if data is None else data
    d = d.strip()
    if not d:
        return ""
    d = os.path.abspath(os.path.expanduser(d)).replace("/", "\\").rstrip("\\").lower()
    return "-" + hashlib.sha1(d.encode("utf-8")).hexdigest()[:8]


def acquire_single_instance(name: str | None = None, wait: float = 6.0) -> bool:
    """True when this is the only daemon. A restarting bar may start the new one a moment before the old one has
    finished exiting, so wait a little before giving up. Always True off Windows (nothing to check there)."""
    global _MUTEX
    if not WIN:
        return True
    name = name or "Local\\NimbusDaemon" + instance_suffix()  # winfix-r2:bar-install
    import ctypes
    import time
    k = _k32()
    end = time.time() + wait
    while True:
        h = k.CreateMutexW(None, False, name)
        if h and ctypes.get_last_error() != 183:  # ERROR_ALREADY_EXISTS
            _MUTEX = h
            return True
        if h:
            k.CloseHandle(h)
        if time.time() >= end:
            return False
        time.sleep(0.25)


def powershell_argv(command: str) -> list[str]:
    """argv that runs a PowerShell command with UTF-8 output (the default is the console code page, which garbles
    anything outside ASCII) and no profile or execution policy surprises."""
    return ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command",
            "[Console]::OutputEncoding=[Text.Encoding]::UTF8; $OutputEncoding=[Text.Encoding]::UTF8; " + command]


def adopt(proc) -> bool:
    """Put a started brain into the kill-on-close job (creating it first if needed). Same as track_child."""
    install_kill_job()
    return track_child(proc)
