import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import unittest

import dictation as d


class FakeTyper(d.Typer):
    """Records what would be typed, and keeps a model of the field so tests can check the result."""
    name = "fake"

    def __init__(self):
        self.calls, self.field, self.sel = [], "", 0

    def available(self):
        return True

    def type_text(self, s):
        self.calls.append(("type", s))
        if self.sel:
            self.field, self.sel = self.field[:-self.sel], 0
        self.field += s

    def backspace(self, n):
        self.calls.append(("bs", n))
        k = self.sel or n
        self.field, self.sel = self.field[:-k], 0

    def select_back(self, n):
        self.calls.append(("sel", n))
        self.sel = n

    def newline(self, soft=False):
        self.calls.append(("nl", soft))
        self.field += "\n"


def session(ask=None, window=None, cfg=None):
    t = FakeTyper()
    s = d.Dictation(typer=t, ask=ask, window=lambda: window, cfg=cfg)
    s.start()
    return s, t


def kinds(text, **kw):
    return [(o.kind, o.text) if o.text else o.kind for o in d.parse_utterance(text, **kw)]


class Grammar(unittest.TestCase):
    def test_plain_text(self):
        self.assertEqual(kinds("hello there"), [("text", "hello there")])

    def test_commands_alone(self):
        for said, kind in (("Scratch that.", "scratch"), ("delete that", "delete"), ("Select last sentence.", "select_sentence"),
                           ("capitalize that", "capitalize"), ("New line.", "newline"), ("new paragraph", "paragraph"),
                           ("Stop dictation.", "stop"), ("put that back", "redo")):
            self.assertEqual(kinds(said), [kind], said)

    def test_new_line_inside_text(self):
        self.assertEqual(kinds("dear Sam new line thanks for the note"),
                         [("text", "dear Sam"), "newline", ("text", "thanks for the note")])

    def test_destructive_commands_need_a_pause(self):
        # these are ordinary sentences, not commands
        self.assertEqual(kinds("I will delete that file tomorrow"), [("text", "I will delete that file tomorrow")])
        self.assertEqual(kinds("please scratch that itch"), [("text", "please scratch that itch")])
        self.assertEqual(kinds("we should stop dictation errors"), [("text", "we should stop dictation errors")])

    def test_command_set_off_by_pauses(self):
        self.assertEqual(kinds("see you at six, scratch that, see you at seven"),
                         [("text", "see you at six,"), "scratch", ("text", "see you at seven")])
        self.assertEqual(kinds("send it tonight scratch that."), [("text", "send it tonight"), "scratch"])

    def test_punctuation_words(self):
        self.assertEqual(kinds("hello comma world period"), [("text", "hello, world.")])
        self.assertEqual(kinds("are you coming question mark"), [("text", "are you coming?")])
        self.assertEqual(kinds("she said open quote hi close quote"), [("text", 'she said "hi"')])
        self.assertEqual(kinds("note open paren draft close paren"), [("text", "note (draft)")])
        self.assertEqual(kinds("well hyphen known"), [("text", "well-known")])

    def test_punctuation_words_can_be_off(self):
        self.assertEqual(kinds("hello comma world", punctuation_words=False), [("text", "hello comma world")])

    def test_no_double_mark_when_whisper_already_wrote_it(self):
        self.assertEqual(kinds("hello, comma world"), [("text", "hello, world")])

    def test_leading_punctuation_word_is_just_a_word(self):
        self.assertEqual(kinds("period of time"), [("text", "period of time")])

    def test_spell_out(self):
        self.assertEqual(kinds("my name is spell out n i m b u s"), [("text", "my name is"), ("spell", "NIMBUS")])
        self.assertEqual(kinds("spell out N-I-M."), [("spell", "NIM")])
        self.assertEqual(kinds("spell out alpha bravo charlie then more"), [("spell", "ABC"), ("text", "then more")])
        self.assertEqual(kinds("spell out ab", spell_case="lower"), [("text", "spell out ab")])
        self.assertEqual(kinds("spell out j o e", spell_case="lower"), [("spell", "joe")])

    def test_spell_without_letters_is_text(self):
        self.assertEqual(kinds("spell it out loud"), [("text", "spell it out loud")])

    def test_start_stop_phrases(self):
        self.assertTrue(d.START_RE.match("Start dictation."))
        self.assertTrue(d.START_RE.match("dictation mode"))
        self.assertTrue(d.STOP_RE.match("stop dictation mode"))
        self.assertFalse(d.START_RE.match("start dictation on the new server"))

    def test_empty(self):
        self.assertEqual(d.parse_utterance(""), [])


