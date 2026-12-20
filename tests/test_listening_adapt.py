"""Tests for voice.listening.adapt (synthetic logs, FakeClock, no audio, no network)."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import math
import random
import tempfile
import unittest
from pathlib import Path

from voice.listening import adapt
from voice.listening.core import Config, Ctx, Dirs, FakeClock, Verdict, log_line, make_decision, Reason

T0 = 1_700_000_000.0
DAY = 86400.0


def dec(uid, verdict, text="hello", p=0.5, ts=T0, feats=None, reasons=()):
    d = make_decision(uid, Verdict(verdict), p=p, text=text, feats=feats or {}, mode="active",
                      reasons=[Reason(c, "t") for c in reasons], t=ts)
    return log_line(d, ts)


def fb(uid, label, ts):
    return {"type": "feedback", "utt_id": uid, "label": label, "ts": ts}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.dirs = Dirs.under(self.root)
        self.log = self.root / "events.jsonl"
        self.recs = []

    def write(self, recs=None):
        recs = self.recs if recs is None else recs
        self.log.write_text("\n".join(json.dumps(r) for r in recs) + "\n", encoding="utf-8")

    def run_adapt(self, now=T0 + 10 * DAY, **kw):
        self.write()
        return adapt.adapt_offline(self.dirs, log_paths=[self.log], now=now, **kw)

    def overlay(self):
        return adapt.load_overlay_dict(self.dirs)

    def bag(self):
        p = self.dirs.config / adapt.BAG_FILE
        return json.loads(p.read_text(encoding="utf-8"))["entries"] if p.exists() else {}


class PatternTests(unittest.TestCase):
    def test_wrong_accept_en_hi(self):
        for t in ("that wasn't for you", "That was not for you.", "that wasn’t for you",
                  "I wasn't talking to you", "not you", "tumse nahi kaha", "ye tumhare liye nahi tha",
                  "main tumse baat nahi kar raha", "तुमसे नहीं कहा"):
            self.assertEqual(adapt.classify_correction(t), "wrong_accept", t)

    def test_wrong_ignore_en_hi(self):
        for t in ("you should have heard that", "you missed that", "why didn't you answer",
                  "I was talking to you", "tumhe sunna chahiye tha", "maine tumse kaha tha",
                  "main tumse baat kar raha tha", "तुमने सुना नहीं"):
            self.assertEqual(adapt.classify_correction(t), "wrong_ignore", t)

    def test_plain_commands_not_corrections(self):
        for t in ("play some music", "not you but him play it", "I was not talking", "", "stop"):
            self.assertIsNone(adapt.classify_correction(t), t)

    def test_stop_text(self):
        for t in ("stop", "Nimbus, stop", "cancel that", "wait", "ruko", "रुको", "never mind"):
            self.assertTrue(adapt.is_stop_text(t), t)
        for t in ("stop the music and play jazz", "waiting room", "what is a stop sign"):
            self.assertFalse(adapt.is_stop_text(t), t)


class BagTests(Base):
    def hall(self, uid, text, ts, lp=-1.0, hp=0.8, verdict="ignore", extra=None):
        f = {"hall.p": hp, "asr.avg_logprob": lp}
        f.update(extra or {})
        return dec(uid, verdict, text, p=0.05, ts=ts, feats=f, reasons=("hallucination",))

    def test_learned_after_three(self):
        for i in range(3):
            self.recs.append(self.hall(i, "Thanks for watching!", T0 + i))
        rep = self.run_adapt()
        self.assertEqual(rep.bag_added, ["thanks for watching"])
        self.assertIn("thanks for watching", self.bag())
        e = self.bag()["thanks for watching"]
        self.assertEqual(e["count"], 3)
        self.assertAlmostEqual(e["last_seen"], T0 + 2)
        compat = json.loads((self.dirs.data / adapt.LEARNED_COMPAT).read_text(encoding="utf-8"))
        self.assertEqual(compat["phrases"], ["thanks for watching"])

    def test_two_sightings_not_enough(self):
        for i in range(2):
            self.recs.append(self.hall(i, "Thanks for watching!", T0 + i))
        rep = self.run_adapt()
        self.assertEqual(rep.bag_added, [])
        self.assertEqual(self.bag(), {})

    def test_counts_accumulate_across_runs(self):
        self.recs += [self.hall(0, "bye bye", T0), self.hall(1, "bye bye", T0 + 1)]
        self.assertEqual(self.run_adapt().bag_added, [])
        self.recs.append(self.hall(2, "bye bye", T0 + 2))
        self.assertEqual(self.run_adapt().bag_added, ["bye bye"])

    def test_confident_text_not_learned(self):
        for i in range(5):
            self.recs.append(self.hall(i, "turn on the lights", T0 + i, lp=-0.1))
        self.assertEqual(self.run_adapt().bag_added, [])

    def test_low_hall_p_or_not_ignored_not_counted(self):
        for i in range(4):
            self.recs.append(self.hall(i, "so yeah", T0 + i, hp=0.3))
        for i in range(4, 8):
            self.recs.append(self.hall(i, "so yeah", T0 + i, verdict="act"))
        self.assertEqual(self.run_adapt().bag_added, [])

    def test_user_corrected_never_learned_and_veto_removes(self):
        for i in range(3):
            self.recs.append(self.hall(i, "lights off", T0 + i))
        self.recs.append(fb(1, "wrong_ignore", T0 + 5))
        self.assertEqual(self.run_adapt().bag_added, [])
        self.assertEqual(self.bag(), {})

    def test_late_correction_removes_learned_entry(self):
        for i in range(3):
            self.recs.append(self.hall(i, "lights off", T0 + i))
        self.assertEqual(self.run_adapt().bag_added, ["lights off"])
        self.recs.append(fb(2, "wrong_ignore", T0 + 50))
        rep = self.run_adapt()
        self.assertEqual(rep.bag_removed, ["lights off"])
        self.assertEqual(self.bag(), {})
        for i in range(10, 14):                             # vetoed: never relearned
            self.recs.append(self.hall(i, "lights off", T0 + 100 + i))
        self.assertEqual(self.run_adapt().bag_added, [])

    def test_wake_word_and_commands_excluded(self):
        for i in range(3):
            self.recs.append(self.hall(i, "hey nimbus", T0 + i))
            self.recs.append(self.hall(10 + i, "stop", T0 + i))
            self.recs.append(self.hall(20 + i, "ok", T0 + i, extra={"wake.hit": 1.0}))
        self.assertEqual(self.run_adapt().bag_added, [])

    def test_expiry_after_60_days(self):
        for i in range(3):
            self.recs.append(self.hall(i, "subtitles by nobody", T0 + i))
        self.run_adapt(now=T0 + 5)
        self.assertIn("subtitles by nobody", self.bag())
        self.run_adapt(now=T0 + 59 * DAY)
        self.assertIn("subtitles by nobody", self.bag())
        rep = self.run_adapt(now=T0 + 61 * DAY)
        self.assertEqual(rep.bag_removed, ["subtitles by nobody"])
        self.assertEqual(self.bag(), {})

    def test_seen_again_refreshes_expiry(self):
        for i in range(3):
            self.recs.append(self.hall(i, "mm hmm", T0 + i))
        self.run_adapt(now=T0 + 5)
        self.recs.append(self.hall(9, "mm hmm", T0 + 50 * DAY))
        self.run_adapt(now=T0 + 51 * DAY)
        self.run_adapt(now=T0 + 100 * DAY)                  # 50 days since last seen
        self.assertIn("mm hmm", self.bag())
        self.assertEqual(self.bag()["mm hmm"]["count"], 4)

    def test_cap_200_evicts_weakest(self):
        uid = 0
        for k in range(205):
            reps = 3 + (1 if k >= 5 else 0)                 # first 5 phrases are the weakest
            for _ in range(reps):
                self.recs.append(self.hall(uid, f"noise phrase {k}", T0 + uid))
                uid += 1
        self.run_adapt()
        bag = self.bag()
        self.assertEqual(len(bag), 200)
        for k in range(5):
            self.assertNotIn(f"noise phrase {k}", bag)

    def test_idempotent(self):
        for i in range(3):
            self.recs.append(self.hall(i, "see you next time", T0 + i))
        self.run_adapt()
        snap = {p.name: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        hist_lines = (self.dirs.data / adapt.HISTORY_FILE).read_text(encoding="utf-8").count("\n")
        rep = self.run_adapt()
        self.assertFalse(rep.changed)
        self.assertEqual(rep.new_records, 0)
        self.assertEqual(snap, {p.name: p.read_bytes() for p in self.root.rglob("*") if p.is_file()})
        self.assertEqual(hist_lines, (self.dirs.data / adapt.HISTORY_FILE).read_text(encoding="utf-8").count("\n"))


def calib_logs(n_bad=40, n_good=20, p_lo=0.72, p_hi=0.95, label="wrong_accept", verdict="act", uid0=0, ts0=T0):
    """n_bad decisions the user flagged, n_good unflagged ones."""
    recs, rng = [], random.Random(7)
    for i in range(n_bad + n_good):
        uid = uid0 + i
        p = rng.uniform(p_lo, p_hi) if verdict == "act" else rng.uniform(0.3, 0.6)
        ts = ts0 + i
        recs.append(dec(uid, verdict, f"cmd {uid}", p=p, ts=ts))
        if i < n_bad:
            recs.append(fb(uid, label, ts + 1))
    return recs


class CalibrationTests(Base):
    def test_too_few_labels_no_change(self):
        self.recs = calib_logs(n_bad=20, n_good=40)
        rep = self.run_adapt()
        self.assertEqual(rep.thresholds, {})
        self.assertIn("need 30", rep.calib_status)
        self.assertFalse((self.dirs.config / adapt.ADAPT_TOML).exists())

    def test_false_accepts_raise_act_within_bound(self):
        self.recs = calib_logs()
        rep = self.run_adapt()
        self.assertIn("act", rep.thresholds)
        old, new = rep.thresholds["act"]
        self.assertAlmostEqual(old, 0.70)
        self.assertGreater(new, 0.70)
        self.assertLessEqual(new, 0.78 + 1e-9)
        ov = self.overlay()
        self.assertAlmostEqual(ov["addressee"]["act"], new, places=4)
        self.assertGreaterEqual(ov["addressee"]["ask"], 0.40 - 1e-9)   # ask never lowered by accepts
        self.assertGreaterEqual(rep.labeled, 30)

    def test_missed_commands_lower_ask(self):
        recs, rng = [], random.Random(3)
        for i in range(60):
            p = rng.uniform(0.25, 0.55)
            recs.append(dec(i, "ignore", f"please do thing {i}", p=p, ts=T0 + i,
                            feats={"hall.p": 0.0}, reasons=("low_conf",)))
            if i < 45:
                recs.append(fb(i, "wrong_ignore", T0 + i + 1))
        self.recs = recs
        rep = self.run_adapt(params=adapt.AdaptParams(implicit_ignore_w=0.3))
        self.assertIn("ask", rep.thresholds)
        old, new = rep.thresholds["ask"]
        self.assertLess(new, old)
        self.assertGreaterEqual(new, 0.32 - 1e-9)
        self.assertGreaterEqual(new, 0.05)

    def test_act_then_stop_within_3s_counts_as_false_accept(self):
        recs = []
        for i in range(40):
            ts = T0 + i * 20
            recs.append(dec(i, "act", "play something loud", p=0.8, ts=ts))
            recs.append(dec(100 + i, "act" if False else "ignore", "stop", p=0.9, ts=ts + 2.0))
        for i in range(10):                                 # stop 5 s later: not a false accept
            ts = T0 + 5000 + i * 20
            recs.append(dec(200 + i, "act", "what time is it", p=0.8, ts=ts))
            recs.append(dec(300 + i, "ignore", "stop", p=0.9, ts=ts + 5.0))
        samples = adapt.build_samples(*adapt.read_records_from(recs)) if hasattr(adapt, "read_records_from") \
            else adapt.build_samples(sorted(recs, key=lambda r: r["ts"]), [])
        cancels = [s for s in samples if s.kind == "cancel"]
        self.assertEqual(len(cancels), 40)
        self.assertTrue(all(s.y == 0 and s.explicit for s in cancels))
        self.recs = recs
        rep = self.run_adapt()
        self.assertIn("act", rep.thresholds)
        self.assertGreater(rep.thresholds["act"][1], 0.70)

    def test_platt_direction(self):
        over = [adapt.Sample(i, T0, 0.85, {}, 1 if i % 4 == 0 else 0, 1.0, True, "x") for i in range(80)]
        a, b = adapt.fit_platt(over)
        self.assertGreater(adapt.platt_inverse(0.7, a, b), 0.7)       # over-confident -> raise
        under = [adapt.Sample(i, T0, 0.5, {}, 1 if i % 4 else 0, 1.0, True, "x") for i in range(80)]
        a, b = adapt.fit_platt(under)
        self.assertLess(adapt.platt_inverse(0.7, a, b), 0.7)          # under-confident -> lower
        self.assertGreater(adapt.platt(0.9, a, b), adapt.platt(0.1, a, b))   # monotone

    def test_weekly_bound_and_hard_cap(self):
        self.recs = calib_logs()
        r1 = self.run_adapt(now=T0 + 1 * DAY)
        v1 = r1.thresholds["act"][1]
        # far more false accepts later: still capped by default +0.08
        self.recs += calib_logs(n_bad=200, n_good=0, p_lo=0.7, p_hi=0.99, uid0=1000, ts0=T0 + 2 * DAY)
        self.run_adapt(now=T0 + 3 * DAY)
        ov = self.overlay()["addressee"]["act"]
        self.assertLessEqual(ov, 0.78 + 1e-9)
        self.assertGreaterEqual(ov, v1 - 1e-9)
        hist = [json.loads(x) for x in (self.dirs.data / adapt.HISTORY_FILE).read_text(encoding="utf-8").splitlines()]
        self.assertTrue(all(h["kind"] != "threshold" or abs(h["new"] - 0.7) <= 0.08 + 1e-9 or h["key"] == "ask"
                            for h in hist))

    def test_every_change_logged(self):
        self.recs = calib_logs()
        self.run_adapt()
        hist = [json.loads(x) for x in (self.dirs.data / adapt.HISTORY_FILE).read_text(encoding="utf-8").splitlines()]
        th = [h for h in hist if h["kind"] == "threshold"]
        self.assertTrue(th)
        self.assertTrue(all({"key", "old", "new", "ts", "n"} <= set(h) for h in th))

    def test_idempotent_without_new_data(self):
        self.recs = calib_logs()
        self.run_adapt()
        before = (self.dirs.config / adapt.ADAPT_TOML).read_text(encoding="utf-8")
        hist = (self.dirs.data / adapt.HISTORY_FILE).read_text(encoding="utf-8")
        for _ in range(3):
            rep = self.run_adapt(now=T0 + 11 * DAY)
            self.assertFalse(rep.changed)
        self.assertEqual(before, (self.dirs.config / adapt.ADAPT_TOML).read_text(encoding="utf-8"))
        self.assertEqual(hist, (self.dirs.data / adapt.HISTORY_FILE).read_text(encoding="utf-8"))

    def test_hard_rule_ignores_not_used_implicitly(self):
        recs = [dec(i, "ignore", "um", p=0.9, ts=T0 + i, reasons=("hallucination",)) for i in range(10)]
        samples = adapt.build_samples(recs, [])
        self.assertEqual(samples, [])

    def test_barge_words_untouched(self):
        cfg = Config()
        cfg.barge.words = ("stop", "wait")
        self.recs = calib_logs()
        self.write()
        adapt.adapt_offline(self.dirs, cfg=cfg, log_paths=[self.log], now=T0 + 10 * DAY)
        text = (self.dirs.config / adapt.ADAPT_TOML).read_text(encoding="utf-8")
        self.assertNotIn("barge", text)
        self.assertNotIn("hall_drop", text)


def weight_logs(n, true_w, logged_w, seed, implicit=True):
    rng = random.Random(seed)
    keys = [k for k in true_w if k != "bias"]
    recs = []
    for i in range(n):
        f = {k: (1.0 if rng.random() < 0.5 else 0.0) for k in keys}
        z_true = true_w["bias"] + sum(true_w[k] * f[k] for k in keys)
        z_log = logged_w["bias"] + sum(logged_w.get(k, 0.0) * f[k] for k in keys)
        p = 1 / (1 + math.exp(-z_log))
        y = 1 if rng.random() < 1 / (1 + math.exp(-z_true)) else 0
        verdict = "act" if p >= 0.5 else "ignore"
        ts = T0 + i
        recs.append(dec(i, verdict, f"u{i}", p=p, ts=ts, feats=f))
        if verdict == "act" and y == 0:
            recs.append(fb(i, "wrong_accept", ts + 1))
        elif verdict == "ignore" and y == 1:
            recs.append(fb(i, "wrong_ignore", ts + 1))
    return recs


class WeightTests(Base):
    PRM = dict(implicit_act_w=1.0, implicit_ignore_w=1.0, implicit_ignore_min_p=0.0,
               weights_max_step=3.0, weights_lr=0.8, calib_min_labeled=10 ** 6)

    def test_better_weights_applied(self):
        true_w = {"bias": -1.0, "wake.hit": 3.0, "lex.cmd": 2.0, "ctx.media": -2.5}
        logged = {"bias": 0.0, "wake.hit": 0.3}
        self.recs = weight_logs(1200, true_w, logged, seed=5)
        rep = self.run_adapt(params=adapt.AdaptParams(**self.PRM), current_weights=logged)
        self.assertTrue(rep.weights_applied, rep.weights_status)
        ov = self.overlay()["addressee"]["weights"]
        self.assertGreater(ov["wake_hit"], 0.3)
        self.assertGreater(ov["lex_cmd"], 0.5)
        self.assertLess(ov["ctx_media"], -0.5)

    def test_worse_or_equal_weights_refused(self):
        true_w = {"bias": -1.0, "wake.hit": 3.0, "lex.cmd": 2.0, "ctx.media": -2.5}
        self.recs = weight_logs(1200, true_w, dict(true_w), seed=11)    # logged p is already calibrated
        rep = self.run_adapt(params=adapt.AdaptParams(**self.PRM), current_weights=dict(true_w))
        self.assertFalse(rep.weights_applied)
        self.assertIn("rejected", rep.weights_status)
        self.assertFalse((self.dirs.config / adapt.ADAPT_TOML).exists())

    def test_needs_100_labeled(self):
        true_w = {"bias": -1.0, "wake.hit": 3.0}
        self.recs = weight_logs(150, true_w, {"bias": 1.0, "wake.hit": -0.5}, seed=2)[:200]
        rep = self.run_adapt(params=adapt.AdaptParams(**{**self.PRM, "weights_min_labeled": 10 ** 6}),
                             current_weights={"bias": 1.0})
        self.assertFalse(rep.weights_applied)
        self.assertIn("need", rep.weights_status)

    def test_no_baseline_no_tuning(self):
        true_w = {"bias": -1.0, "wake.hit": 3.0, "lex.cmd": 2.0}
        self.recs = weight_logs(800, true_w, {"bias": 0.0, "wake.hit": 0.3}, seed=9)
        rep = self.run_adapt(params=adapt.AdaptParams(**self.PRM))
        self.assertFalse(rep.weights_applied)

    def test_step_is_capped(self):
        true_w = {"bias": -1.0, "wake.hit": 3.0, "lex.cmd": 2.0, "ctx.media": -2.5}
        logged = {"bias": 0.0, "wake.hit": 0.3}
        self.recs = weight_logs(1200, true_w, logged, seed=5)
        prm = adapt.AdaptParams(**{**self.PRM, "weights_max_step": 0.2, "weights_gain": -1.0})
        rep = self.run_adapt(params=prm, current_weights=logged)
        ov = self.overlay()["addressee"]["weights"]
        self.assertLessEqual(abs(ov["wake_hit"] - 0.3), 0.2 + 1e-4)
        self.assertTrue(rep.weights_applied)

    def test_hard_rule_inputs_not_tunable(self):
        self.assertNotIn("barge.word", adapt.TUNABLE)


class ResetTests(Base):
    def test_reset_restores_defaults(self):
        self.recs = calib_logs()
        for i in range(3):
            self.recs.append(dec(500 + i, "ignore", "thanks for watching", p=0.02, ts=T0 + 500 + i,
                                 feats={"hall.p": 0.9, "asr.avg_logprob": -1.0}))
        rep = self.run_adapt()
        self.assertTrue(rep.thresholds and rep.bag_added)
        out = adapt.reset_adapt(self.dirs, now=T0 + 11 * DAY)
        self.assertEqual(out["errors"], [])
        self.assertFalse((self.dirs.config / adapt.ADAPT_TOML).exists())
        self.assertEqual(self.bag(), {})
        self.assertFalse((self.dirs.data / adapt.LEARNED_COMPAT).exists())
        merged = Config().overlay(self.overlay())
        self.assertEqual(merged.addressee.act, 0.70)
        self.assertEqual(merged.addressee.ask, 0.40)
        self.assertTrue(list(self.dirs.data.glob("adapt_backup_*.json")))
        hist = (self.dirs.data / adapt.HISTORY_FILE).read_text(encoding="utf-8")
        self.assertIn('"kind": "reset"', hist)
        # old logs are not re-learned after a reset
        rep = self.run_adapt(now=T0 + 12 * DAY)
        self.assertFalse(rep.changed)
        self.assertFalse((self.dirs.config / adapt.ADAPT_TOML).exists())
        # new data after the reset learns again
        self.recs += calib_logs(uid0=2000, ts0=T0 + 13 * DAY)
        rep = self.run_adapt(now=T0 + 14 * DAY)
        self.assertIn("act", rep.thresholds)

    def test_partial_reset_keeps_bag(self):
        self.recs = calib_logs()
        for i in range(3):
            self.recs.append(dec(500 + i, "ignore", "thanks for watching", p=0.02, ts=T0 + 500 + i,
                                 feats={"hall.p": 0.9, "asr.avg_logprob": -1.0}))
        self.run_adapt()
        adapt.reset_adapt(self.dirs, what=("thresholds",), now=T0 + 11 * DAY)
        self.assertFalse((self.dirs.config / adapt.ADAPT_TOML).exists())
        self.assertIn("thanks for watching", self.bag())

    def test_reset_on_empty_dirs_is_safe(self):
        out = adapt.reset_adapt(self.dirs, now=T0)
        self.assertEqual(out["errors"], [])


class RobustnessTests(Base):
    def test_missing_and_garbage_logs(self):
        rep = adapt.adapt_offline(self.dirs, log_paths=[self.root / "nope.jsonl"], now=T0)
        self.assertEqual(rep.errors, [])
        self.log.write_text("not json\n{bad\n[1,2]\n{\"verdict\": \"act\"}\n\x00\xff\n", encoding="utf-8")
        rep = adapt.adapt_offline(self.dirs, log_paths=[self.log], now=T0)
        self.assertEqual(rep.errors, [])
        self.assertFalse(rep.changed)

    def test_corrupt_state_recovers(self):
        self.dirs.ensure()
        (self.dirs.data / adapt.STATE_FILE).write_text("{{{", encoding="utf-8")
        (self.dirs.config / adapt.BAG_FILE).write_text("[]", encoding="utf-8")
        rep = self.run_adapt()
        self.assertEqual(rep.errors, [])

    def test_abort_stops_and_writes_nothing(self):
        self.recs = calib_logs()
        rep = self.run_adapt(abort=lambda: True)
        self.assertTrue(rep.aborted)
        self.assertFalse(any(self.root.rglob("*.toml")))

    def test_dry_run_writes_nothing(self):
        self.recs = calib_logs()
        self.write()
        self.dirs.ensure()
        rep = adapt.adapt_offline(self.dirs, log_paths=[self.log], now=T0 + 10 * DAY, dry_run=True)
        self.assertIn("act", rep.thresholds)
        self.assertFalse((self.dirs.config / adapt.ADAPT_TOML).exists())
        self.assertFalse((self.dirs.data / adapt.STATE_FILE).exists())


class NoiseTests(Base):
    def test_hourly_profile_is_advisory(self):
        hour_ts = T0
        h_tv = adapt.hour_of(hour_ts)
        recs = [dec(i, "ignore", "tv talk", p=0.1, ts=hour_ts + i, feats={"ctx.media": 0.9})
                for i in range(30)]
        recs += [dec(100 + i, "act", "ok", p=0.9, ts=hour_ts + 12 * 3600 + i, feats={"ctx.media": 0.0})
                 for i in range(30)]
        self.recs = recs
        self.run_adapt()
        st = adapt.status(self.dirs)
        self.assertEqual(st["profile_by_hour"][h_tv], "tv")
        self.assertEqual(st["profile_by_hour"][adapt.hour_of(hour_ts + 12 * 3600)], "quiet")
        self.assertIsNone(st["profile_by_hour"][(h_tv + 6) % 24])
        self.assertEqual(st["thresholds"], {})                # advisory: no config change


class AdapterBusTests(Base):
    def make(self):
        cfg = Config()
        cfg.test.sync = True
        cfg.log.path = str(self.log)
        self.clock = FakeClock(1000.0)
        self.ctx = Ctx.make(cfg, self.clock, dirs=self.dirs, platform="linux")
        self.ad = adapt.Adapter(self.ctx)
        self.got = []
        self.ctx.bus.subscribe("feedback", self.got.append)
        self.ad.start(self.ctx)
        self.addCleanup(self.ad.stop)

    def say(self, uid, verdict, text, topic="job.state"):
        self.ctx.bus.publish(topic, {"utt_id": uid, "verdict": verdict, "text": text, "state": "done"})
        self.ctx.bus.drain()

    def test_wrong_accept_goes_to_last_act(self):
        self.make()
        self.say(1, "act", "play music")
        self.say(2, "ignore", "background chatter")
        self.clock.advance(5)
        self.say(3, "ignore", "that wasn't for you")
        fbs = [g for g in self.got if g.get("source") == "adapt"]
        self.assertEqual([(g["utt_id"], g["label"]) for g in fbs], [(1, "wrong_accept")])
        persisted = (self.dirs.data / adapt.FEEDBACK_FILE).read_text(encoding="utf-8")
        self.assertIn('"wrong_accept"', persisted)

    def test_wrong_ignore_goes_to_last_ignore_hindi(self):
        self.make()
        self.say(1, "ignore", "volume kam karo")
        self.say(2, "act", "you should have heard that")           # even if mis-decided as act
        self.say(3, "ignore", "maine tumse kaha tha")
        fbs = [g for g in self.got if g.get("source") == "adapt"]
        self.assertEqual([(g["utt_id"], g["label"]) for g in fbs], [(1, "wrong_ignore"), (1, "wrong_ignore")][:1])

    def test_correction_does_not_become_its_own_target(self):
        self.make()
        self.say(1, "act", "open the browser")
        self.say(2, "ignore", "not you")
        self.say(3, "ignore", "that was not for you")
        fbs = [g for g in self.got if g.get("source") == "adapt"]
        self.assertEqual(len(fbs), 1)                              # one per target, no duplicates
        self.assertEqual(fbs[0]["utt_id"], 1)

    def test_stale_target_ignored(self):
        self.make()
        self.say(1, "act", "open the browser")
        self.clock.advance(300)
        self.say(2, "ignore", "that wasn't for you")
        self.assertEqual([g for g in self.got if g.get("source") == "adapt"], [])

    def test_user_corrected_reason_code(self):
        self.make()
        self.say(1, "act", "send it")
        self.ctx.bus.publish("job.state", {"utt_id": 2, "verdict": "ignore", "text": "hmm",
                                           "reasons": [{"code": "user_corrected"}], "state": "done"})
        self.ctx.bus.drain()
        self.assertEqual([g["label"] for g in self.got if g.get("source") == "adapt"], ["wrong_accept"])

    def test_external_feedback_persisted_for_offline_run(self):
        self.make()
        self.ctx.bus.publish("feedback", {"utt_id": 9, "label": "wrong_ignore", "source": "ui"})
        self.ctx.bus.drain()
        self.assertIn('"utt_id": 9', (self.dirs.data / adapt.FEEDBACK_FILE).read_text(encoding="utf-8"))

    def test_idle_job_waits_for_idle_and_never_runs_during_speech(self):
        self.make()
        self.ctx.bus.publish("phase.changed", {"phase": "speech"})
        self.ctx.bus.drain()
        self.clock.advance(5000)
        self.assertIsNone(self.ad.tick())                          # speech: never
        self.ctx.bus.publish("phase.changed", {"phase": "idle"})
        self.ctx.bus.drain()
        self.clock.advance(300)
        self.assertIsNone(self.ad.tick())                          # idle, but only 5 min
        self.clock.advance(400)
        rep = self.ad.tick()
        self.assertIsNotNone(rep)
        self.assertIsNone(self.ad.tick())                          # not again right away
        self.assertEqual(rep.errors, [])

    def test_job_in_flight_blocks_idle_job(self):
        self.make()
        self.ctx.bus.publish("job.state", {"job_id": 5, "state": "decoding"})
        self.ctx.bus.drain()
        self.clock.advance(5000)
        self.assertIsNone(self.ad.tick())
        self.ctx.bus.publish("job.state", {"job_id": 5, "state": "done"})
        self.ctx.bus.drain()
        self.clock.advance(700)
        self.assertIsNotNone(self.ad.tick())

    def test_phase_fn_overrides_bus_phase(self):
        self.make()
        self.ad.phase_fn = lambda: "decode"
        self.clock.advance(5000)
        self.assertTrue(self.ad.busy())
        self.assertIsNone(self.ad.tick())

    def test_registered(self):
        from voice.listening.core import REGISTRY
        self.assertIn("adapt", REGISTRY)


if __name__ == "__main__":
    unittest.main()
