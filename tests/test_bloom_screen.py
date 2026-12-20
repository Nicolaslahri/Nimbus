"""The Screen and System beats of the bloom in the real shell/shell.qml (offscreen, Quickshell stubbed): each daemon event and ui.*
property the design's state really has becomes its pill and its marks, and what its buttons do reaches the daemon.
Run alone: QT_QPA_PLATFORM=offscreen PYTHONPATH=. python3 -m unittest tests.test_bloom_screen"""
import json, pathlib, sys, time, unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests" / "morph"))
try:
    import PySide6.QtQuick  # noqa: F401
    HAVE = True
except ImportError:
    HAVE = False
if HAVE:
    import shell_harness as H


def ev(name, data):
    return "root.onClient(JSON.stringify(%s))" % json.dumps({"ev": name, "data": data})


class ScreenText(unittest.TestCase):
    def test_the_stage_instantiates_the_screen_parts_and_routes_their_actions(self):
        src = (ROOT / "shell/bloom/BloomStage.qml").read_text(encoding="utf-8")
        for needle in ("SS.ScreenState {", "SS.ScreenOverlays {", 'a.k === "screen"', 'a.k === "panel"', "closeBeat", "beat.walletUnlock", "beat.subClock"):
            self.assertIn(needle, src, needle)
        for f in ("shell/shell.qml", "windows/bar.qml"):
            self.assertIn('case "screen": ScreenIntent.run(root, d)', (ROOT / f).read_text(encoding="utf-8"), f)

    def test_the_legacy_drawings_the_bloom_replaces_are_off(self):
        s = (ROOT / "shell/shell.qml").read_text(encoding="utf-8")
        self.assertIn("Subtitles { id: subtitles; family: root.sans; visible: false }", s)
        self.assertIn("visible: false              // the ring is beads now", s)
        self.assertIn("showCaption: false", s)
        self.assertIn('bloomStage.beatId !== "phone-is-watching"', s)
        self.assertIn("showHint: regionWin.modelData !== root.homeScreen", s)

    def test_voice_click_numbers_are_the_bead_badge(self):
        import voice_click
        self.assertEqual(voice_click.BADGE_COLOR, "#83e4fa")
        d = voice_click.badge_draws([], [], True)
        self.assertEqual(d, [])
        self.assertIn("badge=True", (ROOT / "voice_click.py").read_text(encoding="utf-8"))
        self.assertIn("spec.badge === true", (ROOT / "shell/draw/DrawText.qml").read_text(encoding="utf-8"))


