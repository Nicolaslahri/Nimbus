"""The Modes and Notices of the bloom in the real shell/shell.qml (offscreen, Quickshell stubbed): the daemon events and ui.*
properties each state really has become the pills, the take-over ring and the notice toast, and what they do reaches the daemon.
Run alone: QT_QPA_PLATFORM=offscreen PYTHONPATH=. python3 -m unittest tests.test_bloom_modes"""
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


class ModesText(unittest.TestCase):
    def test_the_hosts_feed_the_stage_every_daemon_event(self):
        for f in ("shell/shell.qml", "windows/bar.qml"):
            src = (ROOT / f).read_text(encoding="utf-8")
            self.assertIn("signal daemonEvent(string ev, var data)", src, f)
            self.assertIn("root.daemonEvent(o.ev, o.data)", src, f)
            self.assertIn('root.daemonEvent("enroll", e)', src, f)

    def test_bloom_hosts_do_not_show_the_old_connection_card_for_the_bridge(self):
        for f in ("shell/shell.qml", "windows/bar.qml"):
            src = (ROOT / f).read_text(encoding="utf-8")
            i = src.index("ConnectionNotice {")
            block = src[i:i + 700]
            self.assertIn("conn: null", block, f)
            self.assertIn("daemonNote: null", block, f)
            self.assertNotIn("feedback.conn", block, f)

    def test_the_stage_instantiates_the_modes_parts_and_routes_their_actions(self):
        src = (ROOT / "shell/bloom/BloomStage.qml").read_text(encoding="utf-8")
        for needle in ("MN.ModesState {", "MN.ModesToast {", "MN.ModesRing {", 'a.k === "modes"', "toast.hitBox"):
            self.assertIn(needle, src, needle)


