import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import nimbusd
import repo_setup
from repo_setup.model import AppRecord


class DaemonHooks(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.svc = repo_setup.Service(lambda ev, d: None, {"repo_setup.data_dir": str(root / "apps"),
                                                           "repo_setup.projects_dir": str(root / "P")})
        patch = mock.patch.object(nimbusd, "REPO_SETUP", self.svc)
        patch.start()
        self.addCleanup(patch.stop)
        self.bridge = mock.Mock(up=False)

    def route(self, text):
        with mock.patch.object(nimbusd.desktop, "active_window", return_value={"app": "firefox"}):
            return nimbusd.fast_path(text, self.bridge)

    def test_setup_phrase_becomes_repo_setup_action(self):
        label, actions = self.route("set up https://github.com/acme/tool on my pc")
        self.assertEqual(actions[0]["do"], "repo_setup")
        self.assertEqual(actions[0]["what"], "setup")
        self.assertIn("github.com/acme/tool", actions[0]["text"])
        self.assertEqual(label, "Set up from GitHub")

    def test_existing_routes_untouched(self):
        self.assertIsNone(self.svc.match("install ffmpeg"))
        _, actions = self.route("install ffmpeg")
        self.assertNotEqual(actions[0]["do"], "repo_setup")

    def test_known_app_run(self):
        self.svc.registry().add(AppRecord(slug="acme-tool", name="tool"))
        _, actions = self.route("start tool")
        self.assertEqual(actions[0], {"do": "repo_setup", "what": "run", "name": "acme-tool"})

    def test_prompt_documents_action(self):
        self.assertIn('"do":"repo_setup"', Path(nimbusd.__file__).read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
