"""Windows system backends for Nimbus: the things quick.py and nimbusd.py do with Linux tools (wpctl, dbus-send, grim,
wl-copy, notify-send, brightnessctl ...), done with Windows APIs. Imported only on Windows (importing it elsewhere is
harmless: nothing here touches a Windows API until a function is called).

  media     Windows' own media session list (what the volume flyout shows), through the winrt packages
  volume    pycaw (Core Audio): level, mute, mic mute, output list, switching the default output
  brightness  laptop panel through WMI, external monitors through DDC/CI (monitorcontrol)
  toast     a toast notification from PowerShell, and a sound
  clipboard text and image through user32
  capture   screenshots with the right DPI scaling
  radios    Wi-Fi / Bluetooth / airplane through Windows.Devices.Radios
  windows   close / minimise / maximise / terminate, and which program owns a window
"""
from __future__ import annotations

import base64
import contextlib
import ctypes
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid

NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW
DETACHED = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
HOME = os.path.expanduser("~")


# ================================================================ small helpers

_PS_EXE: list = []


def ps_exe() -> str:
    """The Windows PowerShell to run, looked up once."""
    if not _PS_EXE:
        _PS_EXE.append(shutil.which("powershell") or "powershell")
    return _PS_EXE[0]


def ps(script: str, timeout: float = 15, env: dict | None = None) -> subprocess.CompletedProcess:
    """Run PowerShell (the Windows one, no profile, no window) and return the finished process; stdout is text."""
    full = ("[Console]::OutputEncoding=[Text.Encoding]::UTF8;$ProgressPreference='SilentlyContinue';"
            "$ErrorActionPreference='Stop';" + script)
    enc = base64.b64encode(full.encode("utf-16-le")).decode()
    r = subprocess.run([ps_exe(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy",
                        "Bypass", "-EncodedCommand", enc], capture_output=True, timeout=timeout,
                       creationflags=NO_WINDOW, stdin=subprocess.DEVNULL, env=env)
    r.stdout = (r.stdout or b"").decode("utf-8", "replace").strip()
    r.stderr = (r.stderr or b"").decode("utf-8", "replace").strip()
    return r


def run_async(fn, *args):
    """Run a coroutine function to completion from a plain thread (or from inside a running loop). They share one
    long-lived loop thread (win_perf.run_coro) instead of building a loop for each call."""
    import win_perf
    try:
        return win_perf.run_coro(fn, *args)
    except RuntimeError as e:
        if "winrt loop thread" not in str(e):
            raise
    box: dict = {}  # asked from the shared loop's own thread, which cannot wait for itself: a thread of its own

    def go():
        import asyncio
        try:
            box["r"] = asyncio.run(fn(*args))
        except BaseException as e:  # noqa: BLE001
            box["e"] = e
    t = threading.Thread(target=go)
    t.start()
    t.join()
    if "e" in box:
        raise box["e"]
    return box["r"]


_K = None


def api():
    """user32 / kernel32 / shell32 with explicit argument types (own copies: nothing shared with other modules)."""
    global _K
    if _K is not None:
        return _K
    from ctypes import wintypes as w

    class NS:
        pass
    n = NS()
    n.w = w
    n.u = u = ctypes.WinDLL("user32", use_last_error=True)
    n.k = k = ctypes.WinDLL("kernel32", use_last_error=True)
    n.sh = ctypes.WinDLL("shell32", use_last_error=True)
    n.ole = ctypes.WinDLL("ole32")
    n.dwm = ctypes.WinDLL("dwmapi")
    P = ctypes.c_void_p
    u.OpenClipboard.argtypes, u.OpenClipboard.restype = [w.HWND], w.BOOL
    u.CloseClipboard.argtypes, u.CloseClipboard.restype = [], w.BOOL
    u.EmptyClipboard.argtypes, u.EmptyClipboard.restype = [], w.BOOL
    u.GetClipboardData.argtypes, u.GetClipboardData.restype = [w.UINT], P
    u.SetClipboardData.argtypes, u.SetClipboardData.restype = [w.UINT, P], P
    u.IsClipboardFormatAvailable.argtypes, u.IsClipboardFormatAvailable.restype = [w.UINT], w.BOOL
    k.GlobalAlloc.argtypes, k.GlobalAlloc.restype = [w.UINT, ctypes.c_size_t], P
    k.GlobalLock.argtypes, k.GlobalLock.restype = [P], P
    k.GlobalUnlock.argtypes, k.GlobalUnlock.restype = [P], w.BOOL
    k.GlobalFree.argtypes, k.GlobalFree.restype = [P], P
    u.GetForegroundWindow.argtypes, u.GetForegroundWindow.restype = [], w.HWND
    u.ShowWindow.argtypes, u.ShowWindow.restype = [w.HWND, ctypes.c_int], w.BOOL
    u.IsZoomed.argtypes, u.IsZoomed.restype = [w.HWND], w.BOOL
    u.PostMessageW.argtypes, u.PostMessageW.restype = [w.HWND, w.UINT, w.WPARAM, w.LPARAM], w.BOOL
    u.GetWindowThreadProcessId.argtypes, u.GetWindowThreadProcessId.restype = [w.HWND, ctypes.POINTER(w.DWORD)], w.DWORD
    u.GetWindowRect.argtypes, u.GetWindowRect.restype = [w.HWND, ctypes.POINTER(w.RECT)], w.BOOL
    u.LockWorkStation.argtypes, u.LockWorkStation.restype = [], w.BOOL
    k.OpenProcess.argtypes, k.OpenProcess.restype = [w.DWORD, w.BOOL, w.DWORD], w.HANDLE
    k.CloseHandle.argtypes, k.CloseHandle.restype = [w.HANDLE], w.BOOL
    k.TerminateProcess.argtypes, k.TerminateProcess.restype = [w.HANDLE, w.UINT], w.BOOL
    k.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)]
    k.QueryFullProcessImageNameW.restype = w.BOOL
    n.sh.SHGetKnownFolderPath.argtypes = [P, w.DWORD, w.HANDLE, ctypes.POINTER(P)]
    n.sh.SHGetKnownFolderPath.restype = ctypes.c_long
    n.ole.CoTaskMemFree.argtypes, n.ole.CoTaskMemFree.restype = [P], None
    n.dwm.DwmGetWindowAttribute.argtypes = [w.HWND, w.DWORD, P, w.DWORD]
    n.dwm.DwmGetWindowAttribute.restype = ctypes.c_long
    _K = n
    return n


