import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402
"""Round 17, Windows status pages: Hotkeys list on the Windows backend, System > Connections / Updates data, the
microphone that never reached ready, and the Windows accent contrast."""
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent


class FakeUser32:
    def __init__(self, taken=()):
        self.taken, self.registered = set(taken), []

    def RegisterHotKey(self, hwnd, hid, mods, vk):
        if (mods & ~0x4000, vk) in self.taken:
            return False
        self.registered.append((hid, mods, vk))
        return True

    def UnregisterHotKey(self, hwnd, hid):
        return True


class HotkeysOnWindows(unittest.TestCase):
    def setUp(self):
        import hotkeys
        self.hk = hotkeys
        self.dir = tempfile.mkdtemp()

    def test_windows_state_lists_every_action_and_is_supported(self):
        be = self.hk.WindowsBackend(FakeUser32())
        st = self.hk.state(self.hk.load(self.dir, "windows"), be, "windows")
        self.assertTrue(st["supported"])
        self.assertEqual(st["backend"], "windows")
        self.assertEqual([a["id"] for a in st["actions"]], self.hk.ACTION_IDS)
        by = {a["id"]: a for a in st["actions"]}
        self.assertEqual(by["toggle"]["chord"], "Ctrl+Space")
        self.assertEqual(by["talk"]["chord"], "Ctrl+Alt+Space")
        self.assertEqual(by["toggle"]["command"], "")   # a bound key needs no command to copy

    def test_set_then_reset_like_the_page_does(self):
        be = self.hk.WindowsBackend(FakeUser32())
        st = self.hk.set_binding("talk", "Ctrl+Alt+J", be, cdir=self.dir, plat="windows")
        self.assertEqual(st["error"], "")
        self.assertEqual({a["id"]: a["chord"] for a in st["actions"]}["talk"], "Ctrl+Alt+J")
        self.assertEqual(self.hk.load(self.dir, "windows")["talk"], "Ctrl+Alt+J")
        # Reset sends the action's own default as the chord (SettingsAppBody resetHotkey)
        dflt = {a["id"]: a for a in st["actions"]}["talk"]["default"]
        st = self.hk.set_binding("talk", dflt, be, cdir=self.dir, plat="windows")
        self.assertEqual(self.hk.load(self.dir, "windows")["talk"], "Ctrl+Alt+Space")
        self.assertEqual(json.load(open(self.hk.store_path(self.dir)))["bindings"], {})

    def test_backend_registers_what_the_bar_loads(self):
        u = FakeUser32()
        be = self.hk.WindowsBackend(u)
        r = be.apply(self.hk.load(self.dir, "windows"))
        self.assertTrue(r["ok"])
        self.assertEqual(set(be.ids.values()), {a for a in self.hk.ACTION_IDS if self.hk.defaults("windows")[a]})

    def test_a_taken_chord_is_reported_by_apply(self):
        u = FakeUser32(taken=[(0x2, 0x20)])   # Ctrl+Space belongs to another program
        be = self.hk.WindowsBackend(u)
        r = be.apply(self.hk.load(self.dir, "windows"))
        self.assertEqual(r["failed"], ["toggle"])

    def test_hosts_ask_the_daemon_for_the_list(self):
        body = (ROOT / "shell" / "SettingsAppBody.qml").read_text(encoding="utf-8")
        i = body.index('id === "hotkeys"')
        self.assertIn('ui.toClient({ cmd: "hotkeys" })', body[i:i + 1800])   # nothing else asked on Windows
        self.assertIn("p.loading", body[i:i + 1800])
        bar = (ROOT / "windows" / "bar.qml").read_text(encoding="utf-8")
        self.assertIn('toClient({ cmd: "hotkeys" })', bar[bar.index('o.ev === "ready"'):][:400])

    def test_daemon_answers_with_the_windows_backend_on_windows(self):
        with mock.patch.object(self.hk, "WIN", True), mock.patch.object(self.hk, "MAC", False):
            self.assertEqual(self.hk.platform(), "windows")
            be = self.hk.make_backend()
        self.assertEqual(be.name, "windows")
        self.assertTrue(be.supported)


