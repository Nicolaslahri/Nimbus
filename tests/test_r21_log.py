"""Round 21: the real log must keep the 'run' command lines even when a library has imported unittest."""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

import nimbusd


class LogGuard(unittest.TestCase):
    def test_unittest_module_alone_is_not_a_test_run(self):
        env = {k: v for k, v in os.environ.items() if k != "NIMBUS_TEST"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(sys, "argv", ["nimbusd.py"]):
            self.assertIn("unittest", sys.modules)
            self.assertFalse(nimbusd._under_test())

    def test_runner_and_env_still_count(self):
        with mock.patch.dict(os.environ, {"NIMBUS_TEST": "1"}):
            self.assertTrue(nimbusd._under_test())
        env = {k: v for k, v in os.environ.items() if k != "NIMBUS_TEST"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(sys, "argv", ["python -m unittest"]):
            self.assertTrue(nimbusd._under_test())

    def test_run_line_written_to_default_log_and_secrets_stay_out(self):
        d = tempfile.mkdtemp()
        path = os.path.join(d, "nimbus.log")
        env = {k: v for k, v in os.environ.items() if k != "NIMBUS_TEST"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(sys, "argv", ["nimbusd.py"]), \
                mock.patch.object(nimbusd, "LOG", path), mock.patch.object(nimbusd, "LOG_DEFAULT", path):
            nimbusd.log_line(json.dumps({"ev": "cmd", "data": {"cmd": "run", "text": "open youtube"}}))
        self.assertIn('"cmd": "run"', open(path).read())

    def test_secret_commands_not_in_logged_set(self):
        for c in ("accounts", "wallet", "apikey", "secret"):
            self.assertNotIn(c, nimbusd.LOGGED_CMDS)
        self.assertIn("run", nimbusd.LOGGED_CMDS)


if __name__ == "__main__":
    unittest.main()
