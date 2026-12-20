import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import os
import socket
import sys
import tempfile
import threading
import time
import unittest

os.environ.setdefault("XDG_CACHE_HOME", tempfile.mkdtemp())
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import bridge_fast  # noqa: E402
import nimbusd  # noqa: E402
from fake_bridge_peer import FakePeer, free_port  # noqa: E402


def slow_unmask(data, mask):
    out = bytearray(data)
    for i in range(len(out)):
        out[i] ^= mask[i & 3]
    return bytes(out)


class Frames(unittest.TestCase):
    def test_unmask_matches_byte_loop(self):
        for n in (0, 1, 3, 4, 5, 125, 126, 1000, 65537):
            data = os.urandom(n)
            mask = os.urandom(4)
            self.assertEqual(bridge_fast.unmask(data, mask), slow_unmask(data, mask), n)

    def test_reader_handles_split_and_back_to_back_frames(self):
        a, b = socket.socketpair()
        r = bridge_fast.FrameReader(b)
        def frame(payload, op=1):
            mask = os.urandom(4)
            n = len(payload)
            head = bytes([0x80 | op]) + (bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + n.to_bytes(2, "big"))
            return head + mask + slow_unmask(payload, mask)
        blob = frame(b"hello") + frame(b"x" * 300) + frame(b"", 9)
        def feed():
            for i in range(0, len(blob), 7):  # trickle in 7-byte pieces
                a.sendall(blob[i:i + 7])
                time.sleep(0.0005)
        threading.Thread(target=feed, daemon=True).start()
        self.assertEqual(r.frame(), (1, b"hello"))
        self.assertEqual(r.frame(), (1, b"x" * 300))
        self.assertEqual(r.frame(), (9, b""))
        a.close()
        with self.assertRaises(ConnectionError):
            r.frame()
        b.close()


class BridgeWithFakePeer(unittest.TestCase):
    def setUp(self):
        self.bridge = nimbusd.Bridge(free_port(), token="TEST-TOKEN")
        self.peer = FakePeer(self.bridge.port, token="TEST-TOKEN").connect()
        end = time.time() + 2
        while not self.bridge.up and time.time() < end:
            time.sleep(0.01)
        self.assertTrue(self.bridge.up)

    def tearDown(self):
        self.peer.close()

    def states(self):
        return [r for r in self.peer.requests if r["op"] == "state"]

    def test_first_state_is_full_second_is_unchanged_and_equal(self):
        s1 = self.bridge.state(max=120)
        s2 = self.bridge.state(max=120)
        self.assertEqual(self.peer.scans, 1)  # the page was scanned once
        self.assertEqual(len(s1["page"]["elements"]), 120)
        self.assertIs(s2["page"], s1["page"])  # same element map, nothing rebuilt
        self.assertIsNone(self.states()[0]["since"])
        self.assertTrue(self.states()[1]["since"])
        self.assertEqual(self.bridge.pages.hits, 1)

    def test_action_invalidates_and_asks_the_page_to_settle_once(self):
        self.bridge.state(max=120)
        self.bridge.call("click", n=3)
        s = self.bridge.state(max=120)
        self.assertEqual(self.peer.scans, 2)
        self.assertGreater(self.states()[1]["settle"], 0)  # after an action: wait for a quiet page
        self.bridge.state(max=120)
        self.assertEqual(self.states()[2]["settle"], 0)  # nothing acted since: no waiting
        self.assertEqual(self.peer.scans, 2)
        self.assertEqual(s["page"]["elements"][2]["n"], 3)

    def test_scroll_and_navigation_invalidate(self):
        self.bridge.state()
        self.bridge.call("scroll", dy=500)
        self.assertEqual(self.bridge.state()["page"]["scrollY"], 500)
        self.bridge.call("navigate", url="https://b.example/")
        st = self.bridge.state()
        self.assertEqual(st["url"], "https://b.example/")
        self.assertEqual(self.peer.scans, 3)

    def test_different_max_is_not_served_from_cache(self):
        self.bridge.state(max=150)
        s = self.bridge.state(max=20)
        self.assertEqual(len(s["page"]["elements"]), 20)
        self.assertEqual(self.peer.scans, 2)

    def test_stale_unchanged_reply_is_retried_without_since(self):
        self.bridge.state()
        orig = self.peer.handle
        calls = []
        def handle(req):
            if req["op"] == "state" and not calls:
                calls.append(1)
                self.bridge.pages.drop(self.bridge.sock)  # the cache vanishes while the reply is in flight
                return self.peer._state({"unchanged": True, "key": req["since"]})
            return orig(req)
        self.peer.handle = handle
        s = self.bridge.state()
        self.assertEqual(len(s["page"]["elements"]), 120)
        self.assertIsNone(self.states()[-1]["since"])

    def test_batch_is_one_round_trip_and_stops_at_first_failure(self):
        n0 = len(self.peer.requests)
        res = self.bridge.batch([{"op": "type", "n": 2, "text": "hi"}, {"op": "click", "n": 1}, {"op": "scroll", "dy": 10}])
        self.assertEqual(len(self.peer.requests) - n0, 1)
        self.assertEqual([r["ok"] for r in res], [True, True, True])
        res = self.bridge.batch([{"op": "click", "n": 1}, {"op": "bogus"}, {"op": "click", "n": 2}])
        self.assertEqual([r["ok"] for r in res], [True, False])  # the third never ran
        self.assertIn("unknown op", res[1]["error"])

    def test_errors_and_timeout(self):
        self.peer.fail_ops.add("click")
        with self.assertRaises(RuntimeError):
            self.bridge.call("click", n=1)
        self.peer.fail_ops.clear()
        orig = self.peer.handle
        self.peer.handle = lambda req: (time.sleep(0.3), orig(req))[1]
        with self.assertRaises(TimeoutError):
            self.bridge.call("click", timeout=0.05, n=1)

    def test_parallel_calls_get_their_own_answers(self):
        out = {}
        def go(i):
            out[i] = self.bridge.call("click", n=i)["clicked"]
        ts = [threading.Thread(target=go, args=(i,)) for i in range(20)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(out, {i: f"element {i}" for i in range(20)})

    def test_wait_focus_returns_early_on_event_and_times_out_otherwise(self):
        t0 = time.time()
        threading.Timer(0.05, lambda: self.peer.send({"focus": True})).start()
        self.assertTrue(self.bridge.wait_focus(t0, 2.0))
        self.assertLess(time.time() - t0, 0.5)
        t1 = time.time()
        self.assertFalse(self.bridge.wait_focus(t1, 0.1))
        self.assertGreaterEqual(time.time() - t1, 0.09)

    def test_disconnect_drops_cache(self):
        self.bridge.state()
        c = self.bridge.sock
        self.peer.close()
        end = time.time() + 2
        while self.bridge.up and time.time() < end:
            time.sleep(0.01)
        self.assertIsNone(self.bridge.pages.since(c, 120))

    def test_timings_recorded(self):
        self.bridge.call("click", n=1)
        self.assertEqual(self.bridge.timings[-1][0], "click")


if __name__ == "__main__":
    unittest.main()