_FOLDERS = {"desktop": "B4BFCC3A-DB2C-424C-B029-7FE99A87C641", "documents": "FDD39AD0-238F-46AF-ADB4-6C85480369C7",
            "downloads": "374DE290-123F-4565-9164-39C4925E467B", "pictures": "33E28130-4E1E-4676-835A-98395C3BC3BB",
            "videos": "18989B1D-99B5-455B-841C-AB7C74E4DDFC", "music": "4BD8D571-6D19-48D3-BE97-422220080E43"}


def known_folder(name: str) -> str:
    """The user's Desktop / Documents / Downloads / Pictures / Videos / Music folder, wherever Windows put it
    (OneDrive moves them). Falls back to ~/Name."""
    fallback = os.path.join(HOME, name.capitalize())
    try:
        a = api()
        out = ctypes.c_void_p()
        buf = ctypes.create_string_buffer(uuid.UUID(_FOLDERS[name.lower()]).bytes_le, 16)
        if a.sh.SHGetKnownFolderPath(buf, 0, None, ctypes.byref(out)) == 0 and out.value:
            path = ctypes.wstring_at(out.value)
            a.ole.CoTaskMemFree(out)
            return path or fallback
    except Exception:  # noqa: BLE001
        pass
    return fallback


# ================================================================ media (Windows' system media transport controls)

_STATUS = {0: "Closed", 1: "Opened", 2: "Changing", 3: "Stopped", 4: "Playing", 5: "Paused"}
_NICE = {"zunemusic": "Media Player", "zunevideo": "Movies & TV", "msedge": "Edge", "applemusic": "Apple Music",
         "applemusicwin": "Apple Music", "spotifymusic": "Spotify", "chrome": "Chrome", "firefox": "Firefox"}
_thumbs: dict = {}


def media_available() -> bool:
    try:
        import winrt.windows.media.control  # noqa: F401
        return True
    except Exception:  # noqa: BLE001
        return False


def _app_name(aumid: str) -> tuple[str, str]:
    """('spotify', 'Spotify') from 'Spotify.exe' / 'SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify'."""
    a = aumid.split("!")[-1]
    a = re.sub(r"(?i)\.exe$", "", a)
    a = re.sub(r"_[a-z0-9]{13}$", "", a)
    if re.fullmatch(r"[0-9A-F]{16}", a):  # Firefox names itself with a hash of its install folder
        return "firefox", "Firefox"
    if "." in a:  # "Chrome.7FBZ..." (per-user install: the hash is a suffix) vs "Microsoft.ZuneMusic" (the name is last)
        head, tail = a.split(".", 1)[0], a.rsplit(".", 1)[-1]
        a = head if len(tail) >= 12 and re.search(r"\d", tail) and not re.search(r"\d", head) else tail
    ident = re.sub(r"[^a-z0-9]", "", a.lower()) or "player"
    return ident, _NICE.get(ident, a or "Player")


# winfix-r2:sys-com  cover art: stable sha1 file names (hash() is salted per run, so every restart leaked new files),
# files removed when evicted / at exit / when old, and failures are retried after a short TTL instead of cached forever.
_ART_FAIL_TTL = 15.0
_ART_MAX_AGE = 24 * 3600
_art_swept = False


def _art_dir() -> str:  # winfix-r3:isolation  a NIMBUS_DATA instance keeps its cover art apart from the real one
    import win_store
    if not win_store.data_root():
        return tempfile.gettempdir()
    d = os.path.join(win_store.cache_dir(), "art")
    os.makedirs(d, exist_ok=True)
    return d


def _art_path(key: str) -> str:
    import hashlib
    return os.path.join(_art_dir(), f"nimbus-art-{hashlib.sha1(key.encode('utf-8', 'replace')).hexdigest()[:16]}.img")


def _art_remove(url: str) -> None:
    if url.startswith("file:///"):
        try:
            os.remove(url[len("file:///"):])
        except OSError:
            pass


def _art_sweep() -> None:
    """Delete cover-art temp files left by earlier runs (older than a day), once per process."""
    global _art_swept
    if _art_swept:
        return
    _art_swept = True
    import glob
    import atexit
    for f in glob.glob(os.path.join(_art_dir(), "nimbus-art-*.img")):
        try:
            if time.time() - os.path.getmtime(f) > _ART_MAX_AGE:
                os.remove(f)
        except OSError:
            pass
    atexit.register(lambda: [_art_remove(v[0]) for v in list(_thumbs.values())])


async def _thumb_file(info, key: str) -> str:
    """The cover art saved to a temp file (file:// URL), or '' when the app gives none."""
    hit = _thumbs.get(key)
    if hit and (hit[0] or time.monotonic() - hit[1] < _ART_FAIL_TTL):
        return hit[0]
    _art_sweep()
    url = ""
    try:
        ref = info.thumbnail
        if ref is not None:
            from winrt.windows.storage.streams import Buffer, InputStreamOptions
            stream = await ref.open_read_async()
            size = int(stream.size)
            if 0 < size < 8_000_000:
                buf = Buffer(size)
                await stream.read_async(buf, size, InputStreamOptions.READ_AHEAD)
                data = bytes(memoryview(buf))  # winrt buffers support the buffer protocol
                path = _art_path(key)
                with open(path, "wb") as f:
                    f.write(data)
                url = "file:///" + path.replace("\\", "/")
    except Exception:  # noqa: BLE001
        url = ""
    _thumbs.pop(key, None)
    _thumbs[key] = (url, time.monotonic())
    while len(_thumbs) > 40:
        _art_remove(_thumbs.pop(next(iter(_thumbs)))[0])
    return url


