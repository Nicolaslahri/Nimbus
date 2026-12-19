import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from phone.ratelimit import Lockout, RateLimiter, TokenBucket  # noqa: E402


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class Limits(unittest.TestCase):
    def test_window(self):
        c = Clock()
        r = RateLimiter(3, 10, c)
        self.assertTrue(all(r.allow("a") for _ in range(3)))
        self.assertFalse(r.allow("a"))
        self.assertTrue(r.allow("b"))
        self.assertGreaterEqual(r.retry_after("a"), 1)
        c.t += 10.5
        self.assertTrue(r.allow("a"))

    def test_window_bounded_memory(self):
        r = RateLimiter(1, 1000, Clock())
        for i in range(10000):
            r.allow(f"ip{i}")
        self.assertLessEqual(len(r.hits), 4096 + 1)

    def test_bucket(self):
        c = Clock()
        b = TokenBucket(2, 4, c)
        self.assertTrue(all(b.take() for _ in range(4)))
        self.assertFalse(b.take())
        c.t += 1.0
        self.assertTrue(b.take() and b.take())
        self.assertFalse(b.take())

    def test_lockout(self):
        c = Clock()
        l = Lockout(3, 60, 300, c)
        self.assertFalse(l.fail("ip") or l.fail("ip"))
        self.assertEqual(l.locked("ip"), 0)
        self.assertTrue(l.fail("ip"))
        self.assertGreater(l.locked("ip"), 290)
        c.t += 301
        self.assertEqual(l.locked("ip"), 0)

    def test_lockout_window_and_clear(self):
        c = Clock()
        l = Lockout(3, 60, 300, c)
        l.fail("ip")
        l.fail("ip")
        c.t += 61  # the old failures aged out
        self.assertFalse(l.fail("ip"))
        l.fail("ip")
        l.clear("ip")
        self.assertFalse(l.fail("ip"))


if __name__ == "__main__":
    unittest.main()
