"""winfix-r2:sys-com regressions: GPU/CPU users speed + caching, nvidia-smi flags/decoding, clipboard handle safety,
cover-art temp files, COM release order. Windows is mocked."""
import gc
import os
import sys
import tempfile
import types
import unittest
import weakref
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import win_sysinfo as w
import winsys


def reset_sysinfo():
    w._cache.clear()
    w._SMI_NA_UNTIL = 0.0


class SysInfo(unittest.TestCase):
    def setUp(self):
        reset_sysinfo()

    def test_decode_never_raises(self):
        self.assertEqual(w.decode_out(b"caf\xe9 \xff"), "caf\ufffd \ufffd")
        self.assertEqual(w.decode_out(None), "")

    def test_smi_bytes_decoded_no_text_mode_and_no_window(self):
        smi = mock.Mock(stdout=b"9, C:\\g\\game.exe, 512\n")
        with mock.patch.dict(sys.modules, {"psutil": None}), mock.patch.object(w.shutil, "which", return_value="nvidia-smi"), \
                mock.patch.object(w.subprocess, "run", return_value=smi) as run:
            self.assertEqual(w.gpu_users(), [("game", "512 MB")])
        self.assertNotIn("text", run.call_args.kwargs)
        self.assertEqual(run.call_args.kwargs["creationflags"], w.NO_WINDOW)

    def test_na_memory_skips_smi_next_time_and_uses_pdh(self):
        smi = mock.Mock(stdout=b"9, C:\\g\\game.exe, [N/A]\n")
        with mock.patch.dict(sys.modules, {"psutil": None}), mock.patch.object(w.shutil, "which", return_value="nvidia-smi"), \
                mock.patch.object(w.subprocess, "run", return_value=smi) as run, \
                mock.patch.object(w, "pdh_gpu_memory", return_value={9: 2048}) as pdh:
            self.assertEqual(w.gpu_users(), [("process 9", "2.0 GB")])
            w._cache.clear()
            w.gpu_users()
        self.assertEqual(run.call_count, 0)  # winfix-r4:models-sys: PDH answers first, nvidia-smi never starts
        self.assertEqual(pdh.call_count, 2)

    def test_pdh_replaces_powershell(self):
        fake = mock.Mock()
        with mock.patch.dict(sys.modules, {"psutil": None, "winsys": fake}), mock.patch.object(w.shutil, "which", return_value=None), \
                mock.patch.object(w, "pdh_gpu_memory", return_value={5: 300}):
            self.assertEqual(w.gpu_users(), [("process 5", "300 MB")])
        fake.ps.assert_not_called()

    def test_powershell_only_when_pdh_missing(self):
        fake = mock.Mock(ps=mock.Mock(return_value=mock.Mock(stdout="5,314572800\n")))
        with mock.patch.dict(sys.modules, {"psutil": None, "winsys": fake}), mock.patch.object(w.shutil, "which", return_value=None), \
                mock.patch.object(w, "pdh_gpu_memory", return_value=None):
            self.assertEqual(w.gpu_users(), [("process 5", "300 MB")])

    def test_pdh_is_none_off_windows(self):
        with mock.patch.object(sys, "platform", "linux"):  # winfix-r3:tests also true when the suite runs on Windows
            self.assertIsNone(w.pdh_gpu_memory())

    def test_results_cached_briefly(self):
        with mock.patch.object(w, "_gpu_users_raw", return_value={"a": 5}) as raw:
            w.gpu_users(); w.gpu_users()
        self.assertEqual(raw.call_count, 1)

    def _fake_psutil(self):
        T = lambda u, s=0.0: types.SimpleNamespace(user=u, system=s)
        seq = {"n": 0}

        def it(attrs):
            seq["n"] += 1
            k = seq["n"]
            rows = [(1, "chrome.exe", 100 * 2**20, T(1.0 + (0.5 if k > 1 else 0))),
                    (2, "chrome.exe", 50 * 2**20, T(1.0)),
                    (3, "System Idle Process", 0, T(99.0 * k)), (4, "code.exe", 2**30, T(2.0))]
            return [types.SimpleNamespace(pid=pid, info={"name": n, "memory_info": types.SimpleNamespace(rss=r), "cpu_times": t})
                    for pid, n, r, t in rows]
        return types.SimpleNamespace(process_iter=it, cpu_count=lambda: 4)

    def test_ram_users_grouped_single_pass(self):
        with mock.patch.dict(sys.modules, {"psutil": self._fake_psutil()}), \
                mock.patch("win_ntquery.snapshot", return_value=None):  # winfix-r3:sysinfo: force the psutil fallback
            got = w.cpu_ram_users("ram", 2)
        self.assertEqual(got, [("code", "1.0 GB"), ("chrome", "150 MB")])

    def test_cpu_users_uses_cpu_time_delta_and_is_fast(self):
        import time
        t = time.monotonic()
        with mock.patch.dict(sys.modules, {"psutil": self._fake_psutil()}), \
                mock.patch("win_ntquery.snapshot", return_value=None):  # winfix-r3:sysinfo: force the psutil fallback
            got = w.cpu_ram_users("cpu", 3)
        self.assertEqual([k for k, _ in got], ["chrome"])  # idle process ignored, code did not move
        self.assertLess(time.monotonic() - t, 0.5)

    def test_voice_gpu_name_flags(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "voice"))
        from voice import win_mic
        seen = {}

        def run(cmd, **kw):
            seen.update(kw)
            return types.SimpleNamespace(stdout="NVIDIA GeForce RTX 3060 \u00ae\n".encode("utf-8"))
        self.assertEqual(win_mic.gpu_name(run), "NVIDIA GeForce RTX 3060 \u00ae")
        self.assertNotIn("text", seen)
        self.assertIn("creationflags", seen)