async def _describe(s, current: bool, art: bool, brief: bool = False) -> dict:
    from datetime import datetime, timezone
    aumid = s.source_app_user_model_id or ""
    ident, name = _app_name(aumid)
    d = {"sid": aumid, "id": ident, "name": name, "current": current, "title": "", "artist": "", "album": "",
         "status": "Stopped", "pos": 0.0, "len": 0.0, "art": "", "can_shuffle": False, "shuffle": False,
         "can_repeat": False, "repeat": False}
    try:
        if brief:   # pause/play only need who and the status: skip the slow per-app title lookup
            raise LookupError
        info = await s.try_get_media_properties_async()
        d["title"], d["artist"], d["album"] = info.title or "", info.artist or "", info.album_title or ""
        if art:
            d["art"] = await _thumb_file(info, f"{aumid}|{d['title']}|{d['artist']}")
    except Exception:  # noqa: BLE001
        pass
    try:
        pb = s.get_playback_info()
        d["status"] = _STATUS.get(int(pb.playback_status), "Stopped")
        d["can_shuffle"] = bool(pb.controls.is_shuffle_enabled)
        d["can_repeat"] = bool(pb.controls.is_repeat_enabled)
        d["shuffle"] = bool(pb.is_shuffle_active)
        d["repeat"] = pb.auto_repeat_mode is not None and int(pb.auto_repeat_mode) != 0
    except Exception:  # noqa: BLE001
        pass
    try:
        tl = s.get_timeline_properties()
        length = (tl.end_time - tl.start_time).total_seconds()
        pos = tl.position.total_seconds()
        if d["status"] == "Playing":  # the position was true at last_updated_time: move it on to now
            stamp = tl.last_updated_time
            if stamp.tzinfo is None:  # a naive time from the winrt projection is UTC
                stamp = stamp.replace(tzinfo=timezone.utc)
            pos += max(0.0, (datetime.now(timezone.utc) - stamp).total_seconds())
        d["len"] = max(0.0, length)
        d["pos"] = max(0.0, min(pos, length) if length > 0 else pos)
    except Exception:  # noqa: BLE001
        pass
    return d


_MGR: list = []


async def _manager():
    """Windows' media session manager, asked for once: requesting it takes tens of milliseconds every time."""
    if not _MGR:
        from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as Mgr
        _MGR.append(await Mgr.request_async())
    return _MGR[0]


async def _sessions_async(art: bool, brief: bool = False) -> list[dict]:
    mgr = await _manager()
    cur = mgr.get_current_session()
    cur_id = cur.source_app_user_model_id if cur else None
    out = []
    for s in mgr.get_sessions():
        out.append(await _describe(s, s.source_app_user_model_id == cur_id, art, brief))
    return out


def media_sessions(art: bool = False, brief: bool = False) -> list[dict]:
    """Every app that is showing a media session: [{sid, id, name, title, artist, status, pos, len, art, ...}].
    brief: no title/artist/album (one slow call per app); enough for pause/play/next."""
    return run_async(_sessions_async, art, brief)


async def _command_async(sid: str, what: str, arg) -> bool:
    mgr = await _manager()
    s = next((x for x in mgr.get_sessions() if x.source_app_user_model_id == sid), None) if sid else mgr.get_current_session()
    if s is None:
        return False
    if what == "play":
        return bool(await s.try_play_async())
    if what == "pause":
        return bool(await s.try_pause_async())
    if what == "toggle":
        return bool(await s.try_toggle_play_pause_async())
    if what == "next":
        return bool(await s.try_skip_next_async())
    if what == "previous":
        return bool(await s.try_skip_previous_async())
    if what == "position":  # arg: seconds from the start
        return bool(await s.try_change_playback_position_async(int(max(0, arg) * 10_000_000)))
    if what == "shuffle":
        return bool(await s.try_change_shuffle_active_async(bool(arg)))
    if what == "repeat":
        from winrt.windows.media import MediaPlaybackAutoRepeatMode as M
        return bool(await s.try_change_auto_repeat_mode_async(M.LIST if arg else M.NONE))
    raise ValueError(what)


def media_command(sid: str | None, what: str, arg=None) -> bool:
    """play / pause / toggle / next / previous / position / shuffle / repeat on one session (None: the system's current)."""
    return bool(run_async(_command_async, sid or "", what, arg))


_MEDIA_KEYS = {"play": "playpause", "pause": "playpause", "toggle": "playpause", "next": "nextsong", "previous": "previoussong"}


def media_key(what: str) -> None:
    """The keyboard media keys: what the transport buttons on a keyboard do, for when the winrt packages are missing."""
    import desktop
    desktop.Hands(False).keys(_MEDIA_KEYS[what])


def spotify_installed() -> bool:
    try:
        import winreg
        winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, "spotify"))  # the spotify: link handler
        return True
    except OSError:
        pass
    return os.path.exists(os.path.join(os.environ.get("APPDATA", ""), "Spotify", "Spotify.exe")) or bool(shutil.which("spotify"))


# ================================================================ volume, outputs, microphone (Core Audio through pycaw)

# winfix-r2:sys-com  COM lifetime rules: CoInitialize once per thread (and never CoUninitialize by hand: comtypes does that
# at exit), and every COM pointer is created, used and released inside one function, in reverse creation order, with no
# reference left in a traceback or a global, so nothing is finalised after the thread's COM apartment has gone.
_com_local = threading.local()


