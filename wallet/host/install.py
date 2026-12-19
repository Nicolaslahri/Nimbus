# SPDX-License-Identifier: MIT
# Copyright (c) Nimbus contributors. See LICENSE.
"""Install, remove and self-check the Native Messaging host manifests for Chrome, Chromium, Brave, Edge and Firefox.

    python -m wallet.host.install install   [--browser NAME ...] [--chrome-extension-id ID] [--firefox-extension-id ID] [--dry-run]
    python -m wallet.host.install uninstall [--browser NAME ...]
    python -m wallet.host.install check     [--browser NAME ...] [--no-ping]

Pinning: Chromium-family manifests carry allowed_origins = ["chrome-extension://<id>/"] (exactly one), Firefox
carries allowed_extensions = ["<id>"]. A browser whose extension id is not supplied is skipped, never installed
with a wildcard. The launcher repeats the pin, so the host refuses any other caller even if the manifest is edited.
The Chrome id is derived from the extension's public key: put a "key" into extension/manifest.json so the id is
stable, then pass it here (or set NIMBUS_CHROME_EXTENSION_ID / NIMBUS_FIREFOX_EXTENSION_ID).

Linux manifests go under the browser's NativeMessagingHosts directory in the home folder. Windows manifests go
under %LOCALAPPDATA%\\Nimbus\\native-host and are registered in HKCU (no admin needed). Windows paths are UNTESTED
on a real Windows machine here; the registry layer is exercised with a fake."""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import stat
import subprocess
import sys
from dataclasses import dataclass, field
from typing import Any, Optional

from .nimbus_native_host import HOST_NAME, PROTOCOL, encode_message

BROWSERS = ("chrome", "chromium", "brave", "edge", "firefox")
CHROMIUM_FAMILY = ("chrome", "chromium", "brave", "edge")
_CHROME_ID = re.compile(r"^[a-p]{32}$")
_FF_ID = re.compile(r"^(?:[A-Za-z0-9._+-]{1,64}@[A-Za-z0-9._+-]{1,64}|\{[0-9a-fA-F-]{36}\})$")
DESCRIPTION = "Nimbus wallet: hands secrets from the local wallet service to the Nimbus extension"

_LINUX_DIRS = {
    "chrome": ".config/google-chrome",
    "chromium": ".config/chromium",
    "brave": ".config/BraveSoftware/Brave-Browser",
    "edge": ".config/microsoft-edge",
    "firefox": ".mozilla",
}
_LINUX_NMH = {k: ("native-messaging-hosts" if k == "firefox" else "NativeMessagingHosts") for k in BROWSERS}
_WIN_KEYS = {
    "chrome": r"Software\Google\Chrome\NativeMessagingHosts",
    "chromium": r"Software\Chromium\NativeMessagingHosts",
    "brave": r"Software\BraveSoftware\Brave-Browser\NativeMessagingHosts",
    "edge": r"Software\Microsoft\Edge\NativeMessagingHosts",
    "firefox": r"Software\Mozilla\NativeMessagingHosts",
}


class InstallError(Exception):
    pass


@dataclass
class Env:
    platform: str = field(default_factory=lambda: sys.platform)
    home: str = field(default_factory=lambda: os.path.expanduser("~"))
    data_dir: Optional[str] = None       # where launchers and (on Windows) manifests live
    winreg: Any = None                   # module-like with CreateKey/SetValue/DeleteKey/OpenKey/QueryValue
    python: str = field(default_factory=lambda: sys.executable)
    script: str = field(default_factory=lambda: os.path.join(os.path.dirname(os.path.abspath(__file__)), "nimbus_native_host.py"))

    @property
    def windows(self) -> bool:
        return self.platform == "win32"

    def base(self) -> str:
        if self.data_dir:
            return self.data_dir
        if self.windows:
            return os.path.join(os.environ.get("LOCALAPPDATA") or os.path.join(self.home, "AppData", "Local"), "Nimbus", "native-host")
        return os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.join(self.home, ".local", "share"), "nimbus", "native-host")

    def reg(self) -> Any:
        if self.winreg is not None:
            return self.winreg
        import winreg  # type: ignore[import-not-found]  # Windows only
        return winreg


# ------------------------------------------------------------------------------------------------ pure builders

def family(browser: str) -> str:
    if browser not in BROWSERS:
        raise InstallError(f"unknown browser {browser!r}")
    return "firefox" if browser == "firefox" else "chromium"


def check_ids(chrome_id: Optional[str], firefox_id: Optional[str]) -> None:
    if chrome_id is not None and not _CHROME_ID.match(chrome_id):
        raise InstallError("chrome extension id must be 32 characters a-p")
    if firefox_id is not None and not _FF_ID.match(firefox_id):
        raise InstallError("firefox extension id must look like name@domain or {uuid}")


def chrome_origin(chrome_id: str) -> str:
    return f"chrome-extension://{chrome_id}/"


def launcher_path(env: Env, browser: str) -> str:
    return os.path.join(env.base(), f"{HOST_NAME}.{family(browser)}" + (".cmd" if env.windows else ".sh"))


