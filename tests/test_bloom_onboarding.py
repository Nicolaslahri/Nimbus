"""First-run setup and the care reminders, said by the orb, in the real shell (offscreen; Quickshell stubbed by tests/morph/stub).
The wizard (shell/ui/OnboardingWizard) keeps running unseen; the stage shows each of its steps as a pill and the pill's buttons call
the step's own functions. Run alone, each module in its own process:
  QT_QPA_PLATFORM=offscreen PYTHONPATH=. python3 -m unittest tests.test_bloom_onboarding"""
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

STEPS = ["welcome", "brain", "mic", "hotkey", "voicereply", "connect", "try"]
KEYS = [{"id": "openai", "name": "OpenAI", "has": False}, {"id": "gemini", "name": "Google Gemini", "has": False}]


@unittest.skipUnless(HAVE, "PySide6 not installed")
class Setup(unittest.TestCase):
    def setUp(self):
        self.h = H.Harness()
        self.h.exec("root.loadingModel = false; root.lstate = 'listening'")
        self.h.pump(300)
        del H.WARNINGS[:]

    def tearDown(self):
        self.assertEqual(H.WARNINGS, [], "QML warnings")
        self.h.close()

    # ---- helpers
    def ready(self, status="todo", phase="first_run", setup=None):
        steps = [{"id": i, "status": status, "msg": "", "required": i == "brain", "applies": True, "new": False} for i in STEPS]
        self.h.event("ready", {"onboarding": {"phase": phase, "current": "welcome", "steps": steps,
                                              "persona": {"os": "linux", "desktop": "hyprland", "hasClaude": True, "localServers": ["Ollama"]}},
                               "setup": {"claude": True, "claude_signed_in": True} if setup is None else setup, "keys": KEYS})
        self.h.pump(500)

    def go(self, step):
        self.h.run("root.onboardWizard.closeWizard('single')"); self.h.pump(100)
        self.h.run("root.onboardWizard.openWizard({mode: 'single', step: %s})" % json.dumps(step)); self.h.pump(500)

    def act(self, d):
        self.h.run("root.bloomStageForTests().runAct({k: 'onb', d: %s})" % json.dumps(d)); self.h.pump(250)

    def beat(self):
        return self.h.run("(function(b){ return {id: b.id, label: b.label, text: b.text, sub: b.sub, value: b.value, input: b.input, secret: b.secret, rows: b.rows.map(r => r.text), acts: b.acts.map(a => a.t)} })(root.bloomStageForTests().beat)")

    def sent(self):
        return [json.loads(x) for x in self.h.q("client", "o.writes")]

    def cmds(self, name):
        return [m for m in self.sent() if m.get("cmd") == name]

    # ---- the wizard is the orb now
    def test_first_run_opens_the_wizard_as_a_pill_and_draws_no_card(self):
        self.ready()
        b = self.beat()
        self.assertEqual(b["id"], "setup-welcome")
        self.assertEqual(b["acts"], ["Skip setup", "Get started"])
        self.assertEqual(self.h.run("root.extraHit.indexOf(root.onboardWizard)"), -1, "the wizard card is not drawn")
        self.assertEqual(self.h.run("root.onboardWizard.opacity"), 0)

    def test_get_started_goes_through_what_stays_private_to_the_brain(self):
        self.ready()
        self.act({"do": "private"})
        self.assertEqual(self.beat()["id"], "setup-what-stays-private")
        self.act({"do": "next"})
        self.assertEqual(self.h.run("root.onboardWizard.currentId"), "brain")
        self.assertTrue(self.beat()["id"].startswith("setup-brain"))

    def test_skip_setup_marks_the_optional_steps_and_leaves_a_nudge(self):
        self.ready()
        self.act({"do": "skipsetup"})
        skips = [m["id"] for m in self.cmds("onboarding_set") if m.get("op") == "skip"]
        self.assertEqual(skips, ["mic", "hotkey", "voicereply", "connect", "try"])
        self.assertFalse(self.h.run("root.onboardWizard.open"))

    def test_nudge_when_setup_is_unfinished(self):
        self.ready(phase="incomplete")
        b = self.beat()
        self.assertEqual(b["id"], "setup-first-setup")
        self.assertEqual(b["acts"], ["Later", "Pick a brain"])
        self.act({"do": "nudge_later"})
        self.assertEqual(self.cmds("onboarding_set")[-1]["op"], "nudge_later")
        self.assertNotEqual(self.beat()["id"], "setup-first-setup")

    def test_finish_later_confirm(self):
        self.ready()
        self.h.run("root.onboardWizard.askLeave()"); self.h.pump(300)
        self.assertEqual(self.beat()["id"], "setup-finish-later")
        self.act({"do": "keep"})
        self.assertEqual(self.beat()["id"], "setup-welcome")
        self.h.run("root.onboardWizard.askLeave()"); self.h.pump(200)
        self.act({"do": "later"})
        self.assertFalse(self.h.run("root.onboardWizard.open"))

    # ---- brain
    def test_brain_lists_what_was_found_and_a_key_goes_to_the_daemon_once(self):
        self.ready(setup={"claude": True, "claude_signed_in": False})
        self.go("brain")
        self.h.event("servers_found", {"servers": [{"name": "Ollama", "url": "http://127.0.0.1:11434/v1", "kind": "ollama"}]}); self.h.pump(300)
        b = self.beat()
        self.assertEqual(b["id"], "setup-brain")
        self.assertEqual(b["text"], "Pick a brain. I found two already.")
        self.act({"do": "choose", "choice": "key"})
        self.assertEqual(self.beat()["rows"], ["OpenAI", "Google Gemini"])
        self.act({"do": "provider", "id": "openai"})
        b = self.beat()
        self.assertTrue(b["input"] and b["secret"])
        self.h.stage("st.pillItem.submitted('sk-secret-key-0123456789')"); self.h.pump(300)
        tests = self.cmds("brain_test")
        self.assertEqual(len(tests), 1)
        self.assertEqual((tests[0]["kind"], tests[0]["provider"], tests[0]["key"]), ("key", "openai", "sk-secret-key-0123456789"))
        self.assertNotIn("sk-secret", json.dumps(self.h.stage("st.beat")), "the key is not kept in the beat")
        self.h.event("brain_result", {"ok": False, "kind": "key", "code": "key_invalid", "detail": "Incorrect API key"}); self.h.pump(300)
        b = self.beat()
        self.assertEqual(b["id"], "setup-brain-refused")
        self.assertEqual(b["label"], "That key was not accepted")
        self.act({"do": "brain_detail"})
        self.assertEqual(self.beat()["sub"], "Incorrect API key")
        self.act({"do": "key_again"})
        self.assertEqual(self.beat()["id"], "setup-brain-the-key")
        self.h.stage("st.pillItem.submitted('sk-second-key-0123456789')"); self.h.pump(200)
        self.h.event("brain_result", {"ok": True, "kind": "key", "last4": "6789", "ms": 800}); self.h.pump(300)
        b = self.beat()
        self.assertEqual((b["id"], b["text"]), ("setup-brain-connected", "Connected to OpenAI."))
        self.act({"do": "next"})
        self.assertEqual(self.h.run("root.onboardWizard.open"), False, "single mode closes on Continue")

    def test_claude_not_signed_in_starts_the_sign_in_and_waits(self):
        self.ready(setup={"claude": True, "claude_signed_in": False})
        self.go("brain")
        self.act({"do": "choose", "choice": "claude"})
        self.assertEqual(self.beat()["id"], "setup-brain-signing-in")
        self.assertEqual(len(self.cmds("signin")), 1)
        self.act({"do": "brain_back"})
        self.assertEqual(self.beat()["id"], "setup-brain")

    def test_no_local_server_asks_for_an_address_and_tests_it(self):
        self.ready()
        self.go("brain")
        self.h.event("servers_found", {"servers": []}); self.h.pump(200)
        self.act({"do": "choose", "choice": "local"})
        b = self.beat()
        self.assertEqual((b["id"], b["label"]), ("setup-brain-no-local-server", "No servers found on this PC"))
        self.assertTrue(b["input"] and not b["secret"])
        self.h.stage("st.pillItem.submitted('192.168.0.5:8080')"); self.h.pump(250)
        t = self.cmds("brain_test")[-1]
        self.assertEqual((t["kind"], t["url"]), ("local", "http://192.168.0.5:8080"))

    # ---- talking, microphone, shortcut
    def test_how_to_talk_sets_the_real_wake_word_setting(self):
        self.ready()
        self.go("mic")
        b = self.beat()
        self.assertEqual(b["text"], "How do you want to talk to me?")
        self.assertEqual(self.h.run("root.alwaysOn"), False)
        self.act({"do": "howtalk", "mode": "name"})
        self.assertTrue(self.h.run("root.alwaysOn"))
        self.assertEqual(self.beat()["acts"][0], "Use typing only")

    def test_microphone_follows_the_daemon_and_hearing_you_unlocks_continue(self):
        self.ready()
        self.go("mic")
        self.act({"do": "howtalk", "mode": "key"})
        self.h.event("mic_devices", {"devices": [{"id": "hx", "name": "HyperX QuadCast", "default": True}], "selected": "hx", "permission": "unknown"}); self.h.pump(250)
        self.assertEqual(self.beat()["acts"], ["Use typing only", "Allow"])
        self.act({"do": "mic_allow"})
        self.assertTrue(any(m.get("probe") for m in self.cmds("mic_list")))
        self.h.event("perm", {"id": "mic", "status": "granted"})
        self.h.event("voice_status", {"phase": "downloading", "pct": 30, "detail": "142 of 480 MB"}); self.h.pump(250)
        b = self.beat()
        self.assertEqual(b["id"], "setup-speech-model")
        self.h.event("voice_status", {"phase": "ready"}); self.h.pump(200)
        self.assertEqual(self.beat()["acts"], ["Use typing only"])
        for lv in (0.3, 0.02, 0.3, 0.02):
            self.h.event("mic_level", {"level": lv, "peak": lv}); self.h.pump(100)
        b = self.beat()
        self.assertEqual((b["text"], b["acts"]), ("I can hear you.", ["Continue"]))

    def test_changing_the_shortcut_captures_keys_and_the_step_judges_it(self):
        self.ready()
        self.go("hotkey")
        self.h.event("hypr_binds", {"kind": "windows", "actions": [{"id": "talk", "label": "Talk", "chord": "Super+Space", "default": "Super+Space"}], "diff": "", "lines": []}); self.h.pump(250)
        self.h.event("hotkey_result", {"combo": "Super+Space", "ok": True}); self.h.pump(250)
        b = self.beat()
        self.assertEqual((b["id"], b["value"]), ("setup-talk-shortcut", "Super + Space"))
        self.act({"do": "hk_change"})
        self.assertEqual(self.beat()["id"], "setup-talk-shortcut-changing")
        ctrl_alt = 0x04000000 | 0x08000000
        flow = "root.bloomStageForTests().onboardingFlow"
        self.assertFalse(self.h.run("%s.keyDown({key: 0x20, modifiers: 0, isAutoRepeat: false}) && %s.capHint === ''" % (flow, flow)))      # space alone: refused with a hint
        self.assertEqual(self.h.run(flow + ".capHint"), "Add Ctrl, Alt, Shift or Super.")
        self.h.run("%s.keyDown({key: 0x20, modifiers: %d, isAutoRepeat: false})" % (flow, ctrl_alt)); self.h.pump(80)
        self.assertEqual(self.beat()["value"], "Ctrl + Alt + Space")
        self.h.run("%s.keyUp({key: 0x20, modifiers: %d, isAutoRepeat: false})" % (flow, ctrl_alt)); self.h.pump(200)
        probe = self.cmds("hotkey_probe")[-1]
        self.assertEqual((probe["combo"], probe["action"]), ("Ctrl+Alt+Space", "talk"))
        self.h.event("hotkey_result", {"combo": "Ctrl+Alt+Space", "ok": True}); self.h.pump(250)
        b = self.beat()
        self.assertEqual(b["value"], "Ctrl + Alt + Space")
        self.assertEqual(b["acts"], ["Change", "Keep the default", "Use this"])
        self.act({"do": "hk_use"})
        self.assertEqual(self.cmds("hotkeys_set")[-1]["chord"], "Ctrl+Alt+Space")

    # ---- spoken replies
    def test_spoken_replies_then_a_voice_that_plays_only_when_asked(self):
        self.ready()
        self.go("voicereply")
        self.h.event("tts_voices", {"available": True, "output": True, "voices": [{"id": "aria", "name": "Aria"}, {"id": "ryan", "name": "Ryan"}], "mode": "off", "sentence": "Your timer is set"}); self.h.pump(250)
        self.assertEqual(self.beat()["rows"], ["Off", "Short", "Full"])
        self.assertEqual(self.cmds("tts_preview"), [])
        self.act({"do": "talkback", "mode": "short"})
        b = self.beat()
        self.assertEqual((b["id"], b["sub"]), ("setup-choosing-a-voice", "Aria  ·  1 of 2"))
        self.assertEqual(self.cmds("tts_preview"), [])
        self.act({"do": "voice_next"})
        self.assertEqual(self.cmds("tts_preview")[-1]["voice"], "ryan")
        self.act({"do": "voice_keep"})
        self.assertEqual(self.cmds("tts_set")[-1], {"cmd": "tts_set", "mode": "short", "voice": "ryan"})

    # ---- permissions, connections, try, all set
    def test_permissions_ask_only_for_what_is_missing_then_connections(self):
        self.ready()
        self.go("connect")
        for i, st in (("screen_capture", "denied"), ("input_control", "granted"), ("notifications", "unknown")):
            self.h.event("perm", {"id": i, "status": st})
        self.h.pump(2200)
        self.assertEqual(self.beat()["text"], "Let Nimbus see your screen?")
        self.act({"do": "perm_allow"})
        self.assertEqual(self.cmds("perm_open_settings")[-1]["id"], "screen_capture")
        self.h.event("perm", {"id": "screen_capture", "status": "granted"}); self.h.pump(250)
        self.assertEqual(self.beat()["text"], "Show notifications?")          # click and type was already granted: not asked
        self.act({"do": "perm_no"})
        self.assertEqual(self.cmds("perm_dismiss")[-1]["id"], "notifications")
        self.assertEqual(self.beat()["id"], "setup-connections")

    def test_browser_pairing_code_comes_from_the_daemon(self):
        self.ready()
        self.go("connect")
        for i in ("screen_capture", "input_control", "notifications"):
            self.h.event("perm", {"id": i, "status": "granted"})
        self.h.event("pair", {"browsers": [{"id": "chrome", "name": "Chrome"}]}); self.h.pump(2200)
        b = self.beat()
        self.assertEqual((b["id"], b["acts"]), ("setup-connections", ["Skip", "Add to Chrome"]))
        self.act({"do": "pair_open"})
        self.assertEqual(self.cmds("pair_open")[-1]["browser"], "chrome")
        self.h.event("pair", {"browsers": [{"id": "chrome", "name": "Chrome"}], "code": "482913"}); self.h.pump(250)
        b = self.beat()
        self.assertEqual((b["label"], b["value"]), ("Type this in the extension", "482 913"))
        self.h.event("bridge", {"connected": True}); self.h.pump(250)
        self.assertEqual(self.beat()["id"], "setup-connections")

    def test_try_runs_for_real_then_all_set(self):
        self.ready()
        self.go("try")
        self.h.event("tryit", {"chips": [{"id": "timer", "label": "Set a timer for five minutes", "run": "timer five minutes"}], "last": None}); self.h.pump(250)
        b = self.beat()
        self.assertEqual((b["id"], b["rows"], b["acts"]), ("setup-try-it", ["Set a timer for five minutes"], ["Skip for now"]))
        self.act({"do": "try", "id": "timer", "text": "timer five minutes"})
        self.assertEqual(self.cmds("run")[-1]["text"], "timer five minutes")
        self.h.run("root.busy = true"); self.h.pump(250)
        self.assertNotEqual(self.beat()["id"], "setup-try-it", "while the sample runs the normal pills show its work")
        self.h.run("root.busy = false")
        self.h.event("first_win", {"id": "timer", "ms": 900}); self.h.event("tryit", {"chips": [], "last": {"n": 1, "id": "timer", "ok": True, "wins": 1}}); self.h.pump(300)
        self.assertEqual(self.beat()["acts"], ["Done"])
        self.act({"do": "try_done"})
        b = self.beat()
        self.assertEqual(b["id"], "setup-all-set")
        self.assertEqual(b["acts"], ["Open settings", "Done"])
        self.act({"do": "allset_done"})
        self.assertNotEqual(self.beat()["id"], "setup-all-set")


