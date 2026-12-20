"""winfix-r3:tests: the shared Qt helper and the import shim every test module relies on."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import os
import sys
import unittest

import tests  # the shim (tests/__init__.py)


class Shim(unittest.TestCase):
    def test_paths_on_sys_path(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for p in (root, os.path.join(root, "windows"), os.path.join(root, "voice"), os.path.dirname(os.path.abspath(__file__))):
            self.assertIn(p, sys.path)

    def test_windows_and_helper_modules_import(self):
        import overlay_hits  # noqa: F401  (windows/)
        import winmock  # noqa: F401  (tests/)


class GuiApp(unittest.TestCase):
    def test_is_gui_app_and_shared(self):
        try:
            from PySide6.QtCore import QCoreApplication
            from PySide6.QtGui import QGuiApplication
        except ImportError:
            self.skipTest("PySide6 not installed")
        from tests.qtapp import gui_app
        a = gui_app()
        self.assertIsInstance(a, QGuiApplication)
        self.assertIs(gui_app(), a)
        self.assertIs(QCoreApplication.instance(), a)


if __name__ == "__main__":
    unittest.main()