def _com() -> None:
    if getattr(_com_local, "ready", False):
        return
    import comtypes
    try:
        comtypes.CoInitialize()
    except OSError:
        pass  # already initialised in another mode on this thread: still usable
    _com_local.ready = True


def _with_endpoint(fn, flow: int = 0, role: int = 1):
    """Call fn(IAudioEndpointVolume) for the default output (flow 0) or microphone (flow 1), then release in order."""
    _com()
    from comtypes import CLSCTX_ALL, CoCreateInstance
    from ctypes import POINTER, cast
    try:
        from pycaw.constants import CLSID_MMDeviceEnumerator
        from pycaw.pycaw import IAudioEndpointVolume, IMMDeviceEnumerator
    except ImportError:
        from pycaw.api.audioclient import ISimpleAudioVolume  # noqa: F401
        from pycaw.api.endpointvolume import IAudioEndpointVolume
        from pycaw.api.mmdeviceapi import IMMDeviceEnumerator
        from pycaw.constants import CLSID_MMDeviceEnumerator
    enum = dev = iface = ep = None
    try:
        enum = CoCreateInstance(CLSID_MMDeviceEnumerator, IMMDeviceEnumerator, CLSCTX_ALL)
        try:
            dev = enum.GetDefaultAudioEndpoint(flow, role)
        except Exception as e:  # noqa: BLE001
            raise RuntimeError("no audio device found" if flow == 0 else "no microphone found") from e
        iface = dev.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
        ep = cast(iface, POINTER(IAudioEndpointVolume))
        return fn(ep)
    except BaseException as e:
        import traceback
        traceback.clear_frames(e.__traceback__)  # the traceback would keep the COM pointers alive past this function
        raise
    finally:
        ep = iface = dev = enum = None  # newest first: the endpoint volume, then the device, then the enumerator


def volume_get() -> int:
    return _with_endpoint(lambda ep: round(ep.GetMasterVolumeLevelScalar() * 100))


def volume_set(pct: float) -> int:
    pct = max(0, min(100, round(pct)))

    def go(ep):
        ep.SetMasterVolumeLevelScalar(pct / 100, None)
        if pct > 0 and ep.GetMute():
            ep.SetMute(0, None)
    _with_endpoint(go)
    return pct


def volume_change(delta: float) -> int:
    return volume_set(volume_get() + delta)


def _mute(state, flow: int, role: int) -> bool:
    def go(ep):
        want = (not ep.GetMute()) if state is None else state
        ep.SetMute(1 if want else 0, None)
        return bool(ep.GetMute())
    return _with_endpoint(go, flow, role)


def volume_mute(state: bool | None = None) -> bool:
    """Mute (True), unmute (False) or toggle (None) the output; returns whether it is muted now."""
    return _mute(state, 0, 1)


def mic_mute(state: bool | None = None) -> bool:
    return _mute(state, 1, 0)


_MM = r"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio"
_FN, _IF = "{a45c254e-df1c-4efd-8020-67d146a850e0}", "{b3f8fa53-0004-438e-9003-51a46e139bfc}"


def audio_outputs(capture: bool = False) -> list[tuple[str, str]]:
    """Active output (or input) devices: [(endpoint id, name)], read from where Windows keeps them."""
    import winreg
    flow = "Capture" if capture else "Render"
    prefix = "{0.0.1.00000000}." if capture else "{0.0.0.00000000}."
    out = []
    try:
        root = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, f"{_MM}\\{flow}")
    except OSError:
        return out
    with root:
        for i in range(winreg.QueryInfoKey(root)[0]):
            guid = winreg.EnumKey(root, i)
            try:
                with winreg.OpenKey(root, guid) as k:
                    if winreg.QueryValueEx(k, "DeviceState")[0] != 1:  # 1 = active (plugged in, enabled)
                        continue
                vals = {}
                with winreg.OpenKey(root, guid + "\\Properties") as pk:
                    for j in range(winreg.QueryInfoKey(pk)[1]):
                        n, v, t = winreg.EnumValue(pk, j)
                        if t == winreg.REG_SZ and v:
                            vals[n.lower()] = v
            except OSError:
                continue
            desc, adapter, full = vals.get(f"{_FN},2"), vals.get(f"{_IF},6"), vals.get(f"{_FN},14")
            name = full or (f"{desc} ({adapter})" if desc and adapter and adapter not in desc else desc or adapter or guid)
            out.append((prefix + guid, name))
    return out


def default_form_factor(name: str, capture: bool = False) -> int:
    """Endpoint form factor (PKEY_AudioEndpoint_FormFactor: 3 headphones, 5 headset, 1 speakers ...) of the active
    device whose friendly name starts like `name` (PortAudio cuts names at 31 characters); -1 if unknown."""
    import winreg
    flow = "Capture" if capture else "Render"
    key = "{1da5d803-d492-4edd-8c23-e0c0ffee7f0e},0"
    want = (name or "").strip().lower()
    if not want:
        return -1
    try:
        root = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, f"{_MM}\\{flow}")
    except OSError:
        return -1
    with root:
        for i in range(winreg.QueryInfoKey(root)[0]):
            guid = winreg.EnumKey(root, i)
            try:
                with winreg.OpenKey(root, guid) as k:
                    if winreg.QueryValueEx(k, "DeviceState")[0] != 1:
                        continue
                with winreg.OpenKey(root, guid + "\\Properties") as pk:
                    names = []
                    form = -1
                    for j in range(winreg.QueryInfoKey(pk)[1]):
                        n, v, t = winreg.EnumValue(pk, j)
                        if n.lower() == key and t == winreg.REG_DWORD:
                            form = int(v)
                        elif t == winreg.REG_SZ and v and n.lower().startswith((f"{_FN},2", f"{_FN},14", f"{_IF},6")):
                            names.append(v.lower())
            except OSError:
                continue
            if form >= 0 and any(want.startswith(n[:31]) or n.startswith(want) or want in n for n in names):
                return form
    return -1


