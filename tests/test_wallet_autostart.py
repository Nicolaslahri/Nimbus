"""The daemon starts the wallet service itself when it is not running, and only when told to (main() does)."""
import os
import shutil
import signal
import tempfile
import unittest
from unittest import mock

import nimbusd


class WalletAutostart(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="nw-")
        p = mock.patch.dict(os.environ, {"NIMBUS_WALLET_RUNTIME": self.dir,
                                         "NIMBUS_WALLET_DIR": os.path.join(self.dir, "home")})
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(shutil.rmtree, self.dir, True)

    def test_off_by_default_says_not_running(self):
        w = nimbusd.WalletLink()
        with self.assertRaisesRegex(RuntimeError, "not running"):
            w.call("status")
        self.assertIsNone(w.proc)

    def test_autostart_starts_it_and_reuses_it(self):
        w = nimbusd.WalletLink(autostart=True)
        try:
            st = w.call("status")
            self.assertIsInstance(st, dict)
            self.assertIsNotNone(w.proc)
            first = w.proc
            self.assertTrue(w.ensure_running())     # already answering: no second service
            self.assertIs(w.proc, first)
            # a fresh daemon (restart) finds the running service instead of starting another
            w2 = nimbusd.WalletLink(autostart=True)
            self.assertIsInstance(w2.call("status"), dict)
            self.assertIsNone(w2.proc)
        finally:
            if w.proc and w.proc.poll() is None:
                os.killpg(w.proc.pid, signal.SIGTERM) if hasattr(os, "killpg") else w.proc.terminate()
                w.proc.wait(5)

    def test_spawn_storm_is_throttled(self):
        w = nimbusd.WalletLink(autostart=True)
        w._last_spawn = nimbusd.time.monotonic()
        with mock.patch.object(nimbusd.subprocess, "Popen") as pop:
            self.assertFalse(w.ensure_running())
            pop.assert_not_called()


if __name__ == "__main__":
    unittest.main()


class ShowMyWallet(unittest.TestCase):
    def fp(self, t):
        return nimbusd.fast_path(t, nimbusd._NoBridge())

    def test_saved_cards_lists_the_wallet(self):
        for t in ("show my saved cards", "list my passwords", "show my wallet", "what are my saved logins"):
            r = self.fp(t)
            self.assertIsNotNone(r, t)
            self.assertEqual(r[1], [{"do": "wallet_list"}], t)

    def test_show_my_thing_is_never_a_missing_app(self):
        for t in ("show my orders", "show my zzqx things", "open my zzqx stuff"):
            r = self.fp(t)
            self.assertFalse(r and "is not installed" in r[0], (t, r))

    def test_missing_program_still_said(self):
        r = self.fp("open zzqxprog")
        self.assertTrue(r and "is not installed" in r[0], r)