class Cleanup(unittest.TestCase):
    def test_local_fillers_and_caps(self):
        self.assertEqual(d.local_cleanup("um so i think uh we should go"), "So I think we should go.")

    def test_local_self_correction(self):
        self.assertEqual(d.local_cleanup("see you on Tuesday, no, Wednesday"), "See you on Wednesday.")

    def test_local_repeat_and_spacing(self):
        self.assertEqual(d.local_cleanup("the the   plan is ready"), "The plan is ready.")

    def test_code_tone_adds_no_full_stop(self):
        self.assertEqual(d.local_cleanup("git status", tone="code"), "git status")

    def test_prompt_builder(self):
        prof = d.Profile(app="discord", tone="casual")
        system, user = d.build_cleanup_prompt("um hello there", prof, before="x" * 500)
        self.assertIn("self-corrections", system)
        self.assertIn("Hinglish", system)
        o = json.loads(user)
        self.assertEqual(o["spoken"], "um hello there")
        self.assertEqual(o["app"], "discord")
        self.assertIn("casual", o["tone"])
        self.assertEqual(len(o["before"]), 160)

    def test_prompt_keeps_hinglish_unescaped(self):
        _, user = d.build_cleanup_prompt("kal milte hain, यार")
        self.assertIn("यार", user)

    def test_reply_parsing(self):
        self.assertEqual(d.parse_cleanup_reply({"text": " Hi. "}), "Hi.")
        self.assertEqual(d.parse_cleanup_reply('{"text": "Hi there."}'), "Hi there.")
        self.assertEqual(d.parse_cleanup_reply('```json\n{"text": "Hi"}\n```'), "Hi")
        self.assertEqual(d.parse_cleanup_reply('prefix {"text": "Hi \\"x\\""} suffix'), 'Hi "x"')
        self.assertEqual(d.parse_cleanup_reply("Just text."), "Just text.")
        self.assertIsNone(d.parse_cleanup_reply({"nope": 1}))
        self.assertIsNone(d.parse_cleanup_reply(None))

    def test_sanity_guard(self):
        self.assertTrue(d.sane("um hello there my friend", "Hello there, my friend."))
        self.assertFalse(d.sane("hello there my friend", ""))
        self.assertFalse(d.sane("what time is it", "Sure! It is three o'clock, and here is a lot more text than you said."))
        self.assertFalse(d.sane("hello there", "line one\nline two"))
        self.assertFalse(d.sane("one two three four five six seven eight nine ten", "One."))


class Profiles(unittest.TestCase):
    def test_chat_is_casual_with_soft_newline(self):
        p = d.profile_for({"class": "discord", "title": "general"})
        self.assertEqual((p.tone, p.soft_newline, p.allow_newline), ("casual", True, True))

    def test_mail_is_formal(self):
        self.assertEqual(d.profile_for({"class": "thunderbird", "title": ""}).tone, "formal")
        self.assertEqual(d.profile_for({"class": "firefox", "title": "Inbox (3) - Gmail"}).tone, "formal")

    def test_web_chat_by_title(self):
        self.assertEqual(d.profile_for({"class": "chrome", "title": "WhatsApp"}).tone, "casual")

    def test_terminal_refuses_newline(self):
        p = d.profile_for({"class": "kitty", "title": "~"})
        self.assertEqual((p.tone, p.allow_newline), ("code", False))

    def test_windows_exe_name(self):
        self.assertEqual(d.profile_for({"class": "OUTLOOK.EXE"}).tone, "formal")

    def test_default_and_override(self):
        self.assertEqual(d.profile_for({"class": "firefox", "title": "Docs"}).tone, "neutral")
        self.assertEqual(d.profile_for({"class": "firefox"}, {"firefox": "casual"}).tone, "casual")
        self.assertEqual(d.profile_for(None).tone, "neutral")


