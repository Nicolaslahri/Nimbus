"""scheduler.model: (de)serialisation, validation, limits."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from scheduler import model  # noqa: E402
from scheduler.model import Job, Kind, Origin, State, Trigger, ValidationError  # noqa: E402


def mk(**kw):
    kw.setdefault("trigger", Trigger(at=2_000_000_000.0))
    return Job(id=kw.pop("id", "abc123"), name=kw.pop("name", "n"), request=kw.pop("request", "pause the music"),
               tz=kw.pop("tz", "UTC"), **kw)


class TriggerTests(unittest.TestCase):
    def test_kind(self):
        self.assertEqual(Trigger(at=1.0).kind, "at")
        self.assertEqual(Trigger(rrule="FREQ=DAILY", dtstart=1.0).kind, "rrule")
        self.assertEqual(Trigger(event={"type": "x"}).kind, "event")
        self.assertEqual(Trigger(interval_s=120).kind, "interval")
        self.assertEqual(Trigger().kind, "none")

    def test_exactly_one(self):
        for t in (Trigger(), Trigger(at=1.0, rrule="FREQ=DAILY"), Trigger(at=1.0, event={"type": "x"})):
            with self.assertRaises(ValidationError):
                t.validate()

    def test_until_count_exclusive(self):
        with self.assertRaises(ValidationError):
            Trigger(rrule="FREQ=DAILY", until=5.0, count=2).validate()

    def test_min_interval(self):
        with self.assertRaises(ValidationError):
            Trigger(interval_s=10).validate()
        Trigger(interval_s=60).validate()

    def test_min_interval_configurable(self):
        old = model.MIN_INTERVAL_S
        try:
            model.configure(min_interval_s=30)
            Trigger(interval_s=30).validate()
        finally:
            model.MIN_INTERVAL_S = old

    def test_event_needs_type_and_dict_match(self):
        with self.assertRaises(ValidationError):
            Trigger(event={}).validate()
        with self.assertRaises(ValidationError):
            Trigger(event={"type": "x", "match": "nope"}).validate()

    def test_rrule_needs_freq(self):
        with self.assertRaises(ValidationError):
            Trigger(rrule="BYDAY=MO").validate()

    def test_count_on_one_shot_rejected(self):
        with self.assertRaises(ValidationError):
            Trigger(at=1.0, count=3).validate()

    def test_roundtrip_drops_none(self):
        t = Trigger(rrule="FREQ=DAILY", dtstart=5.0, count=3)
        self.assertEqual(t.to_dict(), {"rrule": "FREQ=DAILY", "dtstart": 5.0, "count": 3})
        self.assertEqual(Trigger.from_dict(t.to_dict()), t)

    def test_from_dict_ignores_unknown(self):
        self.assertEqual(Trigger.from_dict({"at": 3.0, "bogus": 1}).at, 3.0)


class JobTests(unittest.TestCase):
    def test_roundtrip(self):
        j = mk(kind=Kind.NOTIFY, created_by=Origin.MODEL, risk=["send"], next_run=5.0)
        j.add_history("created", ts=1.0)
        j2 = Job.from_dict(j.to_dict())
        self.assertEqual(j2, j)
        self.assertIsInstance(j2.kind, Kind)
        self.assertEqual(j2.history[0].outcome, "created")

    def test_json_serialisable(self):
        import json
        json.dumps(mk().to_dict())

    def test_history_cap(self):
        j = mk()
        for i in range(50):
            j.add_history("ran", ts=float(i))
        self.assertEqual(len(j.history), model.HISTORY_CAP)
        self.assertEqual(j.history[-1].ts, 49.0)

    def test_result_text_truncated(self):
        j = mk()
        self.assertEqual(len(j.add_history("ok", result_text="x" * 1000).result_text), 400)

    def test_default_grace(self):
        self.assertEqual(mk().effective_grace, model.GRACE_TASK_S)
        self.assertEqual(mk(kind=Kind.NOTIFY).effective_grace, model.GRACE_NOTIFY_S)
        self.assertEqual(mk(grace_s=5).effective_grace, 5)

    def test_validate_empty_request(self):
        with self.assertRaises(ValidationError):
            mk(request=" ").validate()

    def test_routine_needs_name(self):
        with self.assertRaises(ValidationError):
            mk(kind=Kind.ROUTINE, request="").validate()
        mk(kind=Kind.ROUTINE, request="", routine="focus").validate()

    def test_bad_record(self):
        with self.assertRaises(ValidationError):
            Job.from_dict({"id": "x", "kind": "bogus"})
        with self.assertRaises(ValidationError):
            Job.from_dict({"nope": 1})

    def test_live(self):
        self.assertTrue(mk().live)
        self.assertFalse(mk(state=State.DONE).live)

    def test_new_id(self):
        ids = {model.new_id() for _ in range(200)}
        self.assertGreater(len(ids), 190)
        self.assertTrue(all(len(i) == 6 and i.islower() for i in ids))


if __name__ == "__main__":
    unittest.main()
