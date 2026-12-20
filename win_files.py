"""Clipboard files, file dialogs, open-with, reveal, recycle bin and recent files, for Windows and Linux.

Everything that touches Windows is imported or called lazily, so this module imports (and the pure parts test)
anywhere. On Linux the same entry points use the desktop's own tools, so quick.py has one code path.
"""
from __future__ import annotations

import ctypes
import ntpath
import os
import re
import shutil
import struct
import subprocess
import sys
import urllib.parse

WIN = sys.platform == "win32"
HOME = os.path.expanduser("~")
NO_WINDOW = 0x08000000

CF_HDROP = 15


# ================================================================ clipboard: files

def hdrop_bytes(paths: list[str]) -> bytes:
    """A CF_HDROP payload: DROPFILES header (20 bytes, wide chars) then the paths, each NUL-ended, and a final NUL."""
    body = "".join(os.path.abspath(p) + "\0" for p in paths) + "\0"
    return struct.pack("<IiiII", 20, 0, 0, 0, 1) + body.encode("utf-16-le")


def parse_hdrop(data: bytes) -> list[str]:
    """The inverse of hdrop_bytes (and of what Explorer puts there). Honours the header's own offset and wide flag."""
    if len(data) < 20:
        return []
    off, _x, _y, _nc, wide = struct.unpack("<IiiII", data[:20])
    raw = data[off:]
    if wide:
        text = raw.decode("utf-16-le", "replace")
    else:
        text = _ansi(raw)
    return [p for p in text.split("\0") if p]


def _ansi(raw: bytes) -> str:
    """Bytes in the Windows ANSI code page ('mbcs' exists only on Windows; cp1252 stands in elsewhere)."""
    try:
        return raw.decode("mbcs", "replace")
    except LookupError:
        return raw.decode("cp1252", "replace")


def clipboard_files() -> list[str]:
    """The files currently copied (Ctrl+C in Explorer, or Nimbus's own copy). [] when the clipboard holds none."""
    if WIN:
        return _win_clip_files()
    for cmd in (["wl-paste", "-t", "text/uri-list"], ["xclip", "-selection", "clipboard", "-t", "text/uri-list", "-o"]):
        if shutil.which(cmd[0]):
            try:
                out = subprocess.run(cmd, capture_output=True, text=True, timeout=3, encoding="utf-8", errors="replace").stdout
            except (OSError, subprocess.SubprocessError):
                continue
            files = [urllib.parse.unquote(u[7:]) for u in out.splitlines() if u.startswith("file://")]
            if files:
                return files
    return []


def set_clipboard_files(paths: list[str]) -> None:
    """Put files on the clipboard so Ctrl+V in Explorer / a mail client pastes them."""
    paths = [os.path.abspath(p) for p in paths if os.path.exists(p)]
    if not paths:
        raise RuntimeError("no such file")
    if WIN:
        import winsys
        winsys._clip_put(CF_HDROP, hdrop_bytes(paths))
        return
    uris = "".join("file://" + urllib.parse.quote(p) + "\n" for p in paths)
    if shutil.which("wl-copy"):
        subprocess.run(["wl-copy", "-t", "text/uri-list"], input=uris, text=True, timeout=3, encoding="utf-8", errors="replace")
    elif shutil.which("xclip"):
        subprocess.run(["xclip", "-selection", "clipboard", "-t", "text/uri-list"], input=uris, text=True, timeout=3, encoding="utf-8", errors="replace")
    else:
        raise RuntimeError("no clipboard tool (install wl-clipboard or xclip)")


def _win_clip_files() -> list[str]:
    import winsys
    a = winsys.api()
    shell = ctypes.WinDLL("shell32", use_last_error=True)
    shell.DragQueryFileW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_wchar_p, ctypes.c_uint]
    shell.DragQueryFileW.restype = ctypes.c_uint
    winsys._open_clipboard()
    try:
        if not a.u.IsClipboardFormatAvailable(CF_HDROP):
            return []
        h = a.u.GetClipboardData(CF_HDROP)
        if not h:
            return []
        n = shell.DragQueryFileW(h, 0xFFFFFFFF, None, 0)
        out = []
        for i in range(n):
            ln = shell.DragQueryFileW(h, i, None, 0)
            buf = ctypes.create_unicode_buffer(ln + 1)
            shell.DragQueryFileW(h, i, buf, ln + 1)
            out.append(buf.value)
        return out
    finally:
        a.u.CloseClipboard()


