"""Regression tests for the adversarial review of protocol / ptt / eventlog / adapt / pipeline."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import io
import tempfile
import unittest
from pathlib import Path

from voice.listening import adapt as A
from voice.listening import protocol as P
from voice.listening import ptt as PT
from voice.listening.core import (BYTES_PER_SECOND, Bus, Config, Dirs, FakeClock, Reason, Verdict,
                                  make_decision)
from voice.listening.eventlog import EventLog
from voice.listening.testing import make_ctx


def sync_ctx():
    cfg = Config()
    cfg.test.sync = True
    return make_ctx(cfg)


def dec(verdict=Verdict.ACT, p=0.9, t=1.0, codes=("cmd_like",), feats=None, uid=1, text="open youtube"):
    return make_decision(uid, verdict, p=p, text=text, route="command",
                         reasons=[Reason(c, "t") for c in codes], feats=feats or {"asr.dur": 1.0}, t=t)


class ProtocolReview(unittest.TestCase):
    def setUp(self):
        self.ctx = sync_ctx()
        self.out = io.StringIO()
        self.em = P.Emitter(self.ctx, self.out)
        self.disp = P.Dispatcher(self.ctx, self.em, voice_log=P.VoiceLog(None))

    def test_unicode_digit_why_does_not_raise(self):
        self.assertIsNone(P.parse_line("why ²"))
        self.assertIsNone(P.parse_line("why " + "9" * 5000))
        self.assertEqual(P.parse_line("why  3"), ("why", {"n": 3}))
        self.assertIsNone(P.parse_line('{"cmd":"why","n":1e999}'))

    def test_double_space_auto(self):
        self.assertEqual(P.parse_line("auto   on")[0], "auto_on")

    def test_late_wake_act_is_asked_not_dropped(self):
        self.ctx.clock.advance(10.0)                      # 9 s old
        d = dec(t=1.0, feats={"asr.dur": 1.0, "wake.text": 1.0})
        self.assertEqual(self.disp.submit(d), "downgraded")
        self.em.pump()
        obj = [__import__("json").loads(x) for x in self.out.getvalue().splitlines()][0]
        self.assertEqual(obj["verdict"], "ask")
        self.assertTrue(obj["maybe"])

    def test_very_late_wake_act_still_stale(self):
        self.ctx.clock.advance(30.0)
        d = dec(t=1.0, feats={"asr.dur": 1.0, "wake.text": 1.0})
        self.assertEqual(self.disp.submit(d), "stale")

    def test_task_state_expires(self):
        self.ctx.bus.publish("task.state", {"running": True})
        self.ctx.bus.drain()
        self.ctx.clock.advance(P.TASK_STATE_TTL_S + 5)
        d = dec(p=0.6, t=self.ctx.clock.now())
        self.assertEqual(self.disp.submit(d), "emitted")  # not downgraded: the idle line was lost
        self.assertFalse(self.disp.task_running)

    def test_oversized_line_is_split_not_buffered(self):
        r = P.StdinReader(self.ctx, io.StringIO("x" * 200000 + "\nstart\n"))
        got = []
        r.on("start", lambda: got.append(1))
        r.run()
        self.assertEqual(got, [1])


class PttReview(unittest.TestCase):
    def test_silence_detector(self):
        self.assertTrue(PT._is_silent(bytes(BYTES_PER_SECOND)))
        self.assertTrue(PT._is_silent(b""))
        import array
        a = array.array("h", [int(3000 * ((i % 40) / 20 - 1)) for i in range(16000)])
        self.assertFalse(PT._is_silent(a.tobytes()))
        faint = array.array("h", [(-60 if i % 2 else 60) for i in range(16000)])
        self.assertFalse(PT._is_silent(faint.tobytes()))     # a live room is never "silent"


class EventlogReview(unittest.TestCase):
    def test_shell_feedback_kind_marks_latest_decision(self):
        with tempfile.TemporaryDirectory() as tmp:
            bus = Bus(FakeClock(100.0)) if False else None
            el = EventLog(Config(), path=Path(tmp) / "l.jsonl", clip_dir=Path(tmp) / "c",
                          clock=FakeClock(100.0), sync=True)
            el.emit(dec(Verdict.IGNORE, uid=4, text="hello nimbus"))
            el.emit(dec(Verdict.ACT, uid=5))
            el._on_feedback({"kind": "ignored"})
            self.assertEqual(el.mark_of(4), "wrong_ignore")
            el._on_feedback({"kind": "wrong"})
            self.assertEqual(el.mark_of(5), "wrong_accept")
            el._on_feedback({"utt_id": 4, "label": "wrong_ignore"})        # same label: once
            self.assertEqual(el.c["feedback"]["wrong_ignore"], 1)
            el.close()


class AdaptReview(unittest.TestCase):
    def test_poisoned_records_are_dropped(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "l.jsonl"
            p.write_text('{"verdict":"act","utt_id":"x","ts":1}\n'
                         '{"verdict":"act","utt_id":2,"ts":2,"p":"high"}\n'
                         '{"label":"wrong_ignore","utt_id":"zz","ts":3}\n'
                         '{"verdict":"ignore","utt_id":3,"ts":4,"p":0.2}\n', encoding="utf-8")
            d, f = A.read_records([p])
            self.assertEqual([x["utt_id"] for x in d], [3])
            self.assertEqual(f, [])

    def test_act_with_wake_then_stop_is_not_a_false_accept(self):
        ds = [{"verdict": "act", "utt_id": 1, "ts": 10.0, "p": 0.9, "text": "nimbus play music",
               "feats": {"wake.hit": 1.0}},
              {"verdict": "interrupt", "utt_id": 2, "ts": 11.0, "p": 0.9, "text": "stop"}]
        s = A.build_samples(ds, [], A.AdaptParams())
        self.assertFalse([x for x in s if x.kind == "cancel"])
        ds[0]["feats"] = {}
        s = A.build_samples(ds, [], A.AdaptParams())
        self.assertTrue([x for x in s if x.kind == "cancel"])

    def test_command_words_never_enter_hallucination_bag(self):
        self.assertIn(A._n("Yes"), A._PROTECTED)
        self.assertIn(A._n("haan"), A._PROTECTED)

    def test_kind_feedback_creates_labelled_correction(self):
        ctx = sync_ctx()
        ad = A.Adapter(ctx)
        ad.start(ctx)
        ctx.bus.publish("decision", {"verdict": "ignore", "utt_id": 7, "text": "turn on the light",
                                     "reasons": []})
        ctx.bus.drain()
        ctx.bus.publish("feedback", {"kind": "ignored"})
        ctx.bus.drain()
        self.assertEqual(ad.counters["wrong_ignore"], 1)
        ad.stop()


if __name__ == "__main__":
    unittest.main()
