import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import io
import json
import os
import queue
import signal
import subprocess
import sys
import threading
import time
import types
import unittest

from voice.listening import asr_worker as W
from voice.listening import testing as T
from voice.listening.core import AsrCfg, Transcript

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PCM = T.silence(1.5)


# ---------------------------------------------------------------- helpers
class Client:
    """Drives an AsrServer over OS pipes in-process; replies are collected by a reader thread."""

    def __init__(self, backend, settings=None):
        r_in, w_in = os.pipe()
        r_out, w_out = os.pipe()
        self.w_in = os.fdopen(w_in, "wb", buffering=0)
        self.r_out = os.fdopen(r_out, "rb")
        self.replies: "queue.Queue[dict]" = queue.Queue()
        self.server = W.AsrServer(backend, os.fdopen(r_in, "rb"), os.fdopen(w_out, "wb", buffering=0),
                                  settings=settings)
        self.code = None
        self.t = threading.Thread(target=self._serve, daemon=True)
        self.t.start()
        self.rt = threading.Thread(target=self._read, daemon=True)
        self.rt.start()

    def _serve(self):
        self.code = self.server.run()

    def _read(self):
        while True:
            try:
                fr = W.read_frame(self.r_out)
            except Exception:
                return
            if fr is None:
                return
            self.replies.put(W.parse_reply(fr[2]))

    def send(self, op, job_id=0, pcm=None, **kw):
        self.w_in.write(W.encode_request(op, job_id, pcm, **kw))

    def get(self, timeout=5.0, typ=None):
        end = time.monotonic() + timeout
        while True:
            left = end - time.monotonic()
            if left <= 0:
                raise AssertionError("no reply")
            m = self.replies.get(timeout=left)
            if typ is None or m.get("type") == typ:
                return m

    def close(self):
        try:
            self.w_in.close()
        except OSError:
            pass
        self.t.join(3)


def decode(c, job_id, mode="final", pcm=PCM, **kw):
    c.send("decode", job_id, pcm, mode=mode, **kw)


# ---------------------------------------------------------------- framing
class Framing(unittest.TestCase):
    def test_round_trip_json_and_pcm(self):
        data = W.encode_request("decode", 7, b"\x01\x02" * 100, mode="final", lang_hint="hi")
        s = io.BytesIO(data)
        j, k, body = W.read_frame(s)
        self.assertEqual((j, k), (7, W.K_JSON))
        self.assertEqual(W.parse_reply(body)["lang_hint"], "hi")
        j, k, body = W.read_frame(s)
        self.assertEqual((j, k, body), (7, W.K_PCM, b"\x01\x02" * 100))
        self.assertIsNone(W.read_frame(s))          # clean EOF

    def test_unicode_and_empty_pcm(self):
        s = io.BytesIO(W.encode_request("decode", 1, b"", text="खोलो"))
        _, _, body = W.read_frame(s)
        self.assertEqual(W.parse_reply(body)["text"], "खोलो")
        self.assertEqual(W.read_frame(s), (1, W.K_PCM, b""))

    def test_truncated_and_bad_frames(self):
        good = W.encode_frame(1, W.K_JSON, b"{}")
        with self.assertRaises(W.ProtocolError):
            W.read_frame(io.BytesIO(good[:-1]))
        with self.assertRaises(W.ProtocolError):
            W.read_frame(io.BytesIO(good[:4]))
        with self.assertRaises(W.ProtocolError):
            W.read_frame(io.BytesIO(W.HEADER.pack(1, 9, 0)))
        with self.assertRaises(W.ProtocolError):
            W.read_frame(io.BytesIO(W.HEADER.pack(1, W.K_PCM, W.MAX_FRAME + 1)))
        with self.assertRaises(W.ProtocolError):
            W.read_frame(io.BytesIO(W.HEADER.pack(1, W.K_JSON, W.MAX_JSON + 1)))
        with self.assertRaises(W.ProtocolError):
            W.parse_reply(b"[1]")
        with self.assertRaises(W.ProtocolError):
            W.parse_reply(b"\xff")

    def test_short_reads_are_reassembled(self):
        class Dribble:
            def __init__(self, b):
                self.b = io.BytesIO(b)

            def read(self, n):
                return self.b.read(min(n, 3))
        data = W.encode_request("ping", 5)
        self.assertEqual(W.read_frame(Dribble(data))[0], 5)

    def test_transcript_round_trip(self):
        t = T.make_transcript("open the browser", "en", audio_s=2.0)
        t2 = W.transcript_from_dict(json.loads(json.dumps(W.transcript_to_dict(t))))
        self.assertEqual(t, t2)
        self.assertEqual(len(t2.segments[0].words), 3)


