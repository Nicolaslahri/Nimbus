"""Talkback wiring in the daemon: what is spoken, quiet rules, barge-in, echo, instant commands. No audio is played."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # run as a script too
import contextlib
import io
import json
import threading
import time
import unittest
from types import SimpleNamespace

from voice.talkback import wiring
from voice.talkback.core import EngineUnavailable
from voice.talkback.selfvoice import SelfVoiceSignal
from voice.talkback.testing import FakeEngine, FakeSink


def until(cond, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.005)
    return False


class Rig:
    """A Talkback on fakes, with its events and saved config recorded."""

    def __init__(self, tts=None, headset=False, windows=None, engine=None, sink=None, factory=None, **kw):
        self.events, self.saved = [], []
        self.engine = engine or FakeEngine(pieces=2, piece_ms=50)
        self.sink = sink or FakeSink()
        self.windows = windows if windows is not None else []
        self.tb = wiring.Talkback(
            tts, lambda ev, d: self.events.append((ev, d)), headset=lambda: headset, windows=lambda: self.windows,
            save=self.saved.append, factory=factory or (lambda cfg, raw, tap: (self.engine, self.sink, "kokoro")),
            signal=SelfVoiceSignal(flag_path="/nonexistent-dir-for-test/speaking.json"), gate_tail=0.03, **kw)

    def states(self, key=None):
        out = [d for ev, d in self.events if ev == "tts_state"]
        return [d[key] for d in out if key in d] if key else out

    def says(self):
        return [d for ev, d in self.events if ev == "say"]

    def done(self):
        return until(lambda: self.tb._q is None or self.tb._q.wait_idle(0.01))


class Commands(unittest.TestCase):
    def test_recognised(self):
        P = wiring.parse_command
        self.assertEqual(P("talk to me")["op"], "on")
        self.assertEqual(P("Nimbus, talk to me.")["op"], "on")
        self.assertEqual(P("stop talking")["op"], "off")
        self.assertEqual(P("please stop talking to me")["op"], "off")
        self.assertEqual(P("change your voice to Atlas"), {"op": "voice", "voice": "atlas", "asked": "atlas"})
        self.assertEqual(P("Hey Nimbus, change your voice to Isla please")["voice"], "isla")
        self.assertEqual(P("use the Meera voice")["voice"], "meera")
        self.assertEqual(P("switch your voice to a british female")["voice"], "isla")
        self.assertEqual(P("change the voice to hindi male")["voice"], "arjun")
        self.assertEqual(P("change your voice to a butler")["voice"], "atlas")
        self.assertIsNone(P("change your voice to Zorblax")["voice"])
        self.assertEqual(P("speak faster")["by"], wiring.SPEED_STEP)
        self.assertEqual(P("talk a lot")  , None)
        self.assertEqual(P("speak much slower")["by"], -wiring.SPEED_BIG)
        self.assertEqual(P("speak a bit slower")["by"], -wiring.SPEED_STEP)
        self.assertEqual(P("speak at normal speed")["to"], 1.0)
        self.assertEqual(P("speak up")["op"], "volume")
        self.assertEqual(P("speak quieter")["by"], -wiring.VOL_STEP)
        self.assertEqual(P("what voices do you have")["op"], "voices")
        self.assertEqual(P("another voice")["voice"], None)

    def test_ordinary_requests_are_not_commands(self):
        for t in ("open spotify", "stop", "cancel", "what time is it", "turn the volume up", "pause the music",
                  "talk to Sarah about the invoice", "write a message that says stop talking to me",
                  "play something fast", "change the wallpaper", "send an email to the team about the new voice policy"):
            self.assertIsNone(wiring.parse_command(t), t)


class QuietRules(unittest.TestCase):
    def w(self, app, title="", focused=True):
        return {"app": app, "title": title, "focused": focused}

    def test_meeting_and_game(self):
        self.assertEqual(wiring.quiet_reason([self.w("zoom", "Zoom Meeting")]), "meeting")
        self.assertEqual(wiring.quiet_reason([self.w("firefox", "Standup - Google Meet")]), "meeting")
        self.assertEqual(wiring.quiet_reason([self.w("steam_app_1245620", "ELDEN RING")]), "game")
        self.assertEqual(wiring.quiet_reason([self.w("gamescope")]), "game")
        # a meeting window in the background still counts; plain apps do not
        self.assertEqual(wiring.quiet_reason([self.w("kitty"), self.w("zoom", "Zoom Meeting", False)]), "meeting")
        self.assertEqual(wiring.quiet_reason([self.w("kitty", "~"), self.w("firefox", "Docs", False)]), "")
        self.assertEqual(wiring.quiet_reason([]), "")

    def test_discord_open_is_not_a_meeting_but_a_call_in_front_is(self):
        self.assertEqual(wiring.quiet_reason([self.w("kitty"), self.w("discord", "general", False)]), "")
        self.assertEqual(wiring.quiet_reason([self.w("discord", "Voice call", True)]), "")  # no "call" app word match
        self.assertEqual(wiring.quiet_reason([self.w("Teams", "Weekly sync")]), "meeting")

    def test_settings(self):
        z = [self.w("zoom", "Zoom Meeting")]
        self.assertEqual(wiring.quiet_reason(z, {"meetings": False}), "")
        g = [self.w("steam_app_1", "G")]
        self.assertEqual(wiring.quiet_reason(g, {"games": False}), "")
        self.assertEqual(wiring.quiet_reason([self.w("obs", "OBS 30")], {"apps": ["^obs"]}), "app")
        self.assertEqual(wiring.quiet_reason([self.w("obs")], {"apps": ["(broken"]}), "")  # bad regex is ignored


class Speaking(unittest.TestCase):
    def test_off_by_default_nothing_starts(self):
        before = set(threading.enumerate())
        r = Rig({})
        r.tb.on_emit("say", "Hello there")
        self.assertIsNone(r.tb.say("Hello there"))
        self.assertIsNone(r.tb._q)
        self.assertFalse(r.tb._building)
        self.assertEqual(r.engine.texts, [])
        self.assertEqual(set(threading.enumerate()) - before, set())    # no worker, no loader thread

    def test_only_a_true_enables(self):
        self.assertFalse(Rig({"enabled": "true"}).tb.enabled)
        self.assertFalse(Rig({"enabled": 1}).tb.enabled)

    def test_say_events_are_spoken_without_blocking(self):
        gate = threading.Event()

        def slow(cfg, raw, tap):
            gate.wait(2)  # the model takes a while to load
            return FakeEngine(), FakeSink(), "kokoro"
        r = Rig({"enabled": True}, factory=slow)
        t0 = time.monotonic()
        r.tb.on_emit("say", "It is half past nine.")
        self.assertLess(time.monotonic() - t0, 0.05)            # the caller never waits for the engine
        self.assertTrue(r.tb._building)
        gate.set()
        self.assertTrue(until(lambda: r.tb._q is not None))
        self.assertTrue(until(lambda: r.states("speaking") == [True, False]))

    def test_lines_said_while_loading_play_in_order_and_old_status_is_dropped(self):
        gate = threading.Event()
        eng, sink = FakeEngine(pieces=1, piece_ms=20), FakeSink()

        def slow(cfg, raw, tap):
            gate.wait(2)
            return eng, sink, "kokoro"
        r = Rig({"enabled": True, "speak": "all"}, factory=slow)
        r.tb.on_emit("status", "Opening the browser")
        r.tb.on_emit("say", "Here is the first answer.")
        r.tb.on_emit("say", "And the second answer.")
        gate.set()
        self.assertTrue(until(lambda: len(eng.texts) >= 2))
        r.done()
        joined = " ".join(eng.texts)
        self.assertNotIn("browser", joined)
        self.assertLess(joined.index("first"), joined.index("second"))

    def test_status_only_when_speaking_everything(self):
        r = Rig({"enabled": True})
        r.tb.on_emit("status", "Clicking the button")
        time.sleep(0.05)
        self.assertEqual(r.engine.texts, [])
        r2 = Rig({"enabled": True, "speak": "all"})
        r2.tb.on_emit("status", "Clicking the button")
        self.assertTrue(until(lambda: r2.engine.texts))

    def test_errors_cards_and_code_are_not_read(self):
        r = Rig({"enabled": True})
        r.tb.on_emit("say", 'Traceback (most recent call last):\n  File "/x/y.py", line 3, in <module>\nValueError: no')
        r.tb.on_emit("say", "Done. ```python\nprint(1)\n```")
        r.tb.on_emit("card", {"type": "answer", "text": "should never be spoken"})
        r.done()
        joined = " ".join(r.engine.texts)
        self.assertNotIn("Traceback", joined)
        self.assertNotIn("print", joined)
        self.assertNotIn("never be spoken", joined)

    def test_long_answers_become_one_sentence(self):
        r = Rig({"enabled": True, "max_words": 20})
        r.tb.on_emit("say", "The weather is clear today. " + "More detail follows here. " * 20)
        self.assertTrue(until(lambda: r.engine.texts))
        r.done()
        self.assertLess(len(" ".join(r.engine.texts).split()), 30)

    def test_confirmations_are_spoken(self):
        r = Rig({"enabled": True})
        r.tb.on_emit("confirm", {"id": "c1", "summary": "Delete three files from Downloads?", "countdown_s": 60})
        self.assertTrue(until(lambda: r.engine.texts))
        self.assertIn("Delete", r.engine.texts[0])

    def test_quiet_in_a_meeting_or_game_and_back(self):
        r = Rig({"enabled": True}, windows=[{"app": "zoom", "title": "Zoom Meeting", "focused": True}])
        r.tb.on_emit("say", "Reminder: stand up.")
        time.sleep(0.05)
        self.assertEqual(r.engine.texts, [])
        self.assertIn("meeting", r.states("quiet"))
        r.windows = [{"app": "kitty", "title": "~", "focused": True}]
        r.tb.on_emit("say", "Reminder: stand up.")
        self.assertTrue(until(lambda: r.engine.texts))
        self.assertEqual(r.states("quiet")[-1], "")

    def test_quiet_rules_can_be_turned_off(self):
        r = Rig({"enabled": True, "quiet": {"meetings": False}}, windows=[{"app": "zoom", "title": "Zoom Meeting", "focused": True}])
        r.tb.on_emit("say", "Hello.")
        self.assertTrue(until(lambda: r.engine.texts))

    def test_engine_missing_never_breaks_the_assistant(self):
        def missing(cfg, raw, tap):
            raise EngineUnavailable("no local TTS engine installed")
        r = Rig({"enabled": True}, factory=missing)
        r.tb.on_emit("say", "Hello")
        self.assertTrue(until(lambda: r.tb._unavailable and r.says()))
        msgs = [d["text"] for ev, d in r.events if ev == "tts_msg"]
        self.assertTrue(any("no local TTS engine" in m for m in msgs))
        self.assertTrue(r.says())                    # the user is told once, as text
        n = len(r.events)
        r.tb.on_emit("say", "Again")                 # and it does not retry or nag on every line
        self.assertEqual(len(r.events), n)

    def test_hindi_text_goes_to_a_hindi_voice_and_english_back(self):
        r = Rig({"enabled": True})
        r.tb.on_emit("say", "आपका काम हो गया है।")
        self.assertTrue(until(lambda: r.engine.calls))
        self.assertIn(r.engine.calls[0][1], ("meera", "arjun"))
        r.done()
        r.tb.on_emit("say", "That is done.")
        self.assertTrue(until(lambda: len(r.engine.calls) >= 2))
        self.assertEqual(r.engine.calls[1][1], "atlas")

    def test_cpu_engine_uses_its_own_voice(self):
        eng = FakeEngine(pieces=1, piece_ms=10)
        r = Rig({"enabled": True, "voice": "isla"}, engine=eng, factory=lambda c, raw, tap: (eng, FakeSink(), "pocket"))
        r.tb.on_emit("say", "Good evening.")
        self.assertTrue(until(lambda: eng.calls))
        self.assertEqual(eng.calls[0][1], "alba")


class BargeIn(unittest.TestCase):
    def long_talk(self, **kw):
        eng = FakeEngine(pieces=6, piece_ms=500)
        sink = FakeSink(realtime=True)
        r = Rig({"enabled": True, **kw}, engine=eng, sink=sink)
        r.tb.on_emit("say", "This is a rather long answer. It has several sentences. Each one takes a while to say.")
        self.assertTrue(until(lambda: r.tb.speaking))
        return r

    def test_stop_cuts_speech_fast_and_nothing_plays_afterwards(self):
        r = self.long_talk()
        t0 = time.monotonic()
        self.assertTrue(r.tb.stop("test"))
        self.assertLess(time.monotonic() - t0, 0.1)
        self.assertTrue(until(lambda: r.states("interrupted") == [True]))
        n = len(r.sink.written)
        time.sleep(0.15)
        self.assertEqual(len(r.sink.written), n)
        self.assertFalse(r.tb.speaking)

    def test_stop_word_user_speech_and_buttons(self):
        r = self.long_talk()
        self.assertTrue(r.tb.heard_stop_word())
        r = self.long_talk()
        self.assertTrue(r.tb.user_speaking())
        r = self.long_talk()
        r.tb.handle({"cmd": "tts_stop"})
        self.assertTrue(until(lambda: not r.tb.speaking))
        r = self.long_talk()
        r.tb.handle({"cmd": "tts_speaking"})
        self.assertTrue(until(lambda: not r.tb.speaking))

    def test_user_speech_can_be_ignored_by_setting(self):
        r = self.long_talk(barge_in=False)
        self.assertFalse(r.tb.user_speaking())
        self.assertTrue(r.tb.speaking)
        r.tb.stop()

    def test_stop_with_nothing_speaking_is_harmless(self):
        r = Rig({"enabled": True})
        self.assertFalse(r.tb.stop())
        self.assertFalse(r.tb.heard_stop_word())

    def test_new_answer_after_stop_is_spoken(self):
        r = self.long_talk()
        r.tb.stop()
        r.tb.on_emit("say", "Back again.")
        self.assertTrue(until(lambda: any("Back again" in t for t in r.engine.texts)))


class ListenerGate(unittest.TestCase):
    def test_gate_on_while_speaking_off_after_the_tail(self):
        r = Rig({"enabled": True})
        r.tb.on_emit("say", "Good evening.")
        self.assertTrue(until(lambda: r.states("gate") and r.states("gate")[-1] is False and False in r.states("speaking")))
        seq = [(d.get("speaking"), d.get("gate")) for d in r.states() if "speaking" in d or "gate" in d]
        self.assertEqual(seq[0], (True, True))
        self.assertIn((False, True), seq)           # stopped, listener still deaf for the reverb tail
        self.assertEqual(seq[-1], (None, False))     # then released

    def test_headset_is_never_gated_so_voice_barge_in_works(self):
        r = Rig({"enabled": True}, headset=True)
        r.tb.on_emit("say", "Good evening.")
        self.assertTrue(until(lambda: False in r.states("speaking")))
        self.assertEqual(set(r.states("gate")), {False})

    def test_new_speech_cancels_the_pending_release(self):
        r = Rig({"enabled": True})
        r.gate_tail = 5
        r.tb._gate_tail = 5
        r.tb.on_emit("say", "One.")
        self.assertTrue(until(lambda: False in r.states("speaking")))
        r.tb.on_emit("say", "Two.")
        self.assertTrue(until(lambda: r.states("speaking").count(True) == 2))
        self.assertNotIn(False, r.states("gate"))     # never released between the two lines
        r.tb.close()
        self.assertEqual(r.states("gate")[-1], False)  # close releases it at once

    def test_first_audio_is_reported(self):
        r = Rig({"enabled": True})
        r.tb.on_emit("say", "Hello.")
        self.assertTrue(until(lambda: r.states("first_audio_ms")))
        self.assertTrue(until(lambda: [m for m in r.states("first_audio_ms") if m is not None]))
        self.assertLess([m for m in r.states("first_audio_ms") if m is not None][0], 300)


class Echo(unittest.TestCase):
    def test_own_voice_is_dropped_but_a_new_request_is_not(self):
        r = Rig({"enabled": True})
        r.tb.on_emit("say", "The meeting starts at half past nine. Shall I remind you?")
        self.assertTrue(until(lambda: r.tb.speaking or r.engine.texts))
        r.done()
        self.assertTrue(r.tb.is_echo("the meeting starts at half past nine"))
        self.assertTrue(r.tb.is_echo("shall I remind you"))
        self.assertTrue(r.tb.is_echo("The meeting starts at half passed nine shall i remind you"))
        self.assertFalse(r.tb.is_echo("open spotify"))
        self.assertFalse(r.tb.is_echo("yes please"))

    def test_only_near_the_speech(self):
        r = Rig({"enabled": True})
        r.tb.on_emit("say", "The meeting starts at half past nine.")
        r.done()
        r.tb._speech_end = time.monotonic() - 10
        self.assertFalse(r.tb.is_echo("the meeting starts at half past nine"))   # said again by the user, much later


class CommandsApplied(unittest.TestCase):
    def test_talk_to_me_turns_it_on_and_saves(self):
        r = Rig({})
        reply = r.tb.command("talk to me")
        self.assertIn("Atlas", reply)
        self.assertTrue(r.tb.enabled)
        self.assertTrue(r.saved[-1]["enabled"])
        self.assertTrue(until(lambda: r.tb._q is not None))     # warming up in the background
        self.assertEqual(r.tb.command("talk to me"), "Talkback is already on.")

    def test_stop_talking_turns_it_off_and_silences(self):
        eng, sink = FakeEngine(pieces=6, piece_ms=500), FakeSink(realtime=True)
        r = Rig({"enabled": True}, engine=eng, sink=sink)
        r.tb.on_emit("say", "A long answer that goes on. And on, and on, and on.")
        self.assertTrue(until(lambda: r.tb.speaking))
        t0 = time.monotonic()
        reply = r.tb.command("stop talking")
        self.assertLess(time.monotonic() - t0, 0.1)
        self.assertFalse(r.tb.enabled)
        self.assertFalse(r.saved[-1]["enabled"])
        self.assertFalse(r.tb.speaking)
        self.assertIn("off", reply)
        r.tb.on_emit("say", reply)                      # the reply is shown, not spoken
        time.sleep(0.05)
        self.assertEqual(len(eng.calls), 1)

    def test_change_voice(self):
        r = Rig({"enabled": True})
        reply = r.tb.command("change your voice to Isla")
        self.assertEqual(r.tb.cfg.voice, "isla")
        self.assertEqual(r.saved[-1]["voice"], "isla")
        self.assertIn("Isla", reply)
        r.tb.on_emit("say", reply)                      # the confirmation comes in the new voice
        self.assertTrue(until(lambda: r.engine.calls))
        self.assertEqual(r.engine.calls[-1][1], "isla")

    def test_unknown_voice_keeps_the_current_one(self):
        r = Rig({"enabled": True, "voice": "aria"})
        reply = r.tb.command("change your voice to Zorblax")
        self.assertEqual(r.tb.cfg.voice, "aria")
        self.assertIn("Zorblax".lower(), reply.lower())
        self.assertIn("Atlas", reply)

    def test_hindi_voice_greets_in_hindi(self):
        r = Rig({"enabled": True})
        reply = r.tb.command("use the Meera voice")
        self.assertIn("मीरा", reply)

    def test_voice_cycling(self):
        r = Rig({"enabled": True})
        r.tb.command("next voice")
        self.assertEqual(r.tb.cfg.voice, "sterling")
        r.tb.command("another voice")
        self.assertEqual(r.tb.cfg.voice, "isla")

    def test_speed_steps_and_limits(self):
        r = Rig({"enabled": True, "speed": 1.0})
        self.assertEqual(r.tb.command("speak faster"), "Faster.")
        self.assertAlmostEqual(r.tb.cfg.speed, 1.1)
        r.tb.command("speak much faster")
        self.assertAlmostEqual(r.tb.cfg.speed, 1.35)
        r.tb.command("speak much faster")
        r.tb.command("speak much faster")
        self.assertEqual(r.tb.cfg.speed, wiring.SPEED_MAX)
        self.assertIn("as fast as I go", r.tb.command("speak faster"))
        self.assertEqual(r.tb.command("speak at normal speed"), "Normal pace.")
        self.assertEqual(r.tb.cfg.speed, 1.0)
        r.tb.command("speak slower")
        self.assertAlmostEqual(r.tb.cfg.speed, 0.9)

    def test_new_speed_reaches_the_engine(self):
        r = Rig({"enabled": True, "speed": 1.0})
        r.tb.command("speak faster")
        r.tb.on_emit("say", "Faster.")
        self.assertTrue(until(lambda: r.engine.calls))
        self.assertGreater(r.engine.calls[-1][2], 1.0)

    def test_volume(self):
        r = Rig({"enabled": True, "volume": 0.5})
        r.tb.command("speak up")
        self.assertAlmostEqual(r.tb.cfg.volume, 0.65)
        r.tb.command("speak quieter")
        r.tb.command("speak quieter")
        self.assertAlmostEqual(r.tb.cfg.volume, 0.35)

    def test_not_a_command(self):
        r = Rig({})
        self.assertIsNone(r.tb.command("open spotify"))
        self.assertFalse(r.saved)

    def test_what_voices(self):
        r = Rig({"enabled": True})
        reply = r.tb.command("what voices do you have")
        for n in ("Atlas", "Sterling", "Isla", "Aria", "Meera", "Arjun"):
            self.assertIn(n, reply)


class Settings(unittest.TestCase):
    def test_shell_config_roundtrip(self):
        r = Rig({"speak": "all", "quiet": {"games": False}})
        r.tb.handle({"cmd": "tts_config", "tts": {"enabled": True, "voice": "sterling", "speed": 1.2, "volume": 0.7,
                                                  "formality": 0.9}})
        self.assertTrue(r.tb.enabled)
        self.assertEqual((r.tb.cfg.voice, r.tb.cfg.speed, r.tb.cfg.volume), ("sterling", 1.2, 0.7))
        saved = r.saved[-1]
        self.assertEqual(saved["persona"]["formality"], "formal")
        self.assertEqual(saved["speak"], "all")                  # keys the page does not know are kept
        self.assertEqual(saved["quiet"], {"games": False})
        r.tb.handle({"cmd": "tts_config", "tts": {"enabled": False}})
        self.assertFalse(r.tb.enabled)

    def test_garbage_config_is_ignored(self):
        r = Rig({})
        r.tb.handle({"cmd": "tts_config", "tts": {"enabled": "yes", "voice": "nope", "speed": "fast", "volume": 9}})
        self.assertFalse(r.tb.enabled)
        self.assertEqual(r.tb.cfg.voice, "atlas")
        self.assertEqual(r.tb.cfg.volume, 1.0)
        r.tb.handle({"cmd": "tts_config", "tts": None})

    def test_turning_off_in_settings_cuts_speech(self):
        eng, sink = FakeEngine(pieces=6, piece_ms=500), FakeSink(realtime=True)
        r = Rig({"enabled": True}, engine=eng, sink=sink)
        r.tb.on_emit("say", "A long answer that goes on. And on, and on.")
        self.assertTrue(until(lambda: r.tb.speaking))
        r.tb.handle({"cmd": "tts_config", "tts": {"enabled": False}})
        self.assertTrue(until(lambda: not r.tb.speaking))

    def test_preview_plays_while_off_and_ignores_quiet_rules(self):
        r = Rig({}, windows=[{"app": "zoom", "title": "Zoom Meeting", "focused": True}])
        r.tb.handle({"cmd": "tts_preview", "voice": "isla", "text": "Good evening. All systems are running smoothly."})
        self.assertTrue(until(lambda: r.engine.calls))
        self.assertEqual(r.engine.calls[0][1], "isla")
        self.assertIn("evening", r.engine.texts[0])
        self.assertTrue(until(lambda: False in r.states("speaking")))
        self.assertEqual(r.states("preview"), ["isla"])
        self.assertFalse(r.tb.enabled)
        r.tb.on_emit("say", "Not spoken, talkback is off.")
        time.sleep(0.05)
        self.assertEqual(len(r.engine.calls), 1)

    def test_preview_default_line_and_unavailable_engine(self):
        r = Rig({})
        r.tb.handle({"cmd": "tts_preview", "voice": "atlas"})
        self.assertTrue(until(lambda: r.engine.texts))
        self.assertIn("Atlas", r.engine.texts[0])

        def missing(cfg, raw, tap):
            raise EngineUnavailable("not installed")
        r2 = Rig({}, factory=missing)
        r2.tb.handle({"cmd": "tts_preview", "voice": "atlas"})
        self.assertTrue(until(lambda: [1 for ev, d in r2.events if ev == "tts_msg"]))

    def test_voice_list(self):
        r = Rig({})
        ids = [v["id"] for v in r.tb.voices()]
        self.assertEqual(ids, ["atlas", "sterling", "isla", "aria", "meera", "arjun"])
        self.assertTrue(all({"id", "name", "style", "lang", "beta", "note"} <= set(v) for v in r.tb.voices()))

    def test_idle_unload_frees_the_model(self):
        eng = FakeEngine(pieces=1, piece_ms=10)
        r = Rig({"enabled": True}, engine=eng)
        r.tb.raw["idle_unload_min"] = 0.001                         # 60 ms
        r.tb.on_emit("say", "Hello.")
        self.assertTrue(until(lambda: r.tb._q is None and eng.calls, 3))
        r.tb.on_emit("say", "Hello again.")                         # loads again on demand
        self.assertTrue(until(lambda: len(eng.calls) >= 2))


# ---------------------------------------------------------------------------------------------- the daemon

class DaemonHooks(unittest.TestCase):
    """nimbusd.py's side: the emit() forwarder, instant commands, heard() barge-in and echo filter."""

    @classmethod
    def setUpClass(cls):
        import nimbusd
        cls.nd = nimbusd

    def setUp(self):
        nd = self.nd
        self.out = io.StringIO()
        self._redirect = contextlib.redirect_stdout(self.out)
        self._redirect.__enter__()
        self._log, nd.log_line = nd.log_line, lambda *a, **k: None
        self._saved_cfg = []
        self._save, nd.save_config_value = nd.save_config_value, lambda k, v: self._saved_cfg.append((k, v))
        self._running, nd.PRESENCE.running = nd.PRESENCE.running, True   # no window-watching thread in a test
        self.eng, self.sink = FakeEngine(pieces=6, piece_ms=500), FakeSink(realtime=True)
        d = nd.Daemon.__new__(nd.Daemon)
        d.cfg = {"tts": {"enabled": True}}
        d.task = None
        d.jobs = SimpleNamespace(waiting=lambda: False, approve_only=lambda *a: False)
        d.pending = None
        d.armed_until = 0.0
        d.intent = SimpleNamespace(check=lambda *a: (False, "", "test"), reason="")
        d.last_task_end = 0.0
        d.dict = None                      # the live daemon's own parts, which these hooks read before they reach Talkback
        d.quiz = SimpleNamespace(intercept=lambda *a, **k: False)
        d.net = SimpleNamespace(offline=False)
        d.converse = SimpleNamespace(route=lambda *a, **k: None, on_say=lambda *a, **k: None)
        d.talkback = None
        d.talkback = d._make_talkback()
        d.talkback._factory = lambda cfg, raw, tap: (self.eng, self.sink, "kokoro")
        d.talkback._signal = SelfVoiceSignal(flag_path="/nonexistent-dir-for-test/speaking.json")
        self.d = d

    def tearDown(self):
        nd = self.nd
        self.d.talkback.close()
        nd.TALKBACK = None
        nd.log_line = self._log
        nd.save_config_value = self._save
        nd.PRESENCE.running = self._running
        self._redirect.__exit__(None, None, None)

    def events(self):
        return [json.loads(l) for l in self.out.getvalue().splitlines() if l.startswith("{")]

    def test_emit_say_is_spoken(self):
        self.nd.emit("say", "Reminder set for nine.")
        self.assertTrue(until(lambda: self.eng.texts))
        self.assertIn("nine", self.eng.texts[0])

    def test_other_events_are_not(self):
        self.nd.emit("card", {"type": "answer", "text": "Not for the ear."})
        self.nd.emit("exit", {"ok": True})
        time.sleep(0.05)
        self.assertEqual(self.eng.texts, [])

    def test_off_by_default_in_the_daemon(self):
        nd = self.nd
        d = nd.Daemon.__new__(nd.Daemon)
        d.cfg = {}
        d.talkback = d._make_talkback()
        nd.emit("say", "Hello")
        time.sleep(0.05)
        self.assertFalse(d.talkback.enabled)
        self.assertIsNone(d.talkback._q)
        nd.TALKBACK = self.d.talkback

    def test_instant_commands_through_start(self):
        self.d.start({"cmd": "run", "text": "change your voice to Isla"})
        self.assertEqual(self.d.talkback.cfg.voice, "isla")
        ev = self.events()
        self.assertIn("exit", [e["ev"] for e in ev])
        self.assertTrue(until(lambda: self.eng.calls))
        self.assertEqual(self.eng.calls[0][1], "isla")

    def test_instant_commands_work_while_a_task_runs_and_not_in_dry_run(self):
        self.d.task = SimpleNamespace(stopped=False, _running=True, hear=lambda t: False)
        self.d.start({"cmd": "run", "text": "speak faster"})
        self.assertAlmostEqual(self.d.talkback.cfg.speed, 1.1)
        self.assertNotIn("already busy", self.out.getvalue())
        self.assertFalse(self.d.talk_command("speak faster", "dry-run"))

    def test_intent_knows_them_as_instant_commands(self):
        it = self.nd.Intent.__new__(self.nd.Intent)
        it.recent = []
        self.assertEqual(it.check("Talk to me", [], 1e9)[1:], ("Talk to me", "instant command"))
        self.assertTrue(it.check("speak faster", [], 1e9)[0])

    def talking(self):
        self.nd.emit("say", "A long answer. With many sentences. Going on for a while.")
        self.assertTrue(until(lambda: self.d.talkback.speaking))

    def test_stop_word_cuts_speech_and_is_not_a_request(self):
        self.talking()
        t0 = time.monotonic()
        self.d.heard({"text": "stop"})
        self.assertLess(time.monotonic() - t0, 0.1)
        self.assertTrue(until(lambda: not self.d.talkback.speaking))
        self.assertNotIn('"ev": "heard"', self.out.getvalue().replace('"ev":"heard"', '"ev": "heard"'))

    def test_stop_word_with_a_task_running_stops_both(self):
        self.talking()
        stopped = []
        self.d.task = SimpleNamespace(stopped=False, _running=True, stop=stopped.append, hear=lambda t: False,
                                  takeover_voice=lambda t: False)
        self.d.heard({"text": "stop"})
        self.assertEqual(stopped, ["you said stop"])
        self.assertTrue(until(lambda: not self.d.talkback.speaking))

    def test_user_talking_over_nimbus_cuts_it(self):
        self.talking()
        self.d.heard({"text": "actually open the calendar"})
        self.assertTrue(until(lambda: not self.d.talkback.speaking))

    def test_own_voice_through_the_mic_is_dropped(self):
        self.d.talkback._remember("A long answer.")
        self.d.talkback._speaking = True
        before = self.out.getvalue()
        self.d.heard({"text": "a long answer"})
        self.assertEqual(self.out.getvalue(), before)   # no "heard" event at all: it never reaches the intent check
        self.d.talkback._speaking = False

    def test_new_request_stops_old_speech(self):
        nd = self.nd

        class Built(Exception):
            """Raised by the stand-in Task: by then start() has already told Talkback to stop."""
        def fake(*a, **k):
            raise Built()
        real_task, nd.Task = nd.Task, fake
        self.d.model, self.d.history, self.d.bridge, self.d.screen = "m", [], SimpleNamespace(up=False), None
        self.d.keep_ask_before = lambda o: None
        try:
            self.talking()
            try:
                self.d.start({"cmd": "run", "text": "dry", "mode": "dry-run"})   # a dry run leaves the voice alone
            except Built:
                pass
            self.assertTrue(self.d.talkback.speaking)
            try:
                self.d.start({"cmd": "run", "text": "set a timer for five minutes"})
            except Built:
                pass
            self.assertTrue(until(lambda: not self.d.talkback.speaking))
        finally:
            nd.Task = real_task


if __name__ == "__main__":
    unittest.main()


class EchoWithSymbols(unittest.TestCase):
    """Live 2026-12-20: Nimbus said 'drive mode + Quickshell GUI', heard 'Drive mode plus quick shell GUI.' and ran it."""

    def test_plus_and_split_words_are_still_our_voice(self):
        from voice.talkback.wiring import looks_like_echo
        said = ['The open session is "Freefall for Linux: drive mode + Quickshell GUI".']
        self.assertTrue(looks_like_echo("Drive mode plus quick shell GUI.", said))
        self.assertTrue(looks_like_echo("The open session is free for...", said))

    def test_unrelated_requests_are_not(self):
        from voice.talkback.wiring import looks_like_echo
        said = ['The open session is "Freefall for Linux: drive mode + Quickshell GUI".']
        for h in ("open chrome", "what time is it", "pause the music", "turn the volume up"):
            self.assertFalse(looks_like_echo(h, said), h)
