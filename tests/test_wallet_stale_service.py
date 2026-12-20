"""The daemon restarts a wallet service that runs older code than the code on disk, and never during a payment."""
import os
import tempfile
import unittest
from unittest import mock

import nimbusd
from wallet import version


class FakeClient:
    def __init__(self, st):
        self.st = st

    def call(self, method, **p):
        assert method == "status"
        return dict(self.st)


class StaleService(unittest.TestCase):
    def link(self, remote, busy=False, svc_busy=False):
        w = nimbusd.WalletLink(autostart=True)
        st = {"state": "unlocked", "busy": svc_busy}
        if remote is not None:
            st["code_version"] = remote
        w._client = lambda role: FakeClient(st)
        w.busy = lambda: busy
        w._stop_service = mock.Mock()
        w.ensure_running = mock.Mock(return_value=True)
        self.addCleanup(lambda: None)
        return w

    def test_same_version_is_left_alone(self):
        w = self.link(version.code_version())
        self.assertEqual(w.check_version(), "current")
        w._stop_service.assert_not_called()

    def test_stale_service_is_stopped_and_started_again(self):
        w = self.link("0123456789abcdef")
        self.assertEqual(w.check_version(), "restarted")
        w._stop_service.assert_called_once()
        w.ensure_running.assert_called_once()

    def test_an_old_service_without_a_version_counts_as_stale(self):
        w = self.link(None)
        self.assertEqual(w.check_version(), "restarted")

    def test_not_restarted_while_the_daemon_has_a_payment_going(self):
        w = self.link("stale", busy=True)
        self.assertEqual(w.check_version(), "busy")
        w._stop_service.assert_not_called()
        w.ensure_running.assert_not_called()
        self.assertTrue(w._stale)

    def test_not_restarted_while_the_service_has_a_fill_or_approval_open(self):
        w = self.link("stale", svc_busy=True)
        self.assertEqual(w.check_version(), "busy")
        w._stop_service.assert_not_called()

    def test_restarted_after_the_payment_ends(self):
        state = {"busy": True}
        w = self.link("stale")
        w.busy = lambda: state["busy"]
        self.assertEqual(w.check_version(), "busy")
        state["busy"] = False
        self.assertEqual(w.check_version(), "restarted")
        self.assertFalse(w._stale)

    def test_call_rechecks_a_stale_service_after_the_gap(self):
        w = self.link("stale", busy=False)
        w._stale = True
        w._last_ver_check = nimbusd.time.monotonic() - 60
        w.call("status")
        w._stop_service.assert_called_once()

    def test_call_does_not_recheck_inside_the_gap(self):
        w = self.link("stale")
        w._stale = True
        w._last_ver_check = nimbusd.time.monotonic()
        w.call("status")
        w._stop_service.assert_not_called()

    def test_a_service_that_is_down_is_just_down(self):
        w = nimbusd.WalletLink(autostart=True)
        w._client = mock.Mock(side_effect=FileNotFoundError())
        self.assertEqual(w.check_version(), "down")

    def test_shoplink_busy_covers_flows_waiting_and_cvv(self):
        sl = nimbusd.ShopLink.__new__(nimbusd.ShopLink)
        import threading
        sl.cv = threading.Condition()
        sl._starting, sl.waiting, sl.cvv_wait, sl.flows = False, {}, {}, {"t": {"result": {"ok": True}}}
        self.assertFalse(sl.busy())
        sl.flows["u"] = {"result": None}
        self.assertTrue(sl.busy())
        sl.flows = {}
        sl.waiting = {"card": "h"}
        self.assertTrue(sl.busy())


class CodeVersion(unittest.TestCase):
    def test_changes_when_a_file_changes(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "a.py")
            open(p, "w").write("x = 1\n")
            v1 = version.code_version(d)
            self.assertEqual(v1, version.code_version(d))
            open(p, "w").write("x = 2\n")
            self.assertNotEqual(v1, version.code_version(d))

    def test_service_reports_its_version(self):
        from wallet.service import CODE_VERSION
        self.assertEqual(CODE_VERSION, version.code_version())



class ApprovalsAndPids(unittest.TestCase):
    def test_expired_approval_is_not_busy(self):
        t = [0.0]
        a = nimbusd.PayApprovals(clock=lambda: t[0], ttl=10.0)
        self.assertFalse(a.pending())
        a.mint("h", "https://x")
        self.assertTrue(a.pending())
        t[0] = 11.0
        self.assertFalse(a.pending())   # expired and never consumed: must not block a restart forever

    def test_scan_only_finds_service_of_this_checkout(self):
        with mock.patch.object(nimbusd.os, "listdir", return_value=["4242"]), \
             mock.patch("wallet.config.runtime_dir", return_value=tempfile.mkdtemp()), \
             mock.patch.object(nimbusd.os.path, "isdir", return_value=True), \
             mock.patch.object(nimbusd.os, "stat", return_value=mock.Mock(st_uid=os.getuid())), \
             mock.patch.object(nimbusd.os.path, "realpath", side_effect=lambda p: "/elsewhere" if p.endswith("/cwd") else p), \
             mock.patch("builtins.open", mock.mock_open(read_data=b"python3\0-m\0wallet.service\0")):
            self.assertEqual(nimbusd._wallet_service_pids(), [])

if __name__ == "__main__":
    unittest.main()
