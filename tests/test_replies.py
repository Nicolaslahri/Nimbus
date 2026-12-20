import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import time
import unittest
from unittest import mock

import replies


class FakeBrain:
    def __init__(self, reply):
        self.reply, self.calls = reply, []

    def ask(self, content):
        self.calls.append(content)
        return self.reply

    def close(self):
        pass


class FakeHands:
    def __init__(self):
        self.pressed = []

    def keys(self, k):
        self.pressed.append(k)


class FakeBridge:
    def __init__(self, url="https://web.whatsapp.com/", up=True):
        self.up, self.url, self.calls = up, url, []

    def call(self, op, timeout=0, **kw):
        self.calls.append((op, kw))
        if op == "conversation":
            return {"url": self.url, "host": "web.whatsapp.com", "title": "WhatsApp", "selection": "",
                    "text": "Sam: are we still on for dinner tonight? I booked a table for 7 at the new place.\n" * 2,
                    "box": {"found": True, "value": ""}}
        if op == "state":
            return {"url": self.url}
        return {}


class FakeTask:
    def __init__(self, app="google-chrome", bridge=None, dry=False):
        self.d = mock.Mock(bridge=bridge or FakeBridge())
        self.dry, self.hands, self.said = dry, FakeHands(), ""
        self.app = app
        self.screen = mock.Mock(shot=lambda: "JPEG")
        self.typed = []
        self.raised = 0

    def windows(self):
        return [{"id": "0x1", "app": self.app, "title": "Sam", "focused": True}]

    def raise_browser(self, w):
        self.raised += 1

    def type_in(self, app, text, send=True):
        self.typed.append((app, text, send))
        return "ok"


def run_handle(task, reply, instruction=""):
    ev = []
    brain = FakeBrain(reply)
    replies.handle(task, "m", time.time(), instruction, lambda: brain, lambda k, v=None: ev.append((k, v)))
    return ev, brain


class Matching(unittest.TestCase):
    def test_requests(self):
        for t in ["reply to this", "Reply to this message", "draft a reply", "write a reply to him", "respond to this",
                  "Nimbus, reply to this email", "can you reply to her please", "answer this message", "write back"]:
            self.assertIsNotNone(replies.match(t), t)

    def test_instruction_kept(self):
        self.assertEqual(replies.match("reply saying I will be late"), "saying I will be late")
        self.assertEqual(replies.match("reply to this politely"), "politely")
        self.assertEqual(replies.match("reply to this"), "")

    def test_not_replies(self):
        for t in ["what is a reply", "how do I reply to a tweet", "reply all", "play some music", "open gmail",
                  "set a timer for 5 minutes", "answer: what is 2+2"]:
            self.assertIsNone(replies.match(t), t)

    def test_no_clash_with_instant_commands(self):
        import quick
        self.assertIsNone(quick.match("reply to this"))


class FollowUps(unittest.TestCase):
    def setUp(self):
        replies.clear()

    def test_nothing_without_a_draft(self):
        self.assertIsNone(replies.follow_up("send it"))

    def test_with_a_draft(self):
        replies._store("ok", {}, "", "", "")
        self.assertEqual(replies.follow_up("send it"), ("send", ""))
        self.assertEqual(replies.follow_up("Yes"), ("send", ""))
        self.assertEqual(replies.follow_up("Nimbus, cancel"), ("cancel", ""))
        self.assertEqual(replies.follow_up("edit it"), ("edit", ""))
        self.assertEqual(replies.follow_up("make it shorter")[0], "revise")
        self.assertEqual(replies.follow_up("more polite")[0], "revise")
        self.assertIsNone(replies.follow_up("more volume"))
        self.assertIsNone(replies.follow_up("open youtube"))

    def test_expires(self):
        replies._store("ok", {}, "", "", "")
        replies._draft["at"] -= replies.TTL + 1
        self.assertIsNone(replies.follow_up("send it"))