def _policy_config():
    """The (undocumented but long-stable) PolicyConfig COM object that Sound settings itself uses."""
    _com()
    import comtypes
    from comtypes import COMMETHOD, GUID, HRESULT, IUnknown
    from ctypes import c_int, c_void_p, c_wchar_p

    def make(iid: str):
        class IPolicyConfig(IUnknown):
            _iid_ = GUID(iid)
            _methods_ = tuple(
                COMMETHOD([], HRESULT, f"Slot{i}") for i in range(10)  # GetMixFormat ... SetPropertyValue: never called
            ) + (
                COMMETHOD([], HRESULT, "SetDefaultEndpoint", (["in"], c_wchar_p, "wszDeviceId"), (["in"], c_int, "eRole")),
                COMMETHOD([], HRESULT, "SetEndpointVisibility", (["in"], c_wchar_p, "wszDeviceId"), (["in"], c_int, "bVisible")),
            )
        return IPolicyConfig
    last = None
    for clsid, iid in (("{870af99c-171d-4f9e-af0d-e63df40c2bc9}", "{f8679f50-850a-41cf-9c72-430f290290c8}"),
                       ("{294935CE-F637-4E7C-A41B-AB255460B862}", "{568b9108-44bf-40b4-9006-86afe5b5a620}")):
        try:
            return comtypes.CoCreateInstance(GUID(clsid), make(iid), comtypes.CLSCTX_ALL)
        except Exception as e:  # noqa: BLE001
            last = e
    raise RuntimeError(f"Windows would not let Nimbus switch the output ({last})")


def set_default_output(endpoint_id: str) -> None:
    pc = _policy_config()
    try:
        for role in (0, 1, 2):  # console, multimedia, communications: all three, or apps keep the old one
            pc.SetDefaultEndpoint(endpoint_id, role)
    finally:
        pc = None  # released here, while this thread's COM is still initialised


# ================================================================ brightness

_NO_WMI_UNTIL = 0.0  # a desktop PC has no laptop panel: do not start PowerShell to find that out on every call
_NO_PANEL_TTL = 300  # PowerShell said plainly there is no panel
_WMI_RETRY_TTL = 20  # PowerShell or WMI failed some other way (timeout, busy WMI service): try again soon

# 'NOPANEL' is printed only when WMI itself says the brightness class does not exist on this machine
_WMI_BRIGHTNESS_PS = (
    "try { (Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness | Select-Object -First 1).CurrentBrightness } "
    "catch { $c = \"$($_.Exception.NativeErrorCode)\"; "
    "if ($c -in 'NotSupported','InvalidClass','InvalidNamespace') { 'NOPANEL' } else { throw } }")


def _wmi_brightness() -> int | None:
    global _NO_WMI_UNTIL
    if time.monotonic() < _NO_WMI_UNTIL:
        return None
    try:
        r = ps(_WMI_BRIGHTNESS_PS)
    except (subprocess.SubprocessError, OSError):  # timed out or could not start: not proof of a desktop PC
        _NO_WMI_UNTIL = time.monotonic() + _WMI_RETRY_TTL
        return None
    out = (r.stdout or "").strip()
    if r.returncode == 0 and out[:1].isdigit():
        return int(out.split()[0])
    # a clean "no panel" (WMI said so, or an empty answer from a healthy PowerShell) is remembered for a long time;
    # any other failure only for a short while, so one hiccup on a laptop does not switch brightness off for minutes
    no_panel = r.returncode == 0 and (out == "NOPANEL" or not out)
    _NO_WMI_UNTIL = time.monotonic() + (_NO_PANEL_TTL if no_panel else _WMI_RETRY_TTL)
    return None


def set_brightness(arg: str) -> str:
    """Laptop panel through WMI; otherwise every external monitor that answers over DDC/CI. Same words as Linux:
    up / down (10 points), max, min (5), or a percentage."""
    def target(now: int) -> int:
        want = {"up": now + 10, "down": now - 10, "max": 100, "min": 5}.get(arg)
        return max(0, min(100, want if want is not None else int(str(arg).rstrip("%"))))
    now = _wmi_brightness()
    if now is not None:
        want = target(now)
        r = ps("Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods | ForEach-Object { "
               f"Invoke-CimMethod -InputObject $_ -MethodName WmiSetBrightness -Arguments @{{Timeout=[uint32]1;Brightness=[byte]{want}}} | Out-Null }}")
        if r.returncode == 0:
            return f"Brightness {want}%"
    try:
        from monitorcontrol import get_monitors
        mons = get_monitors()
    except Exception:  # noqa: BLE001
        mons = []
    done, wanted = 0, None
    for m in mons:
        try:
            with m:
                try:
                    cur, top = m.vcp.get_vcp_feature(0x10)
                except Exception:  # noqa: BLE001
                    cur, top = m.get_luminance(), 100
                top = max(1, int(top))
                want = target(round(int(cur) * 100 / top))
                m.set_luminance(round(want * top / 100))
                done += 1
                wanted = want if wanted is None else wanted
        except Exception:  # noqa: BLE001
            continue
    if done:
        return f"Brightness {wanted}%"
    raise RuntimeError("no brightness control here: the laptop panel did not answer and no monitor speaks DDC/CI "
                       "(is DDC/CI on in the monitor's menu?)")


# ================================================================ notifications and sound

def toast(title: str, body: str = "", wait: bool = False) -> int:
    """Show a Windows toast (as 'Windows PowerShell', the one app id every PC has). In-process WinRT first, PowerShell
    as the fallback; see win_notifications. Returns PowerShell's exit code when wait=True, else 0."""
    import win_notifications
    return win_notifications.toast(title, body, wait)


