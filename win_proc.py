"""Windows process model for the Nimbus daemon: hidden consoles, killing whole process trees, a job object that ends every
child when the daemon dies, console-close handling and the one-daemon-at-a-time lock.

Everything here is safe to import anywhere: off Windows the helpers do the plain POSIX thing or nothing. The Win32 calls
are made lazily, so tests can swap `ctypes.windll` for a fake. Not exercised on a real Windows machine yet."""
from __future__ import annotations

import subprocess
import sys

WIN = sys.platform.startswith("win")
NO_WINDOW = 0x08000000   # CREATE_NO_WINDOW: no console flashing up
NEW_CONSOLE = 0x00000010  # CREATE_NEW_CONSOLE

_JOB = None          # handle of the kill-on-close job (kept alive for the whole run)
_MUTEX = None        # handle of the single-instance mutex
_HANDLER = None      # the console handler callback (must not be garbage collected)


def popen_flags() -> dict:
    """Keyword arguments that keep a child's console hidden on Windows (empty elsewhere)."""
    return {"creationflags": NO_WINDOW} if WIN else {}


def kill_tree(proc, wait: float = 3.0) -> None:
    """End a child and everything it started. On Windows terminate() only ends the process itself, so a
    `cmd.exe /c claude.cmd` wrapper dies and its grandchild keeps running: taskkill /T takes the whole tree."""
    if proc is None:
        return
    try:
        if proc.poll() is not None:
            return
    except Exception:  # noqa: BLE001
        return
    if WIN:
        try:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, timeout=wait,
                           creationflags=NO_WINDOW, stdin=subprocess.DEVNULL)
            return
        except Exception:  # noqa: BLE001  (taskkill missing or slow: fall back to the process itself)
            pass
    try:
        proc.terminate()
    except Exception:  # noqa: BLE001
        pass


def adopt_kill_on_close_job() -> bool:
    """Put this process in a job object whose children all die when it does, even when it is killed hard (task manager,
    the bar crashing, logoff) and no atexit or signal handler can run. Children inherit the job automatically."""
    global _JOB
    if not WIN or _JOB is not None:
        return _JOB is not None
    try:
        import ctypes
        from ctypes import wintypes
        k = ctypes.windll.kernel32
        k.CreateJobObjectW.restype = wintypes.HANDLE
        k.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k.GetCurrentProcess.restype = wintypes.HANDLE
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
            return False
        if not k.AssignProcessToJobObject(job, k.GetCurrentProcess()):  # fails on Windows 7 inside another job
            return False
        _JOB = job
        return True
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
        return bool(ctypes.windll.kernel32.SetConsoleCtrlHandler(_HANDLER, True))
    except Exception:  # noqa: BLE001
        return False


def acquire_single_instance(name: str = "Local\\NimbusDaemon", wait: float = 6.0) -> bool:
    """True when this is the only daemon. A restarting bar may start the new one a moment before the old one has
    finished exiting, so wait a little before giving up. Always True off Windows (nothing to check there)."""
    global _MUTEX
    if not WIN:
        return True
    import ctypes
    import time
    from ctypes import wintypes
    k = ctypes.windll.kernel32
    k.CreateMutexW.restype = wintypes.HANDLE
    k.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    end = time.time() + wait
    while True:
        h = k.CreateMutexW(None, False, name)
        if h and k.GetLastError() != 183:  # ERROR_ALREADY_EXISTS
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
