import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path

from voice.listening.core import (Bus, Config, Decision, Dirs, FakeClock, Reason, Utterance,
                                  Verdict, make_decision)
from voice.listening import eventlog as el
from voice.listening.eventlog import EventLog, iter_log


def dec(i, verdict=Verdict.IGNORE, text="hello", codes=("tts_echo",), route="command", **kw):
    rs = tuple(Reason(c, "t", 0.5, kw.pop("detail", "")) for c in codes)
    return make_decision(i, verdict, p=0.1, text=text, route=route, reasons=rs, **kw)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.clock = FakeClock(100.0)
        self.logs = []

    def mk(self, **kw):
        kw.setdefault("path", self.root / "l.jsonl")
        kw.setdefault("clip_dir", self.root / "clips")
        kw.setdefault("clock", self.clock)
        e = EventLog(Config(), **kw)
        self.logs.append(e)
        self.addCleanup(e.close)
        return e

    def lines(self, name="l.jsonl"):
        return list(iter_log(self.root / name))


class RingTests(Base):
    def test_ring_bounds_and_queries(self):
        e = self.mk(ring=5, sync=True)
        for i in range(12):
            e.emit(dec(i, Verdict.ACT if i % 2 else Verdict.IGNORE))
        self.assertEqual([d.utt_id for d in e.recent(100)], [7, 8, 9, 10, 11])
        self.assertEqual([d.utt_id for d in e.recent(10, "act")], [7, 9, 11])
        self.assertEqual(e.find(9)[0].utt_id, 9)
        self.assertEqual(e.find(1), [])
        self.assertEqual(e.last_ignored().utt_id, 10)
        self.assertEqual(e.snapshot()["total"], 12)

    def test_config_ring_default(self):
        e = EventLog(Config(), path=self.root / "x.jsonl")
        self.assertEqual(e._ring.maxlen, 500)


class WhyTests(Base):
    def test_sentences(self):
        e = self.mk(sync=True)
        e.emit(dec(1, text="turn it up", codes=("play_corr",), detail="corr 0.8"))
        e.emit(dec(2, Verdict.ACT, text="what time is it", codes=("wake_text",)))
        w = e.why(2)
        self.assertEqual(len(w), 2)
        self.assertIn("Acted on", w[0])
        self.assertIn("wake word", w[0])
        self.assertIn("Ignored", w[1])
        self.assertIn("TV", w[1])
        self.assertIn("corr 0.8", w[1])
        self.assertIn('"turn it up"', w[1])

    def test_orders_by_weight_and_handles_empty(self):
        d = make_decision(3, Verdict.IGNORE, route="command", text="",
                          reasons=(Reason("low_conf", "a", 0.1), Reason("hallucination", "b", 0.9)))
        s = el.explain(d)
        self.assertLess(s.index("hallucination"), s.index("confidence"))
        self.assertIn("(no speech)", s)
        self.assertIn("no reason", el.explain(make_decision(4, Verdict.ACT, route="wake")))

    def test_system_event_and_unknown_codes_all_phrased(self):
        from voice.listening.core import REASONS
        self.assertTrue(set(REASONS) <= set(el.REASON_PHRASES))
        e = self.mk(sync=True)
        e.event("forced_idle", "listening stuck 30s", phase="listening")
        self.assertTrue(e.why()[0].startswith("System event"))
        self.assertEqual(e.why(utt_id=999), [])

    def test_why_filters_verdict(self):
        e = self.mk(sync=True)
        e.emit(dec(1))
        e.emit(dec(2, Verdict.ACT, codes=("wake_hit",)))
        self.assertIn("Ignored", e.why(1, verdict="ignore")[0])


