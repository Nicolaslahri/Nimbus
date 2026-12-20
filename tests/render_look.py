"""Offscreen render of the Windows bar with the "Look" settings page open, in dark and light.

Run:  QT_QPA_PLATFORM=offscreen python3 tests/render_look.py [outdir]
No daemon, microphone or desktop is touched: the bar gets a stub bridge and fake daemon events.
Also imported by test_themes.py, which runs render_all() when PySide6 is installed.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "windows"))
os.environ["QT_QPA_PLATFORM"] = "offscreen"  # never a real window on the user's desktop
os.environ.setdefault("QT_QUICK_BACKEND", "software")


def render_all(outdir: str) -> dict:
    """The Appearance page of the one settings window (SettingsAppBody), dark and light, on the Windows host."""
    from PySide6.QtCore import QObject
    from PySide6.QtTest import QTest
    import themes
    from tests import win_bloom_harness as W

    class H(W.Host):
        def runTest(self):
            pass

    H.setUpClass()
    out = {}
    try:
        for mode, accent in (("dark", "nimbus"), ("light", "sunset")):
            t = H()
            t.setUp()
            try:
                settings = themes.normalize({"mode": mode, "accent": accent, "name": "Cumulus", "size": "large"})
                t.bridge.feed("appearance", themes.payload(settings, system_dark=True, probe=False))
                t.js("root.openFullSettings('appearance')")
                QTest.qWait(1200)
                win = t.root.findChild(QObject, "settingsWin")
                assert win is not None and win.isVisible(), "the settings window did not open"
                win.setColor("#7a7f90")
                img = win.grabWindow()
                path = os.path.join(outdir, f"look-{mode}.png")
                img.save(path)
                out[mode] = {"path": path, "w": img.width(), "h": img.height(), "barWidth": W.plain(t.root.property("barWidth")),
                             "cyan": t.root.property("cyan").name(), "wake": W.plain(t.root.property("wakeName"))}
            finally:
                t.tearDown()
    finally:
        H.tearDownClass()
    return out


if __name__ == "__main__":
    d = sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp()
    print(json.dumps(render_all(d), indent=2))