class UpdaterStatus(unittest.TestCase):
    def setUp(self):
        import updater
        self.up = updater
        self.tmp = Path(tempfile.mkdtemp())
        self.sha1, self.sha2 = "a" * 40, "b" * 40
        self.patches = [mock.patch.object(updater, "ROOT", self.tmp), mock.patch.object(updater, "STATE", self.tmp / ".update"),
                        mock.patch.object(updater, "VERSION_FILE", self.tmp / ".version"),
                        mock.patch.object(updater, "BRANCH_FILE", self.tmp / ".branch")]
        for p in self.patches:
            p.start()
        updater.CHECKED.clear()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def test_status_shows_the_installed_version_and_branch(self):
        (self.tmp / ".version").write_text(self.sha1)
        (self.tmp / ".branch").write_text("integ/final")
        st = self.up.status({})
        self.assertEqual((st["current"], st["branch"], st["mode"]), ("a" * 7, "integ/final", "copy"))
        self.assertFalse(st["canRollback"])
        self.assertEqual(st["checkedAt"], 0)

    def test_placeholder_stamp_is_shown_not_hidden(self):
        (self.tmp / ".version").write_text("branch-main")
        self.assertEqual(self.up.status({})["current"], "branch-main")

    def test_check_finds_a_descendant(self):
        (self.tmp / ".version").write_text(self.sha1)
        with mock.patch.object(self.up, "latest", return_value=self.sha2), mock.patch.object(self.up, "descends", return_value=True):
            st = self.up.check({})
        self.assertEqual(st["available"], "b" * 7)
        self.assertTrue(st["checkOk"])
        self.assertGreater(st["checkedAt"], 0)

    def test_check_up_to_date_and_not_ahead(self):
        (self.tmp / ".version").write_text(self.sha1)
        with mock.patch.object(self.up, "latest", return_value=self.sha1):
            self.assertEqual(self.up.check({})["available"], "")
        with mock.patch.object(self.up, "latest", return_value=self.sha2), mock.patch.object(self.up, "descends", return_value=False):
            st = self.up.check({})
        self.assertEqual(st["available"], "")
        self.assertIn("not ahead", st["message"])

    def test_check_offline_is_a_failed_check_not_unknown(self):
        (self.tmp / ".version").write_text(self.sha1)
        with mock.patch.object(self.up, "latest", side_effect=self.up.UpdateError("GitHub did not answer")):
            st = self.up.check({})
        self.assertIs(st["checkOk"], False)
        self.assertEqual(st["current"], "a" * 7)
        self.assertIn("did not answer", st["message"])

    def test_rollback_flag_follows_the_backup(self):
        (self.tmp / ".version").write_text(self.sha1)
        (self.tmp / ".update" / "last").mkdir(parents=True)
        (self.tmp / ".update" / "last" / "meta.json").write_text(json.dumps({"from": self.sha2}))
        self.assertTrue(self.up.status({})["canRollback"])


class DaemonUpdateCommand(unittest.TestCase):
    def test_status_op_emits_update_status(self):
        import nimbusd
        out = []
        fake = mock.Mock()
        fake.cfg = {}
        fake._update_pending = False
        with mock.patch.object(nimbusd, "emit", lambda ev, d: out.append((ev, d))), \
                mock.patch("updater.status", return_value={"current": "abc1234", "branch": "main", "mode": "copy"}):
            nimbusd.Daemon._update_cmd(fake, {"cmd": "update", "op": "status"})
        self.assertEqual(out, [("update_status", {"current": "abc1234", "branch": "main", "mode": "copy"})])

    def test_check_op_says_checking_first(self):
        import nimbusd
        out = []
        fake = mock.Mock()
        fake.cfg = {}
        fake._update_pending = False
        with mock.patch.object(nimbusd, "emit", lambda ev, d: out.append((ev, d))), \
                mock.patch("updater.status", return_value={"current": "abc1234"}), \
                mock.patch("updater.check", return_value={"current": "abc1234", "available": "def5678"}):
            nimbusd.Daemon._update_cmd(fake, {"cmd": "update", "op": "check"})
        self.assertEqual([e[1].get("busy") for e in out], ["checking", None])
        self.assertEqual(out[-1][1]["available"], "def5678")


class SystemPageWiring(unittest.TestCase):
    def test_system_page_gets_bridge_and_updates(self):
        body = (ROOT / "shell" / "SettingsAppBody.qml").read_text(encoding="utf-8")
        i = body.index('id === "system"')
        seg = body[i:i + 3600]
        for needle in ("p.bridge = ", "p.update = ", "p.updateBusy = ", "p.updateOp.connect", 'cmd: "update", op: "status"'):
            self.assertIn(needle, seg)
        self.assertIn('state: "connected"', body)
        for host in ("windows/bar.qml", "shell/shell.qml"):
            src = (ROOT / host).read_text(encoding="utf-8")
            self.assertIn('o.ev === "update_status"', src)
            self.assertIn("property var updateStatus", src)


