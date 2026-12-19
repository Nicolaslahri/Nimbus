"""Windows hot-path caching in winsys, exercised on Linux with fakes (no Windows API is touched)."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import winsys  # noqa: E402


class HotPath(unittest.TestCase):

    def test_pid_exe_cache(self):
        winsys._EXE_CACHE.clear()
        calls = []

        class K:
            def OpenProcess(self, *a):
                calls.append(a)
                return 0  # unknown process
        fake = mock.Mock(k=K(), w=mock.Mock())
        with mock.patch.object(winsys, "api", return_value=fake):
            self.assertEqual(winsys.pid_exe(42), "")
            self.assertEqual(winsys.pid_exe(42), "")
        self.assertEqual(len(calls), 1)  # the miss is cached too

    def test_bt_cache(self):
        winsys._BT_CACHE = (0.0, [])
        with mock.patch.object(winsys, "_bt_devices_ps", return_value=["Buds"]) as p:
            self.assertEqual(winsys.bt_devices(), ["Buds"])
            self.assertEqual(winsys.bt_devices(), ["Buds"])
            self.assertEqual(p.call_count, 1)
        winsys._BT_CACHE = (0.0, [])


if __name__ == "__main__":
    unittest.main()
