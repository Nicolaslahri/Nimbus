"""Keep Qt's Python message handler out of QML loads (winfix-r5).

A Python callback installed with qInstallMessageHandler needs the GIL whenever Qt logs. While the main thread sits inside
QQuickView.setSource() it holds the GIL, and Qt compiles on another thread: the first warning from that thread (any
binding or propertyCache warning) waits for the GIL while the main thread waits for the compile, and the bar hangs for
good. So the handler is taken off for the length of a load and put back afterwards; load errors are still read from
view.errors() by the caller. Qt-free until a handler is registered, so it is safe to import anywhere."""
from __future__ import annotations

import contextlib

_handler = None   # the callback bar.install_qt_message_handler installed, or None


def register(handler) -> None:
    global _handler
    _handler = handler


@contextlib.contextmanager
def quiet_load():
    """Use around setSource / QQmlComponent.create: no Python code runs on Qt's log path while it is open."""
    h = _handler
    if h is None:
        yield
        return
    try:
        from PySide6.QtCore import qInstallMessageHandler
    except ImportError:
        yield
        return
    qInstallMessageHandler(None)
    try:
        yield
    finally:
        qInstallMessageHandler(h)