# ---------------------------------------------------------------- pure policy
def cand(lang, text, score, echo=False):
    return {"lang": lang, "text": text, "score": score, "echo": echo}


class PickLanguage(unittest.TestCase):
    def test_higher_score_wins_and_alt_reported(self):
        w, alt = W.pick_language_result(cand("en", "volume come car oh", 0.55), cand("hi", "volume kam karo", 0.9))
        self.assertEqual(w["lang"], "hi")
        self.assertEqual(alt["lang"], "en")
        self.assertEqual(alt["text"], "volume come car oh")

    def test_tie_prefers_first(self):
        w, _ = W.pick_language_result(cand("hi", "a", 0.80), cand("en", "b", 0.81))
        self.assertEqual(w["lang"], "hi")

    def test_empty_or_echo_loses(self):
        w, alt = W.pick_language_result(cand("en", "", 0.0), cand("hi", "kholo", 0.4))
        self.assertEqual(w["lang"], "hi")
        self.assertIsNone(alt)
        w, alt = W.pick_language_result(cand("en", "Hinglish kholo browser volume kam karo", 0.99, True),
                                        cand("hi", "chalo", 0.5))
        self.assertEqual(w["lang"], "hi")
        self.assertIsNone(alt)

    def test_both_empty(self):
        w, alt = W.pick_language_result(cand("en", "", 0), cand("hi", "", 0))
        self.assertEqual(w["lang"], "en")
        self.assertIsNone(alt)

    def test_prompt_echo(self):
        self.assertTrue(W.is_prompt_echo("Hinglish: kholo browser, volume kam karo.", W.HINGLISH_PROMPT))
        self.assertFalse(W.is_prompt_echo("volume kam karo", W.HINGLISH_PROMPT))
        self.assertFalse(W.is_prompt_echo("anything", None))

    def test_mean_word_prob(self):
        t = T.make_transcript("a b c", word_p=0.6)
        self.assertAlmostEqual(W.mean_word_prob(t.segments), 0.6)
        self.assertEqual(W.mean_word_prob(()), 0.0)


class PlanLanguage(unittest.TestCase):
    def test_forced_hint_wins(self):
        p = W.plan_language("hi", "en", {"en": 0.9, "hi": 0.05})
        self.assertEqual((p.kind, p.runs), ("forced", [("hi", None)]))

    def test_single_language_config(self):
        self.assertEqual(W.plan_language(None, None, None, ("en",)).runs, [("en", None)])

    def test_hinglish_dual(self):
        p = W.plan_language(None, None, {"en": 0.45, "hi": 0.40, "ur": 0.05})
        self.assertEqual(p.kind, "dual")
        self.assertEqual([r[0] for r in p.runs], ["en", "hi"])
        self.assertEqual(p.runs[0][1], W.HINGLISH_PROMPT)
        self.assertIsNone(p.runs[1][1])

    def test_dual_order_follows_prev_lang(self):
        p = W.plan_language(None, "hi", {"en": 0.45, "hi": 0.40})
        self.assertEqual([r[0] for r in p.runs], ["hi", "en"])

    def test_not_dual_when_far_apart_or_other_language_in_top2(self):
        self.assertEqual(W.plan_language(None, None, {"en": 0.8, "hi": 0.1}).kind, "single")
        self.assertEqual(W.plan_language(None, None, {"en": 0.4, "ur": 0.35, "hi": 0.2}).kind, "single")

    def test_prev_lang_prior_flips_close_call(self):
        probs = {"en": 0.50, "hi": 0.40, "ur": 0.001}
        self.assertEqual(W.plan_language(None, None, probs, window=0.05).runs[0][0], "en")
        self.assertEqual(W.plan_language(None, "hi", probs, window=0.05).runs[0][0], "hi")

    def test_prior_too_small_to_flip_clear_win(self):
        p = W.plan_language(None, "hi", {"en": 0.80, "hi": 0.10})
        self.assertEqual(p.runs[0][0], "en")

    def test_detection_failure_falls_back(self):
        self.assertEqual(W.plan_language(None, "hi", {}).runs[0][0], "hi")
        self.assertEqual(W.plan_language(None, "xx", None).runs[0][0], "en")

    def test_collect_segments_checks_before_each_segment(self):
        calls = {"n": 0}

        def abort():
            calls["n"] += 1
            return "deadline" if calls["n"] > 2 else ""
        segs, reason = W.collect_segments(iter(range(10)), abort)
        self.assertEqual((segs, reason), ([0, 1], "deadline"))


