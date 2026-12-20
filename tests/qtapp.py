"""One shared way for tests to get a Qt application (winfix-r3:tests).

A GUI test needs a QGuiApplication: a QCoreApplication left alive by an earlier test makes every later
QGuiApplication use hard-crash the process on Windows. Always go through gui_app(), never create a
QCoreApplication. The offscreen platform keeps any window off the user's desktop.
"""
import os

_app = None


def gui_app():
    """The process-wide QGuiApplication (created once, kept alive). Raises ImportError when PySide6 is missing."""
    global _app
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtGui import QGuiApplication
    app = QGuiApplication.instance()
    if app is None:
        app = _app = QGuiApplication([])
    return app
