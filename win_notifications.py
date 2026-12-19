"""Windows toasts for Nimbus: in-process WinRT first, PowerShell as a fallback. Importable anywhere; only the
WinRT and PowerShell calls need Windows. Windows itself honours the Settings notification switches."""
from __future__ import annotations

import base64
import logging
import os
import shutil
import subprocess
import sys
import threading
from xml.sax.saxutils import escape as _esc

log = logging.getLogger("nimbus.notifications")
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
            log.info("winrt packages missing, using PowerShell for toasts")
            with _lock:      # sends this one toast down the PowerShell path
                _winrt_ok = False
        except Exception as e:
            log.warning("winrt toast failed (%r), falling back to PowerShell", e)
    rc = _show_powershell(xml, wait)
    if rc:
        log.warning("PowerShell toast failed with exit code %s", rc)
    return rc