# ---------------------------------------------------------------- fake backend + server
class FakeBackend(unittest.TestCase):
    def req(self, **kw):
        return W.DecodeRequest(kw.pop("job_id", 1), kw.pop("pcm", PCM), **kw)

    def test_scripted_in_order_and_default(self):
        b = W.FakeAsrBackend(["open browser", {"text": "namaste", "lang": "hi"}], default_text="")
        o = b.decode(self.req(), lambda: "")
        self.assertEqual((o.transcript.text, o.transcript.ok), ("open browser", True))
        self.assertEqual(len(o.transcript.segments[0].words), 2)
        o = b.decode(self.req(job_id=2), lambda: "")
        self.assertEqual(o.transcript.lang, "hi")
        self.assertEqual(b.decode(self.req(job_id=3), lambda: "").transcript.text, "")
        self.assertEqual([c["job_id"] for c in b.calls], [1, 2, 3])

    def test_keyed_callable_exception_and_transcript(self):
        b = W.FakeAsrBackend({5: "five"})
        self.assertEqual(b.decode(self.req(job_id=5), lambda: "").transcript.text, "five")
        b = W.FakeAsrBackend(lambda r: "stop" if r.mode == "keyword" else "x")
        self.assertEqual(b.decode(self.req(mode="keyword"), lambda: "").transcript.text, "stop")
        b = W.FakeAsrBackend([ValueError("boom")])
        with self.assertRaises(ValueError):
            b.decode(self.req(), lambda: "")
        t = T.make_transcript("hi there")
        self.assertIs(W.FakeAsrBackend([t]).decode(self.req(), lambda: "").transcript, t)

    def test_crash_and_error(self):
        b = W.FakeAsrBackend([{"crash": True}, {"error": "cuda oom"}])
        with self.assertRaises(W.FakeAsrCrash):
            b.decode(self.req(), lambda: "")
        with self.assertRaises(RuntimeError):
            b.decode(self.req(), lambda: "")

    def test_hang_released(self):
        b = W.FakeAsrBackend([{"text": "late", "hang": True}], hang_max_s=10)
        threading.Timer(0.1, b.release).start()
        t0 = time.monotonic()
        o = b.decode(self.req(), lambda: "")
        self.assertLess(time.monotonic() - t0, 3)
        self.assertEqual(o.transcript.text, "late")

    def test_segment_deadline_abort_keeps_done_segments(self):
        b = W.FakeAsrBackend([{"segments": [{"text": f"w{i}", "delay": 0.05} for i in range(10)]}])
        end = time.monotonic() + 0.12
        o = b.decode(self.req(), lambda: "deadline" if time.monotonic() >= end else "")
        t = o.transcript
        self.assertFalse(t.ok)
        self.assertEqual(t.err, "deadline")
        self.assertTrue(0 < len(t.segments) < 10)
        self.assertEqual(t.text, " ".join(s.text for s in t.segments))