class Session(unittest.TestCase):
    def test_types_cleaned_text_without_model(self):
        s, t = session()
        r = s.handle("um hello world")
        self.assertEqual(t.field, "Hello world.")
        self.assertEqual((r.via, r.typed), ("local", "Hello world."))

    def test_model_cleanup_is_used_and_gets_context(self):
        seen = []

        def ask(system, user):
            seen.append(json.loads(user))
            return {"text": "See you on Wednesday."}
        s, t = session(ask=ask, window={"class": "thunderbird"})
        r = s.handle("see you on Tuesday no Wednesday")
        self.assertEqual(t.field, "See you on Wednesday.")
        self.assertEqual(r.via, "model")
        self.assertEqual(seen[0]["app"], "thunderbird")
        self.assertIn("professional", seen[0]["tone"])

    def test_bad_model_answer_falls_back_to_local(self):
        s, t = session(ask=lambda sy, u: {"text": "Sure! Here is a very long answer nobody asked for at all today."})
        r = s.handle("um what is up")
        self.assertEqual(r.via, "local")
        self.assertEqual(t.field, "What is up.")

    def test_model_error_and_timeout_fall_back(self):
        def boom(sy, u):
            raise RuntimeError("down")
        s, t = session(ask=boom)
        s.handle("um we should go home")
        self.assertEqual(t.field, "We should go home.")
        import time
        s2, t2 = session(ask=lambda sy, u: (time.sleep(1), {"text": "late"})[1], cfg={"model_timeout": 0.05})
        s2.handle("hello there my friend")
        self.assertEqual(t2.field, "Hello there my friend.")

    def test_short_utterance_skips_model(self):
        called = []
        s, t = session(ask=lambda sy, u: called.append(1) or {"text": "x"})
        s.handle("hi there")
        self.assertEqual(called, [])
        self.assertEqual(t.field, "Hi there.")

    def test_spacing_between_utterances(self):
        s, t = session()
        s.handle("hello there")
        s.handle("how are you")
        self.assertEqual(t.field, "Hello there. How are you.")

    def test_scratch_that_removes_last_insertion(self):
        s, t = session()
        s.handle("first sentence here")
        s.handle("second sentence here")
        r = s.handle("scratch that")
        self.assertEqual(t.field, "First sentence here.")
        self.assertIn("Took back", r.note)
        s.handle("delete that")
        self.assertEqual(t.field, "")
        s.handle("delete that")   # nothing left: no crash, no stray backspace
        self.assertEqual(t.calls[-1][0], "bs")
        self.assertEqual(s.last_inserted(), "")

    def test_scratch_in_same_breath_cancels_preceding_words(self):
        s, t = session()
        s.handle("see you at six, scratch that, see you at seven")
        self.assertEqual(t.field, "See you at seven.")
        self.assertNotIn("bs", [c[0] for c in t.calls])  # nothing was typed then taken back

    def test_put_that_back(self):
        s, t = session()
        s.handle("keep this text")
        s.handle("scratch that")
        s.handle("put that back")
        self.assertEqual(t.field, "Keep this text.")

    def test_new_line_and_paragraph(self):
        s, t = session()
        s.handle("dear Sam new paragraph thanks a lot")
        self.assertEqual(t.field, "Dear Sam.\n\nThanks a lot.")
        s.handle("scratch that")
        self.assertEqual(t.field, "Dear Sam.\n\n")

    def test_chat_new_line_is_soft(self):
        s, t = session(window={"class": "discord"})
        s.handle("hello new line there")
        self.assertIn(("nl", True), t.calls)
        s2, t2 = session(window={"class": "firefox"})
        s2.handle("hello new line there")
        self.assertIn(("nl", False), t2.calls)

    def test_no_enter_in_terminal(self):
        s, t = session(window={"class": "kitty"})
        r = s.handle("ls new line")
        self.assertFalse([c for c in t.calls if c[0] == "nl"])
        self.assertIn("terminals", r.note)

    def test_text_never_contains_newlines_typed_raw(self):
        s, t = session(ask=lambda sy, u: {"text": "line one\nline two"})
        s.handle("line one and line two please")
        self.assertTrue(all("\n" not in c[1] for c in t.calls if c[0] == "type"))

    def test_select_last_sentence_then_delete(self):
        s, t = session()
        s.handle("first one is here. second one is here.")
        s.handle("select last sentence")
        self.assertEqual(t.calls[-1], ("sel", len("second one is here.")))
        s.handle("delete that")
        self.assertEqual(t.field, "First one is here.")

    def test_select_then_type_replaces(self):
        s, t = session()
        s.handle("I like cats. I like dogs.")
        s.handle("select last sentence")
        s.handle("we love birds")
        self.assertEqual(t.field, "I like cats. We love birds.")
        self.assertEqual(s.tail(), "I like cats. We love birds.")

    def test_capitalize_last_word_and_selection(self):
        s, t = session(cfg={"punctuation_words": False})
        s.handle("meet me in paris")
        s.handle("capitalize that")
        self.assertEqual(t.field, "Meet me in Paris.")
        s.handle("select last sentence")
        s.handle("capitalize that")
        self.assertEqual(t.field, "Meet Me In Paris.")

    def test_spell_out_types_letters_verbatim(self):
        s, t = session()
        s.handle("my tag is spell out n i m b u s")
        self.assertEqual(t.field, "My tag is NIMBUS")

    def test_stop_dictation(self):
        events = []
        t = FakeTyper()
        s = d.Dictation(typer=t, emit=lambda ev, data: events.append((ev, data)))
        s.start()
        r = s.handle("thanks a lot stop dictation")
        self.assertTrue(r.stopped)
        self.assertFalse(s.active)
        self.assertEqual(t.field, "Thanks a lot.")
        self.assertFalse(events[-1][1]["active"])
        self.assertFalse(s.handle("more words").ok)

    def test_once_works_while_off(self):
        t = FakeTyper()
        s = d.Dictation(typer=t)
        self.assertEqual(s.handle("hello there", once=True).typed, "Hello there.")

    def test_typer_failure_reported_not_raised(self):
        class Bad(FakeTyper):
            def type_text(self, s):
                raise d.TyperError("boom")
        s = d.Dictation(typer=Bad())
        s.start()
        r = s.handle("hello there")
        self.assertFalse(r.ok)
        self.assertIn("boom", r.error)

    def test_no_typer_available(self):
        s = d.Dictation(typer=d.Typer())
        self.assertFalse(s.start().ok)
        self.assertFalse(s.active)

    def test_history_cap(self):
        s, t = session()
        for i in range(d.Dictation.HISTORY + 20):
            s.handle("ok")
        self.assertLessEqual(len(s.chunks), d.Dictation.HISTORY)


