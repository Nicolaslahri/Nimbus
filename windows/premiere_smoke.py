"""Nimbus + Premiere Pro smoke test for Windows.

Run from the Nimbus folder (Premiere open with a project for the live checks):

    python windows\\premiere_smoke.py            # check only
    python windows\\premiere_smoke.py --install  # also install/refresh the panel first
    python windows\\premiere_smoke.py --offline  # skip checks that need Premiere running

Prints PASS / FAIL / SKIP per check and exits 1 when anything FAILs. Nothing here edits a project:
the live checks only read the playhead and ping the panel. Secrets are never printed.

This file is now a thin wrapper: running it starts tools/editing_smoke.py with --app premiere --read-only (the full runner:
every tools/smoke_checks file, timings, a report; run that one without --read-only for the editing checks on a scratch
sequence). run() below is the old offline-capable check list, kept for tests/test_premiere_windows.py.
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import premiere  # noqa: E402

PASS, FAIL, SKIP = "PASS", "FAIL", "SKIP"


def check_platform():
    return (PASS, sys.platform) if sys.platform.startswith("win") else (FAIL, f"not Windows ({sys.platform})")


def check_app():
    p = premiere.app_path()
    return (PASS, p) if p else (FAIL, "Premiere Pro not found (Program Files or the App Paths registry key)")


def check_panel_source():
    need = [os.path.join(premiere.PANEL_SRC, *p) for p in
            (("CSXS", "manifest.xml"), ("src", "index.html"), ("src", "panel.js"), ("src", "host", "premiere.jsx"))]
    gone = [os.path.relpath(p, premiere.PANEL_SRC) for p in need if not os.path.isfile(p)]
    return (FAIL, "missing: " + ", ".join(gone)) if gone else (PASS, "panel sources present")


def check_host_source():
    try:
        src = premiere.host_source()
    except OSError as e:
        return FAIL, f"cannot read the host scripts ({e.__class__.__name__})"
    extras = [n for n in os.listdir(premiere.HOST_EXTRAS) if n.endswith(".jsx")] if os.path.isdir(premiere.HOST_EXTRAS) else []
    return (PASS, f"{len(src) // 1024} KB, {len(extras)} editing skill file(s) bundled") if len(src) > 10000 \
        else (FAIL, "host script suspiciously small")


def check_installed():
    d = premiere.ext_dir()
    stamp = os.path.join(d, ".nimbus-stamp")
    if not os.path.isfile(stamp):
        return FAIL, f"panel not installed in {d} (run with --install)"
    have = open(stamp, encoding="utf-8").read().strip()
    want = premiere._panel_stamp(premiere.PANEL_SRC)
    if have != want:
        return FAIL, f"installed panel is out of date in {d} (run with --install, then restart Premiere)"
    jsx = os.path.join(d, "src", "host", "premiere.jsx")
    if not os.path.isfile(jsx) or os.path.getsize(jsx) < 10000:
        return FAIL, "installed premiere.jsx is missing or truncated"
    return PASS, d


def check_registry():
    try:
        import winreg
    except ImportError:
        return SKIP, "winreg unavailable"
    bad = []
    for v in premiere.CSXS_VERSIONS:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"Software\Adobe\CSXS.{v}") as k:
                if str(winreg.QueryValueEx(k, "PlayerDebugMode")[0]) != "1":
                    bad.append(v)
        except OSError:
            bad.append(v)
    first, last = premiere.CSXS_VERSIONS[0], premiere.CSXS_VERSIONS[-1]
    return (FAIL, "PlayerDebugMode is not 1 for CSXS " + ", ".join(map(str, bad))) if bad \
        else (PASS, f"PlayerDebugMode=1 for CSXS {first}..{last}")


def check_token():
    try:
        t = open(premiere.TOKEN_PATH, encoding="utf-8").read().strip()
    except OSError:
        return FAIL, f"no token file at {premiere.TOKEN_PATH}"
    return (PASS, f"{premiere.TOKEN_PATH} ({len(t)} characters)") if len(t) >= 32 else (FAIL, "token is too short")


def check_running():
    return (PASS, "Premiere Pro is running") if premiere.premiere_running() else (SKIP, "Premiere Pro is not running")


def check_ping():
    return (PASS, f"panel answers on 127.0.0.1:{premiere.PORT}") if premiere.ping() else \
        (FAIL, "panel does not answer. Restart Premiere, then open Window > Extensions > Nimbus for Premiere Pro")


def check_call():
    try:
        r = premiere.call("getPlayheadPosition", timeout=8)
    except Exception as e:  # noqa: BLE001
        return FAIL, f"{e.__class__.__name__}: {e}"
    return PASS, f"getPlayheadPosition -> {str(r)[:80]}"


def check_front():
    try:
        import desktop
        import winsys
    except Exception as e:  # noqa: BLE001
        return SKIP, f"desktop layer unavailable ({e.__class__.__name__})"
    hits = [w for w in desktop.list_windows() if premiere.window_is_premiere(w)]
    if hits:
        return PASS, f"Premiere window detected: {hits[0]['title'][:60]!r}"
    return SKIP, "no Premiere window visible (minimised, or on another virtual desktop)"


OFFLINE = [("Windows", check_platform), ("Premiere installed", check_app), ("Panel sources", check_panel_source),
           ("Host scripts bundle", check_host_source), ("Panel installed and current", check_installed),
           ("PlayerDebugMode registry", check_registry), ("Shared token", check_token)]
LIVE = [("Premiere running", check_running), ("Premiere window detection", check_front),
        ("Panel connection", check_ping), ("Host call", check_call)]


def run(install: bool = False, offline: bool = False, out=print) -> int:
    if install:
        out(f"install: {premiere.install(force=False)}")
    failed = 0
    skip_live = offline
    for name, fn in OFFLINE + LIVE:
        if name in dict(LIVE) and skip_live:
            status, msg = SKIP, "offline mode"
        else:
            try:
                status, msg = fn()
            except Exception as e:  # noqa: BLE001
                status, msg = FAIL, f"{e.__class__.__name__}: {e}"
        if name == "Premiere running" and status == SKIP:
            skip_live = True  # no point pinging a panel that is not there
        failed += status == FAIL
        out(f"[{status}] {name}: {msg}")
    out("RESULT: " + ("all good" if not failed else f"{failed} check(s) failed"))
    return 1 if failed else 0


def main(argv=None) -> int:
    """Delegate to tools/editing_smoke.py: --app premiere --read-only plus whatever flags were given (--install, --json, ...)."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--offline" in argv:  # the old offline mode: the original check list, no connection
        return run("--install" in argv, True)
    tools = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools")
    sys.path.insert(0, tools)
    import editing_smoke
    flags, skip = [], False
    for a in argv:  # drop --read-only and any --app X / --app=X: the wrapper pins both
        if skip:
            skip = False
        elif a == "--app":
            skip = True
        elif a != "--read-only" and not a.startswith("--app="):
            flags.append(a)
    return editing_smoke.main(["--app", "premiere", "--read-only"] + flags)


if __name__ == "__main__":
    sys.exit(main())
