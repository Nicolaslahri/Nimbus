"""The offline speed benchmark as a test: instant phrases stay instant and never use the model or a screenshot, and the
model tier gives feedback before the model answers. Cases whose fix is not in the tree are skipped, not failed."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import tmp_profile  # noqa: E402
tmp_profile.install()   # the journal must not land in the real profile
import bench_speed_live as bench  # noqa: E402  (sets QT_QPA_PLATFORM=offscreen and a temp NIMBUS_LOG first)


def setUpModule():
    if os.name == "nt":
        # comtypes releases its COM pointers in __del__. A pointer made by a background poll thread (focus.py, quick.py) and
        # collected later by the cyclic GC on this thread is an access violation that kills the whole run, so the collector
        # stays off for the rest of this process (refcount frees still happen); a test process is short-lived.
        import gc
        gc.collect()
        gc.disable()


class SpeedLive(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "the cases drive the Linux wpctl/ydotool command paths; Windows has its own volume and open-app code")
    def test_every_case(self):
        rows = bench.run_checks(runs=10)
        bench.print_table(rows)
        failed = [r for r in rows if r.status == "FAIL"]
        self.assertFalse(failed, "\n".join(f"{r.name}: {'; '.join(r.notes)}" for r in failed))
        self.assertTrue(any(r.status == "PASS" for r in rows), "nothing ran")

    def test_log_override_and_test_guard(self):
        import tempfile
        from unittest import mock
        import nimbusd
        # nimbusd may have been imported by an earlier test module before NIMBUS_LOG was set: patch, do not assume
        tmp = os.path.join(tempfile.mkdtemp(prefix="nimbus-logtest-"), "nimbus.log")
        with mock.patch.object(nimbusd, "LOG", tmp), mock.patch.object(nimbusd, "LOG_DEFAULT", "/nonexistent/real.log"):
            nimbusd.log_line('{"ev": "bench"}')  # an explicit override is written even under a test runner
        with open(tmp, encoding="utf-8") as f:
            self.assertIn('"bench"', f.read())

    def test_real_log_is_never_written_by_tests(self):
        import nimbusd
        from unittest import mock
        real = nimbusd.LOG_DEFAULT
        before = os.path.getsize(real) if os.path.exists(real) else 0
        with mock.patch.object(nimbusd, "LOG", real):
            nimbusd.log_line('{"ev": "fake", "data": "Discord -> Rahul"}')
        self.assertEqual(os.path.getsize(real) if os.path.exists(real) else 0, before)


if __name__ == "__main__":
    unittest.main()
