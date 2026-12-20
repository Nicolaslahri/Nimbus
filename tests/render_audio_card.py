"""Offscreen render check for the audio card: loads shell/ResultCard.qml with a stub UI object, feeds it a card, grabs
the frame and exits non-zero if QML reported errors or the card drew nothing. Run: python3 tests/render_audio_card.py [out.png]"""
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"  # never a real window on the user's desktop
from PySide6.QtCore import QTimer, QUrl, QtMsgType, qInstallMessageHandler
from PySide6.QtGui import QGuiApplication
from PySide6.QtQuick import QQuickView

ROOT = Path(__file__).resolve().parent.parent
CARD = {"type": "audio", "title": "Audio output", "per_app": True, "outputs": [
    {"id": "a", "name": "Arctis Nova 7 Analog Stereo", "default": True, "volume": 52, "muted": False, "kind": "usb"},
    {"id": "b", "name": "WH-1000XM5", "default": False, "volume": 80, "muted": False, "kind": "bluetooth"},
    {"id": "c", "name": "HDMI / DisplayPort 1", "default": False, "volume": None, "muted": False, "kind": "hdmi"}],
    "bluetooth": [{"id": "AA:BB", "name": "WH-1000XM5", "connected": True}, {"id": "CC:DD", "name": "JBL Flip", "connected": False}]}
WRAP = """import QtQuick
Rectangle {
    width: 700; height: 520; color: "#101220"
    QtObject { id: ui; property string sans: "Sans"; property color cyan: "#83e4fa"; property color violet: "#bdaaff"
        property color ink: "#f5f5ff"; property color dim: "#b0b4ce"; property color danger: "#ff899c"; property color hairline: "#24ffffff"
        function toClient(o) {} }
    ResultCard { x: 20; y: 20; width: 640; ui: ui; d: %s }
}
"""


def main() -> int:
    errors = []
    qInstallMessageHandler(lambda t, c, m: errors.append(m) if t in (QtMsgType.QtWarningMsg, QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg) and "propagateSizeHints" not in m else None)
    app = QGuiApplication(sys.argv[:1])
    tmp = Path(tempfile.mkdtemp())
    for n in ("ResultCard.qml", "NimbusButton.qml", "JobCard.qml"):
        shutil.copy(ROOT / "shell" / n, tmp / n)
    (tmp / "main.qml").write_text(WRAP % json.dumps(CARD), encoding="utf-8")
    view = QQuickView()
    view.setSource(QUrl.fromLocalFile(str(tmp / "main.qml")))
    view.show()
    result = {}

    def grab():
        img = view.grabWindow()
        result["img"] = img
        app.quit()
    QTimer.singleShot(900, grab)
    app.exec()
    img = result.get("img")
    if len(sys.argv) > 1 and img:
        img.save(sys.argv[1])
    shutil.rmtree(tmp, ignore_errors=True)
    errors += [str(e) for e in view.errors()]
    if errors:
        print("QML errors:\n" + "\n".join(errors))
        return 1
    if not img or img.isNull():
        print("nothing rendered")
        return 1
    # the card must have painted something different from the flat background
    colours = {img.pixelColor(x, y).name() for x in range(40, 600, 23) for y in range(40, 400, 17)}
    print("distinct colours sampled:", len(colours))
    return 0 if len(colours) > 8 else 1


if __name__ == "__main__":
    sys.exit(main())
