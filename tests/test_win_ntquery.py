import os, struct, sys, unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import win_ntquery as nq
import win_sysinfo as w

ENTRY = 160
BASE = 0x7000_0000


def build(procs):
    """procs: [(pid, name, user100ns, kernel100ns, ws)] -> (buffer bytes, base address) laid out like ntdll's."""
    body = bytearray()
    names = bytearray()
    ent = len(procs) * ENTRY
    for i, (pid, name, u, k, ws) in enumerate(procs):
        raw = name.encode("utf-16-le")
        e = bytearray(ENTRY)
        struct.pack_into("<I", e, 0, 0 if i == len(procs) - 1 else ENTRY)
        struct.pack_into("<qq", e, 40, u, k)
        struct.pack_into("<HH", e, 56, len(raw), len(raw) + 2)
        struct.pack_into("<Q", e, 64, BASE + ent + len(names) if raw else 0)
        struct.pack_into("<Q", e, 80, pid)
        struct.pack_into("<Q", e, 144, ws)
        names += raw + b"\0\0"
        body += e
    return bytes(body + names), BASE


class T(unittest.TestCase):
    def setUp(self):
        w._cache.clear()

    def test_parse_buffer(self):
        buf, base = build([(0, "", 0, 0, 8192), (4, "System", 5_000_000, 5_000_000, 1 << 20),
                           (123, "chrome.exe", 20_000_000, 10_000_000, 300 << 20)])
        got = nq.parse_processes(buf, base)
        self.assertEqual(got[0], ("", 0.0, 8192))
        self.assertEqual(got[4], ("System", 1.0, 1 << 20))
        self.assertEqual(got[123], ("chrome.exe", 3.0, 300 << 20))

    def test_truncated_and_bad_pointer_do_not_raise(self):
        buf, base = build([(1, "a.exe", 1, 1, 1), (2, "b.exe", 1, 1, 1)])
        self.assertEqual(set(nq.parse_processes(buf[:ENTRY + 10], base)), {1})
        self.assertEqual(nq.parse_processes(buf, base + 10**9)[1][0], "")
        self.assertEqual(nq.parse_processes(b"", 0), {})

    def test_snapshot_none_off_windows(self):
        with mock.patch.object(nq.sys, "platform", "linux"):
            self.assertIsNone(nq.snapshot())

    def test_aggregate_ram_groups_by_name(self):
        snap = {0: ("", 0, 100), 1: ("chrome.exe", 0, 1000), 2: ("Chrome.EXE", 0, 500), 3: ("code.exe", 0, 700)}
        self.assertEqual(w.aggregate_ram(snap), {"chrome": 1000.0, "Chrome": 500.0, "code": 700.0})

    def test_aggregate_cpu_diff(self):
        a = {1: ("busy.exe", 10.0, 0), 2: ("calm.exe", 1.0, 0), 0: ("", 0.0, 0)}
        b = {1: ("busy.exe", 10.2, 0), 2: ("calm.exe", 1.0, 0), 0: ("", 9.0, 0), 5: ("new.exe", 7.0, 0)}
        got = w.aggregate_cpu(a, b, 0.1, 4)
        self.assertAlmostEqual(got["busy"], 50.0)
        self.assertEqual(got["calm"], 0.0)
        self.assertEqual(got["new"], 0.0)  # started between snapshots: no baseline, so no spike
        self.assertNotIn("", got)

    def test_cpu_ram_users_uses_ntquery_not_psutil(self):
        snaps = [{1: ("x.exe", 1.0, 2 << 30)}, {1: ("x.exe", 1.05, 2 << 30)}]
        fake_psutil = mock.Mock(process_iter=mock.Mock(side_effect=AssertionError("psutil used")))
        with mock.patch.object(nq, "snapshot", side_effect=[snaps[0], snaps[0], snaps[1]]), \
                mock.patch.object(w.time, "sleep"), mock.patch.dict(sys.modules, {"psutil": fake_psutil}):
            self.assertEqual(w.cpu_ram_users("ram"), [("x", "2.0 GB")])
            w._cache.clear()
            self.assertEqual(len(w.cpu_ram_users("cpu")), 1)

    def test_falls_back_to_psutil_when_snapshot_unavailable(self):
        with mock.patch.object(nq, "snapshot", return_value=None), mock.patch.dict(sys.modules, {"psutil": None}):
            self.assertEqual(w.cpu_ram_users("ram"), [])


if __name__ == "__main__":
    unittest.main()