def manifest_path(env: Env, browser: str) -> str:
    if env.windows:
        return os.path.join(env.base(), f"{HOST_NAME}.{browser}.json")
    return os.path.join(env.home, _LINUX_DIRS[browser], _LINUX_NMH[browser], f"{HOST_NAME}.json")


def build_manifest(browser: str, launcher: str, chrome_id: Optional[str], firefox_id: Optional[str]) -> dict:
    m: dict = {"name": HOST_NAME, "description": DESCRIPTION, "path": launcher, "type": "stdio"}
    if family(browser) == "firefox":
        if not firefox_id:
            raise InstallError("firefox needs an extension id")
        m["allowed_extensions"] = [firefox_id]
    else:
        if not chrome_id:
            raise InstallError("chromium family needs an extension id")
        m["allowed_origins"] = [chrome_origin(chrome_id)]
    return m


def _unsafe(p: str) -> bool:
    return any(c in p for c in '"%\n\r\x00') or not os.path.isabs(p)


def build_launcher(env: Env, browser: str, chrome_id: Optional[str], firefox_id: Optional[str]) -> str:
    for p in (env.python, env.script):
        if _unsafe(p):
            raise InstallError("python or host path contains characters that cannot be quoted safely")
    pin = ["--firefox-id", firefox_id or ""] if family(browser) == "firefox" else ["--chrome-origin", chrome_origin(chrome_id or "")]
    if env.windows:
        return "@echo off\r\n\"%s\" \"%s\" %s %%*\r\n" % (env.python, env.script, " ".join(pin))
    return "#!/bin/sh\n# generated by the Nimbus wallet installer; do not edit\nexec %s %s %s \"$@\"\n" % (
        shlex.quote(env.python), shlex.quote(env.script), " ".join(shlex.quote(x) for x in pin))


def _ids_for(browser: str, chrome_id: Optional[str], firefox_id: Optional[str]) -> bool:
    return bool(firefox_id) if family(browser) == "firefox" else bool(chrome_id)


def detect(env: Env) -> list:
    """Browsers whose profile folder exists (Linux). On Windows all are listed; HKCU keys are created on demand."""
    if env.windows:
        return list(BROWSERS)
    return [b for b in BROWSERS if os.path.isdir(os.path.join(env.home, _LINUX_DIRS[b]))]


# ------------------------------------------------------------------------------------------------ install / remove

def _write(path: str, text: str, mode: int) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
        f.write(text)
    os.replace(tmp, path)


def install(env: Env, browsers: Optional[list] = None, chrome_id: Optional[str] = None, firefox_id: Optional[str] = None,
            dry_run: bool = False) -> list:
    chrome_id = chrome_id or os.environ.get("NIMBUS_CHROME_EXTENSION_ID") or None
    firefox_id = firefox_id or os.environ.get("NIMBUS_FIREFOX_EXTENSION_ID") or None
    check_ids(chrome_id, firefox_id)
    explicit = browsers is not None
    results = []
    for b in (browsers if explicit else detect(env)):
        family(b)
        if not _ids_for(b, chrome_id, firefox_id):
            results.append({"browser": b, "ok": False, "action": "skipped", "reason": "no_extension_id"})
            continue
        launcher, mpath = launcher_path(env, b), manifest_path(env, b)
        manifest = build_manifest(b, launcher, chrome_id, firefox_id)
        text = build_launcher(env, b, chrome_id, firefox_id)
        if not dry_run:
            _write(launcher, text, 0o700)
            if not env.windows:
                os.chmod(launcher, 0o700)
            _write(mpath, json.dumps(manifest, indent=2) + "\n", 0o644)
            if env.windows:
                w = env.reg()
                key = w.CreateKey(w.HKEY_CURRENT_USER, _WIN_KEYS[b] + "\\" + HOST_NAME)
                w.SetValue(key, "", w.REG_SZ, mpath)
        results.append({"browser": b, "ok": True, "action": "would_install" if dry_run else "installed", "manifest": mpath, "launcher": launcher})
    return results


def _owned_manifest(path: str) -> bool:
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f).get("name") == HOST_NAME
    except (OSError, ValueError, AttributeError):
        return False


def uninstall(env: Env, browsers: Optional[list] = None) -> list:
    results = []
    for b in (browsers if browsers is not None else list(BROWSERS)):
        family(b)
        mpath, launcher = manifest_path(env, b), launcher_path(env, b)
        removed = []
        if os.path.exists(mpath) and _owned_manifest(mpath):
            os.remove(mpath)
            removed.append("manifest")
        if env.windows:
            w = env.reg()
            try:
                w.DeleteKey(w.HKEY_CURRENT_USER, _WIN_KEYS[b] + "\\" + HOST_NAME)
                removed.append("registry")
            except OSError:
                pass
        results.append({"browser": b, "ok": True, "removed": removed})
    # launchers are shared by a family: delete once no manifest of that family is left
    for fam in ("chromium", "firefox"):
        members = [b for b in BROWSERS if family(b) == fam]
        if not any(os.path.exists(manifest_path(env, b)) and _owned_manifest(manifest_path(env, b)) for b in members):
            lp = launcher_path(env, members[0])
            if os.path.exists(lp):
                os.remove(lp)
                results.append({"browser": fam, "ok": True, "removed": ["launcher"]})
    return results