class MicrophoneBoot(unittest.TestCase):
    def test_slow_source_gets_a_first_frame_window(self):
        from voice.listening import core as C, testing as T
        from voice.listening.capture import Capture
        import test_listening_capture as TC

        class Slow(TC.QSource):
            first_frame_s = 15.0

        for src, expect_stall in ((TC.QSource(), 1), (Slow(), 0)):
            cfg = C.Config()
            ctx = T.make_ctx(cfg)
            cap = Capture(ctx, source_factory=TC.Factory(src, TC.QSource()))
            cap.start(ctx)
            try:
                time.sleep(0.15)
                ctx.clock.advance(4.0)       # > 3 x stall_s, no frame yet
                time.sleep(0.3)
                self.assertEqual(cap.counters["stall"], expect_stall, type(src).__name__)
            finally:
                cap.stop()

    def test_windows_source_declares_the_window(self):
        from voice.listening import capture_win
        self.assertGreaterEqual(capture_win.SoundDeviceSource.first_frame_s, 10.0)
        self.assertGreaterEqual(capture_win.OPEN_BOUND_S, 10.0)

    def test_open_falls_back_to_the_default_input(self):
        from voice.listening import capture_win as CW

        class Sd:
            def __init__(self):
                self.calls = []

            def query_hostapis(self):
                return [{"name": "Windows WASAPI", "default_input_device": 7}]

            def query_devices(self, dev=None, kind=None):
                return {"name": "Mic", "index": 7}

            class WasapiSettings:
                def __init__(self, **kw):
                    pass

            def RawInputStream(self, **kw):
                self.calls.append(kw.get("device"))
                if kw.get("device") is not None:
                    raise OSError("Invalid sample rate [PaErrorCode -9997]")
                return object()

        sd = Sd()
        src = CW.SoundDeviceSource(None, sd=sd, poller=False)
        self.assertIsNotNone(src._make_stream())
        self.assertEqual(sd.calls, [7, 7, None])

    def test_boot_gives_up_waiting_for_a_dead_mic_after_the_wait(self):
        import voice.listening.pipeline as P
        self.assertLessEqual(P.MIC_WAIT_S, 30.0)

    def test_stale_status_of_a_dead_voice_process_is_ignored_on_windows(self):
        from nimbus_onboarding import cmd_mic
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "nimbus-voice-status.json"
            f.write_text(json.dumps({"phase": "loading", "pid": 4242}))
            with mock.patch.object(cmd_mic, "_status_path", return_value=str(f)), mock.patch.object(cmd_mic, "_win_pid_alive", return_value=False), \
                    mock.patch.object(cmd_mic, "WIN", True):
                self.assertEqual(cmd_mic._read_voice_status(), {})
            with mock.patch.object(cmd_mic, "_status_path", return_value=str(f)), mock.patch.object(cmd_mic, "_win_pid_alive", return_value=True), \
                    mock.patch.object(cmd_mic, "WIN", True):
                self.assertEqual(cmd_mic._read_voice_status()["phase"], "loading")


class AccentContrast(unittest.TestCase):
    def test_default_accents_pass_and_os_accent_is_lifted(self):
        theme = (ROOT / "shell" / "ui" / "Theme.qml").read_text(encoding="utf-8")
        self.assertIn("return ensure(accentOS, surfaceBase, 3.2)", theme)
        self.assertIn("if (accentCustom.a > 0) return accentCustom\n", theme)   # a chosen swatch is untouched

        def lum(h):
            h = h.lstrip("#")
            c = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
            c = [v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in c]
            return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]

        def ratio(a, b):
            la, lb = lum(a), lum(b)
            return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)
        self.assertGreater(ratio("#83e4fa", "#1b1d28"), 3.0)    # dark default on dark cards
        self.assertGreater(ratio("#00677f", "#ffffff"), 3.0)    # light default on light cards
        self.assertLess(ratio("#005a9e", "#1b1d28"), 3.0)       # a deep Windows accent: what the laptop measured


if __name__ == "__main__":
    unittest.main()
