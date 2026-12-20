import os, sys, types, unittest, tempfile, queue
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "voice"))
import numpy as np
import win_mic as wa


class FakeStream:
    def __init__(self, **kw):
        self.kw = kw
        self.active = False

    def start(self):
        self.active = True

    def stop(self):
        self.active = False

    def close(self):
        pass


class FakeSD:
    def __init__(self, ok_rates=(16000,), rate=48000, ch=2):
        self.ok, self.rate, self.ch, self.opened = ok_rates, rate, ch, []

    def RawInputStream(self, **kw):
        if kw["samplerate"] not in self.ok:
            raise RuntimeError("Invalid sample rate")
        self.opened.append(kw)
        return FakeStream(**kw)

    def query_devices(self, device, kind):
        return {"default_samplerate": self.rate, "max_input_channels": self.ch}


class T(unittest.TestCase):
    def test_parse_device(self):
        self.assertIsNone(wa.parse_device(""))
        self.assertEqual(wa.parse_device("3"), 3)
        self.assertEqual(wa.parse_device("Headset"), "Headset")

    def test_resample_length(self):
        d = np.zeros(4800, np.int16).tobytes()
        self.assertEqual(len(wa.resample_s16(d, 48000)), 1600 * 2)
        self.assertEqual(wa.resample_s16(d, 16000), d)

    def test_downmix(self):
        d = np.array([100, 300, -50, 50], np.int16).tobytes()
        self.assertEqual(np.frombuffer(wa.downmix_s16(d, 2), np.int16).tolist(), [200, 0])

    def test_direct_open(self):
        sd = FakeSD()
        p = wa.SDProc(50, sd=sd)
        self.assertEqual(sd.opened[0]["samplerate"], 16000)
        p._cb(np.zeros(800, np.int16).tobytes(), 800, None, None)
        self.assertEqual(len(p.read(1600)), 1600)

    def test_fallback_native_rate(self):
        sd = FakeSD(ok_rates=(48000,))
        p = wa.SDProc(50, sd=sd)
        self.assertEqual((p.src_rate, p.channels), (48000, 2))
        p._cb(np.zeros(2400 * 2, np.int16).tobytes(), 2400, None, None)
        self.assertEqual(len(p.read(800 * 2)), 1600)

    def test_both_fail_raises(self):
        with self.assertRaises(RuntimeError):
            wa.SDProc(50, sd=FakeSD(ok_rates=()))

    def test_dead_stream_does_not_block(self):
        p = wa.SDProc(50, sd=FakeSD())
        p.stream.active = False
        self.assertEqual(p.read(1600), b"")
        self.assertTrue(p.dead)

    def test_queue_bounded(self):
        p = wa.SDProc(50, sd=FakeSD())
        for _ in range(wa.SDProc.MAX_QUEUE + 50):
            p._cb(b"\0\0" * 10, 10, None, None)
        self.assertLessEqual(p.q.qsize(), wa.SDProc.MAX_QUEUE)

    def test_cuda_dirs(self):
        with tempfile.TemporaryDirectory() as t:
            d = os.path.join(t, "Lib", "site-packages", "nvidia", "cublas", "bin")
            os.makedirs(d)
            self.assertEqual(wa.cuda_dll_dirs([t, ""], t), [d])

    def test_cuda_dirs_case_insensitive_dedupe(self):
        # Windows: Lib and lib are one folder; simulate with a case-folding normcase and both spellings present
        from unittest import mock
        with tempfile.TemporaryDirectory() as t:
            for top in ("Lib", "lib"):
                os.makedirs(os.path.join(t, top, "site-packages", "nvidia", "cudnn", "bin"), exist_ok=True)
            both = len(os.listdir(t)) == 2  # False on a case-insensitive filesystem (Windows/Wine): one folder
            with mock.patch.object(os.path, "normcase", lambda p: p.lower()):
                self.assertEqual(len(wa.cuda_dll_dirs([t], t)), 1)
            self.assertEqual(len(wa.cuda_dll_dirs([t], None)), 2 if both else 1)

    @staticmethod
    def _tone(freq, rate, secs=1.0, amp=12000):
        t = np.arange(int(rate * secs)) / rate
        return (amp * np.sin(2 * np.pi * freq * t)).astype(np.int16)

    @staticmethod
    def _rms(b):
        a = np.frombuffer(b, np.int16).astype(np.float64)
        return float(np.sqrt(np.mean(a[200:-200] ** 2)))

    def test_resample_no_aliasing(self):
        # 10 kHz at 48 kHz is above the 8 kHz Nyquist of 16 kHz: plain interpolation folds it down to 6 kHz at full volume
        loud = self._rms(wa.resample_s16(self._tone(1000, 48000).tobytes(), 48000))
        alias = self._rms(wa.resample_s16(self._tone(10000, 48000).tobytes(), 48000))
        self.assertGreater(loud, 6000)
        self.assertLess(alias, loud * 0.05)
        naive = np.interp(np.linspace(0, 47999, 16000), np.arange(48000), self._tone(10000, 48000)).astype(np.int16)
        self.assertGreater(self._rms(naive.tobytes()), loud * 0.5)  # confirms the test would catch the old behaviour

    def test_resample_streaming_matches_oneshot(self):
        # chunked output must be continuous: same total length, no per-chunk stretching, same signal
        raw = self._tone(440, 44100, 1.0).tobytes()
        whole = np.frombuffer(wa.resample_s16(raw, 44100), np.int16).astype(np.int32)
        r = wa.Resampler(44100)
        parts = [r.process(raw[i:i + 2205 * 2]) for i in range(0, len(raw), 2205 * 2)]
        chunked = np.frombuffer(b"".join(parts), np.int16).astype(np.int32)
        self.assertLessEqual(abs(len(chunked) - len(whole)), 2)
        n = min(len(chunked), len(whole))
        self.assertLess(np.abs(chunked[:n] - whole[:n]).max(), 50)
        self.assertAlmostEqual(len(chunked), 16000, delta=70)  # filter delay of a few samples only

    def test_resample_odd_chunk_sizes(self):
        r = wa.Resampler(48000)
        total = sum(len(r.process(self._tone(300, 48000, 0.01).tobytes()[:k])) for k in (1, 3, 481, 960, 2, 7) * 50)
        self.assertGreater(total, 0)

    def test_fallback_stream_uses_streaming_resampler(self):
        sd = FakeSD(ok_rates=(48000,), ch=1)
        p = wa.SDProc(50, sd=sd)
        for _ in range(20):
            p._cb(self._tone(300, 48000, 0.05).tobytes(), 2400, None, None)
        self.assertAlmostEqual(len(p.read(-1)) // 2, 16000, delta=40)  # 1 s in, 1 s out

    def test_pick_whisper_gpu_ok(self):
        class Ct:
            get_cuda_device_count = staticmethod(lambda: 1)
            get_supported_compute_types = staticmethod(lambda d: {"int8", "float16"})
        calls, logs = [], []

        class M:
            def transcribe(self, *a, **k):
                calls.append(a)
                return iter([[]]), None
        load = lambda n, d, c: (calls.append((n, d, c)) or M())
        m = wa.pick_whisper(Ct, load, np, {}, logs.append)
        self.assertEqual(calls[0], ("large-v3-turbo", "cuda", "float16"))
        self.assertEqual(len(calls), 2)  # load, then the self-test transcription
        self.assertEqual(logs, [])

    def test_pick_whisper_selftest_failure_falls_back_to_cpu(self):
        class Ct:
            get_cuda_device_count = staticmethod(lambda: 1)
            get_supported_compute_types = staticmethod(lambda d: {"int8"})
        loaded, logs = [], []

        class Bad:
            def transcribe(self, *a, **k):
                raise RuntimeError("cublas64_12.dll not found")
        def load(n, d, c):
            loaded.append((n, d, c))
            return Bad() if d == "cuda" else "cpu-model"
        m = wa.pick_whisper(Ct, load, np, {}, logs.append)
        self.assertEqual(m, "cpu-model")
        self.assertEqual(loaded, [("large-v3-turbo", "cuda", "int8"), ("small", "cpu", "int8")])
        self.assertIn("cublas64_12.dll", logs[0])

    def test_pick_whisper_no_gpu_and_env_override(self):
        class Ct:
            get_cuda_device_count = staticmethod(lambda: 0)
        loaded = []
        wa.pick_whisper(Ct, lambda n, d, c: loaded.append((n, d, c)), np, {"NIMBUS_WHISPER": "base"}, print)
        self.assertEqual(loaded, [("base", "cpu", "int8")])

    def test_stt_banner(self):
        g = wa.stt_banner("cuda", "large-v3-turbo", "float16", "NVIDIA GeForce RTX 3060 Laptop GPU")
        self.assertIn("GPU (NVIDIA GeForce RTX 3060 Laptop GPU, CUDA)", g)
        self.assertIn("large-v3-turbo", g)
        self.assertIn("float16", g)
        self.assertIn("CUDA device", wa.stt_banner("cuda", "m", "int8"))
        c = wa.stt_banner("cpu", "small", "int8")
        self.assertEqual(c, "Speech-to-text on CPU: model small, compute type int8")

    def test_gpu_name(self):
        ok = lambda *a, **k: types.SimpleNamespace(stdout="NVIDIA GeForce RTX 3060\n")
        self.assertEqual(wa.gpu_name(ok), "NVIDIA GeForce RTX 3060")
        def boom(*a, **k):
            raise FileNotFoundError("nvidia-smi")
        self.assertEqual(wa.gpu_name(boom), "")


if __name__ == "__main__":
    unittest.main()