@unittest.skipUnless(HAVE, "PySide6 not installed")
class Care(unittest.TestCase):
    def setUp(self):
        self.h = H.Harness()
        self.h.exec("root.loadingModel = false; root.lstate = 'listening'")
        self.h.pump(300)
        del H.WARNINGS[:]

    def tearDown(self):
        self.assertEqual(H.WARNINGS, [], "QML warnings")
        self.h.close()

    def beat(self):
        return self.h.run("(function(b){ return {id: b.id, glyph: b.glyph, level: b.level, text: b.text, acts: b.acts.map(a => a.t)} })(root.bloomStageForTests().beat)")

    def card(self, d):
        self.h.event("card", d); self.h.pump(400)

    def test_water_card_is_a_glass_filled_to_today(self):
        self.card({"type": "info", "title": "Water", "kind": "water", "text": "Time for a glass of water. 5 of 8 glasses today.", "cups": 5, "goal": 8, "snooze_left": True, "at": time.time()})
        b = self.beat()
        self.assertEqual((b["id"], b["glyph"], b["level"], b["acts"]), ("water", "glass", 0.625, ["Later", "Had one"]))
        self.assertEqual(self.h.stage("st.beadsItem === undefined ? 0 : 1"), 1)
        self.assertAlmostEqual(self.h.stage("st.beadsItem.level"), 0.625)
        self.h.run("root.bloomStageForTests().runAct(root.bloomStageForTests().actByName('Had one'))"); self.h.pump(250)
        sent = [json.loads(x) for x in self.h.q("client", "o.writes")]
        self.assertEqual([m for m in sent if m.get("what") == "breaks_water"][0]["cmd"], "card")
        self.assertIsNone(self.h.run("root.card"), "the button answers the card and clears it")

    def test_eye_break_counts_back_and_then_offers_done(self):
        self.card({"type": "info", "title": "Eye break", "kind": "eye", "text": "Look 20 feet away.", "seconds": 20, "snooze_left": True, "at": time.time()})
        b = self.beat()
        self.assertEqual((b["id"], b["glyph"], b["acts"]), ("eye-break", "eye", ["Skip"]))
        self.assertTrue(self.h.stage("st.beat.countdown !== null"))
        self.assertEqual(self.h.stage("st.beat.countdown.text"), "back in")
        self.card({"type": "info", "title": "Eye break", "kind": "eye", "text": "Look 20 feet away.", "seconds": 20, "snooze_left": True, "at": time.time() - 30})
        self.assertEqual(self.beat()["acts"], ["Done"])

    def test_stretch_posture_break_and_the_bell(self):
        self.card({"type": "info", "title": "Stretch", "kind": "stretch", "text": "Stand up.", "snooze_left": True})
        self.assertEqual((self.beat()["id"], self.beat()["glyph"]), ("stretch-and-posture", "stretch"))
        self.card({"type": "break", "title": "Posture coach", "text": "A stretch might help.", "buttons": [{"label": "Snooze 30 min", "what": "posture_snooze"}, {"label": "Done", "what": "posture_done"}]})
        b = self.beat()
        # the posture coach uses the design's "Stretch and posture" state (stretch figure, Later / Done), not the cup
        self.assertEqual((b["id"], b["glyph"], b["acts"]), ("stretch-and-posture", "stretch", ["Later", "Done"]))
        self.card({"type": "ring", "kind": "reminder", "id": "r1", "label": "Call the dentist.", "snooze": True})
        b = self.beat()
        self.assertEqual((b["id"], b["glyph"], b["acts"]), ("reminder", "bell", ["In an hour", "Done"]))     # design/orb-bloom/Bloom.qml "Reminder"

    def test_other_info_cards_are_untouched(self):
        self.card({"type": "info", "title": "Nimbus updated", "text": "Now running version abc."})
        self.assertEqual(self.beat()["id"], "an-answer")


