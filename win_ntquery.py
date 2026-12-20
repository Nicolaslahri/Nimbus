"""One NtQuerySystemInformation(SystemProcessInformation) call lists every process with its CPU time and working set.

psutil.process_iter costs 700-900 ms per pass on Windows (a handle per process); this is one syscall, ~5 ms for 300
processes. Windows x64 only: snapshot() returns None anywhere else so callers fall back to psutil.
parse_processes() is pure (bytes in, dict out) so it is unit-tested with built buffers on any OS.
"""
from __future__ import annotations

import struct
import sys

# winfix-r3:sysinfo  SYSTEM_PROCESS_INFORMATION field offsets on x64
_OFF_NEXT = 0          # ULONG NextEntryOffset (0 = last entry)
_OFF_USER = 40         # LARGE_INTEGER UserTime   (100 ns units)
_OFF_KERNEL = 48       # LARGE_INTEGER KernelTime
_OFF_NAME_LEN = 56     # USHORT UNICODE_STRING.Length (bytes)
_OFF_NAME_PTR = 64     # PWSTR   UNICODE_STRING.Buffer (points inside the same buffer)
_OFF_PID = 80          # HANDLE UniqueProcessId
_OFF_WS = 144          # SIZE_T WorkingSetSize
_MIN_ENTRY = _OFF_WS + 8

STATUS_INFO_LENGTH_MISMATCH = 0xC0000004
_SYSTEM_PROCESS_INFORMATION = 5


def parse_processes(buf: bytes, base: int = 0) -> dict[int, tuple[str, float, int]]:
    """{pid: (image name, cpu seconds user+kernel, working set bytes)} from a SystemProcessInformation buffer.

    `base` is the address the buffer lived at: ImageName.Buffer holds absolute pointers into it. Malformed or
    truncated entries end the walk instead of raising. The idle process (pid 0, no name) is kept as ''."""
    out: dict[int, tuple[str, float, int]] = {}
    pos, n = 0, len(buf)
    while pos + _MIN_ENTRY <= n:
        nxt = struct.unpack_from("<I", buf, pos + _OFF_NEXT)[0]
        user, kernel = struct.unpack_from("<qq", buf, pos + _OFF_USER)
        nlen = struct.unpack_from("<H", buf, pos + _OFF_NAME_LEN)[0]
        nptr = struct.unpack_from("<Q", buf, pos + _OFF_NAME_PTR)[0]
        pid = struct.unpack_from("<Q", buf, pos + _OFF_PID)[0]
        ws = struct.unpack_from("<Q", buf, pos + _OFF_WS)[0]
        name = ""
        off = nptr - base
        if nlen and 0 <= off and off + nlen <= n:
            name = buf[off:off + nlen].decode("utf-16-le", "replace")
        out[pid] = (name, (user + kernel) / 1e7, ws)
        if not nxt:
            break
        pos += nxt
    return out


def snapshot() -> dict[int, tuple[str, float, int]] | None:
    """Live process list via ntdll, or None when unavailable (not Windows, not 64-bit, any error)."""
    if sys.platform != "win32" or struct.calcsize("P") != 8:
        return None
    try:
        import ctypes
        nt = ctypes.WinDLL("ntdll")
        fn = nt.NtQuerySystemInformation
        fn.argtypes = [ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong)]
        fn.restype = ctypes.c_long
        size = 1 << 20
        for _ in range(6):
            buf = ctypes.create_string_buffer(size)
            need = ctypes.c_ulong(0)
            st = fn(_SYSTEM_PROCESS_INFORMATION, buf, size, ctypes.byref(need)) & 0xFFFFFFFF
            if st == STATUS_INFO_LENGTH_MISMATCH:
                size = max(size * 2, need.value + (64 << 10))
                continue
            if st != 0:
                return None
            return parse_processes(buf.raw[:need.value or size], ctypes.addressof(buf))
    except Exception:  # noqa: BLE001
        return None
    return None