class ServerLoop(unittest.TestCase):
    def test_warm_ping_decode(self):
        c = Client(W.FakeAsrBackend(["open the browser"]))
        c.send("ping", seq=3)
        pong = c.get(typ="pong")
        self.assertEqual(pong["seq"], 3)
        self.assertEqual(pong["busy"], [])
        c.send("warm")
        r = c.get(typ="ready")
        self.assertEqual((r["model"], r["device"]), ("fake", "cpu"))
        decode(c, 11, lang_hint="en")
        res = c.get(typ="result")
        self.assertEqual(res["job_id"], 11)
        self.assertEqual(res["text"], "open the browser")
        self.assertTrue(res["ok"])
        t = W.transcript_from_dict(res)
        self.assertIsInstance(t, Transcript)
        self.assertEqual(t.audio_s, 1.5)
        self.assertEqual(len(t.segments[0].words), 3)
        c.send("quit")
        c.t.join(3)
        self.assertEqual(c.code, 0)

    def test_deadline_aborts_cleanly_with_partial_text(self):
        segs = [{"text": f"w{i}", "delay": 0.05} for i in range(10)]
        c = Client(W.FakeAsrBackend([{"segments": segs}]))
        decode(c, 1, deadline_s=0.12)
        r = c.get(typ="result")
        self.assertFalse(r["ok"])
        self.assertEqual(r["err"], "deadline")
        self.assertTrue(0 < len(r["segments"]) < 10)
        c.send("ping")                                  # still alive and answering
        c.get(typ="pong")
        c.close()

    def test_deadline_expired_while_queued(self):
        b = W.FakeAsrBackend([{"text": "slow", "delay": 0.4}, "never"])
        c = Client(b)
        decode(c, 1)
        decode(c, 2, deadline_s=0.05)
        self.assertEqual(c.get(typ="result")["job_id"], 1)
        e = c.get(typ="error")
        self.assertEqual((e["job_id"], e["msg"]), (2, "deadline_expired"))
        self.assertEqual([x["job_id"] for x in b.calls], [1])
        c.close()

    def test_ping_answers_during_hung_decode_and_keyword_lane_is_independent(self):
        b = W.FakeAsrBackend(lambda r: {"text": "stop"} if r.mode == "keyword" else {"text": "x", "hang": True},
                             hang_max_s=10)
        c = Client(b)
        decode(c, 1, mode="final")
        time.sleep(0.15)
        c.send("ping")
        pong = c.get(typ="pong")
        self.assertEqual(pong["busy"], [1])
        decode(c, 2, mode="keyword", pcm=T.silence(1.0))
        r = c.get(typ="result", timeout=2)
        self.assertEqual((r["job_id"], r["text"]), (2, "stop"))
        b.release()
        self.assertEqual(c.get(typ="result")["job_id"], 1)
        c.close()

    def test_cancel(self):
        segs = [{"text": f"w{i}", "delay": 0.05} for i in range(20)]
        c = Client(W.FakeAsrBackend([{"segments": segs}]))
        decode(c, 9)
        time.sleep(0.12)
        c.send("cancel", job_id=9)
        r = c.get(typ="result")
        self.assertEqual(r["err"], "cancelled")
        self.assertFalse(r["ok"])
        c.close()

    def test_backend_error_does_not_kill_lane(self):
        c = Client(W.FakeAsrBackend([RuntimeError("cuda exploded"), "fine"]))
        decode(c, 1)
        e = c.get(typ="error")
        self.assertIn("cuda exploded", e["msg"])
        decode(c, 2)
        self.assertEqual(c.get(typ="result")["text"], "fine")
        c.close()

    def test_protocol_violations(self):
        c = Client(W.FakeAsrBackend(["x"]))
        c.w_in.write(W.encode_frame(4, W.K_PCM, b"\x00\x00"))          # PCM with no request
        self.assertEqual(c.get(typ="error")["job_id"], 4)
        c.w_in.write(W.encode_frame(5, W.K_JSON, b"not json"))
        self.assertEqual(c.get(typ="error")["job_id"], 5)
        c.send("frobnicate", 6)
        self.assertIn("unknown op", c.get(typ="error")["msg"])
        c.w_in.write(W.encode_frame(7, W.K_JSON, b'{"op": "decode", "job_id": 7}'))   # JSON only, no PCM
        c.send("ping")                                                  # next JSON frame flushes the orphan
        self.assertEqual(c.get(typ="error")["job_id"], 7)
        c.get(typ="pong")
        decode(c, 8, mode="bogus")
        self.assertIn("bad mode", c.get(typ="error")["msg"])
        c.close()

    def test_garbage_header_is_fatal_protocol_error(self):
        c = Client(W.FakeAsrBackend())
        c.w_in.write(W.HEADER.pack(1, 99, 0))
        e = c.get(typ="error")
        self.assertTrue(e["fatal"])
        c.t.join(3)
        self.assertEqual(c.code, W.EXIT_PROTOCOL)

    def test_load_failure_is_fatal_and_reported(self):
        codes = []
        b = W.FakeAsrBackend(load_fail="faster-whisper is not installed")
        c = Client(b)
        c.server.on_fatal = codes.append
        c.send("warm")
        e = c.get(typ="error")
        self.assertTrue(e["fatal"])
        self.assertIn("not installed", e["msg"])
        self.assertEqual(codes, [W.EXIT_FATAL])
        c.close()

    def test_eof_exits(self):
        c = Client(W.FakeAsrBackend())
        c.w_in.close()
        c.t.join(3)
        self.assertFalse(c.t.is_alive())
        self.assertEqual(c.code, 0)


