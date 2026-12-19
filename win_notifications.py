"""Windows notifications for Nimbus: toasts (in-process WinRT first, PowerShell as a fallback) and a best-effort
reader for the notifications already on screen. Importable anywhere; only the WinRT calls need Windows."""
from __future__ import annotations

import base64
import os
import shutil
import subprocess
import sys
import threading
from xml.sax.saxutils import escape as _esc

NO_WINDOW = 0x08000000
# 'Windows PowerShell' app id: exists on every PC, so a toast from an unregistered app still shows.
AUMID = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"
_MAX_TITLE, _MAX_BODY = 200, 1000


def _clean(s, limit: int) -> str:
    s = "" if s is None else str(s)
    # XML 1.0 forbids most control characters; one in the text makes LoadXml throw
    s = "".join(ch for ch in s if ch in "\t\n\r" or (ord(ch) >= 32 and not 0xD800 <= ord(ch) <= 0xDFFF
                                                         and ord(ch) not in (0xFFFE, 0xFFFF)))
    return s[:limit]


def toast_xml(title: str, body: str = "", silent: bool = True) -> str:
    """The toast payload. Text is escaped (including quotes) and stripped of characters XML cannot hold."""
    t = _esc(_clean(title, _MAX_TITLE), {'"': "&quot;"})
    b = _esc(_clean(body, _MAX_BODY), {'"': "&quot;"})
    lines = f"<text>{t}</text>" + (f"<text>{b}</text>" if b else "")
    return (f'<toast duration="long"><visual><binding template="ToastGeneric">{lines}</binding></visual>'
            f'<audio silent="{"true" if silent else "false"}"/></toast>')


def toasts_enabled() -> bool:
    """False when the Settings master switch for notification banners is off (Nimbus's own do-not-disturb)."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\PushNotifications") as k:
            return winreg.QueryValueEx(k, "ToastEnabled")[0] != 0
    except Exception:
        return True


def _show_winrt(xml: str) -> None:
    from winrt.windows.data.xml.dom import XmlDocument
    from winrt.windows.ui.notifications import ToastNotification, ToastNotificationManager
    doc = XmlDocument()
    doc.load_xml(xml)
    ToastNotificationManager.create_toast_notifier_with_id(AUMID).show(ToastNotification(doc))


_PS = ("[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime] | Out-Null;"
       "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType=WindowsRuntime] | Out-Null;"
       "$x = New-Object Windows.Data.Xml.Dom.XmlDocument; $x.LoadXml($env:NIMBUS_XML);"
       "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('" + AUMID + "').Show("
       "[Windows.UI.Notifications.ToastNotification]::new($x))")


def _show_powershell(xml: str, wait: bool) -> int:
    enc = base64.b64encode(("$ErrorActionPreference='Stop';" + _PS).encode("utf-16-le")).decode()
    try:
        from winsys import ps_exe  # looked up once, not on every toast
        exe = ps_exe()
    except Exception:  # noqa: BLE001
        exe = shutil.which("powershell") or "powershell"
    cmd = [exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
           "-EncodedCommand", enc]
    env = {**os.environ, "NIMBUS_XML": xml}
    flags = NO_WINDOW if sys.platform == "win32" else 0
    if wait:
        return subprocess.run(cmd, env=env, capture_output=True, timeout=20, creationflags=flags,
                              stdin=subprocess.DEVNULL).returncode
    subprocess.Popen(cmd, env=env, creationflags=flags, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL)
    return 0


_winrt_ok = True  # flips to False after the first failure so later toasts skip straight to PowerShell
_lock = threading.Lock()


def toast(title: str, body: str = "", wait: bool = False) -> int:
    """Show a toast. In-process WinRT when the winrt packages are installed (about 1 ms, no PowerShell spawn),
    otherwise PowerShell. Returns 0 on success, nonzero when wait=True and PowerShell failed."""
    global _winrt_ok
    xml = toast_xml(title, body)
    with _lock:
        use = _winrt_ok
    if use:
        try:
            _show_winrt(xml)
            return 0
        except ImportError:  # packages missing: stop trying. Any other error (a transient COM failure) only
            with _lock:      # sends this one toast down the PowerShell path
                _winrt_ok = False
        except Exception:
            pass
    return _show_powershell(xml, wait)


# ---------------------------------------------------------------- reading what is on screen

def read_notifications(limit: int = 10) -> list[dict]:
    """Toasts currently in Action Centre as [{app, title, body}], newest first.

    Needs the UserNotificationListener permission, which Windows grants only to apps with package identity; a plain
    Python process is normally refused. Raises RuntimeError with a plain-English reason then."""
    from winsys import run_async  # lazy: winsys is Windows-only
    return run_async(_read_async, limit)


async def _read_async(limit: int) -> list[dict]:
    try:
        from winrt.windows.ui.notifications import NotificationKinds
        from winrt.windows.ui.notifications.management import UserNotificationListener, UserNotificationListenerAccessStatus
    except ImportError:
        raise RuntimeError("reading notifications needs the winrt-Windows.UI.Notifications.Management package")
    lis = UserNotificationListener.current
    status = lis.get_access_status()
    if status != UserNotificationListenerAccessStatus.ALLOWED:
        status = await lis.request_access_async()
    if status != UserNotificationListenerAccessStatus.ALLOWED:
        raise RuntimeError("Windows does not let Nimbus read notifications (Settings > Privacy > Notifications, and "
                           "it needs an app with package identity)")
    out = []
    for n in await lis.get_notifications_async(NotificationKinds.TOAST):
        try:
            texts = [t.text for t in n.notification.visual.get_binding("ToastGeneric").get_text_elements()]
        except Exception:
            texts = []
        try:  # winfix-r2:tests-premiere: display_info needs winrt-Windows.ApplicationModel; fall back to the app id
            app = n.app_info.display_info.display_name
        except Exception:
            try:
                app = str(n.app_info.app_user_model_id or "")
            except Exception:
                app = ""
        out.append({"app": app,
                    "title": texts[0] if texts else "", "body": " ".join(texts[1:]), "_t": n.creation_time})
    out.sort(key=lambda d: str(d["_t"]), reverse=True)
    for d in out:
        d.pop("_t", None)
    return out[:limit]