class FileTests(Base):
    def test_jsonl_line_format(self):
        e = self.mk(sync=True)
        e.emit(dec(7, text="नमस्ते"))
        rec = self.lines()[0]
        self.assertEqual(rec["v"], 1)
        self.assertIn("ts", rec)
        self.assertEqual(rec["utt_id"], 7)
        self.assertEqual(Decision.from_json(rec).text, "नमस्ते")
        self.assertIn("नमस्ते", (self.root / "l.jsonl").read_text(encoding="utf-8"))
        self.assertNotIn("audio_ref", rec)

    def test_threaded_writer_flushes(self):
        e = self.mk()
        for i in range(20):
            e.emit(dec(i))
        self.assertTrue(e.flush(3))
        self.assertEqual(len(self.lines()), 20)

    def test_rotation_keeps_three(self):
        e = self.mk(sync=True, max_bytes=2000)
        for i in range(200):
            e.emit(dec(i, text="x" * 40))
        e.close()
        names = sorted(p.name for p in self.root.glob("l.jsonl*"))
        self.assertEqual(names, ["l.jsonl", "l.jsonl.1", "l.jsonl.2", "l.jsonl.3"])
        for n in names:
            self.assertLessEqual((self.root / n).stat().st_size, 2000 + 600)
        self.assertGreater(e.snapshot()["rotations"], 3)
        ids = [r["utt_id"] for r in iter_log(self.root / "l.jsonl", include_rotated=True)]
        self.assertEqual(ids, sorted(ids))
        self.assertEqual(ids[-1], 199)

    def test_iter_log_skips_garbage(self):
        p = self.root / "g.jsonl"
        p.write_text('{"a":1}\nnot json\n\n[1]\n{"b":2}\n', encoding="utf-8")
        self.assertEqual(list(iter_log(p)), [{"a": 1}, {"b": 2}])
        self.assertEqual(list(iter_log(self.root / "missing")), [])


class OverflowTests(Base):
    def test_drops_oldest_and_counts(self):
        e = self.mk(queue_max=10)
        e.close()  # closed: not even a thread; use internals directly
        e2 = EventLog(Config(), path=self.root / "o.jsonl", clock=self.clock, queue_max=10)
        e2._ensure_thread = lambda: None  # keep the writer off so the queue fills
        for i in range(25):
            e2.emit(dec(i))
        s = e2.snapshot()
        self.assertEqual(s["log_overflow"], 15)
        self.assertEqual(s["queued"], 10)
        self.assertEqual(s["total"], 25)
        self.assertEqual(len(e2.recent(100)), 25)  # ring unaffected
        e2._drain_once()
        ids = [r["utt_id"] for r in iter_log(self.root / "o.jsonl")]
        self.assertEqual(ids, list(range(15, 25)))
        e2.close()


class DiskErrorTests(Base):
    def test_unwritable_path_never_raises_and_cools_down(self):
        blocker = self.root / "blocker"
        blocker.write_text("file", encoding="utf-8")
        e = self.mk(sync=True, path=blocker / "sub" / "l.jsonl")
        e.emit(dec(1))  # parent is a file -> OSError
        s = e.snapshot()
        self.assertEqual(s["disk_errors"], 1)
        self.assertFalse(s["file_enabled"])
        e.emit(dec(2))
        e.emit(dec(3))
        s = e.snapshot()
        self.assertEqual(s["disk_errors"], 1)      # not retried during cooldown
        self.assertEqual(s["file_skipped"], 2)
        self.assertEqual([d.utt_id for d in e.recent(5)], [1, 2, 3])  # ring alive
        self.assertIn("file off", e.summary())
        # after 60 s the sink retries; fix the path first
        blocker.unlink()
        self.clock.advance(61)
        e.emit(dec(4))
        self.assertEqual(self.lines("blocker/sub/l.jsonl")[0]["utt_id"], 4)
        self.assertTrue(e.snapshot()["file_enabled"])

    def test_write_failure_midstream(self):
        e = self.mk(sync=True)
        e.emit(dec(1))

        class Boom:
            def write(self, b): raise OSError(28, "No space left on device")
            def flush(self): raise OSError(28, "full")
            def close(self): pass
        e._close_fh()
        e._fh = Boom()
        e.emit(dec(2))
        self.assertEqual(e.snapshot()["disk_errors"], 1)
        e.reenable()
        e.emit(dec(3))
        self.assertEqual([r["utt_id"] for r in self.lines()], [1, 3])

    def test_emit_never_raises_on_bad_decision(self):
        e = self.mk(sync=True)
        e.emit(object())  # not a Decision
        e.emit(None)
        self.assertGreaterEqual(e.snapshot()["emit_errors"], 1)
        e.emit(dec(1))
        self.assertEqual(len(e.recent(5)), 1)

    def test_hung_disk_does_not_block_emit(self):
        e = self.mk()
        gate = threading.Event()
        orig = e._append
        e._append = lambda line: gate.wait(5) or orig(line)
        e.emit(dec(1))
        e.emit(dec(2))
        done = threading.Event()
        threading.Thread(target=lambda: (e.emit(dec(3)), done.set()), daemon=True).start()
        self.assertTrue(done.wait(1.0))
        self.assertFalse(e.flush(0.1))
        gate.set()
        self.assertTrue(e.flush(3))