class Adapters(unittest.TestCase):
    def linux(self, have, wayland=True):
        calls = []
        ty = d.LinuxTyper(run=lambda cmd, **kw: calls.append(cmd), which=lambda b: b if b in have else None,
                          env={"WAYLAND_DISPLAY": "wayland-1"} if wayland else {})
        return ty, calls

    def test_prefers_wtype_on_wayland(self):
        ty, calls = self.linux({"wtype", "ydotool"})
        self.assertEqual(ty.name, "wtype")
        ty.type_text("hi यार")
        ty.backspace(3)
        ty.select_back(2)
        ty.newline(soft=True)
        ty.newline()
        self.assertEqual(calls, [["wtype", "--", "hi यार"],
                                 ["wtype", "-k", "BackSpace", "-k", "BackSpace", "-k", "BackSpace"],
                                 ["wtype", "-M", "shift", "-k", "Left", "-k", "Left", "-m", "shift"],
                                 ["wtype", "-M", "shift", "-k", "Return", "-m", "shift"],
                                 ["wtype", "-k", "Return"]])

    def test_ydotool_fallback_and_clipboard_for_unicode(self):
        ty, calls = self.linux({"ydotool", "wl-copy"})
        self.assertEqual(ty.name, "ydotool")
        ty.type_text("hello")
        ty.backspace(1)
        ty.select_back(1)
        ty.newline(soft=True)
        self.assertEqual(calls[0], ["ydotool", "type", "-d", "4", "-H", "4", "--", "hello"])
        self.assertEqual(calls[1], ["ydotool", "key", "14:1", "14:0"])
        self.assertEqual(calls[2], ["ydotool", "key", "42:1", "105:1", "105:0", "42:0"])
        self.assertEqual(calls[3], ["ydotool", "key", "42:1", "28:1", "28:0", "42:0"])
        import unittest.mock as m
        with m.patch("time.sleep"):
            ty.type_text("यार")
        self.assertEqual(calls[4], ["wl-copy"])
        self.assertEqual(calls[5], ["ydotool", "key", "29:1", "47:1", "47:0", "29:0"])

    def test_xdotool_only_on_x11(self):
        ty, calls = self.linux({"xdotool"}, wayland=False)
        self.assertEqual(ty.name, "xdotool")
        ty.newline(soft=True)
        self.assertEqual(calls, [["xdotool", "key", "--clearmodifiers", "shift+Return"]])
        self.assertEqual(self.linux({"xdotool"}, wayland=True)[0].name, "none")

    def test_nothing_installed(self):
        ty, _ = self.linux(set())
        self.assertFalse(ty.available())
        with self.assertRaises(d.TyperError):
            ty.type_text("x")

    def test_large_backspace_is_chunked(self):
        ty, calls = self.linux({"wtype"})
        ty.backspace(450)
        self.assertEqual([c.count("BackSpace") for c in calls], [200, 200, 50])

    def test_windows_adapter_uses_sendinput_helpers(self):
        typed, taps = [], []
        ty = d.WindowsTyper(type_fn=typed.append, tap_fn=lambda *v, repeat=1: taps.append((v, repeat)))
        ty.type_text("hello\nthere")
        ty.backspace(5)
        ty.select_back(4)
        ty.newline(soft=True)
        ty.newline()
        self.assertEqual(typed, ["hello there"])
        self.assertEqual(taps, [((0x08,), 5), ((0x10, 0x25), 4), ((0x10, 0x0D), 1), ((0x0D,), 1)])

    def test_mac_adapter_scripts(self):
        calls = []
        ty = d.MacTyper(run=lambda cmd, **kw: calls.append(cmd), which=lambda b: b)
        self.assertTrue(ty.available())
        ty.type_text('say "hi"')
        ty.newline(soft=True)
        self.assertIn('keystroke "say \\"hi\\""', calls[0][-1])
        self.assertIn("using shift down", calls[1][-1])
        self.assertFalse(d.MacTyper(which=lambda b: None).available())

    def test_http_asker_parses_reply(self):
        import unittest.mock as m
        resp = m.MagicMock()
        resp.__enter__.return_value = resp
        resp.read.return_value = json.dumps({"choices": [{"message": {"content": '{"text": "Hi."}'}}]}).encode()
        with m.patch("urllib.request.urlopen", return_value=resp) as up:
            out = d.http_asker({"url": "http://x/v1", "model": "q"})("sys", "usr")
        self.assertEqual(out, {"text": "Hi."})
        self.assertEqual(up.call_args[0][0].full_url, "http://x/v1/chat/completions")


