"""A request that arrives while a task runs waits and runs right after; stop clears the line."""
import unittest
from unittest import mock

import nimbusd


class FakeTask:
    def __init__(self, stopped=False):
        self.stopped = stopped


def daemon():
    d = object.__new__(nimbusd.Daemon)
    d.end_run = mock.Mock()
    d.start = mock.Mock()
    return d


class BusyQueue(unittest.TestCase):
    def test_queued_not_cancelled(self):
        d, sent = daemon(), []
        with mock.patch.object(nimbusd, "emit", lambda ev, x: sent.append((ev, x))):
            self.assertTrue(d.queue_request({"cmd": "run", "text": "open notes"}, "r1"))
        d.end_run.assert_called_once_with("r1", "queued")
        self.assertEqual(d.busy_queue[0]["text"], "open notes")
        self.assertIn("queue", [e for e, _ in sent])

    def test_runs_next_after_finish(self):
        d = daemon()
        d.busy_queue = [{"text": "a"}, {"text": "b"}]
        with mock.patch.object(nimbusd, "emit", lambda *a: None):
            d.run_next_queued(FakeTask())
        d.start.assert_called_once_with({"text": "a"})
        self.assertEqual(d.busy_queue, [{"text": "b"}])

    def test_stop_clears_line(self):
        d = daemon()
        d.busy_queue = [{"text": "a"}]
        with mock.patch.object(nimbusd, "emit", lambda *a: None):
            d.run_next_queued(FakeTask(stopped=True))
        d.start.assert_not_called()
        self.assertEqual(d.busy_queue, [])

    def test_phone_and_read_only_not_queued(self):
        d = daemon()
        self.assertFalse(d.queue_request({"text": "x", "source": "phone"}, "r"))
        self.assertFalse(d.queue_request({"text": "x", "read_only": True}, "r"))

    def test_cap(self):
        d = daemon()
        d.busy_queue = [{"text": str(i)} for i in range(d.BUSY_QUEUE_MAX)]
        with mock.patch.object(nimbusd, "emit", lambda *a: None):
            self.assertTrue(d.queue_request({"text": "more"}, "r"))
        self.assertEqual(d.end_run.call_args.args[1], "failed")
        self.assertEqual(len(d.busy_queue), d.BUSY_QUEUE_MAX)


if __name__ == "__main__":
    unittest.main()
