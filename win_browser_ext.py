"""Windows helpers for the Nimbus Hands browser extension (Chrome, Edge, Brave, Vivaldi, Opera, Chromium).

Nimbus has no native-messaging host: the extension connects out to ws://127.0.0.1:<port>/hands, so nothing is
registered in the registry. A Chromium browser on Windows only takes an unpacked extension through its extensions page
(Chrome and Edge removed --load-extension for normal builds, and force-install policies need a signed store build).
This module finds the browsers that are installed, picks the one the user actually uses, and says where its extensions
page and Developer-mode switch are. Pure standard library; winreg is imported lazily so it also imports on Linux.
"""
from __future__ import annotations

import os

# key, display name, exe name, extensions page, default-browser ProgId prefix, App Paths / install sub-path
BROWSERS = (
    ("chrome", "Chrome", "chrome.exe", "chrome://extensions", ("ChromeHTML",), r"Google\Chrome\Application"),
    ("edge", "Edge", "msedge.exe", "edge://extensions", ("MSEdgeHTM",), r"Microsoft\Edge\Application"),
    ("brave", "Brave", "brave.exe", "brave://extensions", ("BraveHTML",), r"BraveSoftware\Brave-Browser\Application"),
    ("vivaldi", "Vivaldi", "vivaldi.exe", "vivaldi://extensions", ("VivaldiHTM",), r"Vivaldi\Application"),
    ("opera", "Opera", "opera.exe", "opera://extensions", ("OperaStable", "Opera"), r"Programs\Opera"),
    ("chromium", "Chromium", "chrome.exe", "chrome://extensions", ("ChromiumHTM",), r"Chromium\Application"),
)
_BY_KEY = {b[0]: b for b in BROWSERS}


def _reg_value(hive: str, path: str, name: str = ""):
    """A registry string value (hive is "HKCU" or "HKLM"), or None. Never raises. Injectable as the `reg` argument."""
    try:
        import winreg
        root = {"HKCU": winreg.HKEY_CURRENT_USER, "HKLM": winreg.HKEY_LOCAL_MACHINE}[hive]
        with winreg.OpenKey(root, path) as k:
            return winreg.QueryValueEx(k, name)[0]
    except Exception:  # noqa: BLE001
        return None


def _info(key: str, exe: str) -> dict:
    b = _BY_KEY[key]
    return {"key": key, "name": b[1], "exe": exe, "page": b[3]}


def installed(env: dict | None = None, reg=None) -> list[dict]:
    """Installed Chromium browsers, in preference order (Chrome, Edge, Brave, ...), each once.

    env: environment mapping (default os.environ). reg: registry reader reg(hive, path, name) -> str | None
    (default the real registry); pass `lambda *a: None` to ignore the registry."""
    env = os.environ if env is None else env
    reg = _reg_value if reg is None else reg
    bases = [env.get(k, "") for k in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
    found = []
    for key, _n, exe, _p, _ids, sub in BROWSERS:
        hit = None
        for b in bases:
            f = os.path.join(b, sub, exe) if b else ""
            if f and os.path.isfile(f):
                hit = f
                break
        if hit is None and key != "chromium":  # App Paths: covers installs on another drive or in a custom folder
            for hive in ("HKCU", "HKLM"):
                v = reg(hive, rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}", "")
                if v and os.path.isfile(str(v).strip('"')):
                    hit = str(v).strip('"')
                    break
        if hit:
            found.append(_info(key, hit))
    return found


def default_key(reg=None) -> str | None:
    """Key of the user's default web browser when it is one of ours, from the https UserChoice ProgId."""
    reg = _reg_value if reg is None else reg
    pid = reg("HKCU", r"SOFTWARE\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice", "ProgId")
    for key, _n, _e, _p, ids, _s in BROWSERS:
        if pid and any(str(pid).startswith(i) for i in ids):
            return key
    return None


def pick(browsers: list[dict] | None = None, default: str | None = None, env: dict | None = None, reg=None) -> dict | None:
    """The browser to set the extension up in: the user's default when it is Chromium-based, else the first installed."""
    bs = installed(env, reg) if browsers is None else browsers
    d = default_key(reg) if default is None else default
    for b in bs:
        if b["key"] == d:
            return b
    return bs[0] if bs else None


def picker_hint(b: dict) -> str:
    """Where the Developer-mode switch sits differs: Edge keeps it in the left column, the others top right."""
    where = "in the left column" if b["key"] == "edge" else "(top right)"
    return (f"If the 'Developer mode' switch {where} is off, turn it on.")