class Daemon(unittest.TestCase):
    """The card the daemon sends and what its buttons do (no Qt)."""
    def setUp(self):
        import datetime as dt, os, tempfile
        sys.path.insert(0, str(ROOT))
        import breaks
        self.breaks = breaks
        d = tempfile.mkdtemp()
        self.now = dt.datetime(2026, 12, 15, 10, 0).timestamp()
        self.cards = []
        self.old_emit = breaks._EMIT
        breaks._EMIT = lambda ev, data: self.cards.append((ev, data))
        self.e = breaks.Breaks(clock=lambda: self.now, idle=lambda: 0.0, context=lambda: "", deliver=breaks._deliver_default,
                               cfg_path=os.path.join(d, "c.json"), state_path=os.path.join(d, "s.json"))
        self.e.cfg["notify"] = False
        self.old_engine = breaks.ENGINE
        breaks.ENGINE = self.e

    def tearDown(self):
        self.breaks._EMIT = self.old_emit
        self.breaks.ENGINE = self.old_engine

    def test_water_card_carries_cups_and_goal(self):
        self.e.today()["water_ml"] = 1250
        self.e._fire("water", self.now)
        ev, c = self.cards[-1]
        self.assertEqual((ev, c["type"], c["kind"], c["cups"], c["goal"], c["snooze_left"]), ("card", "info", "water", 5.0, 8.0, True))
        self.assertEqual(c["at"], self.now)

    def test_eye_card_carries_its_seconds_and_stretch_stays_plain(self):
        self.e._fire("eye", self.now)
        self.assertEqual((self.cards[-1][1]["kind"], self.cards[-1][1]["seconds"]), ("eye", 20))
        self.e._fire("stretch", self.now)
        self.assertNotIn("cups", self.cards[-1][1])

    def test_card_buttons_answer_like_the_spoken_phrases(self):
        import quick
        said = []
        emit = lambda ev, d=None: said.append((ev, d))
        self.e._fire("water", self.now)
        quick.card_action("breaks_water", None, emit)
        self.assertEqual(self.e.today()["water_ml"], 250)
        self.e._fire("stretch", self.now)
        quick.card_action("breaks_later", None, emit)
        self.assertFalse(self.e.pending)
        self.e._fire("eye", self.now)
        quick.card_action("breaks_done", "eye", emit)
        self.assertEqual(self.e.today()["eye"], 1)
        self.assertTrue(all(ev == "say" for ev, _ in said))


if __name__ == "__main__":
    unittest.main()