class FakeApi:
    """user32/kernel32 stand-ins that record what happened to the memory handle."""
    def __init__(self, open_ok=True, lock_ok=True, set_ok=True):
        self.log, self.open_ok, self.lock_ok, self.set_ok = [], open_ok, lock_ok, set_ok
        buf = (ctypes_buf := __import__("ctypes").create_string_buffer(64))
        self.buf = buf
        k = types.SimpleNamespace(
            GlobalAlloc=lambda f, n: self.log.append("alloc") or 7,
            GlobalLock=lambda h: (self.log.append("lock") or __import__("ctypes").addressof(self.buf)) if self.lock_ok else 0,
            GlobalUnlock=lambda h: self.log.append("unlock"),
            GlobalFree=lambda h: self.log.append("free"))
        u = types.SimpleNamespace(
            OpenClipboard=lambda h: self.open_ok, CloseClipboard=lambda: self.log.append("close"),
            EmptyClipboard=lambda: self.log.append("empty"), SetClipboardData=lambda f, h: 1 if self.set_ok else 0)
        self.k, self.u = k, u


class Clipboard(unittest.TestCase):
    def go(self, **kw):
        fa = FakeApi(**kw)
        with mock.patch.object(winsys, "api", return_value=fa), mock.patch.object(winsys.time, "sleep"):
            try:
                winsys._clip_put(13, b"hi\0")
                err = None
            except RuntimeError as e:
                err = str(e)
        return fa.log, err

    def test_ok_hands_block_to_clipboard(self):
        log, err = self.go()
        self.assertIsNone(err)
        self.assertNotIn("free", log)
        self.assertEqual(log[-1], "close")

    def test_busy_clipboard_allocates_nothing(self):
        log, err = self.go(open_ok=False)
        self.assertIn("busy", err)
        self.assertNotIn("alloc", log)

    def test_lock_failure_frees_handle_and_closes(self):
        log, err = self.go(lock_ok=False)
        self.assertIn("lock", err)
        self.assertIn("free", log)
        self.assertEqual(log[-1], "close")

    def test_set_failure_frees_handle(self):
        log, err = self.go(set_ok=False)
        self.assertIn("free", log)

    def test_borrow_restores_previous_text(self):
        sets = []
        with mock.patch.object(winsys, "clipboard_get", return_value="mine"), \
                mock.patch.object(winsys, "clipboard_set", side_effect=sets.append):
            with winsys.clipboard_borrow("हिन्दी"):
                self.assertEqual(sets, ["हिन्दी"])
        self.assertEqual(sets, ["हिन्दी", "mine"])

    def test_borrow_restores_even_when_paste_fails(self):
        sets = []
        with mock.patch.object(winsys, "clipboard_get", return_value="mine"), \
                mock.patch.object(winsys, "clipboard_set", side_effect=sets.append):
            with self.assertRaises(ValueError):
                with winsys.clipboard_borrow("x"):
                    raise ValueError
        self.assertEqual(sets[-1], "mine")