def sound(name: str = "alarm") -> None:
    import winsound
    wav = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Media",
                       "Alarm01.wav" if "alarm" in name else "Windows Notify System Generic.wav")
    if os.path.exists(wav):
        winsound.PlaySound(wav, winsound.SND_FILENAME | winsound.SND_ASYNC)
    else:
        winsound.PlaySound("SystemExclamation", winsound.SND_ALIAS | winsound.SND_ASYNC)


# ================================================================ clipboard

CF_UNICODETEXT, CF_DIB = 13, 8


def _open_clipboard() -> None:
    u = api().u
    for _ in range(20):  # another program may hold it for a moment
        if u.OpenClipboard(None):
            return
        time.sleep(0.025)
    raise RuntimeError("the clipboard is busy")


def clipboard_get() -> str:
    a = api()
    _open_clipboard()
    try:
        if not a.u.IsClipboardFormatAvailable(CF_UNICODETEXT):
            return ""
        h = a.u.GetClipboardData(CF_UNICODETEXT)
        if not h:
            return ""
        p = a.k.GlobalLock(h)
        if not p:
            return ""
        try:
            return ctypes.wstring_at(p)
        finally:
            a.k.GlobalUnlock(h)
    finally:
        a.u.CloseClipboard()


def _clip_put(fmt: int, data: bytes) -> None:
    a = api()
    _open_clipboard()  # winfix-r2:sys-com  open first: a busy clipboard used to leak the allocated block
    h = a.k.GlobalAlloc(0x0002, len(data))  # GMEM_MOVEABLE
    owned = bool(h)  # the clipboard owns the block once SetClipboardData succeeds; until then we must free it
    try:
        if not h:
            raise RuntimeError("out of memory")
        p = a.k.GlobalLock(h)
        if not p:
            raise RuntimeError("could not lock clipboard memory")
        try:
            ctypes.memmove(p, data, len(data))
        finally:
            a.k.GlobalUnlock(h)
        a.u.EmptyClipboard()
        if not a.u.SetClipboardData(fmt, h):
            raise RuntimeError("could not put it on the clipboard")
        owned = False
    finally:
        if owned:
            a.k.GlobalFree(h)
        a.u.CloseClipboard()


def clipboard_set(text: str) -> None:
    _clip_put(CF_UNICODETEXT, (text + "\0").encode("utf-16-le"))


@contextlib.contextmanager
def clipboard_borrow(text: str):
    """winfix-r2:sys-com  Put `text` on the clipboard for a paste (Ctrl+V) and put the person's previous text back after.
    Only text can be restored: when the clipboard holds an image or files, the paste still works and they are left lost."""
    prev = ""
    try:
        prev = clipboard_get()
    except RuntimeError:
        pass
    clipboard_set(text)
    try:
        yield
    finally:
        try:
            if prev:
                clipboard_set(prev)
        except Exception:  # noqa: BLE001
            pass


def clipboard_set_image(img) -> None:
    """A PIL image as a bitmap (CF_DIB): every program can paste it."""
    import io
    bio = io.BytesIO()
    img.convert("RGB").save(bio, "BMP")
    _clip_put(CF_DIB, bio.getvalue()[14:])  # drop the 14-byte file header: the clipboard wants the bare DIB


# ================================================================ screenshots

class _Dpi:
    """Per-monitor DPI awareness for the current thread only, so window rectangles and pixels agree."""

    def __enter__(self):
        try:
            self.u = ctypes.WinDLL("user32")
            self.u.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
            self.u.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
            self.old = self.u.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
        except Exception:  # noqa: BLE001
            self.old = None
        return self

    def __exit__(self, *_):
        if self.old:
            self.u.SetThreadDpiAwarenessContext(ctypes.c_void_p(self.old))


def window_rect(hwnd: int | None = None) -> tuple[int, int, int, int]:
    """The visible rectangle of a window (no invisible resize border), in physical pixels."""
    a = api()
    hwnd = hwnd or a.u.GetForegroundWindow()
    r = a.w.RECT()
    if a.dwm.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(r), ctypes.sizeof(r)) != 0:  # DWMWA_EXTENDED_FRAME_BOUNDS
        a.u.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


def capture(kind: str = "screen"):
    """A PIL image of the whole desktop (every monitor), or of the window in front."""
    import win_capture
    with _Dpi():
        if kind == "window":
            hwnd = top_window() or api().u.GetForegroundWindow()
            l, t, r, b = window_rect(hwnd)
            if r - l > 8 and b - t > 8:
                vs = win_capture.virtual_screen()
                if vs and (l < vs[0] or t < vs[1] or r > vs[2] or b > vs[3]):
                    # Partly or wholly off the desktop (dragged past an edge, or on a monitor that was unplugged):
                    # a screen grab would come back black there, so ask the window for its own pixels. PrintWindow
                    # includes the invisible resize border, which is why it is only used for this case.
                    clip = (max(l, vs[0]), max(t, vs[1]), min(r, vs[2]), min(b, vs[3]))
                    try:
                        return win_capture.grab_window(hwnd, clip if clip[2] > clip[0] and clip[3] > clip[1] else None)
                    except RuntimeError:
                        pass  # nothing to show of it: fall through to the whole screen
                else:
                    # The screen rectangle (no invisible resize border) is what the user sees.
                    return win_capture.grab((l, t, r, b))
        a = api()
        l, t = a.u.GetSystemMetrics(76), a.u.GetSystemMetrics(77)  # SM_X/YVIRTUALSCREEN
        w, h = a.u.GetSystemMetrics(78), a.u.GetSystemMetrics(79)
        if w > 0 and h > 0:
            return win_capture.grab((l, t, l + w, t + h))
        from PIL import ImageGrab
        return ImageGrab.grab(all_screens=True).convert("RGB")


# ================================================================ radios

