"""Glue between the learning, loops, feedback, scheduler and goals features after they were merged."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import os
import tempfile
import types
import unittest

import nimbusd


class LoopsAndScheduler(unittest.TestCase):
    def test_hourly_refresh_is_left_to_the_scheduler(self):
        b = types.SimpleNamespace(up=False, has_window=False)
        got = nimbusd.fast_path("every hour refresh this page", b, False, "")   # a job (a scheduled prompt), never a loop
        self.assertTrue(got is None or all(a["do"] != "loop" for a in got[1]))
        got = nimbusd.fast_path("every 10 minutes refresh the page", b, False, "")           # a loop until "stop"
        self.assertEqual([a["do"] for a in got[1]], ["loop"])


class LearningStore(unittest.TestCase):
    def test_settings_cache_follows_a_rollback(self):
        from learning.core import Store
        with tempfile.TemporaryDirectory() as d:
            s = Store.open(d)
            s.kv_set("k", 1)
            try:
                with s.batch("x"):
                    s.kv_set("k", 2)
                    raise RuntimeError("undo")
            except RuntimeError:
                pass
            self.assertEqual(s.kv_get("k"), 1)
            s.close()

    def test_reads_see_the_writers_own_uncommitted_rows(self):
        from learning.core import Store, Item, Kind, Status, Trust, new_id
        with tempfile.TemporaryDirectory() as d:
            s = Store.open(d)
            it = Item(id=new_id(), kind=Kind.fact, scope="global", text="x is y", trigger_norm="x is y", body={},
                      trust=Trust.USER_VOICE, status=Status.active, source="t", conf=0.9)
            with s.batch("w"):
                s.put(it)
                self.assertIsNotNone(s.get(it.id))   # same thread, inside the batch
            self.assertIsNotNone(s.get(it.id))
            s.close()


if __name__ == "__main__":
    unittest.main()
