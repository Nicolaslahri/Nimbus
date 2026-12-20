import os
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

from drawing import gpu_ocr, resolve_ocr as ro
from drawing.geometry import ShotMap

FAKE_WORKER = textwrap.dedent('''
    import json, sys
    print(json.dumps({"ready": True, "gpu": True, "provider": "cuda"}), flush=True)
    for line in sys.stdin:
        req = json.loads(line)
        if req["path"] == "boom":
            sys.exit(3)
        print(json.dumps({"lines": [[[[10, 10], [110, 10], [110, 30], [10, 30]], "Save file", 0.97]], "ms": 5}), flush=True)
''')


class GpuOcrClient(unittest.TestCase):
    def fake_engine(self, body=FAKE_WORKER):
        d = tempfile.mkdtemp()
        w = os.path.join(d, "w.py")
        open(w, "w").write(body)
        e = gpu_ocr.GpuOcr(sys.executable)
        patch = mock.patch.object(gpu_ocr, "_HERE", d)
        patch.start()
        self.addCleanup(patch.stop)
        os.rename(w, os.path.join(d, "gpu_ocr_worker.py"))
        self.addCleanup(e.kill)
        return e

    def test_not_ready_returns_none_and_never_starts_a_process(self):
        e = gpu_ocr.GpuOcr(sys.executable)
        self.assertIsNone(e.read("x.png"))
        self.assertIsNone(e.p)

    def test_worker_round_trip(self):
        e = self.fake_engine()
        e.start(block=True)
        self.assertTrue(e.ready)
        self.assertEqual(e.provider, "cuda")
        lines = e.read("any.png")
        self.assertEqual(lines[0][1], "Save file")

    def test_worker_crash_falls_back_and_marks_failed(self):
        e = self.fake_engine()
        e.start(block=True)
        self.assertIsNone(e.read("boom"))
        self.assertFalse(e.ready)
        self.assertEqual(e.state, "failed")
        self.assertIsNone(e.read("again.png"))

    def test_cpu_only_worker_is_rejected(self):
        e = self.fake_engine(FAKE_WORKER.replace('"gpu": True', '"gpu": False'))
        e.start(block=True)
        self.assertEqual(e.state, "failed")
        self.assertIsNone(e.read("x.png"))

    def test_disabled_by_env(self):
        with mock.patch.dict(os.environ, {"NIMBUS_GPU_OCR": "0"}):
            self.assertFalse(gpu_ocr.warm())
            e = gpu_ocr.GpuOcr(sys.executable)
            e.start(block=True)
            self.assertFalse(e.ready)

    def test_ocr_python_env_override(self):
        d = tempfile.mkdtemp()
        os.makedirs(os.path.join(d, "bin"))
        exe = os.path.join(d, "bin", "python")
        open(exe, "w").close()
        with mock.patch.dict(os.environ, {"NIMBUS_OCR_VENV": d}):
            self.assertEqual(gpu_ocr.ocr_python(), exe if os.name != "nt" else None)


class Backends(unittest.TestCase):
    LINES = [[[[100, 50], [300, 50], [300, 90], [100, 90]], "Save file", 0.95]]

    def test_rapid_layout_scales_and_offsets_into_layout_points(self):
        shot = ShotMap.plain("DP-1", 1000, 200, 2560, 1440)
        words = ro.words_from_rapid_layout(self.LINES, shot, 2.0)    # grab is twice the layout size
        save = next(w for w in words if w.text == "Save")
        self.assertEqual((save.box.x, save.box.y), (1000 + 50.0, 200 + 25.0))
        self.assertEqual(save.box.screen, "DP-1")
        self.assertAlmostEqual(save.box.h, 20.0)

    def test_auto_backend_uses_gpu_when_ready(self):
        shot = ShotMap.plain("DP-1", 0, 0, 800, 600)
        eng = mock.Mock()
        eng.read.return_value = self.LINES
        with mock.patch.object(gpu_ocr, "engine", return_value=eng), \
                mock.patch.object(ro, "tesseract_backend", side_effect=AssertionError("tesseract must not run")):
            words = ro.auto_backend("x.png", shot)
        self.assertEqual([w.text for w in words], ["Save", "file"])

    def test_auto_backend_falls_back_to_tesseract(self):
        shot = ShotMap.plain("DP-1", 0, 0, 800, 600)
        eng = mock.Mock()
        eng.read.return_value = None
        with mock.patch.object(gpu_ocr, "engine", return_value=eng), \
                mock.patch.object(ro, "tesseract_backend", return_value=["T"]) as t:
            self.assertEqual(ro.auto_backend("x.png", shot), ["T"])
        t.assert_called_once()

    def test_gpu_error_is_never_raised(self):
        shot = ShotMap.plain("DP-1", 0, 0, 800, 600)
        with mock.patch.object(gpu_ocr, "engine", side_effect=RuntimeError("x")):
            self.assertIsNone(ro.gpu_words("x.png", shot))


class WhereIsFullRes(unittest.TestCase):
    def test_gpu_path_reads_the_full_grab_and_skips_the_model_screenshot(self):
        import where_is
        shot = ShotMap.plain("DP-1", 0, 0, 1000, 500)
        eng = mock.Mock(ready=True)
        eng.read.return_value = Backends.LINES
        shots = []
        f = where_is.ocr_finder(lambda: shots.append(1) or "", shot, full_fn=lambda: ("/x/screen.ppm", 2000))
        with mock.patch.object(gpu_ocr, "engine", return_value=eng):
            box = f("Save")
            again = f("file")
        self.assertEqual((box.x, box.y), (50.0, 25.0))     # grab is 2x the layout size
        self.assertIsNotNone(again)
        self.assertEqual(eng.read.call_count, 1)            # second look reuses the words (< 1 s)
        self.assertEqual(shots, [])

    def test_falls_back_to_the_model_screenshot_when_gpu_is_not_ready(self):
        import where_is
        shot = ShotMap.plain("DP-1", 0, 0, 1000, 500)
        eng = mock.Mock(ready=False)
        eng.read.return_value = None
        words = [ro.Word("Save", ro.Box(5, 5, 20, 10, "DP-1", "ocr"), 0.9)]
        f = where_is.ocr_finder(lambda: "AAAA", shot, full_fn=lambda: self.fail("no grab when GPU is down"))
        with mock.patch.object(gpu_ocr, "engine", return_value=eng), \
                mock.patch.object(ro, "tesseract_backend", return_value=words):
            self.assertIsNotNone(f("Save"))


if __name__ == "__main__":
    unittest.main()