# ---------------------------------------------------------------- real backend with fake models
class FakeModel:
    """Mimics the bits of faster_whisper.WhisperModel the backend uses."""

    def __init__(self, name, device, compute, detect=None, texts=None, fail_decode=None):
        self.name, self.device, self.compute = name, device, compute
        self.detect = detect or [("en", 0.9), ("hi", 0.05)]
        self.texts = texts or {}                 # lang -> (text, word prob)
        self.calls = []
        self.detect_audio_len = None
        self.fail_decode = fail_decode

    def detect_language(self, audio):
        self.detect_audio_len = len(audio)
        return self.detect[0][0], self.detect[0][1], list(self.detect)

    def transcribe(self, audio, **kw):
        self.calls.append(kw)
        if self.fail_decode:
            raise RuntimeError(self.fail_decode)
        lang = kw["language"] or "en"
        text, p = self.texts.get(lang, (f"text-{lang}", 0.9))
        words = [types.SimpleNamespace(start=0.1 * i, end=0.1 * i + 0.1, word=" " + w, probability=p)
                 for i, w in enumerate(text.split())]
        seg = types.SimpleNamespace(start=0.0, end=1.0, text=" " + text, avg_logprob=-0.2, no_speech_prob=0.01,
                                    compression_ratio=1.1, words=words if kw["word_timestamps"] else None)
        return iter([seg] if text else []), types.SimpleNamespace(language=lang, language_probability=1.0)


