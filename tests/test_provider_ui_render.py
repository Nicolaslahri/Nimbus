"""Offscreen render of the Windows bar's settings page with the new provider form (skipped without PySide6)."""
import json
import os
import tempfile
import unittest
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"  # never a real window on the user's desktop
try:
    from PySide6.QtCore import QObject, QUrl, Signal, Slot, Property
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQuick import QQuickView
except ImportError:  # pragma: no cover
    QObject = None

ROOT = Path(__file__).resolve().parent.parent
OUT = os.environ.get("NIMBUS_RENDER_OUT", "")


@unittest.skipIf(QObject is None, "PySide6 not installed")
class ProviderForm(unittest.TestCase):
    def test_settings_page_loads_with_provider_form(self):
        class Bridge(QObject):
            client, voice = Signal(str), Signal(str)
            toggled, talkPressed, shown, relaunch = Signal(), Signal(), Signal(), Signal()
            sent = []

            @Slot(str)
            def send(self, line): self.sent.append(json.loads(line))
            @Slot(str)
            def voiceSend(self, line): pass
            @Slot(result=str)
            def loadSettings(self): return "{}"
            @Slot(str)
            def saveSettings(self, s): pass
            @Slot(str)
            def setMask(self, s): pass
            @Slot()
            def startMove(self): pass
            @Slot()
            def resetPosition(self): pass
            @Slot()
            def quit(self): pass
            avatarUrl = Property(str, lambda self: "", constant=True)

        app = QGuiApplication.instance() or QGuiApplication([])
        # the same file copy windows/bar.py build_qml does, without importing the Windows-only module
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            import shutil
            shutil.copytree(ROOT / "shell" / "arc", d / "arc", ignore=shutil.ignore_patterns("__pycache__"))
            bar = (ROOT / "windows" / "bar.qml").read_text(encoding="utf-8")
            (d / "bar.qml").write_text(bar.replace('import "../shell/arc"', 'import "arc"').replace('import "../shell/HeroLogic.js"', 'import "HeroLogic.js"'), encoding="utf-8")
            for f in (ROOT / "shell").glob("*.qml"):  # every shared control, as windows/bar.py build_qml copies them
                if f.name != "shell.qml":
                    (d / f.name).write_bytes(f.read_bytes())
            for f in (ROOT / "shell").glob("*.js"):  # the helpers the shared files import (BgFormat.js ...)
                (d / f.name).write_bytes(f.read_bytes())
            shutil.copytree(ROOT / "shell" / "ui", d / "ui", ignore=shutil.ignore_patterns("__pycache__"))  # bar.qml imports "ui" (a later feature)
            (d / "LiveStrip.qml").write_bytes((ROOT / "windows" / "LiveStrip.qml").read_bytes())  # the island's pills, a Windows-side file
            view = QQuickView()
            bridge = Bridge()
            view.rootContext().setContextProperty("bridge", bridge)
            view.setColor("#0b0c14")
            view.resize(760, 640)
            view.setSource(QUrl.fromLocalFile(str(d / "bar.qml")))
            self.assertNotEqual(view.status(), QQuickView.Error, [e.toString() for e in view.errors()])
            root = view.rootObject()
            keys = [{"id": "openai", "name": "OpenAI", "has": True, "hint": "", "help": "", "env": False},
                    {"id": "custom-gw", "name": "My gateway", "has": True, "hint": "", "help": "", "env": False,
                     "custom": True, "kind": "openai", "url": "http://x/v1"}]
            root.setProperty("keys", keys)
            root.setProperty("expanded", True)
            root.setProperty("showSettings", True)
            root.setProperty("page", 1)
            view.show()
            from PySide6.QtTest import QTest
            QTest.qWait(400)
            bridge.client.emit(json.dumps({"ev": "provider", "data": {"action": "test", "ok": True, "name": "My gateway",
                                                                       "model": "m1", "ms": 120}}))
            QTest.qWait(200)
            self.assertIn("works", root.property("providerMsg"))
            if OUT:
                view.grabWindow().save(OUT)
            view.close()


if __name__ == "__main__":
    unittest.main()