class FeedbackTests(Base):
    def test_feedback_line_append_only(self):
        e = self.mk(sync=True)
        e.emit(dec(5, text="stop"))
        before = (self.root / "l.jsonl").read_text(encoding="utf-8")
        self.assertTrue(e.feedback(5, "wrong_ignore"))
        after = (self.root / "l.jsonl").read_text(encoding="utf-8")
        self.assertTrue(after.startswith(before))
        fb = self.lines()[-1]
        self.assertEqual((fb["kind"], fb["utt_id"], fb["label"]), ("feedback", 5, "wrong_ignore"))
        self.assertEqual(e.mark_of(5), "wrong_ignore")
        self.assertIn("marked this wrong_ignore", e.why(utt_id=5)[0])
        self.assertEqual(e.snapshot()["feedback"], {"wrong_ignore": 1})

    def test_bad_label_rejected(self):
        e = self.mk(sync=True)
        self.assertFalse(e.feedback(1, "nope"))
        self.assertEqual(e.snapshot()["feedback_unknown"], 1)
        self.assertEqual(self.lines(), [])

    def test_via_bus(self):
        bus = Bus()
        e = self.mk(sync=True, bus=bus)
        e.emit(dec(9))
        bus.publish("feedback", {"utt_id": 9, "label": "wrong_accept"})
        bus.publish("feedback", {"utt_id": "garbage"})
        bus.drain()
        self.assertEqual(e.mark_of(9), "wrong_accept")
        self.assertEqual(self.lines()[-1]["label"], "wrong_accept")
        e.detach()
        bus.publish("feedback", {"utt_id": 9, "label": "wrong_ignore"})
        bus.drain()
        self.assertEqual(e.mark_of(9), "wrong_accept")


class BusEventTests(Base):
    def test_phase_job_fault(self):
        bus = Bus()
        e = self.mk(sync=True, bus=bus)
        bus.publish("phase.changed", {"old": "listening", "new": "idle", "why": "timeout"})
        bus.publish("phase.changed", {"old": "listening", "new": "idle", "why": "timeout"})
        bus.publish("phase.changed", {"old": "thinking", "new": "idle", "why": "forced_idle"})
        bus.publish("job.state", {"id": 4, "state": "dropped", "reason": "queue_drop"})
        bus.publish("job.state", {"id": 5, "state": "expired", "reason": "deadline"})
        bus.publish("fault", {"component": "capture", "kind": "restart"})
        bus.publish("fault", {"component": "vad", "kind": "degraded"})
        bus.drain()
        s = e.snapshot()
        self.assertEqual(s["phase_timeouts"], {"listening": 2})
        self.assertEqual(s["forced_idles"], 1)
        self.assertEqual(s["queue_drops"], 1)
        self.assertEqual(s["restarts"], 1)
        self.assertEqual(s["faults"], 2)
        self.assertEqual(s["reasons"].get("stale"), 1)
        recs = self.lines()
        self.assertTrue(all(r["route"] == "none" for r in recs))
        self.assertEqual(sorted(r["reasons"][0]["code"] for r in recs),
                         ["forced_idle", "queue_drop", "stale"])