@unittest.skipUnless(HAVE, "PySide6 not installed")
class ScreenInTheShell(unittest.TestCase):
    def setUp(self):
        self.h = H.Harness()
        self.h.exec("root.loadingModel = false; root.lstate = 'listening'")
        self.h.pump(300)
        del H.WARNINGS[:]

    def tearDown(self):
        self.assertEqual(H.WARNINGS, [])
        self.h.close()

    def beat(self):
        return self.h.run("root.bloomStageForTests().beatId")

    def settle(self, frames=12):
        for _ in range(frames):
            self.h.exec("root.bloomStageForTests().step(1/30)"); self.h.pump(6)
        self.h.pump(200)

    def kinds(self):
        return self.h.run("root.bloomStageForTests().screenKinds")

    def stage(self, expr):
        return self.h.stage(expr)

    def sent(self):
        return [json.loads(x) for x in self.h.q("client", "o.writes")]

    def press(self, name):
        self.h.exec("root.bloomStageForTests().runAct(root.bloomStageForTests().actByName(%s))" % json.dumps(name))

    # ---- Screen
    def test_subtitles_pill_and_the_words_over_the_screen(self):
        h = self.h
        h.exec(ev("subtitle", {"text": "Where is the nearest pharmacy?", "original": "Onde fica a farmácia mais próxima?", "src": "pt", "dst": "en"}))
        self.settle()
        self.assertEqual(self.beat(), "subtitles")
        self.assertEqual(self.stage("[st.beat.label, st.beat.text]"), ["Interpreter", "Portuguese → English"])
        self.assertEqual(self.kinds(), ["subtitles"])
        self.assertTrue(h.run("root.bloomStageForTests().children.some(c => c.kinds !== undefined && c.sub !== undefined && c.sub !== null && c.sub.text === 'Where is the nearest pharmacy?')"))
        h.exec(ev("subtitle", {"clear": True}))
        self.settle()
        self.assertEqual(self.beat(), "resting")
        self.assertEqual(self.kinds(), [])

    def test_the_pointer_says_what_it_presses_and_rings_the_target(self):
        h = self.h
        h.exec(ev("step", {"id": "s1", "label": "Click Export", "icon": "visibility", "points": [[400, 300]]}) + ";root.busy = true")
        self.settle()
        self.assertEqual(self.beat(), "guiding-the-pointer")
        self.assertEqual(self.stage("[st.beat.label, st.beat.text, st.beat.scene]"), ["Working", "Pressing Export…", "click"])
        self.assertEqual(self.kinds(), [])
        h.exec(ev("target", {"step": "s1", "label": "Export", "rect": [300, 200, 130, 32], "kind": "element", "clear": False}))
        self.settle()
        self.assertEqual(self.kinds(), ["pointer"])
        h.exec(ev("target", {"step": "s1", "clear": True}))
        self.settle()
        self.assertEqual(self.kinds(), [])

    def test_circle_to_ask_follows_the_region_overlay(self):
        h = self.h
        h.exec(ev("region_select", {"hint": "Drag around what you want to ask about. Esc cancels."}))
        self.settle()
        self.assertEqual(self.beat(), "circle-to-ask")
        self.assertEqual(self.stage("[st.beat.label, st.beat.text, st.beat.scene]"), ["Circle to ask", "Drag around what you want to ask about.", "lens"])
        h.exec(ev("region_select", {"cancel": True}))
        self.settle()
        self.assertEqual(self.beat(), "resting")

    def test_click_by_voice_counts_the_numbers_on_screen(self):
        h = self.h
        for n in range(1, 8):
            h.exec(ev("draw", {"id": "vc%d" % n, "shape": "text", "at": [10 * n, 20], "text": str(n), "size": 17, "box": True, "badge": True, "color": "#83e4fa"}))
        self.settle()
        self.assertEqual(self.beat(), "click-by-voice")
        self.assertEqual(self.stage("st.beat.label"), "Say a number")
        self.assertIn("7", self.stage("st.beat.text"))
        h.exec(ev("draw", {"clear": True}))
        self.settle()
        self.assertEqual(self.beat(), "resting")

    def test_click_by_voice_pill_lapses_and_ignores_a_foreign_clear(self):
        h = self.h
        h.exec(ev("draw", {"id": "vc1", "shape": "text", "at": [10, 20], "text": "1", "size": 17, "box": True, "badge": True, "color": "#83e4fa"}))
        self.settle()
        h.exec(ev("draw", {"clear": True, "id": "other-drawing"}))
        self.settle()
        self.assertEqual(self.beat(), "click-by-voice")
        src = (ROOT / "shell/bloom/screen-system/ScreenState.qml").read_text(encoding="utf-8")
        self.assertIn("badgeLapse", src)      # voice_click's overlay lapses after 120 s without a clear event: the pill must not outlive it
        h.exec(ev("draw", {"clear": True}))
        self.settle()
        self.assertEqual(self.beat(), "resting")

    def test_air_draw_pill_and_the_fingertip(self):
        h = self.h
        h.exec(ev("card", {"type": "airdraw", "id": "airdraw", "state": "on", "label": "Air draw", "quiet": True}))
        h.exec(ev("airpointer", {"on": True, "x": 400, "y": 300, "down": True}))
        self.settle()
        self.assertEqual(self.beat(), "air-draw")
        self.assertEqual(self.stage("st.beat.text"), "Draw with your fingertip. Hold still to finish.")
        self.assertEqual(self.kinds(), ["airdraw"])
        h.exec(ev("card", {"type": "airdraw", "id": "airdraw", "state": "removed"}) + ";" + ev("airpointer", {"on": False}))
        self.settle()
        self.assertEqual(self.beat(), "resting")

    def test_marking_up_while_shapes_are_on_screen(self):
        h = self.h
        h.exec(ev("draw2", {"op": "upsert", "d": {"id": "d1", "shape": "spotlight"}}))
        self.settle()
        self.assertEqual(self.beat(), "marking-up")
        self.assertEqual(self.stage("st.beat.label"), "Marking up")
        h.exec(ev("draw2", {"op": "remove", "id": "d1"}))
        self.settle()
        self.assertEqual(self.beat(), "resting")

    def test_widgets_hint_after_hiding_them_from_the_menu(self):
        h = self.h
        h.exec("root.widgetLayerVisible = false")
        self.settle()
        self.assertEqual(self.kinds(), ["widgets"])
        h.exec("root.widgetLayerVisible = true")
        self.settle()
        self.assertEqual(self.kinds(), [])

    # ---- System
    def test_offline_offers_choose_model_and_reconnect_and_no_network_opens_settings(self):
        h = self.h
        h.exec(ev("offline", {"offline": True, "mode": "auto", "queued": 2, "model": "", "hint": "", "link": True}))
        self.settle()
        self.assertEqual(self.beat(), "offline")
        self.assertEqual(self.stage("st.beat.acts.map(a => a.t)"), ["Choose model", "Reconnect"])
        self.press("Reconnect")
        self.assertIn({"cmd": "net_recheck"}, self.sent())
        self.press("Choose model")
        self.settle()
        self.assertEqual(self.beat(), "choosing-a-model", "the panel outranks the notice")
        h.exec("root.bloomStageForTests().panel = ''; root.bloomStageForTests().notice = ''")
        h.exec(ev("offline", {"offline": True, "mode": "auto", "queued": 0, "model": "", "hint": "", "link": False}))
        h.exec("root.bloomStageForTests().notice = 'offline'")
        self.settle()
        self.assertEqual(self.beat(), "no-network")
        self.press("Open network settings")
        self.assertIn({"cmd": "open_network_settings"}, self.sent())

    def test_updating_while_it_installs(self):
        h = self.h
        h.exec(ev("update_status", {"current": "abc", "busy": "applying"}))
        self.settle()
        self.assertEqual(self.beat(), "updating")
        self.assertEqual(self.stage("[st.beat.label, st.beat.sub, st.figureText]"), ["Updating", "it restarts by itself", ""])
        h.exec(ev("update_status", {"current": "def", "busy": ""}))
        self.settle()
        self.assertEqual(self.beat(), "resting")

    def test_phone_is_watching_with_stop(self):
        h = self.h
        h.exec(ev("phone_indicator", {"active": True, "device": "Pixel 9", "since_ms": int(time.time() * 1000) - 134000}))
        self.settle()
        self.assertEqual(self.beat(), "phone-is-watching")
        self.assertEqual(self.stage("[st.beat.label, st.beat.text]"), ["Screen shared", "Pixel 9 can see your screen."])
        h.exec("root.bloomStageForTests().nowMs = Date.now()")
        self.assertRegex(self.stage("st.subLive"), r"^for 2:1\d$")
        self.press("Stop")
        self.assertIn({"cmd": "phone", "what": "stop_screen"}, self.sent())

    def test_away_stop_watching_and_resume(self):
        h = self.h
        h.exec(ev("presence", {"active": True, "state": "paused", "away_s": 400}))
        self.settle()
        self.assertEqual(self.beat(), "away")
        self.press("Resume")
        self.press("Stop watching")
        cams = [s for s in self.sent() if s.get("cmd") == "camera"]
        self.assertEqual([c["op"] for c in cams], ["presence_resume", "presence_stop"])
        h.exec(ev("presence", {"active": True, "state": "back"}))
        self.settle()
        self.assertEqual(self.beat(), "resting")

    def test_camera_on_note_for_a_few_seconds(self):
        h = self.h
        h.exec("root.cameraSettings = { features: [{ id: 'posture', title: 'Posture check' }], killed: false, error: '' }")
        h.exec(ev("camera", {"active": True, "level": "local", "features": ["posture"], "purposes": [], "fps": 5, "killed": False}))
        self.settle()
        self.assertEqual(self.beat(), "camera-on")
        self.assertEqual(self.stage("[st.beat.label, st.beat.text]"), ["Camera is on", "Frames stay on this computer."])
        self.press("Camera off")
        self.assertIn({"cmd": "camera", "op": "stop_all"}, self.sent())

    def test_microphone_setup_shows_level_and_noise(self):
        h = self.h
        h.exec("root.showMic = true")
        h.exec("root.micMessage({ kind: 'devices', devices: [], selected: '', gain: 1, floor: 0.0025 })")
        h.exec("root.micMessage({ kind: 'level', level: 0.62, db: -20 })")
        h.pump(400); self.settle()
        self.assertEqual(self.beat(), "microphone-setup")
        rows = self.stage("st.beat.rows")
        self.assertEqual([r["text"] for r in rows], ["Level", "Room noise"])
        self.assertEqual(rows[0]["note"], "good")
        self.assertEqual(rows[1]["note"], "−52 dB")
        self.assertEqual(self.stage("st.beat.acts.map(a => a.t)"), ["Record and transcribe"])
        self.press("Record and transcribe")
        h.exec("root.micMessage({ kind: 'test', text: 'hello there' })")
        self.settle()
        self.assertEqual(self.stage("st.beat.text"), "“hello there”")
        h.exec("root.bloomStageForTests().closeBeat()")
        self.settle()
        self.assertEqual(self.beat(), "resting")
        self.assertFalse(h.run("root.showMic"))

    def test_wallet_locked_takes_the_master_password(self):
        h = self.h
        h.exec("root.walletHost.state = 'locked'")
        self.settle()
        self.assertEqual(self.beat(), "resting", "a locked wallet alone is not a request")
        h.exec(ev("wallet", {"cmd": "wallet.reveal", "ok": False, "error": "wallet is locked"}))
        self.settle()
        self.assertEqual(self.beat(), "wallet-locked")
        self.assertEqual(self.stage("[st.beat.label, st.beat.sub, st.beat.secret, st.beat.input, st.beat.hint]"),
                         ["Wallet locked", "Unlocks saved logins and cards", True, True, "Master password"])
        h.exec("root.bloomStageForTests().pillItem.submitted('hunter2 hunter2')")
        unlock = [s for s in self.sent() if s.get("cmd") == "wallet.unlock"]
        self.assertEqual(len(unlock), 1)
        self.assertEqual(unlock[0]["password"], "hunter2 hunter2")

    def test_pay_by_upi_hides_the_old_card_and_answers_through_the_wallet(self):
        h = self.h
        h.exec(ev("handoff", {"task": "t1", "merchant": "Coffee beans", "state": "waiting_user_upi", "upi_view": "qr", "cancellable": True, "total": 1180}))
        self.settle()
        self.assertEqual(self.beat(), "pay-by-upi-code")
        self.assertEqual(self.stage("[st.beat.label, st.beat.text, st.beat.sub]"), ["Scan with your UPI app", "Coffee beans  ·  ₹1,180", "Waiting for you  ·  screenshots paused"])
        self.assertEqual(self.stage("st.beat.acts.map(a => a.t)"), ["Cancel", "I have finished"])
        self.press("I have finished")
        self.assertIn({"cmd": "shop.confirm", "id": "ht1", "ok": True, "action": "continue"}, self.sent())

    def test_sound_output_lists_the_outputs_and_picks_one(self):
        h = self.h
        h.exec(ev("card", {"type": "audio", "title": "Audio output", "focus": "", "outputs": [
            {"id": "sp", "name": "Speakers", "default": True, "volume": 70}, {"id": "hp", "name": "Headphones", "default": False, "kind": "bluetooth"}]}))
        self.settle()
        self.assertEqual(self.beat(), "sound-output")
        self.assertEqual(self.stage("st.beat.rows.map(r => [r.text, r.note, r.state])"), [["Speakers", "70%", "done"], ["Headphones", "Bluetooth", "pick"]])
        h.exec("root.bloomStageForTests().runAct(root.bloomStageForTests().beat.rows[1].pick)")
        self.assertIn({"cmd": "card", "what": "audio_default", "arg": {"id": "hp"}}, self.sent())

    def test_my_apps_lists_and_closes(self):
        h = self.h
        h.exec(ev("repo_apps", {"apps": [{"slug": "immich", "name": "immich", "running": True, "url": "http://localhost:2283", "status": "verified", "folder": "/tmp/i", "log": "/tmp/i.log", "updated_at": 0, "can_start": True, "commit": "abc1234", "removal": {"remove": [], "system": [], "data": []}},
                                      {"slug": "paperless", "name": "paperless", "running": False, "url": "", "status": "verified", "folder": "/tmp/p", "log": "/tmp/p.log", "updated_at": 0, "can_start": True, "commit": "abc1234", "removal": {"remove": [], "system": [], "data": []}}]}))
        h.exec("root.repo.showApps = true")
        self.settle()
        self.assertEqual(self.beat(), "my-apps")
        self.assertEqual(self.stage("[st.beat.label, st.beat.text]"), ["My apps", "2 apps from GitHub."])
        self.press("Close")
        self.settle()
        self.assertFalse(h.run("root.repo.showApps"))
        self.assertEqual(self.beat(), "resting")

    def test_model_and_scheduled_panels(self):
        h = self.h
        h.exec("root.schedJobs = [{ name: 'Back up Projects', human: 'tonight 23:00' }, { name: 'Morning brief', human: 'tomorrow 08:00' }]; root.bloomStageForTests().panel = 'jobs'")
        self.settle()
        self.assertEqual(self.beat(), "scheduled")
        self.assertEqual(self.stage("st.beat.text"), "Two jobs coming up.")
        h.exec("root.offline = true; root.bloomStageForTests().panel = 'model'")
        self.settle()
        self.assertEqual(self.beat(), "choosing-a-model")
        self.assertIn("offline", self.stage("st.beat.rows.map(r => r.note)"))


if __name__ == "__main__":
    unittest.main()