async def _radios_async(kinds: tuple, on: bool | None) -> list[tuple[str, bool]]:
    from winrt.windows.devices.radios import Radio, RadioAccessStatus, RadioKind, RadioState
    names = {RadioKind.WI_FI: "wifi", RadioKind.BLUETOOTH: "bluetooth", RadioKind.MOBILE_BROADBAND: "mobile"}
    status = await Radio.request_access_async()
    if on is not None and status != RadioAccessStatus.ALLOWED:
        raise RuntimeError("Windows does not let Nimbus switch radios (Settings > Privacy & security > Radios)")
    out = []
    for r in await Radio.get_radios_async():
        n = names.get(r.kind)
        if n not in kinds:
            continue
        if on is not None:
            res = await r.set_state_async(RadioState.ON if on else RadioState.OFF)
            if res != RadioAccessStatus.ALLOWED:
                raise RuntimeError(f"Windows refused to switch {n}")
        out.append((n, r.state == RadioState.ON))
    return out


def radios(kinds: tuple, on: bool | None = None) -> list[tuple[str, bool]]:
    """Switch (or with on=None just read) the radios of these kinds: 'wifi', 'bluetooth', 'mobile'."""
    try:
        res = run_async(_radios_async, kinds, on)
    except ImportError as e:
        raise RuntimeError("the winrt packages are missing (pip install winrt-Windows.Devices.Radios)") from e
    if not res and on is not None:
        raise RuntimeError("this PC has no " + " or ".join(kinds).replace("wifi", "Wi-Fi").replace("bluetooth", "Bluetooth") + " radio")
    return res


_BT_CACHE: tuple[float, list[str]] = (0.0, [])


def bt_devices() -> list[str]:
    """Names of paired Bluetooth devices (what Windows lists under Bluetooth in the device manager). Cached 10 s:
    the query is a PowerShell spawn."""
    global _BT_CACHE
    if time.monotonic() - _BT_CACHE[0] < 10 and _BT_CACHE[0]:
        return list(_BT_CACHE[1])
    names = _bt_devices_ps()
    _BT_CACHE = (time.monotonic(), names)
    return list(names)


def _bt_devices_ps() -> list[str]:
    r = ps("Get-PnpDevice -Class Bluetooth -ErrorAction SilentlyContinue | Where-Object { $_.FriendlyName } | "
           "Select-Object -ExpandProperty FriendlyName", timeout=15)
    skip = re.compile(r"enumerator|radio|adapter|transport|^microsoft|generic|avrcp|rfcomm|service|gatt|wireless bluetooth|intel", re.I)
    names = []
    for n in r.stdout.splitlines():
        n = n.strip()
        if n and not skip.search(n) and n not in names:
            names.append(n)
    return names


# ================================================================ Do not disturb

_TOAST_KEY = r"Software\Microsoft\Windows\CurrentVersion\PushNotifications"


def dnd(on: bool | None) -> str:
    """Windows has no public switch for Focus / Do not disturb. What can be done: the 'Get notifications from apps and
    other senders' switch (HKCU ToastEnabled), which turns every banner off. The reply says so."""
    import winreg
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _TOAST_KEY) as k:
        try:
            cur = winreg.QueryValueEx(k, "ToastEnabled")[0]
        except OSError:
            cur = 1
        want_on = (cur != 0) if on is None else on
        winreg.SetValueEx(k, "ToastEnabled", 0, winreg.REG_DWORD, 0 if want_on else 1)
    return ("Do not disturb on: Windows notification banners are switched off (Windows has no Focus switch Nimbus can "
            "reach, so this is the Settings > System > Notifications master switch)" if want_on else
            "Do not disturb off: notification banners are back on")


# ================================================================ power

def lock() -> None:
    api().u.LockWorkStation()


# `rundll32 powrprof.dll,SetSuspendState 0,1,0` hibernates whenever hibernation is switched on (the default on most
# PCs); the .NET call with 'Suspend' really sleeps. quick._win_sleep calls powrprof directly and falls back to this.
_SLEEP_CMD = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
              "Add-Type -AssemblyName System.Windows.Forms; "
              "[System.Windows.Forms.Application]::SetSuspendState('Suspend', $false, $false) | Out-Null"]
POWER = {"sleep": _SLEEP_CMD,
         "hibernate": ["shutdown", "/h"], "restart": ["shutdown", "/r", "/t", "0"], "shut down": ["shutdown", "/s", "/t", "0"],
         "log out": ["shutdown", "/l"]}
POWER["suspend"] = POWER["sleep"]
POWER["reboot"] = POWER["restart"]
POWER["shutdown"] = POWER["power off"] = POWER["shut down"]


SETTINGS = {"wifi": "network-wifi", "network": "network", "bluetooth": "bluetooth", "sound": "sound", "display": "display",
            "power": "powersleep", "settings": "", "nightlight": "nightlight", "notifications": "notifications",
            "apps": "appsfeatures", "privacy": "privacy", "update": "windowsupdate", "storage": "storagesense"}


def open_settings(page: str) -> str:
    os.startfile("ms-settings:" + SETTINGS.get(page, ""))  # noqa: S606
    return f"Opened {page} settings"


# ================================================================ system

def battery() -> dict | None:
    import psutil
    b = psutil.sensors_battery()
    return {"pct": round(b.percent), "charging": bool(b.power_plugged)} if b else None


def cpu_percent() -> int:
    import psutil
    return round(psutil.cpu_percent(interval=0.25))


def memory() -> tuple[int, int]:
    """(used bytes, total bytes), the way the Linux card counts it (total minus available)."""
    import psutil
    m = psutil.virtual_memory()
    return m.total - m.available, m.total


def local_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.settimeout(2)
        s.connect(("1.1.1.1", 80))  # no packet is sent: this only makes Windows pick the outgoing interface
        return s.getsockname()[0]
    except OSError:
        return "?"
    finally:
        s.close()


def desktop_count() -> int:
    from pyvda import get_virtual_desktops
    return len(get_virtual_desktops())


# ================================================================ files

SEARCH_ROOTS = ("desktop", "documents", "downloads", "pictures", "videos", "music")