class ClipTests(Base):
    def utt(self, i, secs=0.5):
        return Utterance(i, 0.0, secs, b"\x01\x00" * int(16000 * secs), 200, "auto", {}, {})

    def test_off_by_default(self):
        e = self.mk(sync=True)
        u = self.utt(1)
        e.offer_audio(u)
        e.emit(dec(1), u)
        self.assertFalse((self.root / "clips").exists())
        self.assertNotIn("audio_ref", self.lines()[0])

    def test_saves_ignored_and_ask_only_with_ring(self):
        e = self.mk(sync=True, keep_audio=True)
        e.clip_ring = 3
        for i in range(1, 6):
            u = self.utt(i)
            e.offer_audio(u)
            e.emit(dec(i, Verdict.ASK if i % 2 else Verdict.IGNORE))
        u = self.utt(50)
        e.offer_audio(u)
        e.emit(dec(50, Verdict.ACT, route="wake"))  # ACT -> no clip
        clips = sorted((self.root / "clips").glob("*.wav"))
        self.assertEqual(len(clips), 3)
        self.assertTrue(all(f"utt{n}-" in c.name for c, n in zip(clips, (3, 4, 5))))
        import wave
        with wave.open(str(clips[0])) as w:
            self.assertEqual((w.getframerate(), w.getnchannels(), w.getsampwidth()), (16000, 1, 2))
        ref = e.audio_ref(5)
        self.assertTrue(ref and os.path.exists(ref))
        self.assertEqual(self.lines()[4]["audio_ref"], ref)
        self.assertIsNone(e.audio_ref(50))
        self.assertEqual(e.snapshot()["clips"], 5)

    def test_event_without_audio_gets_no_clip(self):
        e = self.mk(sync=True, keep_audio=True)
        e.event("decode_timeout", "asr 8s", utt_id=3)
        self.assertEqual(list((self.root / "clips").glob("*")) if (self.root / "clips").exists() else [], [])

    def test_pending_audio_bounded(self):
        e = self.mk(sync=True, keep_audio=True)
        for i in range(100):
            e.offer_audio(self.utt(i, 0.05))
        self.assertLessEqual(len(e._pending_pcm), el.PENDING_AUDIO_MAX)

    def test_replay_cmd(self):
        e = self.mk(sync=True, keep_audio=True)
        u = self.utt(8)
        e.emit(dec(8), u)
        self.assertIn("--wav", e.replay_cmd(8))
        self.assertIn(".wav", e.replay_cmd(8))
        c = e.replay_cmd(99)
        self.assertIn("--log", c)
        self.assertIn("--utt-id 99", c)


class MetricsTests(Base):
    def test_counters_and_summary(self):
        e = self.mk(sync=True)
        e.emit(dec(1, codes=("tts_echo", "play_corr")))
        e.emit(dec(2, Verdict.ACT, codes=("wake_text",)))
        e.event("decode_timeout", "8s", utt_id=3)
        e.event("forced_idle")
        e.event("queue_drop")
        e.note_restart()
        s = e.snapshot()
        self.assertEqual(s["total"], 5)
        self.assertEqual(s["verdicts"]["ignore"], 4)
        self.assertEqual(s["reasons"]["tts_echo"], 1)
        self.assertEqual((s["decode_timeouts"], s["forced_idles"], s["queue_drops"], s["restarts"]),
                         (1, 1, 1, 1))
        line = e.summary()
        self.assertNotIn("\n", line)
        self.assertIn("5 decisions", line)
        self.assertIn("restarts 1", line)

    def test_snapshot_is_a_copy(self):
        e = self.mk(sync=True)
        e.emit(dec(1))
        s = e.snapshot()
        s["verdicts"]["ignore"] = 99
        self.assertEqual(e.snapshot()["verdicts"]["ignore"], 1)

    def test_health_and_registry(self):
        from voice.listening.core import Ctx, build
        ctx = Ctx.make(Config(), self.clock, dirs=Dirs.under(self.root))
        e = build("eventlog", ctx)
        self.addCleanup(e.close)
        self.assertTrue(e.health().ok)
        self.assertEqual(e.clip_dir, self.root / "cache" / "nimbus" / "clips")
        e.close()
        self.assertEqual(e.health().state, "closed")


class ThreadSafetyTests(Base):
    def test_concurrent_emit_and_queries(self):
        e = self.mk(ring=100)
        errs = []

        def worker(base):
            try:
                for i in range(300):
                    e.emit(dec(base * 1000 + i))
                    e.recent(5)
                    e.why(1)
                    e.snapshot()
                    if i % 50 == 0:
                        e.feedback(base * 1000 + i, "wrong_ignore")
            except Exception as ex:
                errs.append(ex)

        ts = [threading.Thread(target=worker, args=(b,)) for b in range(6)]
        for t in ts:
            t.start()
        for t in ts:
            t.join(10)
        self.assertEqual(errs, [])
        self.assertTrue(e.flush(5))
        s = e.snapshot()
        self.assertEqual(s["total"], 1800)
        self.assertEqual(s["written"] + s["log_overflow"], 1800 + 36)
        recs = self.lines()
        self.assertEqual(len(recs), s["written"])

    def test_writer_heals_after_death(self):
        e = self.mk()
        e.emit(dec(1))
        e.flush(2)
        t = e._thread
        with e._cond:
            e._closed = False
        self.assertIsNotNone(t)
        e.emit(dec(2))
        self.assertTrue(e.flush(2))
        self.assertEqual([r["utt_id"] for r in self.lines()], [1, 2])


if __name__ == "__main__":
    unittest.main()
