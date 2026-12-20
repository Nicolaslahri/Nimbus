"""The design's Asleep, Waking, Looking, A choice, A repeating task, A standing goal, Scheduled job, Install plan, Bank check, Paying,
Password and Done pills in the real shell/shell.qml (offscreen, Quickshell stubbed), each from the daemon event it really has.
Run alone: QT_QPA_PLATFORM=offscreen PYTHONPATH=. python3 -m unittest tests.test_bloom_design0"""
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

ST = "root.bloomStageForTests()"


class Wiring(unittest.TestCase):
    def test_stage_owns_the_state_and_routes_its_buttons(self):
        src = (ROOT / "shell/bloom/BloomStage.qml").read_text(encoding="utf-8")
        for needle in ("D0State {", 'a.k === "d0"', "d0.dismiss()", "asleep: stage.beat.asleep === true", "textLive"):
            self.assertIn(needle, src, needle)

    def test_old_cards_step_aside_in_both_hosts(self):
        for f in ("shell/shell.qml", "windows/bar.qml"):
            s = (ROOT / f).read_text(encoding="utf-8")
            self.assertNotIn("WalletCards", s, f)          # no wallet / shop card is drawn outside the pill any more
            self.assertRegex(s, r"goalPill[\s\S]{0,60}bloom: true", f)
            self.assertNotIn("visible: root.loopList.length > 1", s, f)          # several loops are the repeating pill too

    def test_daemon_says_what_the_pills_need(self):
        d = (ROOT / "nimbusd.py").read_text(encoding="utf-8")
        self.assertIn('emit("looking", {"hold_ms": 2400})', d)
        self.assertIn('emit("choice", {"id": cid', d)
        self.assertIn('cmd == "choice" and t', d)
        self.assertIn('"folder": os.path.dirname(str(job.out))', d)
        self.assertIn('"text": self.spec.text', (ROOT / "goals/loop.py").read_text(encoding="utf-8"))