# ------------------------------------------------------------------------------------------------ self-check

def _ping(launcher: str, caller: str, env: Env) -> Optional[str]:
    """Run the launcher the way a browser would and send one ping. Returns a problem string or None."""
    args = [launcher, caller] if env.windows else ["/bin/sh", launcher, caller]
    try:
        p = subprocess.run(args, input=bytes(encode_message({"type": "ping", "id": 1})), capture_output=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return "ping_failed_to_run"
    out = p.stdout
    if len(out) < 4:
        return "ping_no_reply"
    try:
        reply = json.loads(out[4:4 + int.from_bytes(out[:4], sys.byteorder)].decode("utf-8"))
    except ValueError:
        return "ping_bad_reply"
    return None if reply.get("pong") is True and reply.get("protocol") == PROTOCOL else "ping_wrong_reply"


def self_check(env: Env, browsers: Optional[list] = None, ping: bool = True) -> list:
    """Verify each installed browser end to end. Never prints secrets; there are none here."""
    out = []
    for b in (browsers if browsers is not None else list(BROWSERS)):
        mpath, problems = manifest_path(env, b), []
        if not os.path.exists(mpath):
            out.append({"browser": b, "installed": False, "ok": None, "problems": []})
            continue
        try:
            with open(mpath, encoding="utf-8") as f:
                m = json.load(f)
        except (OSError, ValueError):
            out.append({"browser": b, "installed": True, "ok": False, "problems": ["manifest_unreadable"]})
            continue
        fam = family(b)
        if m.get("name") != HOST_NAME:
            problems.append("wrong_name")
        if m.get("type") != "stdio":
            problems.append("wrong_type")
        pins = m.get("allowed_extensions") if fam == "firefox" else m.get("allowed_origins")
        bad_key = "allowed_origins" if fam == "firefox" else "allowed_extensions"
        if bad_key in m:
            problems.append("wrong_pin_key")
        pin_re = _FF_ID if fam == "firefox" else re.compile(r"^chrome-extension://[a-p]{32}/$")
        if not (isinstance(pins, list) and len(pins) == 1 and isinstance(pins[0], str) and pin_re.match(pins[0])):
            problems.append("pin_not_exactly_one_extension")
        path = m.get("path")
        if not isinstance(path, str) or not os.path.isabs(path) or path != launcher_path(env, b):
            problems.append("path_not_our_launcher")
        elif not os.path.isfile(path):
            problems.append("launcher_missing")
        else:
            if not env.windows and (os.stat(path).st_mode & stat.S_IXUSR == 0 or os.stat(path).st_mode & 0o022):
                problems.append("launcher_permissions")
            try:
                text = open(path, encoding="utf-8").read()
            except OSError:
                text = ""
            if isinstance(pins, list) and pins and isinstance(pins[0], str):
                needle = pins[0]
                if needle not in text:
                    problems.append("launcher_pin_mismatch")
        if env.windows:
            try:
                w = env.reg()
                val = w.QueryValue(w.HKEY_CURRENT_USER, _WIN_KEYS[b] + "\\" + HOST_NAME)
                if val != mpath:
                    problems.append("registry_points_elsewhere")
            except OSError:
                problems.append("registry_missing")
        if ping and not problems and isinstance(pins, list):
            caller = pins[0]
            prob = _ping(path, caller, env)
            if prob:
                problems.append(prob)
        out.append({"browser": b, "installed": True, "ok": not problems, "problems": problems})
    return out


# ------------------------------------------------------------------------------------------------ CLI

def main(argv: Optional[list] = None, env: Optional[Env] = None) -> int:
    ap = argparse.ArgumentParser(prog="wallet.host.install", description=__doc__.split("\n")[0])
    ap.add_argument("command", choices=("install", "uninstall", "check"))
    ap.add_argument("--browser", action="append", choices=BROWSERS)
    ap.add_argument("--chrome-extension-id")
    ap.add_argument("--firefox-extension-id")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-ping", action="store_true")
    a = ap.parse_args(argv)
    env = env or Env()
    try:
        if a.command == "install":
            res = install(env, a.browser, a.chrome_extension_id, a.firefox_extension_id, a.dry_run)
            code = 0 if res and all(r["ok"] for r in res) else 1
        elif a.command == "uninstall":
            res, code = uninstall(env, a.browser), 0
        else:
            res = self_check(env, a.browser, not a.no_ping)
            inst = [r for r in res if r["installed"]]
            code = 0 if inst and all(r["ok"] for r in inst) else 1
    except InstallError as e:
        sys.stderr.write(f"error: {e}\n")
        return 2
    for r in res:
        sys.stdout.write(json.dumps(r, sort_keys=True) + "\n")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