class Art(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.p = [mock.patch.object(tempfile, "gettempdir", return_value=self.tmp), mock.patch.object(winsys, "_art_swept", True)]
        for p in self.p:
            p.start()
        winsys._thumbs.clear()

    def tearDown(self):
        for p in self.p:
            p.stop()
        winsys._thumbs.clear()

    def test_names_are_stable_sha1(self):
        a = winsys._art_path("x|y|z")
        self.assertEqual(a, winsys._art_path("x|y|z"))
        self.assertRegex(os.path.basename(a), r"^nimbus-art-[0-9a-f]{16}\.img$")
        self.assertNotEqual(a, winsys._art_path("x|y|q"))

    async def test_failure_retried_after_ttl_not_forever(self):
        info = types.SimpleNamespace(thumbnail=None)
        self.assertEqual(await winsys._thumb_file(info, "k"), "")
        calls = []

        class Ref:
            async def open_read_async(s):
                calls.append(1)
                raise OSError
        info.thumbnail = Ref()
        self.assertEqual(await winsys._thumb_file(info, "k"), "")  # inside the TTL: not retried
        self.assertEqual(calls, [])
        url, t = winsys._thumbs["k"]
        winsys._thumbs["k"] = (url, t - winsys._ART_FAIL_TTL - 1)
        wr = types.SimpleNamespace(Buffer=mock.Mock(), InputStreamOptions=types.SimpleNamespace(READ_AHEAD=0))
        mods = {"winrt": types.ModuleType("winrt"), "winrt.windows": types.ModuleType("w"),
                "winrt.windows.storage": types.ModuleType("s"), "winrt.windows.storage.streams": wr}
        with mock.patch.dict(sys.modules, mods):
            await winsys._thumb_file(info, "k")
        self.assertEqual(calls, [1])

    def test_eviction_deletes_files(self):
        paths = []
        for i in range(41):
            f = os.path.join(self.tmp, f"nimbus-art-{i}.img")
            open(f, "w").close()
            paths.append(f)
            winsys._thumbs[f"k{i}"] = ("file:///" + f, 0)
        winsys._thumbs["k41"] = ("", 0)
        while len(winsys._thumbs) > 40:
            winsys._art_remove(winsys._thumbs.pop(next(iter(winsys._thumbs)))[0])
        self.assertFalse(os.path.exists(paths[0]))
        self.assertFalse(os.path.exists(paths[1]))
        self.assertTrue(os.path.exists(paths[5]))


class Com(unittest.TestCase):
    def test_com_initialised_once_per_thread(self):
        ct = types.SimpleNamespace(CoInitialize=mock.Mock())
        winsys._com_local.__dict__.clear()
        with mock.patch.dict(sys.modules, {"comtypes": ct}):
            winsys._com(); winsys._com()
        self.assertEqual(ct.CoInitialize.call_count, 1)
        winsys._com_local.__dict__.clear()

    def test_endpoint_objects_released_even_when_call_raises(self):
        refs = []

        class P:
            def __init__(s, n): s.n = n; refs.append(weakref.ref(s))
            def GetDefaultAudioEndpoint(s, f, r): return P("dev")
            def Activate(s, *a): return P("iface")
            def GetMute(s): raise OSError("boom")
        cm = types.SimpleNamespace(CLSCTX_ALL=1, CoCreateInstance=lambda *a: P("enum"))
        pw = types.SimpleNamespace(IAudioEndpointVolume=types.SimpleNamespace(_iid_=0), IMMDeviceEnumerator=0)
        pc = types.SimpleNamespace(CLSID_MMDeviceEnumerator=0)
        ctypes_cast = types.SimpleNamespace(POINTER=lambda t: t, cast=lambda o, t: o)
        winsys._com_local.ready = True
        mods = {"comtypes": cm, "pycaw": types.ModuleType("pycaw"), "pycaw.constants": pc, "pycaw.pycaw": pw}
        with mock.patch.dict(sys.modules, mods), mock.patch("ctypes.cast", ctypes_cast.cast), mock.patch("ctypes.POINTER", ctypes_cast.POINTER):
            with self.assertRaises(OSError):
                winsys.volume_mute()
        gc.disable()
        try:
            self.assertTrue(refs and all(r() is None for r in refs), "COM stand-ins were still alive after the call")
        finally:
            gc.enable()
        winsys._com_local.__dict__.clear()


if __name__ == "__main__":
    unittest.main()
