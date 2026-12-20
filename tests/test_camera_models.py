import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))),) if _p not in _sys.path]  # noqa: E402,E702
import hashlib
import io
import re
import tempfile
import unittest
import urllib.error
from unittest import mock

from camera import deps, models, settings_api
from camera import features as feat

PAYLOAD = b"x" * 200000 + b"model"


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class Models(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = mock.patch.dict(_os.environ, {"APPDATA": tmp.name, "XDG_CONFIG_HOME": tmp.name})
        env.start()
        self.addCleanup(env.stop)
        self.name = "gesture_recognizer.task"
        entry = ("gesture_recognizer/gesture_recognizer/float16/1/gesture_recognizer.task", len(PAYLOAD),
                 hashlib.sha256(PAYLOAD).hexdigest(), "gestures")
        p = mock.patch.dict(models.MODELS, {self.name: entry})
        p.start()
        self.addCleanup(p.stop)
        self.urls = []

    def opener(self, data=PAYLOAD):
        def op(u):
            self.urls.append(u)
            return _Resp(data)
        return op

    def leftovers(self):
        return [f for f in _os.listdir(models.models_dir())] if _os.path.isdir(models.models_dir()) else []

    def test_pinned_table_is_official_and_covers_every_model_the_code_reads(self):
        real = dict(mock.patch.dict(models.MODELS).in_dict)  # unpatched copy is the patched one here; check URLs only
        for n in real:
            self.assertTrue(models.url(n).startswith("https://storage.googleapis.com/mediapipe-models/"), n)
        for n, (_rel, size, sha, _use) in real.items():
            self.assertRegex(sha, r"^[0-9a-f]{64}$")
            self.assertGreater(size, 1000)
        from camera.features import gesture_keys
        self.assertIn(gesture_keys.MODEL_FILE, real)
        for kind in ("hand_landmarker", "face_landmarker", "pose_landmarker"):
            self.assertIn(kind + ".task", real)
        self.assertIn("face_detector.tflite", real)
        src = open(_os.path.join(_os.path.dirname(models.__file__), "reframe_track.py"), encoding="utf-8").read()
        self.assertEqual(set(re.findall(r'"([a-z_]+\.tflite)"', src)) - set(real), set())

    def test_download_writes_atomically_and_checks(self):
        self.assertEqual(models.missing([self.name]), [self.name])
        seen = []
        path = models.download(self.name, opener=self.opener(), progress=lambda n, g, s: seen.append(g))
        self.assertEqual(open(path, "rb").read(), PAYLOAD)
        self.assertEqual(self.leftovers(), [self.name])             # no .part left behind
        self.assertTrue(models.have(self.name) and models.verify(self.name))
        self.assertEqual(seen[-1], len(PAYLOAD))
        self.assertEqual(self.urls, [models.url(self.name)])
        models.download(self.name, opener=self.opener())             # already there: no second download
        self.assertEqual(len(self.urls), 1)

    def test_wrong_checksum_is_not_saved(self):
        bad = bytearray(PAYLOAD); bad[5] ^= 1
        with self.assertRaisesRegex(models.ModelError, "SHA-256"):
            models.download(self.name, opener=self.opener(bytes(bad)))
        self.assertEqual(self.leftovers(), [])

    def test_truncated_and_oversize_are_not_saved(self):
        with self.assertRaisesRegex(models.ModelError, "incompletely"):
            models.download(self.name, opener=self.opener(PAYLOAD[:1000]))
        with self.assertRaisesRegex(models.ModelError, "larger than expected"):
            models.download(self.name, opener=self.opener(PAYLOAD + b"more"))
        self.assertEqual(self.leftovers(), [])

    def test_offline_gives_a_clear_error_and_leaves_nothing(self):
        def boom(u):
            raise urllib.error.URLError("no route")
        with self.assertRaisesRegex(models.ModelError, "Could not reach storage.googleapis.com.*internet connection"):
            models.download(self.name, opener=boom)
        self.assertEqual(self.leftovers(), [])
        err = models.fetch_missing([self.name], opener=boom)
        self.assertIn("Could not reach", err)
        self.assertEqual(models.fetch_missing([self.name], opener=self.opener()), "")

    def test_unwritable_folder_is_a_clear_error(self):
        with mock.patch.object(models.os, "makedirs", side_effect=PermissionError(13, "Permission denied")):
            with self.assertRaisesRegex(models.ModelError, "Could not save"):
                models.download(self.name, opener=self.opener())

    def test_cli_check_and_fetch(self):
        self.assertEqual(models.main(["--check", self.name]), 1)
        with mock.patch("urllib.request.urlopen", lambda *a, **k: _Resp(PAYLOAD)):
            self.assertEqual(models.main([self.name]), 0)
        self.assertEqual(models.main(["--check", self.name]), 0)


class DepsAndPage(unittest.TestCase):
    def setUp(self):
        deps._st.update(installing=False, error="")
        self.addCleanup(deps._st.update, installing=False, error="")
        for name, fn in (("have", lambda m: True), ("camera_count", lambda: 1)):
            p = mock.patch.object(deps, name, fn); p.start(); self.addCleanup(p.stop)
        p = mock.patch.object(feat, "discover", return_value=[]); p.start(); self.addCleanup(p.stop)

    def test_state_reports_missing_models_and_download_op_runs_in_background(self):
        with mock.patch.object(models, "missing", lambda names=None: ["gesture_recognizer.task"]):
            st = settings_api.state()
            self.assertEqual(st["deps"]["models_missing"], ["gesture_recognizer.task"])
            self.assertIn("Download model", st["deps"]["models_hint"])
            with mock.patch.object(deps.threading, "Thread") as T:
                st = settings_api.handle({"op": "download_models"})
            self.assertEqual(st["error"], "")
            self.assertTrue(st["deps"]["installing"])
            with mock.patch.object(models, "fetch_missing", return_value="offline sentence"):
                T.call_args.kwargs["target"]()
        st = settings_api.state()
        self.assertFalse(st["deps"]["installing"])
        self.assertEqual(st["deps"]["error"], "offline sentence")

    def test_nothing_to_download(self):
        with mock.patch.object(models, "missing", lambda names=None: []):
            self.assertIn("already downloaded", deps.download_models())

    def test_install_deps_fetches_models_too_and_runs_when_only_models_are_missing(self):
        with mock.patch.object(models, "missing", lambda names=None: ["gesture_recognizer.task"]), \
                mock.patch.object(deps.threading, "Thread") as T, \
                mock.patch.object(models, "fetch_missing", return_value="") as fm:
            self.assertEqual(deps.install(), "")                   # packages present, models missing: still installs
            T.call_args.kwargs["target"]()
        fm.assert_called_once()
        self.assertEqual(deps.info()["error"], "")

    def test_a_failed_model_download_is_the_install_error(self):
        with mock.patch.object(models, "missing", lambda names=None: ["x"]), mock.patch.object(deps.threading, "Thread") as T, \
                mock.patch.object(models, "fetch_missing", return_value="Could not reach storage.googleapis.com"):
            deps.install()
            T.call_args.kwargs["target"]()
        self.assertIn("Could not reach", deps.info()["error"])

    def test_error_messages_point_at_the_button_not_at_a_manual_download(self):
        from camera.features import gesture_keys
        self.assertNotIn("does not download it for you", open(gesture_keys.__file__, encoding="utf-8").read())
        with tempfile.TemporaryDirectory() as t, mock.patch.dict(_os.environ, {"APPDATA": t, "XDG_CONFIG_HOME": t}):
            fake = mock.MagicMock()
            with mock.patch.dict(_sys.modules, {"mediapipe": fake, "mediapipe.tasks": fake, "mediapipe.tasks.python": fake,
                                                "mediapipe.tasks.python.vision": fake}):
                with self.assertRaisesRegex(Exception, "Download model"):
                    gesture_keys.MediaPipeRecognizer()


if __name__ == "__main__":
    unittest.main()