# ================================================================ reveal / open with

def reveal(path: str) -> None:
    """Show the file selected in its folder (Explorer on Windows, the file manager on Linux)."""
    path = os.path.abspath(path)
    if not os.path.exists(path):
        raise RuntimeError(f"{os.path.basename(path)} is not there")
    if WIN:
        # explorer wants /select,"path" as ONE raw command line; a list would wrap the whole switch in quotes
        subprocess.Popen(f'explorer.exe /select,"{path}"', creationflags=NO_WINDOW)  # noqa: S603
        return
    uri = "file://" + urllib.parse.quote(path)
    if shutil.which("dbus-send"):
        r = subprocess.run(["dbus-send", "--session", "--dest=org.freedesktop.FileManager1", "--type=method_call",
                            "/org/freedesktop/FileManager1", "org.freedesktop.FileManager1.ShowItems",
                            f"array:string:{uri}", "string:"], capture_output=True, timeout=5)
        if r.returncode == 0:
            return
    folder = path if os.path.isdir(path) else os.path.dirname(path)
    subprocess.Popen(["xdg-open", folder], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _app_path(name: str) -> str | None:
    """An executable for an app name: PATH first, then the Windows 'App Paths' registry keys."""
    exe = shutil.which(name)
    if exe or not WIN:
        return exe
    try:
        import winreg
    except ImportError:
        return None
    leaf = name if name.lower().endswith(".exe") else name + ".exe"
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(root, r"Software\Microsoft\Windows\CurrentVersion\App Paths" + "\\" + leaf) as k:
                val = winreg.QueryValueEx(k, None)[0]
                val = os.path.expandvars((val or "").strip().strip('"'))
                if val and os.path.exists(val):
                    return val
        except OSError:
            continue
    return None


def open_with(path: str, app: str | None = None) -> str:
    """Open a file with a named app; with no app, the system's 'choose an app' dialog (Windows)."""
    path = os.path.abspath(path)
    if not os.path.exists(path):
        raise RuntimeError(f"{os.path.basename(path)} is not there")
    if not app:
        if WIN:
            subprocess.Popen(["rundll32.exe", "shell32.dll,OpenAs_RunDLL", path], creationflags=NO_WINDOW)
            return "Choose an app"
        raise RuntimeError("say which app to open it with")
    exe = _app_path(app.strip())
    if not exe:
        raise RuntimeError(f"I can't find {app}")
    kw = {"creationflags": NO_WINDOW} if WIN else {"start_new_session": True}
    subprocess.Popen([exe, path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw)  # noqa: S603
    return os.path.basename(exe)


# ================================================================ recycle bin

def trash(path: str) -> str:
    """Move to the Recycle Bin / trash (recoverable). Never deletes outright."""
    path = os.path.abspath(path)
    if not os.path.lexists(path):
        raise RuntimeError(f"{os.path.basename(path)} is not there")
    if WIN:
        _win_check_bin(path)  # winfix-r2:run-safety
    try:
        from send2trash import send2trash
        send2trash(path)
        return "send2trash"
    except ImportError:
        pass
    if WIN:
        _win_trash(path)
        return "SHFileOperation"
    for cmd in (["gio", "trash", path], ["trash-put", path]):
        if shutil.which(cmd[0]) and subprocess.run(cmd, capture_output=True, timeout=10).returncode == 0:
            return cmd[0]
    raise RuntimeError("no trash tool (install gio or trash-cli, or pip install send2trash)")


def _win_check_bin(path: str) -> None:
    """Network, removable and UNC locations have no Recycle Bin: Windows would delete outright, so refuse."""
    root = ntpath.splitdrive(path)[0]
    if not root or root.startswith("\\\\"):
        raise RuntimeError("that location has no Recycle Bin")
    try:
        kind = ctypes.windll.kernel32.GetDriveTypeW(root + "\\")
    except (AttributeError, OSError):
        return
    if kind != 3:  # DRIVE_FIXED
        raise RuntimeError(f"drive {root} has no Recycle Bin")


def _win_trash(path: str) -> None:
    if len(path) >= 260:
        # SHFileOperation cannot recycle long paths (a \\?\ path would be deleted outright), so refuse
        raise RuntimeError("that path is too long to move to the Recycle Bin")
    from ctypes import wintypes as w
    pack = 1 if ctypes.sizeof(ctypes.c_void_p) == 4 else 0  # the struct is packed on 32-bit only

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _pack_ = pack
        _fields_ = [("hwnd", w.HWND), ("wFunc", ctypes.c_uint), ("pFrom", w.LPCWSTR), ("pTo", w.LPCWSTR),
                    ("fFlags", ctypes.c_ushort), ("fAnyOperationsAborted", w.BOOL),
                    ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", w.LPCWSTR)]

    FO_DELETE, FOF_SILENT, FOF_ALLOWUNDO, FOF_NOERRORUI, FOF_WANTNUKEWARNING = 3, 0x4, 0x40, 0x400, 0x4000
    op = SHFILEOPSTRUCTW()
    op.wFunc = FO_DELETE
    op.pFrom = path + "\0"  # ctypes adds the second NUL: the list must end with a double NUL
    # WANTNUKEWARNING: if the bin cannot take it (too big), ask instead of deleting outright
    op.fFlags = FOF_ALLOWUNDO | FOF_WANTNUKEWARNING | FOF_SILENT | FOF_NOERRORUI
    sh = ctypes.WinDLL("shell32", use_last_error=True)
    sh.SHFileOperationW.argtypes = [ctypes.POINTER(SHFILEOPSTRUCTW)]
    sh.SHFileOperationW.restype = ctypes.c_int
    rc = sh.SHFileOperationW(ctypes.byref(op))
    if rc or op.fAnyOperationsAborted:
        raise RuntimeError(f"could not move it to the Recycle Bin (code {rc})")


# ================================================================ file dialogs

def pick_file(title: str = "Choose a file", folder: bool = False, patterns: str = "") -> str | None:
    """A native open dialog. Returns the chosen path, or None when cancelled. patterns: 'png;jpg' style list."""
    if WIN:
        return _win_pick(title, folder, patterns)
    for cmd in (["zenity", "--file-selection", "--title", title] + (["--directory"] if folder else []),
                ["kdialog", "--getexistingdirectory" if folder else "--getopenfilename", HOME]):
        if shutil.which(cmd[0]):
            r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
            return r.stdout.strip() or None
    raise RuntimeError("no file dialog tool (install zenity or kdialog)")


from win_ps import ps_quote as _ps_quote  # winfix-r2:quoting  (doubles all five PowerShell single-quote chars)


def _win_pick(title: str, folder: bool, patterns: str) -> str | None:
    if folder:
        script = ("Add-Type -AssemblyName System.Windows.Forms;"
                  "$d=New-Object System.Windows.Forms.FolderBrowserDialog;$d.Description=" + _ps_quote(title) + ";"
                  "if($d.ShowDialog() -eq 'OK'){$d.SelectedPath}")
    else:
        exts = [e.strip().lstrip("*.") for e in re.split(r"[;,\s]+", patterns) if e.strip()]
        flt = "All files|*.*"
        if exts:
            flt = "Files (" + ", ".join(exts) + ")|" + ";".join("*." + e for e in exts) + "|" + flt
        script = ("Add-Type -AssemblyName System.Windows.Forms;"
                  "$d=New-Object System.Windows.Forms.OpenFileDialog;$d.Title=" + _ps_quote(title) + ";"
                  "$d.Filter=" + _ps_quote(flt) + ";"
                  "if($d.ShowDialog() -eq 'OK'){$d.FileName}")
    import base64
    full = ("[Console]::OutputEncoding=[Text.Encoding]::UTF8;" + script)
    enc = base64.b64encode(full.encode("utf-16-le")).decode()
    # -STA: WinForms dialogs need a single-threaded apartment
    r = subprocess.run([shutil.which("powershell") or "powershell", "-NoProfile", "-NonInteractive", "-STA",
                        "-ExecutionPolicy", "Bypass", "-EncodedCommand", enc], capture_output=True,
                       creationflags=NO_WINDOW, stdin=subprocess.DEVNULL, timeout=600)
    out = (r.stdout or b"").decode("utf-8", "replace").strip()
    return out or None


# ================================================================ recent files

def recent_dir() -> str:
    return os.path.join(os.environ.get("APPDATA") or os.path.join(HOME, "AppData", "Roaming"),
                        "Microsoft", "Windows", "Recent")


def _utf16z(d: bytes, start: int) -> str:
    end = start
    while end + 1 < len(d) and d[end:end + 2] != b"\0\0":
        end += 2  # stay on 2-byte boundaries
    return d[start:end].decode("utf-16-le", "replace")


def _cstr(d: bytes, start: int) -> str:
    return _ansi(d[start:d.index(b"\0", start)])


def lnk_target(path: str) -> str | None:
    """The local target path stored in a .lnk shortcut (MS-SHLLINK), or None. Pure parsing: no COM, no PowerShell."""
    try:
        with open(path, "rb") as f:
            d = f.read(65536)
        if len(d) < 0x4C or struct.unpack_from("<I", d, 0)[0] != 0x4C:
            return None
        flags = struct.unpack_from("<I", d, 0x14)[0]
        pos = 0x4C
        if flags & 1:  # HasLinkTargetIDList
            pos += 2 + struct.unpack_from("<H", d, pos)[0]
        if not flags & 2:  # HasLinkInfo
            return None
        hdr = struct.unpack_from("<4I", d, pos)  # size, header size, flags, volume id offset
        size, hsize, lflags = hdr[0], hdr[1], hdr[2]
        if not lflags & 1:  # VolumeIDAndLocalBasePath
            return None
        uni = struct.unpack_from("<I", d, pos + 28)[0] if hsize >= 0x24 else 0
        if uni:
            base = _utf16z(d, pos + uni)
            soff = struct.unpack_from("<I", d, pos + 32)[0]
            suf = _utf16z(d, pos + soff) if soff else ""
            if base:
                return base + suf
        off = struct.unpack_from("<I", d, pos + 16)[0]
        base = _cstr(d, pos + off)
        suf_off = struct.unpack_from("<I", d, pos + 24)[0]
        # the target is LocalBasePath + CommonPathSuffix (the suffix is usually empty for files)
        return (base + (_cstr(d, pos + suf_off) if suf_off else "")) or None
    except (OSError, struct.error, ValueError):
        return None


def recent_files(n: int = 10) -> list[dict]:
    """Newest first: [{"path", "name", "mtime", "open": what to hand to the shell}]. Files that are gone are dropped."""
    out: list[dict] = []
    seen: set[str] = set()
    if WIN:
        d = recent_dir()
        try:
            entries = sorted((e for e in os.scandir(d) if e.name.lower().endswith(".lnk")),
                             key=lambda e: e.stat().st_mtime, reverse=True)
        except OSError:
            return []
        for e in entries:
            tgt = lnk_target(e.path)
            if not tgt or not os.path.exists(tgt) or tgt.lower() in seen:
                continue
            seen.add(tgt.lower())
            out.append({"path": tgt, "name": os.path.basename(tgt), "mtime": e.stat().st_mtime, "open": tgt})
            if len(out) >= n:
                break
        return out
    xbel = os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.join(HOME, ".local", "share"), "recently-used.xbel")
    try:
        with open(xbel, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return []
    items = re.findall(r'<bookmark href="file://([^"]+)"[^>]*?modified="([^"]+)"', text)
    for href, mod in sorted(items, key=lambda x: x[1], reverse=True):
        p = urllib.parse.unquote(href)
        if p in seen or not os.path.exists(p):
            continue
        seen.add(p)
        out.append({"path": p, "name": os.path.basename(p), "mtime": 0, "open": p})
        if len(out) >= n:
            break
    return out