class DaemonHook(unittest.TestCase):
    """nimbusd routes dictation commands and, while dictation is on, always-on speech to dictation.py."""

    def daemon(self):
        import threading
        from unittest import mock
        import nimbusd
        dm = object.__new__(nimbusd.Daemon)
        dm.cfg, dm.dict, dm.dict_gate, dm.dict_lock = {"dictation": {"ai": False}}, None, None, threading.Lock()
        dm._typer = FakeTyper()
        real = d.default_typer
        self.addCleanup(setattr, d, "default_typer", real)
        d.default_typer = lambda: dm._typer
        return dm, nimbusd, mock

    def test_toggle_text_and_stop_phrase(self):
        dm, nimbusd, mock = self.daemon()
        with mock.patch.object(nimbusd, "emit") as em, mock.patch.object(nimbusd.desktop, "active_window", return_value=None):
            dm.dictation_cmd({"action": "toggle"})
            self.assertTrue(dm.dict.active)
            dm.heard({"text": "um hello there"})      # always-on speech while dictating: typed, not run as a task
            self.assertEqual(dm._typer.field, "Hello there.")
            dm.start({"text": "stop dictation"})     # typed or said as a request
            self.assertFalse(dm.dict.active)
            self.assertTrue(any(c.args[0] == "dictation" and c.args[1]["active"] is False for c in em.call_args_list))

    def test_missing_typer_says_so(self):
        dm, nimbusd, mock = self.daemon()
        dm._typer = d.Typer()
        with mock.patch.object(nimbusd, "emit") as em:
            dm.dictation_cmd({"action": "start"})
        self.assertFalse(dm.dict.active)
        self.assertEqual(em.call_args_list[-1].args[0], "say")


if __name__ == "__main__":
    unittest.main()