@unittest.skipUnless(HAVE, "PySide6 not installed")
class ModesInTheShell(unittest.TestCase):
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

    def settle(self, ms=300, frames=30):
        for _ in range(frames):
            self.h.exec("root.bloomStageForTests().step(1/30)"); self.h.pump(6)
        self.h.pump(ms)

    def modes(self, expr):
        return self.h.run("(function(m){ return %s })(root.bloomStageForTests().modesObj)" % expr)

    def sent(self):
        return [json.loads(x) for x in self.h.q("client", "o.writes")]

    # ---- Modes
    def test_taking_over_rings_the_orb_then_hands_back(self):
        h = self.h
        h.exec(ev("step", {"id": "s1", "label": "Click Export", "icon": "ads_click"}) + ";root.busy = true")
        self.settle(100, 6)
        self.assertTrue(self.modes("m.hot"))
        self.assertEqual(self.beat(), "in-control")                          # the pill that announces it, for a moment
        self.assertTrue(h.run("root.bloomStageForTests().children.some(c => c.on === true && c.cx !== undefined && c.k !== undefined)"), "the amber ring is on")
        self.settle(2800, 90)
        self.assertEqual(self.beat(), "steps-of-a-task")                     # then the steps, the ring stays
        self.assertTrue(h.run("root.bloomStageForTests().beat.hot"))
        h.exec("root.busy = false")
        self.settle(200, 10)
        self.assertFalse(self.modes("m.hot"))
        self.assertTrue(self.modes("m.released"))
        self.assertEqual(self.beat(), "handing-back")
        self.settle(3900, 130)
        self.assertEqual(self.beat(), "resting")

    def test_your_turn_when_a_step_waits_and_enter_continues(self):
        h = self.h
        h.exec(ev("step_wait", {"id": "s2", "label": "Click Export", "points": []}))
        self.settle()
        self.assertEqual(self.beat(), "your-turn")
        self.assertEqual(h.run("root.bloomStageForTests().beat.acts.map(a => a.t)"), ["Skip", "Continue"])
        self.assertTrue(self.modes("m.key(Qt.Key_Return, 's2')"))
        self.assertTrue(self.modes("m.key(Qt.Key_S, 's2')"))
        self.assertFalse(self.modes("m.key(Qt.Key_A, 's2')"))
        steps = [s for s in self.sent() if s.get("cmd") == "step"]
        self.assertEqual([s["do"] for s in steps], ["next", "skip"])

    def test_dictation_shows_the_words_and_stop_reaches_the_daemon(self):
        h = self.h
        h.exec(ev("dictation", {"active": True, "last": "send the draft to Maya", "app": "Notes"}))
        self.settle()
        self.assertEqual(self.beat(), "dictation")
        self.assertEqual(h.run("root.bloomStageForTests().beat.text"), "send the draft to Maya")
        h.exec("root.bloomStageForTests().runAct(root.bloomStageForTests().actByName('Stop'))")
        self.assertIn({"cmd": "dictation", "action": "stop"}, self.sent())
        h.exec(ev("dictation", {"active": False, "last": ""}))
        self.settle()
        self.assertEqual(self.beat(), "resting")

    def test_a_focus_session_and_its_end(self):
        h = self.h
        h.exec(ev("card", {"type": "timer", "id": "f1", "label": "Deep work", "ends": time.time() + 600, "total": 1500, "focus": True}))
        self.settle()
        self.assertEqual(self.beat(), "focus-session")
        h.exec("root.card = null")
        self.settle()
        self.assertEqual(self.beat(), "focus-session", "it stays after the card fades")
        h.exec("root.bloomStageForTests().runAct(root.bloomStageForTests().actByName('End'))")
        self.assertIn({"cmd": "card", "what": "cancel_timer", "arg": "f1"}, self.sent())
        h.exec(ev("card", {"type": "ring", "kind": "timer", "label": "Focus complete · 25:00", "id": "f1"}))
        self.settle()
        self.assertEqual(self.beat(), "focus-complete")
        self.assertIsNone(self.modes("m.focus"))

    def test_a_meeting_from_offer_to_saved(self):
        h = self.h
        h.exec(ev("card", {"type": "info", "title": "Zoom call detected", "text": "Record it?", "id": "meeting-offer",
                           "actions": [{"label": "Not now", "what": "meeting_offer_no", "arg": "Zoom"}, {"label": "Record", "what": "meeting_start", "arg": "meeting"}]}))
        self.settle()
        self.assertEqual(self.beat(), "a-call-started")
        h.exec("root.bloomStageForTests().runAct(root.bloomStageForTests().actByName('Record'))")
        self.assertIn({"cmd": "card", "what": "meeting_start", "arg": "meeting"}, self.sent())
        h.exec("root.card = null;" + ev("meeting_state", {"recording": True, "current": {"title": "Weekly sync", "kind": "meeting", "started": time.time() - 125, "bookmarks": 1}}))
        self.settle()
        self.assertEqual(self.beat(), "recording-a-meeting")
        self.assertRegex(h.run("root.bloomStageForTests().figureText"), r"^2:0\d$")
        h.exec("root.bloomStageForTests().runAct(root.bloomStageForTests().actByName('Mark'))")
        self.assertIn({"cmd": "card", "what": "meeting_mark", "arg": None}, self.sent())
        h.exec(ev("meeting_state", {"recording": False}) + ";" + ev("card", {"type": "info", "title": "Meeting saved", "id": "meeting", "text": "40 lines\n/x/sync",
                                                                              "actions": [{"label": "Open", "what": "open", "arg": "/x/sync"}]}))
        self.settle()
        self.assertEqual(self.beat(), "meeting-saved")

    def test_learning_your_voice_from_the_voice_process(self):
        h = self.h
        h.exec("root.onVoice(JSON.stringify({enroll: {state: 'start', have: 0, need: 3, prompt: 'The harbour lights came on at dusk.'}}))")
        self.settle()
        self.assertEqual(self.beat(), "learning-your-voice")
        self.assertEqual(h.run("root.bloomStageForTests().beat.label"), "Learning your voice  ·  1 of 3")
        h.exec("root.bloomStageForTests().runAct(root.bloomStageForTests().actByName('Cancel'))")
        self.settle()
        self.assertEqual(self.beat(), "resting")
        h.exec("root.onVoice(JSON.stringify({enroll: {state: 'done'}}))")
        self.settle()
        self.assertEqual(self.beat(), "voice-learned")

    # ---- Notices
    def test_notices_queue_one_toast_at_a_time_and_count_the_rest(self):
        h = self.h
        h.exec(ev("usage_alert", {"text": "Usage limit is close"}) + ";" + ev("guard", {"verdict": "block", "why": "x"}) + ";" + ev("notice", {"kind": "extension", "text": "Third notice"}))
        self.settle(700, 20)
        self.assertEqual(self.modes("m.current.text"), "Usage limit is close")
        self.assertEqual(self.modes("m.moreText"), "+2 more waiting")
        self.assertEqual(len(json.loads(h.run("root.bloomStageForTests().hitRects"))), 2, "the orb and the toast are clickable")
        self.settle(300, 180)                                                      # it drains and the next comes up
        self.assertEqual(self.modes("m.current.text"), "Blocked an action")
        self.assertEqual(self.modes("m.moreText"), "+1 more waiting")
        self.assertEqual(self.modes("m.history.length"), 3)

    def test_back_online_and_undo_are_real_events(self):
        h = self.h
        h.exec(ev("conn", {"state": "reconnecting", "detail": "model server"}) + ";" + ev("conn", {"state": "ok"}))
        self.settle(300, 10)
        self.assertEqual(self.modes("m.current.text"), "Back online")
        self.settle(100, 160)
        h.exec(ev("change", {"summary": "Moved 12 files to Archive", "undo_id": "u1", "undo_until": time.time() + 1800}))
        self.settle(300, 10)
        self.assertEqual(self.beat(), "done")                               # the Done pill says a change, with Undo (no toast as well)
        self.assertEqual(h.run("root.bloomStageForTests().beat.acts[0].t"), "Undo")
        h.exec("root.bloomStageForTests().runAct(root.bloomStageForTests().beat.acts[0])")
        self.assertIn({"cmd": "undo", "undo_id": "u1"}, self.sent())      # from the notice's own undo id, whatever the feedback layer holds

    def test_bridge_toast_only_when_it_stays_down_and_goes_when_back(self):
        h = self.h
        h.exec("root.bloomStageForTests().modesObj.bridgeDelayMs = 400")
        # a flap / normal daemon restart: down, then back inside the delay: no toast at all
        h.exec(ev("conn", {"state": "restarted", "detail": "Nimbus restarted"}))
        self.settle(100, 6)
        h.exec(ev("conn", {"state": "ok"}))
        self.settle(700, 20)
        self.assertFalse(any(x["text"] == "Browser disconnected" for x in self.modes("m.history")))
        # it stays down: the toast, with the one Reconnect action
        h.exec(ev("conn", {"state": "reconnecting", "detail": "Browser bridge", "fix": {"id": "reconnect_browser", "label": "Reconnect browser"}}))
        self.settle(100, 6)
        self.assertNotEqual(self.modes("m.current ? m.current.text : ''"), "Browser disconnected", "not before the delay")
        self.settle(700, 20)
        if self.modes("m.current.text") == "Back online":      # the flap's own toast is still up: the bridge toast waits its turn
            self.assertTrue(self.modes("m.pending.some(n => n.key === 'bridge')"))
            h.exec("root.bloomStageForTests().modesObj.advance()")
        self.assertEqual(self.modes("m.current.text"), "Browser disconnected")
        self.assertEqual(self.modes("m.current.action"), "Reconnect")
        self.assertEqual(self.modes("m.current.act"), {"k": "fix", "d": {"id": "reconnect_browser"}})
        h.exec(ev("conn", {"state": "down", "detail": "Browser bridge", "fix": {"id": "reconnect_browser", "label": "Reconnect browser"}}))
        self.settle(100, 6)
        self.assertEqual(self.modes("m.current.text"), "Browser disconnected", "reconnecting -> down keeps the one toast")
        # back: the toast leaves by itself ("Back online" follows)
        h.exec(ev("conn", {"state": "ok"}))
        self.settle(100, 6)
        self.assertNotEqual(self.modes("m.current ? m.current.text : ''"), "Browser disconnected")
        self.assertFalse(self.modes("m.bridgeShown"))

    def test_a_daemon_restart_with_the_browser_back_never_shows_the_toast(self):
        # live 2026-12-20: ready{restarted} left conn at "restarted / Nimbus restarted" and the extension came back with
        # only a `bridge` event, so "Browser disconnected" sat there while the browser was connected
        h = self.h
        h.exec("root.bloomStageForTests().modesObj.bridgeDelayMs = 300")
        h.exec(ev("ready", {"restarted": True, "lost": [], "bridge": False}))
        self.settle(100, 4)
        h.exec(ev("bridge", {"connected": True}))
        self.settle(700, 20)
        self.assertFalse(any(x["text"] == "Browser disconnected" for x in self.modes("m.history")))
        self.assertFalse(self.modes("m.bridgeShown"))

    def test_bridge_toast_reappears_if_dismissed_while_still_down(self):
        h = self.h
        h.exec("root.bloomStageForTests().modesObj.bridgeDelayMs = 300")
        h.exec(ev("conn", {"state": "down", "detail": "Browser bridge", "fix": {"id": "reconnect_browser", "label": "Reconnect browser"}}))
        self.settle(600, 20)
        self.assertEqual(self.modes("m.current.text"), "Browser disconnected")
        h.exec("root.bloomStageForTests().modesObj.advance()")
        self.assertFalse(self.modes("m.toastOn"))
        self.settle(600, 20)
        self.assertEqual(self.modes("m.current.text"), "Browser disconnected")

    def test_a_daemon_notice_with_a_fix_runs_the_fix(self):
        h = self.h
        h.exec(ev("notice", {"kind": "extension", "text": "The browser extension did not connect.", "fix": {"id": "open_settings", "label": "Open settings"}}))
        self.settle(300, 10)
        self.assertEqual(self.modes("m.current.action"), "Open settings")
        a = self.modes("m.current.act")
        self.assertEqual(a, {"k": "fix", "d": {"id": "open_settings"}})

    def test_the_history_lists_notices_with_unread_and_clears(self):
        h = self.h
        h.exec(ev("usage_alert", {"text": "Usage limit is close"}) + ";" + ev("guard", {"verdict": "block", "why": "x"}))
        self.settle(300, 10)
        h.exec("root.bloomStageForTests().modesObj.historyRequested()")
        self.settle(300, 10)
        self.assertEqual(self.beat(), "notification-history")
        self.assertEqual(h.run("root.bloomStageForTests().beat.label"), "Notifications  ·  2 unread")
        h.exec("root.bloomStageForTests().runAct(root.bloomStageForTests().actByName('Clear all'))")
        self.settle(300, 10)
        self.assertEqual(self.beat(), "no-notifications")
        h.exec("root.bloomStageForTests().panel = ''")
        self.settle(300, 10)
        self.assertEqual(self.beat(), "resting")

    def test_a_tip_and_a_repair_offer_answer_the_daemon(self):
        h = self.h
        h.exec(ev("tip", {"id": "clip", "title": "Say clip that.", "body": "Saves the last 30 seconds", "action": {"label": "Try it", "cmd": "clip", "payload": {"n": 30}}}))
        self.settle()
        self.assertEqual(self.beat(), "a-tip")
        h.exec("root.bloomStageForTests().runAct(root.bloomStageForTests().actByName('Try it'))")
        s = self.sent()
        self.assertIn({"n": 30, "cmd": "clip"}, s)
        self.assertIn({"cmd": "tips_dismiss", "id": "clip", "accepted": True}, s)
        self.settle()
        self.assertEqual(self.beat(), "resting")
        h.exec(ev("onboarding", {"onboarding": {"repair": [{"id": "mic", "since": 1}]}}))
        self.settle()
        self.assertEqual(self.beat(), "repair-after-an-update")
        h.exec("root.bloomStageForTests().runAct(root.bloomStageForTests().actByName('Fix'))")
        self.assertIn({"cmd": "setup_fix", "id": "mic"}, self.sent())
        self.settle()
        self.assertEqual(self.beat(), "resting")


if __name__ == "__main__":
    unittest.main()