def backend(models=None, cuda=1, **settings):
    made = []

    def factory(name, device, compute):
        if name in (models or {}) and isinstance(models[name], Exception):
            raise models[name]
        m = (models or {}).get(name) or FakeModel(name, device, compute)
        if isinstance(m, FakeModel):
            m.name, m.device, m.compute = name, device, compute
        made.append(m)
        return m
    b = W.WhisperBackend(W.WorkerSettings(**settings), model_factory=factory, cuda_count=lambda: cuda)
    b._pcm_conv = lambda pcm: [0.0] * (len(pcm) // 2)       # no numpy needed
    return b, made


def final(b, pcm=PCM, **kw):
    kw.setdefault("mode", "final")
    return b.decode(W.DecodeRequest(1, pcm, **kw), lambda: "")


class WhisperPolicy(unittest.TestCase):
    def test_cuda_model_and_report(self):
        b, made = backend()
        info = b.load()
        self.assertEqual((info["model"], info["device"], info["compute"]), ("large-v3-turbo", "cuda", "float16"))
        self.assertFalse(info["fallback"])
        self.assertEqual(info["kw_model"], "tiny")
        self.assertEqual(info["kw_device"], "cuda")

    def test_no_cuda_falls_back_to_small_int8(self):
        b, _ = backend(cuda=0)
        info = b.load()
        self.assertEqual((info["model"], info["device"], info["compute"]), ("small", "cpu", "int8"))
        self.assertTrue(info["fallback"])
        self.assertIn("no CUDA", info["fallback_reason"])

    def test_cuda_load_failure_falls_back(self):
        b, _ = backend({"large-v3-turbo": RuntimeError("libcublas.so.12 not found")})
        info = b.load()
        self.assertEqual(info["device"], "cpu")
        self.assertIn("libcublas", info["fallback_reason"])

    def test_not_installed_message(self):
        b = W.WhisperBackend(W.WorkerSettings(device="cpu"))
        try:
            import faster_whisper  # noqa: F401
            self.skipTest("faster-whisper installed")
        except ImportError:
            pass
        with self.assertRaises(RuntimeError) as cm:
            b.load()
        self.assertIn("not installed", str(cm.exception))

    def test_decode_time_cuda_error_reloads_on_cpu_and_retries(self):
        bad = FakeModel("large-v3-turbo", "cuda", "float16", fail_decode="Library libcublas.so.12 is not found")
        b, made = backend({"large-v3-turbo": bad})
        b._ensure_big()
        t = final(b, lang_hint="en").transcript
        self.assertTrue(t.ok)
        self.assertEqual(b.device, "cpu")
        self.assertTrue(b.fallback)

    def test_final_settings(self):
        b, _ = backend()
        final(b, lang_hint="en")
        kw = b.big.calls[-1]
        self.assertEqual(kw["beam_size"], 5)
        self.assertEqual(kw["best_of"], 1)
        self.assertFalse(kw["vad_filter"])
        self.assertFalse(kw["condition_on_previous_text"])
        self.assertTrue(kw["word_timestamps"])
        self.assertEqual(kw["temperature"], [0.0, 0.2, 0.4])
        self.assertEqual(kw["language"], "en")

    def test_partial_settings_cheap(self):
        b, _ = backend()
        final(b, mode="partial", lang_hint="en")
        kw = b.big.calls[-1]
        self.assertEqual(kw["beam_size"], 1)
        self.assertFalse(kw["word_timestamps"])
        self.assertEqual(kw["temperature"], 0.0)

    def test_vad_flag(self):
        b, _ = backend()
        final(b, lang_hint="en", vad=True)
        self.assertTrue(b.big.calls[-1]["vad_filter"])

    def test_hotwords_only_when_vetted(self):
        b, _ = backend()
        final(b, lang_hint="en")
        self.assertNotIn("hotwords", b.big.calls[-1])
        final(b, lang_hint="en", vetted=True)
        self.assertIn("Nimbus", b.big.calls[-1]["hotwords"])
        b2, _ = backend(hotwords_on_vetted_only=False)
        final(b2, lang_hint="en")
        self.assertIn("hotwords", b2.big.calls[-1])

    def test_keyword_uses_tiny_never_hotwords_or_prompt(self):
        b, made = backend()
        t = final(b, mode="keyword", lang_hint="en", vetted=True).transcript
        kw = b.kw.calls[-1]
        self.assertEqual(b.kw.name, "tiny")
        self.assertNotIn("hotwords", kw)
        self.assertNotIn("initial_prompt", kw)
        self.assertEqual(b.big.calls, [])
        self.assertEqual(t.lang, "en")

    def test_keyword_without_hint_lets_tiny_detect(self):
        b, _ = backend()
        final(b, mode="keyword")
        self.assertIsNone(b.kw.calls[-1]["language"])
        final(b, mode="keyword", prev_lang="hi")
        self.assertEqual(b.kw.calls[-1]["language"], "hi")

    def test_keyword_model_failure_reports_without_touching_big(self):
        b, _ = backend({"tiny": RuntimeError("no tiny")})
        b._ensure_big()
        with self.assertRaises(RuntimeError) as cm:
            final(b, mode="keyword", lang_hint="en")
        self.assertIn("keyword model unavailable", str(cm.exception))
        self.assertEqual(final(b, lang_hint="en").transcript.ok, True)

    def test_detect_only_first_3s(self):
        b, _ = backend()
        final(b, pcm=T.silence(10.0))
        self.assertEqual(b.big.detect_audio_len, 3 * 16000)

    def test_single_language_pick(self):
        b, _ = backend()
        t = final(b).transcript
        self.assertEqual(t.lang, "en")
        self.assertAlmostEqual(t.lang_p, 0.9)
        self.assertEqual(len(b.big.calls), 1)

    def test_prev_lang_prior_in_decode(self):
        m = FakeModel("x", "cuda", "float16", detect=[("en", 0.55), ("ur", 0.0), ("hi", 0.45)])
        b, _ = backend({"large-v3-turbo": m}, dual_window=0.01)
        t = final(b, prev_lang="hi").transcript
        self.assertEqual(t.lang, "hi")

    def test_forced_lang_skips_detection(self):
        b, _ = backend()
        t = final(b, lang_hint="hi").transcript
        self.assertIsNone(b.big.detect_audio_len)
        self.assertEqual((t.lang, t.lang_p), ("hi", 1.0))

    def test_dual_decode_picks_higher_word_prob_and_reports_alt(self):
        m = FakeModel("x", "cuda", "float16", detect=[("en", 0.46), ("hi", 0.42), ("ur", 0.02)],
                      texts={"en": ("volume come car oh", 0.45), "hi": ("volume kam karo", 0.93)})
        b, _ = backend({"large-v3-turbo": m})
        o = final(b)
        self.assertEqual(len(m.calls), 2)
        self.assertEqual(m.calls[0]["language"], "en")
        self.assertEqual(m.calls[0]["initial_prompt"], W.HINGLISH_PROMPT)
        self.assertNotIn("initial_prompt", m.calls[1])
        self.assertEqual((o.transcript.lang, o.transcript.text), ("hi", "volume kam karo"))
        self.assertEqual(o.alt["lang"], "en")
        self.assertEqual(o.alt["text"], "volume come car oh")
        self.assertTrue(o.extra["dual"])
        self.assertAlmostEqual(o.transcript.lang_p, 0.42)

    def test_dual_prompt_echo_is_dropped(self):
        m = FakeModel("x", "cuda", "float16", detect=[("en", 0.46), ("hi", 0.42)],
                      texts={"en": ("Hinglish kholo browser volume kam karo", 0.99), "hi": ("chalo", 0.5)})
        b, _ = backend({"large-v3-turbo": m})
        o = final(b)
        self.assertEqual(o.transcript.text, "chalo")

    def test_partial_never_dual(self):
        m = FakeModel("x", "cuda", "float16", detect=[("en", 0.46), ("hi", 0.42)])
        b, _ = backend({"large-v3-turbo": m})
        o = final(b, mode="partial")
        self.assertEqual(len(m.calls), 1)
        self.assertNotIn("Hinglish", m.calls[0].get("initial_prompt") or "")   # the Nimbus name hint is fine
        self.assertTrue(o.transcript.partial)

    def test_dual_stops_between_passes_on_deadline(self):
        m = FakeModel("x", "cuda", "float16", detect=[("en", 0.46), ("hi", 0.42)])
        b, _ = backend({"large-v3-turbo": m})
        state = {"n": 0}

        def abort():
            state["n"] += 1
            return "deadline" if state["n"] > 2 else ""      # first pass (2 checks) completes, then expired
        o = b.decode(W.DecodeRequest(1, PCM, "final"), abort)
        self.assertEqual(len(m.calls), 1)
        self.assertTrue(o.transcript.ok)
        self.assertIsNone(o.alt)

    def test_settings_from_cfg_and_json(self):
        s = W.WorkerSettings.from_cfg(AsrCfg(model="small", device="cpu", beam=3))
        self.assertEqual((s.model, s.device, s.beam_final), ("small", "cpu", 3))
        s2 = W.WorkerSettings.from_json(s.to_json())
        self.assertEqual(s, s2)
        argv = W.build_argv(s, python="py")
        self.assertEqual(argv[:4], ["py", "-u", "-m", "voice.listening.asr_worker"])
        self.assertEqual(W.WorkerSettings.from_json(argv[-1]), s)


# ---------------------------------------------------------------- real child process
@unittest.skipIf(sys.platform == "win32", "signals and /proc are POSIX")
class ChildProcess(unittest.TestCase):
    def spawn(self, fake):
        s = W.WorkerSettings(fake=fake)
        p = subprocess.Popen(W.build_argv(s), cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL)
        self.addCleanup(self._reap, p)
        return p

    @staticmethod
    def _reap(p):
        if p.poll() is None:
            p.kill()
        p.wait(5)
        for f in (p.stdin, p.stdout):
            try:
                f.close()
            except OSError:
                pass

    @staticmethod
    def reply(p, timeout=20.0):
        box = []
        t = threading.Thread(target=lambda: box.append(W.read_frame(p.stdout)), daemon=True)
        t.start()
        t.join(timeout)
        if t.is_alive() or not box:
            raise AssertionError("worker did not answer")
        return None if box[0] is None else W.parse_reply(box[0][2])

    def test_ping_pong_and_decode(self):
        p = self.spawn({"script": ["hello nimbus"]})
        p.stdin.write(W.encode_request("ping", seq=1))
        p.stdin.flush()
        self.assertEqual(self.reply(p)["type"], "pong")
        p.stdin.write(W.encode_request("decode", 2, PCM, mode="final", lang_hint="en"))
        p.stdin.flush()
        r = self.reply(p)
        self.assertEqual((r["type"], r["text"]), ("result", "hello nimbus"))
        p.stdin.write(W.encode_request("quit"))
        p.stdin.flush()
        self.assertEqual(p.wait(10), 0)

    def test_stray_prints_do_not_corrupt_protocol(self):
        # stdout is claimed for frames: a first reply that parses proves nothing wrote to it
        p = self.spawn({"script": []})
        p.stdin.write(W.encode_request("warm"))
        p.stdin.flush()
        self.assertEqual(self.reply(p)["type"], "ready")

    def test_sigkill_mid_decode_leaves_no_zombie(self):
        p = self.spawn({"script": [{"text": "stuck", "hang": True}], "hang_max_s": 60})
        p.stdin.write(W.encode_request("decode", 1, PCM, mode="final"))
        p.stdin.flush()
        deadline = time.monotonic() + 10
        while True:                                   # wait until the decode is really running
            p.stdin.write(W.encode_request("ping"))
            p.stdin.flush()
            pong = self.reply(p)
            if pong["busy"] == [1]:
                break
            self.assertLess(time.monotonic(), deadline, "decode never started")
            time.sleep(0.05)
        pid = p.pid
        p.send_signal(signal.SIGKILL)
        self.assertEqual(p.wait(5), -signal.SIGKILL)
        self.assertIsNotNone(p.poll())
        self.assertFalse(os.path.exists(f"/proc/{pid}") and open(f"/proc/{pid}/stat").read().split(")")[-1].split()[0] == "Z")
        self.assertIsNone(self.reply(p, 5))            # parent sees clean EOF, not a hang

    def test_stdin_eof_exits_even_during_hung_decode(self):
        p = self.spawn({"script": [{"text": "stuck", "hang": True}], "hang_max_s": 60})
        p.stdin.write(W.encode_request("decode", 1, PCM, mode="final"))
        p.stdin.flush()
        time.sleep(0.3)
        p.stdin.close()
        self.assertEqual(p.wait(10), 0)

    def test_scripted_hard_crash(self):
        p = self.spawn({"script": [{"crash": True}]})
        p.stdin.write(W.encode_request("decode", 1, PCM, mode="final"))
        p.stdin.flush()
        self.assertEqual(p.wait(10), 13)
        self.assertIsNone(self.reply(p, 5))


if __name__ == "__main__":
    unittest.main()