def search_files(name: str, limit: int = 8, seconds: float = 6.0) -> list[str]:
    """Files whose name contains `name` in the user's own folders (a walk with a time limit)."""
    want = name.lower()
    end = time.time() + seconds
    hits: list[str] = []
    skip = {"node_modules", "__pycache__", "appdata", "site-packages", ".git", "$recycle.bin"}
    for root in dict.fromkeys(known_folder(r) for r in SEARCH_ROOTS):
        stack = [root]
        while stack and time.time() < end and len(hits) < limit * 4:
            d = stack.pop()
            try:
                with os.scandir(d) as it:
                    for e in it:
                        if e.name.lower() in skip or e.name.startswith("."):
                            continue
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                        elif want in e.name.lower():
                            hits.append(e.path)
            except OSError:
                continue
    return hits


# ================================================================ windows

def window_pid(hwnd: int) -> int:
    a = api()
    pid = a.w.DWORD(0)
    a.u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


_EXE_CACHE: dict[int, tuple[float, str]] = {}


def pid_exe(pid: int) -> str:
    """'spotify.exe' for a process id ('' when unknown). Cached 30 s per pid, successes and misses alike: finding a
    window by app name asks this for every window, and each ask is OpenProcess + QueryFullProcessImageName."""
    now = time.monotonic()
    hit = _EXE_CACHE.get(pid)
    if hit and now - hit[0] < 30:
        return hit[1]
    a = api()
    name = ""
    h = a.k.OpenProcess(0x1000, False, pid) if pid else None  # PROCESS_QUERY_LIMITED_INFORMATION
    if h:
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = a.w.DWORD(1024)
            name = os.path.basename(buf.value) if a.k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)) else ""
        finally:
            a.k.CloseHandle(h)
    if len(_EXE_CACHE) > 512:
        _EXE_CACHE.clear()
    _EXE_CACHE[pid] = (now, name)
    return name


def window_exe(hwnd: int) -> str:
    """'spotify.exe' for the program that owns this window ('' when unknown)."""
    return pid_exe(window_pid(hwnd))



_SHELL_CLASSES = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}


def top_window() -> int | None:
    """The window the user is working in: the front-most one that is not Nimbus' own bar (which has the keyboard focus
    while a command is typed) and not the desktop or taskbar."""
    import desktop
    own = desktop.own_pids()
    best = None
    for w in desktop.list_windows():
        if w.get("class") in _SHELL_CLASSES:
            continue
        try:
            if window_pid(int(w["address"])) in own:
                continue
        except (ValueError, OSError):
            continue
        if best is None or w.get("recent", 99) < best.get("recent", 99):
            best = w
    return int(best["address"]) if best else None


def real_pid(hwnd: int) -> int:
    """The process that owns a window. A UWP app's top window belongs to ApplicationFrameHost.exe; the app itself
    owns a child (Windows.UI.Core.CoreWindow), so that child's pid is the one to end.  # winfix-r2:apps-keys"""
    pid = window_pid(hwnd)
    if pid_exe(pid).lower() != "applicationframehost.exe":
        return pid
    a = api()
    found: list[int] = []
    proc = ctypes.WINFUNCTYPE(a.w.BOOL, a.w.HWND, a.w.LPARAM)

    def cb(child, _lp):
        try:
            cp = window_pid(child)
            if cp and cp != pid:
                found.append(cp)
                return False
        except Exception:  # noqa: BLE001
            pass
        return True
    a.u.EnumChildWindows.argtypes = [a.w.HWND, proc, a.w.LPARAM]
    a.u.EnumChildWindows(hwnd, proc(cb), 0)
    if not found:
        raise RuntimeError("could not tell which app owns that window (a Store app that is suspended?)")
    return found[0]


def window_op(hwnd: int, what: str) -> str:
    a = api()
    if what == "minimize":
        a.u.ShowWindow(hwnd, 6)  # SW_MINIMIZE
        return "Minimized"
    if what == "maximize":
        if a.u.IsZoomed(hwnd):
            a.u.ShowWindow(hwnd, 9)  # SW_RESTORE
            return "Restored"
        a.u.ShowWindow(hwnd, 3)  # SW_MAXIMIZE
        return "Maximized"
    if what == "close":
        if not a.u.PostMessageW(hwnd, 0x0010, 0, 0):  # WM_CLOSE: the program may ask to save first
            raise RuntimeError("Windows would not let Nimbus close that window (it runs as administrator?)")
        return "Closed"
    if what == "kill":
        h = a.k.OpenProcess(0x0001, False, real_pid(hwnd))  # PROCESS_TERMINATE
        if not h:
            raise RuntimeError("Windows would not let Nimbus end that program (it runs as administrator?)")
        try:
            a.k.TerminateProcess(h, 1)
        finally:
            a.k.CloseHandle(h)
        return "Force quit"
    raise ValueError(what)


def default_mic_name() -> str:
    """The default recording device's name (for "is it a headset?"); '' if it cannot be read."""
    try:
        import sounddevice as sd
        return str(sd.query_devices(kind="input").get("name", ""))
    except Exception:  # noqa: BLE001
        return ""


def place_window(hwnd: int, x: int, y: int, w: int, h: int) -> None:
    """Move and size a window (restoring it first when it is minimised or maximised): workspace layouts use it."""
    a = api()
    u = a.u
    u.SetWindowPos.argtypes = [a.w.HWND, a.w.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, a.w.UINT]
    u.SetWindowPos.restype = a.w.BOOL
    if u.IsZoomed(hwnd):
        u.ShowWindow(hwnd, 9)  # SW_RESTORE
    # SWP_NOZORDER | SWP_NOACTIVATE
    if not u.SetWindowPos(hwnd, None, int(x), int(y), int(w), int(h), 0x0004 | 0x0010):
        raise OSError(f"SetWindowPos failed ({ctypes.get_last_error()})")
