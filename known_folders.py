"""Where the user's Desktop / Documents / Downloads / Pictures / Videos / Music really are.
Windows: SHGetKnownFolderPath (follows OneDrive redirection and moved folders). Linux: XDG user-dirs. Else ~/Name."""
import os
import sys
import uuid

NAMES = ("desktop", "documents", "downloads", "pictures", "videos", "music")
_GUID = {"desktop": "B4BFCC3A-DB2C-424C-B029-7FE99A87C641", "documents": "FDD39AD0-238F-46AF-ADB4-6C85480369C7",
         "downloads": "374DE290-123F-4565-9164-39C4925E467B", "pictures": "33E28130-4E1E-4676-835A-98395C3BC3BB",
         "videos": "18989B1D-99B5-455B-841C-AB7C74E4DDFC", "music": "4BD8D571-6D19-48D3-BE97-422220080E43"}
_XDG = {"desktop": "DESKTOP", "documents": "DOCUMENTS", "downloads": "DOWNLOAD", "pictures": "PICTURES",
        "videos": "VIDEOS", "music": "MUSIC"}


def _win(name: str) -> str:
    import ctypes
    sh, ole = ctypes.windll.shell32, ctypes.windll.ole32
    sh.SHGetKnownFolderPath.argtypes = [ctypes.c_char_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    out = ctypes.c_void_p()
    buf = ctypes.create_string_buffer(uuid.UUID(_GUID[name]).bytes_le, 16)
    try:
        if sh.SHGetKnownFolderPath(buf, 0, None, ctypes.byref(out)) == 0 and out.value:
            return ctypes.wstring_at(out.value) or ""
    finally:
        if out.value:
            ole.CoTaskMemFree(out)
    return ""


def _xdg(name: str, home: str) -> str:
    key = _XDG[name]
    val = os.environ.get("XDG_" + key + "_DIR", "")
    if not val:
        conf = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config"), "user-dirs.dirs")
        try:
            with open(conf, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line.startswith("XDG_" + key + "_DIR="):
                        val = line.split("=", 1)[1].strip().strip('"')
                        break
        except OSError:
            pass
    if not val:
        return ""
    val = val.replace("$HOME", home)
    return val if os.path.isabs(val) else ""


def get(name: str) -> str:
    """Absolute folder path for 'videos', 'pictures', ... (case-insensitive). Never raises; falls back to ~/Name."""
    n = name.lower()
    home = os.path.expanduser("~")
    path = ""
    try:
        if sys.platform == "win32" and n in _GUID:
            path = _win(n)
        elif sys.platform.startswith("linux") and n in _XDG:
            path = _xdg(n, home)
    except Exception:  # noqa: BLE001
        path = ""
    if path and os.path.normpath(path) == os.path.normpath(home) and n != "desktop":
        path = ""  # an unset XDG dir points at $HOME: not a real folder of its own
    return path or os.path.join(home, n.capitalize())


def listing() -> dict:
    return {n: get(n) for n in NAMES}
