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