@unittest.skipUnless(HAVE, "PySide6 not installed")
class InTheShell(unittest.TestCase):
    def setUp(self):
        self.h = H.Harness()
        self.h.exec("root.loadingModel = false; root.lstate = 'listening'")
        self.h.pump(300)
        del H.WARNINGS[:]

    def tearDown(self):
        self.assertEqual(H.WARNINGS, [])
        self.h.close()

    def beat(self):
        return self.h.run(ST + ".beatId")

    def settle(self, frames=12, ms=60):
        for _ in range(frames):
            self.h.exec(ST + ".step(1/30)"); self.h.pump(6)
        self.h.pump(ms)

    def sent(self):
        return [json.loads(x) for x in self.h.q("client", "o.writes")]

    def test_asleep_is_the_idle_eyes_with_the_lids_shut(self):
        h = self.h
        h.exec(ST + ".design0Obj.asleep = true")
        self.settle()
        self.assertEqual(self.beat(), "asleep")
        self.assertTrue(h.run(ST + ".beat.eyes"))
        self.assertTrue(h.run(ST + ".eyesItem.asleep"))
        self.assertTrue(h.run(ST + ".eyesItem.active"))
        for _ in range(60):
            h.exec(ST + ".step(1/30)")
        self.assertGreater(h.run(ST + ".eyesItem.lid"), 0.9)            # shut, whatever the blink routine does
        h.exec(ST + ".design0Obj.asleep = false")
        self.settle()
        self.assertEqual(self.beat(), "resting")
        self.assertFalse(h.run(ST + ".eyesItem.asleep"))

    def test_the_wake_word_says_yes_for_a_moment(self):
        h = self.h
        h.event("heard", {"how": "wake", "text": ""})
        self.settle(6)
        self.assertEqual(self.beat(), "waking")
        self.assertEqual(h.run(ST + ".beat.label"), "Yes?")
        self.assertEqual(h.run(ST + ".beat.text"), "I heard my name.")
        h.pump(2200)
        self.settle(4)
        self.assertNotEqual(self.beat(), "waking")

    def test_looking_outranks_thinking_while_a_screenshot_goes_out(self):
        h = self.h
        h.exec("root.busy = true")
        self.settle(4)
        self.assertEqual(self.beat(), "thinking")
        h.event("looking", {"hold_ms": 800})
        self.settle(4)
        self.assertEqual(self.beat(), "looking-at-the-screen")
        h.pump(1200); self.settle(4)
        self.assertEqual(self.beat(), "thinking")

    def test_a_choice_pick_goes_back_to_the_daemon(self):
        h = self.h
        h.event("choice", {"id": "q9", "label": "Which project?", "text": "I found two Premiere projects.", "timeout_s": 60,
                           "options": [{"text": "Coast · Final", "note": "edited today"}, {"text": "Coast · Draft", "note": "3 weeks ago"}]})
        self.settle(6)
        self.assertEqual(self.beat(), "a-choice")
        h.exec(ST + ".runAct(" + ST + ".beat.rows[1].pick)")
        self.assertIn({"cmd": "choice", "id": "q9", "index": 1}, self.sent())
        self.settle(4)
        self.assertNotEqual(self.beat(), "a-choice")

    def test_a_loop_and_a_goal_get_their_pills_with_a_running_clock(self):
        h = self.h
        h.exec("root.loopList = [{id: 'l1', name: 'Scroll', kind: 'scroll', label: 'Scrolling slowly', state: 'running', speed: 1.5, elapsed_s: 5, remaining_s: 252}]")
        self.settle(6)
        self.assertEqual(self.beat(), "a-repeating-task")
        self.assertRegex(h.run(ST + ".textLive"), r"^1\.5×  ·  4:(1\d|0\d) left$")
        h.exec(ST + ".runAct(" + ST + ".beat.acts[0])")
        self.assertIn({"cmd": "loop", "op": "stop", "id": "l1"}, self.sent())
        h.exec("root.loopList = []")
        h.event("goal", {"id": "g1", "state": "running", "cycle": 12, "pill": "Generic #12: archived 3 newsletters", "text": "Keep the inbox at zero", "cost": 0, "elapsed": 845})
        self.settle(6)
        self.assertEqual(self.beat(), "a-standing-goal")
        self.assertEqual(h.run(ST + ".beat.label"), "Goal  ·  cycle 12")
        self.assertRegex(h.run(ST + ".subLive"), r"^Running for 14:0\d  ·  archived 3 newsletters$")
        h.exec(ST + ".runAct(" + ST + ".beat.acts[1])")
        self.assertIn({"cmd": "ctl", "op": "pause", "params": {}}, self.sent())

    def test_a_job_about_to_run_counts_down_in_the_orb(self):
        h = self.h
        h.event("card", {"type": "job_countdown", "id": "job:7", "name": "Back up Projects", "summary": "x", "risk": [], "countdown_s": 20, "ends": time.time() + 20, "scheduled": "job:7"})
        self.settle(6)
        self.assertEqual(self.beat(), "scheduled-job-about-to-run")
        self.assertEqual(h.run(ST + ".beat.text"), "Back up Projects")
        h.exec(ST + ".runAct(" + ST + ".beat.acts[2])")
        self.assertIn({"cmd": "card", "what": "job_run_now", "arg": "job:7"}, self.sent())

    def test_install_plan_and_password_are_the_pills_not_the_cards(self):
        h = self.h
        h.event("repo_plan", {"id": "p1", "text": "t", "plan": {"repo": {"name": "immich-app/immich"}, "tier": 2, "download_mb": 1843, "ports": [2283],
                                                                  "steps": [{"id": "a", "title": "Create the data folder", "command": "mkdir x", "elevation": False, "source": "detector", "stage": "Run"}]}})
        self.settle(6)
        self.assertEqual(self.beat(), "install-plan")
        self.assertEqual(h.run(ST + ".beat.label"), "Set up immich?")
        self.assertTrue(h.run("root.repo.plan !== null && root.repo.bloom"))          # the old plan card is hidden by this flag
        h.exec(ST + ".runAct(" + ST + ".beat.acts[1])")
        self.assertIn({"cmd": "repo_plan", "id": "p1", "decision": "yes", "opts": {}}, self.sent())
        self.settle(4)
        h.event("ask_secret", {"id": "k1", "label": "Administrator password", "hint": "Needed once, to install the update", "key": "Password"})
        self.settle(6)
        self.assertEqual(self.beat(), "password")
        self.assertEqual(h.run(ST + ".beat.acts.length"), 0)
        h.exec(ST + ".closeAll()")                                     # Esc leaves it: nothing is sent as a password
        self.assertIn({"cmd": "secret", "id": "k1", "value": None}, self.sent())

    def test_paying_and_the_bank_check_come_from_the_wallet_events(self):
        h = self.h
        h.event("confirm_card", {"id": "o1", "merchant": "beans.example", "lines": [{"name": "Coffee beans", "qty": 1, "unit_price": 12.9, "line_total": 12.9}],
                                 "total": 12.9, "currency": "EUR", "payment_hint": "Visa ••6411", "cart_hash": "h1", "needs_extra_confirm": False,
                                 "reasons": [], "findings": [], "expires_at": time.time() + 120})
        self.settle(6)
        self.assertEqual(self.beat(), "paying")
        self.assertEqual(h.run(ST + ".beat.label"), "Pay 12.90 €?")
        self.assertEqual(h.run("root.extraCards.filter(c => c && c.payHere !== undefined).length"), 0)   # there is no old pay card to draw as well
        h.exec(ST + ".runAct(" + ST + ".beat.acts[1])")                 # too soon: the card is still arming
        self.assertFalse(any(m.get("cmd") == "shop.confirm" for m in self.sent()))
        h.pump(1000)
        h.exec(ST + ".runAct(" + ST + ".beat.acts[1])")
        self.assertIn({"cmd": "shop.confirm", "id": "o1", "ok": True, "action": "pay", "cart_hash": "h1", "acknowledged": False}, self.sent())
        self.settle(4)
        h.event("handoff", {"task": "t1", "state": "waiting_user_otp", "merchant": "beans.example", "message": "", "cancellable": True, "at": time.time() - 42})
        self.settle(6); h.pump(500); self.settle(2)
        self.assertEqual(self.beat(), "bank-check")
        self.assertRegex(h.run(ST + ".subLive"), r"^Nimbus never sees it  ·  waiting for you 0:4\d$")
        h.exec(ST + ".runAct(" + ST + ".beat.acts[1])")
        self.assertTrue(any(m.get("cmd") == "shop.confirm" and m.get("action") == "continue" for m in self.sent()))

    def test_a_change_is_a_done_pill_with_undo_and_no_toast(self):
        h = self.h
        h.event("change", {"id": "ch1", "summary": "Moved both clips to Archive.", "undo_id": "u1", "folder": "/tmp", "undo_until": time.time() + 1800})
        self.settle(6)
        self.assertEqual(self.beat(), "done")
        self.assertEqual(h.run(ST + ".beat.text"), "Moved both clips to Archive.")
        self.assertEqual(h.run(ST + ".beat.acts.map(a => a.t)"), ["Undo", "Show in folder"])
        self.assertFalse(h.run(ST + ".modesObj.current !== null"))
        h.exec(ST + ".closeAll()")                                     # a click or Esc clears it
        self.settle(4)
        self.assertNotEqual(self.beat(), "done")

    def test_a_shop_question_a_permission_and_a_result_are_pills_not_corner_cards(self):
        h = self.h
        base = {"id": "m1", "merchant": "Blinkit", "origin": "https://blinkit.com", "lines": [], "fees": [], "discounts": [], "total": 0, "currency": "",
                "payment_hint": "", "cart_hash": "", "needs_extra_confirm": False, "findings": [], "expires_at": time.time() + 120,
                "reasons": ["first_time_merchant: First order from this shop. Continue?"]}
        h.event("confirm_card", base)
        self.settle(6)
        self.assertEqual(self.beat(), "a-choice")
        self.assertEqual(h.run(ST + ".beat.label"), "Blinkit")
        self.assertEqual(h.run(ST + ".beat.acts.map(a => a.t)"), ["No", "Yes"])
        h.pump(1000)
        h.exec(ST + ".runAct(" + ST + ".beat.acts[1])")
        self.assertTrue(any(m.get("cmd") == "shop.confirm" and m.get("id") == "m1" and m.get("ok") is True and m.get("action") == "continue" for m in self.sent()))
        self.settle(4)
        h.event("confirm_card", dict(base, id="a1", payment_hint="login:blinkit", reasons=[]))
        self.settle(6)
        self.assertEqual(self.beat(), "permission")
        self.assertEqual(h.run(ST + ".beat.acts.map(a => a.t)"), ["Deny", "Allow once", "Allow for this task"])
        h.exec(ST + ".runAct(" + ST + ".beat.acts[0])")
        self.assertTrue(any(m.get("id") == "a1" and m.get("ok") is False for m in self.sent()))
        self.settle(4)
        h.event("shop_state", {"task": "o1", "state": "failed", "message": "Payment did not complete."})
        self.settle(6)
        self.assertEqual(self.beat(), "could-not-finish")
        self.assertEqual(h.run(ST + ".beat.text"), "Payment did not complete.")
        h.exec(ST + ".runAct(" + ST + ".beat.acts[0])")                  # Done
        self.settle(4)
        self.assertNotEqual(self.beat(), "could-not-finish")
        h.event("shop_state", {"task": "o2", "state": "placed", "message": "", "total": 75})
        self.settle(6)
        self.assertEqual(self.beat(), "done")
        self.assertEqual(h.run(ST + ".beat.text"), "Order placed.")
        h.exec(ST + ".closeAll()")
        self.settle(4)
        self.assertNotEqual(self.beat(), "done")

    def test_the_cvv_is_typed_in_the_pills_secret_field_and_goes_out_once(self):
        h = self.h
        h.event("handoff", {"task": "o9", "state": "waiting_user_cvv", "merchant": "Blinkit", "message": "Type your card CVV below.",
                            "cancellable": True, "secure_input": True, "at": time.time()})
        self.settle(6)
        self.assertEqual(self.beat(), "bank-check")
        self.assertTrue(h.run(ST + ".beat.input === true && " + ST + ".beat.secret === true"))
        h.exec(ST + ".emit('screen', { op: 'cvv', task: " + ST + ".beat.cvvTask, value: '913' })")
        self.assertTrue(any(m.get("cmd") == "shop.cvv" and m.get("task") == "o9" and m.get("value") == "913" and "source" not in m for m in self.sent()))
        self.settle(6)
        self.assertEqual(h.run(ST + ".beat.input === true"), False)       # filled: Continue is next

    def test_the_old_corner_notes_are_toasts_and_the_corner_cards_are_off(self):
        h = self.h
        h.exec("root.voiceNote = { kind: 'crash', text: 'Speech recognition keeps stopping' }")
        self.settle(6)
        self.assertEqual(h.run(ST + ".modesObj.current.text"), "Speech recognition keeps stopping")
        h.exec(ST + ".modesObj.advance()")
        h.exec("root.setBusyNote('Queued: open the mail', 0)")
        self.settle(6)
        self.assertEqual(h.run(ST + ".modesObj.current.text"), "Queued: open the mail")
        h.exec(ST + ".modesObj.advance()")
        h.exec("root.loopEvent = { kind: 'end', name: 'Scroll', why: 'done' }")
        self.settle(6)
        self.assertEqual(h.run(ST + ".modesObj.current.text"), "Scroll stopped: done")
        h.exec(ST + ".modesObj.advance()")
        h.event("exit", {"ok": True, "verified": False})
        self.settle(6)
        self.assertEqual(h.run(ST + ".modesObj.current.text"), "Finished, not confirmed")
        # none of the old cards is up: the extra window has nothing to show
        self.assertEqual(h.run("root.extraHit.length"), 0)

    def test_two_loops_are_one_repeating_pill_with_stop_all(self):
        h = self.h
        h.event("loops", {})
        h.exec("root.loopList = [{id:'l1', label:'Scrolling', state:'running'}, {id:'l2', label:'Skipping ads', state:'running'}]")
        self.settle(8)
        self.assertEqual(self.beat(), "a-repeating-task")
        self.assertEqual(h.run(ST + ".beat.label"), "2 repeating tasks")
        h.exec(ST + ".runAct(" + ST + ".beat.acts[0])")
        self.assertIn({"cmd": "loop", "op": "stop_all", "id": ""}, self.sent())
        self.assertEqual(h.run("root.extraHit.length"), 0)


if __name__ == "__main__":
    unittest.main()