class Parsing(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(replies.parse({"reply": ' "Sure, see you!" ', "to": "Sam"}), ("Sure, see you!", "Sam", False))
        self.assertEqual(replies.parse({"reply": "Here is a draft: Hi", "needs_screen": True})[2], True)
        self.assertEqual(replies.parse(None), ("", "", False))
        self.assertEqual(replies.parse({"reply": 5}), ("", "", False))
        self.assertEqual(len(replies.parse({"reply": "x" * 5000})[0]), replies.MAX_DRAFT)

    def test_clip_keeps_the_end(self):
        text = "\n".join(f"line {i}" for i in range(2000))
        out = replies.clip(text, 500)
        self.assertLessEqual(len(out), 520)
        self.assertTrue(out.endswith("line 1999"))

    def test_note_uses_memory_voice(self):
        with mock.patch.object(replies.memory, "facts", return_value=["Writes short casual messages, no emoji", "Lives in Pune"]):
            note = replies.build_note("", {"app": "chrome", "text": "hi"})
        self.assertIn("Writes short casual messages, no emoji", note["what_you_know_about_the_user"]["how_the_user_writes"])
        self.assertIn("Lives in Pune", note["what_you_know_about_the_user"]["other_facts"])
        self.assertEqual(note["conversation"], "hi")


class Drafting(unittest.TestCase):
    def setUp(self):
        replies.clear()
        p = mock.patch.object(replies.memory, "facts", return_value=[])
        p.start()
        self.addCleanup(p.stop)

    def test_browser_draft_shows_card_and_sends_nothing(self):
        t = FakeTask()
        ev, brain = run_handle(t, {"reply": "Yes, 7 works!", "to": "Sam"}, "")
        cards = [v for k, v in ev if k == "card"]
        self.assertEqual(cards[0]["type"], "reply")
        self.assertEqual(cards[0]["text"], "Yes, 7 works!")
        self.assertEqual(replies.pending()["text"], "Yes, 7 works!")
        self.assertEqual(t.hands.pressed, [])
        self.assertEqual(t.typed, [])
        self.assertFalse([c for c in t.d.bridge.calls if c[0] == "type"])
        self.assertEqual(len(brain.calls[0]), 1)  # page text was enough: no screenshot sent

    def test_app_uses_screenshot(self):
        t = FakeTask(app="discord", bridge=FakeBridge(up=False))
        ev, brain = run_handle(t, {"reply": "on my way"})
        self.assertEqual(brain.calls[0][0]["type"], "image")
        self.assertEqual(replies.pending()["target"]["kind"], "app")

    def test_nothing_to_reply_to(self):
        t = FakeTask()
        ev, _ = run_handle(t, {"reply": "", "needs_screen": True})
        self.assertIsNone(replies.pending())
        self.assertTrue([v for k, v in ev if k == "exit" and not v["ok"]])

    def test_model_failure(self):
        t = FakeTask()
        brain = mock.Mock(ask=mock.Mock(side_effect=RuntimeError("down")))
        ev = []
        replies.handle(t, "m", time.time(), "", lambda: brain, lambda k, v=None: ev.append((k, v)))
        self.assertIsNone(replies.pending())
        self.assertTrue([v for k, v in ev if k == "exit" and not v["ok"]])

    def test_revise_replaces_draft(self):
        t = FakeTask()
        run_handle(t, {"reply": "Yes, 7 works for me, thanks for booking!"})
        ev, brain = [], FakeBrain({"reply": "7 works!"})
        replies.revise(t, "m", time.time(), "shorter", lambda: brain, lambda k, v=None: ev.append((k, v)))
        self.assertEqual(replies.pending()["text"], "7 works!")
        note = brain.calls[0][-1]["text"]
        self.assertIn("your_previous_draft", note)
        self.assertEqual(t.hands.pressed, [])


class Sending(unittest.TestCase):
    def setUp(self):
        replies.clear()
        self.ev = []
        self.emit = lambda k, v=None: self.ev.append((k, v))

    def draft(self, task):
        run_handle(task, {"reply": "Yes, 7 works!"})
        return replies.pending()

    def act(self, task, what, arg=None):
        d = replies.pending()
        replies.card_action(None, what, arg or {"id": d["id"]}, self.emit, lambda: task)

    def test_send_types_then_presses_enter(self):
        t = FakeTask()
        self.draft(t)
        self.act(t, "reply_send")
        typed = [c for c in t.d.bridge.calls if c[0] == "type"]
        self.assertEqual(typed[0][1], {"n": "reply", "text": "Yes, 7 works!", "enter": False})
        self.assertEqual(t.hands.pressed, ["enter"])
        self.assertIsNone(replies.pending())

    def test_send_uses_text_edited_on_the_card(self):
        t = FakeTask()
        self.draft(t)
        d = replies.pending()
        self.act(t, "reply_send", {"id": d["id"], "text": "Yes. 7."})
        self.assertEqual([c for c in t.d.bridge.calls if c[0] == "type"][0][1]["text"], "Yes. 7.")

    def test_edit_never_presses_enter(self):
        t = FakeTask()
        self.draft(t)
        self.act(t, "reply_edit")
        self.assertEqual(t.hands.pressed, [])
        self.assertTrue([c for c in t.d.bridge.calls if c[0] == "type"])
        self.assertIsNone(replies.pending())

    def test_cancel_types_nothing(self):
        t = FakeTask()
        self.draft(t)
        self.act(t, "reply_cancel")
        self.assertEqual(t.hands.pressed, [])
        self.assertFalse([c for c in t.d.bridge.calls if c[0] == "type"])
        self.assertIsNone(replies.pending())
        self.assertIn(("say", "Cancelled. Nothing was sent"), self.ev)

    def test_page_changed_refuses(self):
        t = FakeTask()
        self.draft(t)
        t.d.bridge.url = "https://web.whatsapp.com/other-chat"
        t.d.bridge.url = "https://example.com/"
        self.act(t, "reply_send")
        self.assertEqual(t.hands.pressed, [])
        self.assertFalse([c for c in t.d.bridge.calls if c[0] == "type"])
        self.assertTrue(replies.pending())  # still there to retry
        self.assertTrue(any("did not send" in str(v) for k, v in self.ev if k == "say"))

    def test_app_send_goes_through_type_in(self):
        t = FakeTask(app="discord", bridge=FakeBridge(up=False))
        run_handle(t, {"reply": "on my way"})
        self.act(t, "reply_send")
        self.assertEqual(t.typed, [("discord", "on my way", True)])

    def test_app_edit_is_not_sent(self):
        t = FakeTask(app="discord", bridge=FakeBridge(up=False))
        run_handle(t, {"reply": "on my way"})
        self.act(t, "reply_edit")
        self.assertEqual(t.typed, [("discord", "on my way", False)])

    def test_dry_run_sends_nothing(self):
        t = FakeTask(dry=True)
        self.draft(t)
        self.act(t, "reply_send")
        self.assertEqual(t.hands.pressed, [])
        self.assertFalse([c for c in t.d.bridge.calls if c[0] == "type"])

    def test_stale_card_is_ignored(self):
        t = FakeTask()
        self.draft(t)
        replies.card_action(None, "reply_send", {"id": "old"}, self.emit, lambda: t)
        self.assertEqual(t.hands.pressed, [])
        self.assertTrue(replies.pending())

    def test_spoken_send_it(self):
        t = FakeTask()
        self.draft(t)
        self.assertTrue(replies.handle_follow_up(t, "m", time.time(), "send", "", lambda: None, self.emit, lambda: t))
        self.assertEqual(t.hands.pressed, ["enter"])

    def test_failed_type_in_keeps_draft(self):
        t = FakeTask(app="discord", bridge=FakeBridge(up=False))
        run_handle(t, {"reply": "hi"})
        t.type_in = lambda a, x, s=True: "FAILED: no open discord window"
        self.act(t, "reply_send")
        self.assertTrue(replies.pending())


class Wiring(unittest.TestCase):
    def test_nimbusd_hooks(self):
        import nimbusd
        src = open(nimbusd.__file__, encoding="utf-8").read()
        self.assertIn("replies.card_action", src)
        self.assertIn("self.reply_request(model, t0)", src)
        self.assertTrue(hasattr(nimbusd.Task, "reply_request"))


if __name__ == "__main__":
    unittest.main()
