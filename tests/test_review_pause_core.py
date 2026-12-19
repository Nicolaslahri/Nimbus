"""Review pause core: settings, phrase lexicons, the countdown state machine, hooks. Nothing real is sent or moved."""
import os
import sys
import threading
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import review_pause as rp  # noqa: E402
from review_types import Candidate, Target  # noqa: E402


class FakeClock:
    """wait() advances time instead of sleeping; `events` maps a time to a callback fired when it is reached."""
    def __init__(self):
        self.t, self.events = 100.0, []

    def now(self):
        return self.t

    def wall_ms(self):
        return int(self.t * 1000)

    def wait(self, cv, timeout):
        self.t += timeout
        for ev in list(self.events):
            if self.t >= ev[0]:
                self.events.remove(ev)
                ev[1]()


class FakeHover:
    def __init__(self, pointer=(10, 20), verify=True):
        self.pointer, self.ok, self.away, self.released, self.begun = pointer, verify, False, 0, None

    def begin(self, target, kind="pixel", seconds=5.0):
        self.begun = (target, kind, seconds)

        class R:
            pass
        r = R()
        r.pointer, r.rect = self.pointer, (0, 0, 50, 20)
        return r

    def verify(self):
        return self.ok

    def moved_away(self, tol=24):
        return self.away

    def release(self):
        self.released += 1


class FakeTask:
    def __init__(self, text="", cfg=None, dry=False):
        self.text, self.dry, self.stopped = text, dry, False
        self.cv = threading.Condition()
        self.review_cfg = cfg if cfg is not None else {}
        self.instant = rp.parse_instant(text).instant
        self.pause, self.events, self.clock = None, [], FakeClock()
        self.emit = lambda ev, d: self.events.append((ev, d))
        self.learn_calls = []

    def kinds(self):
        return [e for e, _ in self.events]


def kb(task, category="message", label="Sending…", window=""):
    """What nimbusd does: `before` stashes the detector's verdict, `keyboard_pause` runs it just before Enter."""
    task.kb_cand = Candidate(category=category, label=label, short="send", target=Target(), keyboard=True)
    return rp.keyboard_pause(task, category, label, window)


class NoLearn:
    def record(self, *a):
        pass

    def suggest(self, *a):
        return None

    def forget(self):
        pass


def cand(cat="email", kb=False, **t):
    return Candidate(category=cat, label="Sending to Rahul…", short="send", target=Target(**t), keyboard=kb)


class Base(unittest.TestCase):
    def setUp(self):
        rp.LEARNER = NoLearn()
        rp.ACTIVE_WINDOW = None
        self.addCleanup(setattr, rp, "LEARNER", None)


class Settings(Base):
    def test_defaults(self):
        s = rp.Settings.load({})
        self.assertTrue(s.enabled)
        self.assertEqual(s.seconds, 5.0)
        self.assertEqual(s.seconds_for("email"), 5.0)
        self.assertEqual(len(s.categories), 9)

    def test_clamp_and_junk(self):
        s = rp.Settings.load({"review_pause": {"seconds": 99, "enabled": "yes", "hover": 3,
                                               "categories": {"email": False, "bogus": True},
                                               "category_seconds": {"git": -4, "bogus": 2, "post": "x"}}})
        self.assertEqual(s.seconds, 10.0)
        self.assertTrue(s.enabled and s.hover)
        self.assertFalse(s.categories["email"])
        self.assertNotIn("bogus", s.categories)
        self.assertEqual(s.category_seconds, {"git": 0.0})
        self.assertEqual(s.seconds_for("email"), 0.0)       # category off
        self.assertEqual(s.seconds_for("git"), 0.0)
        self.assertEqual(rp.Settings.load({"seconds": float("nan")}).seconds, 5.0)
        self.assertEqual(rp.Settings.load({"seconds": True}).seconds, 5.0)
        self.assertEqual(rp.Settings.load("junk").seconds, 5.0)

    def test_master_off_and_roundtrip(self):
        s = rp.Settings.load({"enabled": False})
        self.assertEqual(s.seconds_for("post"), 0.0)
        s2 = rp.Settings.load(s.to_dict())
        self.assertEqual(s.to_dict(), s2.to_dict())
        self.assertEqual(set(s.ui_dict()) >= {"enabled", "seconds", "categories", "hover", "learn"}, True)

    def test_patch_and_save(self):
        saved, evs, cfg = {}, [], {}
        rp.apply_settings(cfg, {"seconds": 3, "categories": {"git": False}}, lambda k, v: saved.update({k: v}),
                          lambda e, d: evs.append((e, d)))
        self.assertEqual(saved["review_pause"]["seconds"], 3.0)
        self.assertFalse(saved["review_pause"]["categories"]["git"])
        self.assertTrue(saved["review_pause"]["categories"]["email"])
        self.assertEqual(evs[0][0], "review_settings")
        self.assertEqual(cfg["review_pause"]["seconds"], 3.0)
        evs.clear()
        saved.clear()
        rp.apply_settings(cfg, None, lambda k, v: saved.update({k: v}), lambda e, d: evs.append((e, d)))
        self.assertEqual((saved, evs[0][1]["seconds"]), ({}, 3.0))     # no patch: report only

    def test_forget(self):
        calls = []
        rp.LEARNER = type("L", (), {"forget": lambda self: calls.append(1)})()
        rp.apply_settings({}, {"forget": True}, lambda k, v: calls.append("saved"), None)
        self.assertEqual(calls, [1])


EN_YES = ["just send it", "Just send it!", "just send", "just post it", "just submit it", "just do it", "just merge it",
          "just publish that", "send it now", "send now", "send it right now", "send it right away", "send it immediately",
          "send it instantly", "send it straight away", "send it at once", "send it asap", "post it now", "post now",
          "submit it now", "publish it now", "reply now", "merge it now", "do it now", "no need to check",
          "no need to review", "no need to confirm", "no need to double check", "no need to wait", "no need to pause",
          "don't wait", "do not wait", "don't pause", "don't hold", "don't check", "don't review", "no pause",
          "no countdown", "without waiting", "without checking", "without reviewing", "without pausing",
          "without the pause", "without the countdown", "skip the pause", "skip the countdown", "skip the check",
          "skip the review", "skip the hover", "skip pause", "go ahead and send", "go ahead and post", "go ahead and submit",
          "send it already", "post already", "fire it off", "fire off", "fire away", "yolo",
          "email rahul that I am late, just send it", "write to priya and send it now please",
          "send an email to rahul saying hi and no need to check", "send the email now", "send the message now",
          "just send the email", "send this immediately", "send the reply right now", "reply to him and just send it",
          "type hello and send it right away", "compose it, don't wait, send it", "just do it please",
          "post it immediately", "submit the form instantly", "send the email to rahul right now",
          "message rahul hi and send it asap", "send directly", "please just send it",
          "he said no, just send it", "I don't want to wait, just send it",
          "send hi to rahul without waiting", "post the comment, no need to review", "just send it now",
          "Just. Send. It.", "SEND IT NOW", "send it NOW!!!", ]
EN_NO = ["send it", "send an email to Rahul", "don't send it now", "do not send it now", "send it later",
         "send it tomorrow", "send it after lunch", "wait before sending", "do not post that yet", "never send it now",
         "I'll send it later", "send me the file", "just send me the file", "just send me", "what is the weather",
         "open gmail", "reply to rahul", "send hi to rahul", "post this on twitter", "don't just send it",
         "please send it to Rahul", "email rahul", "submit the form", "send it later tonight", "do it later",
         "do it", "now what", "what should I do now", "send", "just kidding", "send a quick note to rahul",
         "send it after the meeting", "not now send it", "can you send it", "cant send it now", "wont send it now",
         "should I send it", "i did not send it now", "never just send it", "send the email to rahul",
         "reply all", "post", "submit", "comment on the video", "merge the PR", "book a table",
         "send it now tomorrow", "send it now later", ]

HI_YES = ["seedha bhej do", "seedha bhej de", "sidha bhej do", "sidhe bhej do", "seedhe bhejo", "seedha post kar do",
          "seedha submit kar", "seedha kar do", "direct bhej do", "turant bhej do", "turant bhejo", "abhi bhej do",
          "abhi bhejo", "jaldi bhej do", "jaldi bhejo", "foran bhej do", "fatafat bhej do", "ekdum bhej do", "ek dum bhej do",
          "abhi post kar do", "turant submit kar do", "abhi kar do", "bhej do abhi", "bhej do turant", "bhej de seedha",
          "bhej dena jaldi", "bina ruke bhej do", "bina rukke bhej do", "bina dekhe bhej do", "bina check kiye bhej do",
          "bina pooche bhej do", "bina puchhe bhej do", "check mat karo bhej do", "wait mat karo", "ruko mat",
          "ruk mat", "rukna mat", "pause mat karo", "dekhne ki zaroorat nahi", "dekhne ki zarurat nahi",
          "check karne ki zaroorat nahi", "pehle dekhne ki zaroorat nahi", "jaise hai waise bhej do",
          "jaise hai waise hi bhej do", "jaldi se bhej do", "jaldi bhej", "bhej hi do", "bhej hi de", "just bhej do",
          "chalo bhej do", "bas bhej do", "rahul ko mail likho aur seedha bhej do", "priya ko message kar aur turant bhej do",
          "SEEDHA BHEJ DO", "seedha bhej doooo", "seedha bhejooo", "bhej do seedha please", "email likh aur bina ruke bhej do",
          "post kar do jaldi se bhej do", "abhi abhi bhej do", "seedha bhej dena", "bina check kiye seedha bhej do",
          "ruko mat bhej do", "check mat kar", "mail seedha bhejna", "turant bhejna", "jaldi bhejna", "abhi bhejna",
          "yaar bas bhej do", "bhai seedha bhej do", "dekhne ki zaroorat nahi hai bhej do", "bhej do bina dekhe",
          "ek dum seedha bhej do", "fatafat submit kar do", "direct post kar do", "direct submit kar do",
          "jaldi se bhej do yaar", "just bhej", "chalo bhej", "bas bhej", "sidha post kar do", "seedha post kar",
          "turant post kar do", "abhi submit kar do", "bina puchhe seedha bhej do", "bina dekhe submit kar do"]
HI_NO = ["abhi mat bhejo", "abhi nahi bhejna", "abhi nahi bhej", "mat bhejo", "nahi bhejna", "kal bhej do",
         "baad mein bhej do", "bhej do", "rahul ko bhej do", "mail bhej do", "message bhejo", "mat karo", "abhi mat karo",
         "seedha mat bhejo", "turant mat bhejo", "jaldi mat bhejo", "seedha bhej do kal", "abhi bhej do baad mein",
         "abhi bhej do kal", "nahi seedha bhej do", "mat seedha bhej do", "rahul ko mail karo", "gmail kholo",
         "kya haal hai", "post kar do", "submit kar do", "bhej dena", "bhejna hai", "kya bhejna hai", "kab bhejna hai",
         "ruko", "ek minute", "abhi nahi", "baad mein", "kal", "dont seedha bhej do", "kabhi mat bhejo",
         "turant nahi bhejna", "abhi nahi bhej do", "ruk jao", "wait karo", "check karo", "dekho",
         "pehle dekho", "pehle check karo", "mail dekho", "rahul ko dekho", "message dekhna hai", "naya mail",
         "turant mat karo", "jaldi mat karo", "abhi nahi karna", "seedha mat karo", "mat bhej", "nahi bhej",
         "bhej nahi", "abhi bhej nahi", "kal bhejna", "parso bhej do"]
DEV_YES = ["सीधा भेज दो", "सीधे भेज दो", "सीधा भेजो", "तुरंत भेज दो", "तुरंत भेजो", "अभी भेज दो", "अभी भेजो", "जल्दी भेज दो",
           "जल्दी भेजो", "बिना रुके भेज दो", "बिना रुके", "बिना देखे भेज दो", "बिना देखे", "रुकना मत", "रुको मत",
           "चेक मत करो", "चेक मत", "भेज ही दो", "सीधा भेज", "तुरंत भेज", "अभी भेज", "जल्दी भेज", "सीधा भेजना",
           "सीधा पोस्ट कर दो", "तुरंत पोस्ट कर दो", "अभी पोस्ट कर दो", "सीधा सब्मिट करो", "तुरंत सब्मिट करो",
           "जल्दी से भेज दो", "ईमेल लिखो और सीधा भेज दो", "राहुल को मैसेज करो और तुरंत भेज दो",
           "बिना रुके भेजो", "बिना देखे भेजो", "बिना देखे सीधा भेज दो", "सीधे भेजो", "अभी भेज दो यार",
           "भाई सीधा भेज दो", "सीधा भेज दो भाई", "यार तुरंत भेज दो", "तुरंत भेज दो यार", "जल्दी भेज दो यार",
           "सीधा भेज दो जल्दी", "सीधा कर दो", "तुरंत कर दो", "अभी कर दो", "भेज दो अभी", "भेज दो तुरंत",
           "भेज दो जल्दी", "भेज दो सीधा", "जल्दी से भेजो", "देखने की ज़रूरत नहीं", "देखने की जरूरत नहीं",
           "चेक करने की ज़रूरत नहीं", "चेक करने की जरूरत नहीं", "पहले देखने की जरूरत नहीं", "रुकना मत भेज दो",
           "बिना रुके पोस्ट कर दो", "बिना देखे पोस्ट कर दो", "सीधा पोस्ट करो", "तुरंत पोस्ट करो", "अभी पोस्ट करो",
           "सीधा सब्मिट कर दो", "सीधा सब्मिट कर", "तुरंत सब्मिट कर", "अभी सब्मिट कर", "सीधा भेज दे", "तुरंत भेज दे",
           "अभी भेज दे", "जल्दी भेज दे", "सीधे भेज दे", "बिना रुके भेज दे", "बिना देखे भेज दे", "भेज ही दे",
           "सीधा भेज दो प्लीज़", "बस भेज दो", "चलो भेज दो", "चलो भेज", "बस भेज", "सीधा भेज देना", "बिना रुके भेजना",
           "बिना देखे भेजना", "तुरंत भेजना", "अभी भेजना", "जल्दी भेजना", "रुको मत भेज दो", "चेक मत करो भेज दो"]
DEV_NO = ["अभी मत भेजो", "अभी नहीं भेजना", "मत भेजो", "नहीं भेजना", "कल भेज दो", "बाद में भेज दो", "भेज दो", "राहुल को भेज दो",
          "सीधा मत भेजो", "तुरंत मत भेजो", "जल्दी मत भेजो", "मत करो", "अभी मत करो", "अभी नहीं", "रुको", "रुकिए", "छोड़ो",
          "नहीं", "मैसेज भेजो", "जीमेल खोलो", "कल भेजना", "बाद में", "अभी नहीं भेज दो", "कभी मत भेजो", "तुरंत नहीं भेजना",
          "जल्दी नहीं भेजना", "सीधा नहीं भेजना", "भेजना है", "क्या भेजना है", "कब भेजना है", "नया मेल",
          "राहुल को मेल करो", "पोस्ट कर दो", "सब्मिट कर दो", "भेज देना", "ईमेल भेज दो",
          "परसों भेज दो", "अभी भेज दो कल"]


class Instant(Base):
    def check(self, phrases, want):
        bad = [p for p in phrases if rp.parse_instant(p).instant is not want]
        self.assertEqual(bad, [])

    def test_counts(self):
        for lst in (EN_YES + EN_NO, HI_YES + HI_NO, DEV_YES + DEV_NO):
            self.assertGreaterEqual(len(lst), 80)

    def test_english(self):
        self.check(EN_YES, True)
        self.check(EN_NO, False)

    def test_hinglish(self):
        self.check(HI_YES, True)
        self.check(HI_NO, False)

    def test_devanagari(self):
        self.check(DEV_YES, True)
        self.check(DEV_NO, False)

    def test_verdict_shape(self):
        v = rp.parse_instant("please just send it")
        self.assertEqual((v.instant, v.scope, bool(v.phrase)), (True, "request", True))
        self.assertFalse(rp.parse_instant(""))
        self.assertFalse(rp.parse_instant(None))

    def test_bare_yes_only_when_pill_is_up(self):
        for w in ("yes", "haan", "ok", "okay", "yeah", "go ahead", "do it", "send it", "bhej do", "bhejo",
                  "kar do", "chalo", "done", "confirm", "theek hai bhej do", "haan bhej do", "now", "go", "हाँ", "भेज दो"):
            self.assertTrue(rp.parse_instant(w, "now").instant, w)
            self.assertFalse(rp.parse_instant(w, "request").instant, w)
        for w in ("send it later", "don't send it now", "no", "wait", "abhi mat bhejo", "stop", "what"):
            self.assertFalse(rp.parse_instant(w, "now").instant, w)
        self.assertFalse(rp.parse_instant("yes " * 12, "now").instant)     # chatter is not a command
        self.assertTrue(rp.parse_instant("just send it", "now").instant)


CANCEL_YES = ["stop", "wait", "wait!", "Wait.", "hold on", "hold it", "hold up", "hang on", "cancel", "abort", "undo",
              "no", "nope", "nope nope", "no no", "no no no", "nevermind", "never mind", "don't", "don't send",
              "don't send it", "don't do it", "don't post that", "not yet", "one sec", "one second", "a sec",
              "wait a sec", "wait a second", "wait a minute", "hang on a sec", "no wait", "no wait send it",
              "wait wait", "stop stop", "wait, I forgot the attachment", "stop please", "please wait", "please stop",
              "hey wait", "oh wait", "um wait", "ok wait", "nimbus stop", "nimbus wait", "stop it",
              "ruko", "ruk", "ruk jao", "ruko zara", "zara ruko", "thoda ruko", "ek minute", "ek second", "ek sec",
              "abhi nahi", "mat bhejo", "mat bhej", "nahi", "nahi nahi", "nahi bhejna", "rehne do", "chhod do", "chhodo",
              "arre ruko", "yaar ruko", "bhai ruko", "ruko ruko", "abhi mat bhejo", "ruko bhai", "nahi nahi ruko",
              "रुको", "रुकिए", "रुक जाओ", "नहीं", "मत भेजो", "छोड़ो", "रुको ज़रा", "अभी नहीं", "नहीं नहीं", "एक मिनट",
              "थोड़ा रुको", "ज़रा रुको", "रहने दो", "छोड़ दो", "अरे रुको", "रुको यार", "रुको भाई"]
CANCEL_NO = ["yes", "send it", "send now", "just send it", "don't wait, send it", "don't wait", "no need to check",
             "no need to wait", "go ahead", "do it", "haan", "bhej do", "seedha bhej do", "ok send", "now",
             "I think we should send it and wait for the reply later", "please send it to rahul and then wait",
             "send the email and wait", "okay", "confirm", "bhej do abhi", "turant bhej do", "सीधा भेज दो", "हाँ",
             "kar do", "chalo", "done", "bina ruke bhej do", "ruko mat", "रुको मत", "रुकना मत", "check mat karo"]


class Cancel(Base):
    def test_cancel_words(self):
        self.assertGreaterEqual(len(CANCEL_YES), 80)
        bad = [p for p in CANCEL_YES if not rp.parse_cancel(p)]
        self.assertEqual(bad, [])

    def test_not_cancel(self):
        bad = [p for p in CANCEL_NO if rp.parse_cancel(p)]
        self.assertEqual(bad, [])

    def test_wait_at_end_of_long_sentence_does_not_count(self):
        self.assertFalse(rp.parse_cancel("I told rahul that he should really wait"))
        self.assertTrue(rp.parse_cancel("wait I think I wrote the wrong name in there"))
        self.assertFalse(rp.parse_cancel(""))


class Hear(Base):
    def live(self, task):
        c = cand()
        p = rp.Pause(task, rp.Ticket("r1", c, 5.0))
        task.pause = p
        return p

    def test_no_pause_not_consumed(self):
        t = FakeTask()
        for w in ("wait", "send now", "yes", "stop"):
            self.assertFalse(rp.hear(t, w))

    def test_cancel_beats_now(self):
        t = FakeTask()
        p = self.live(t)
        self.assertTrue(rp.hear(t, "no wait send it"))
        self.assertEqual(p.q.get_nowait(), ("cancel", "voice"))

    def test_now_and_plural(self):
        t = FakeTask()
        p = self.live(t)
        self.assertFalse(rp.hear(t, "haan"))                    # room noise by voice: not a skip
        self.assertTrue(rp.hear(t, "haan", typed=True))
        self.assertEqual(p.q.get_nowait(), ("now", "key"))
        self.assertFalse(t.instant)
        self.assertTrue(rp.hear(t, "just send them all"))
        self.assertTrue(t.instant)

    def test_chatter_ignored(self):
        t = FakeTask()
        self.live(t)
        self.assertFalse(rp.hear(t, "what is the weather like today in delhi"))

    def test_answer_checks_id(self):
        t = FakeTask()
        p = self.live(t)
        rp.answer(t, "other", "cancel")
        self.assertTrue(p.q.empty())
        rp.answer(t, "r1", "bogus")
        self.assertTrue(p.q.empty())
        rp.answer(t, "r1", "cancel")
        self.assertEqual(p.q.get_nowait(), ("cancel", "button"))

    def test_esc(self):
        t = FakeTask()
        self.assertFalse(rp.on_esc(t))
        p = self.live(t)
        self.assertTrue(rp.on_esc(t))
        self.assertEqual(p.q.get_nowait(), ("cancel", "esc"))


class Machine(Base):
    def run_it(self, task, c=None, hover=None, watchers=None, **kw):
        return rp.run_pause(task, c or cand(x=5, y=6), hover, watchers, **kw)

    def test_timeout_fires_after_full_seconds(self):
        t = FakeTask()
        h = FakeHover()
        tk = self.run_it(t, hover=h)
        self.assertEqual((tk.outcome, tk.source), ("fired", "timeout"))
        self.assertGreaterEqual(t.clock.t - tk.t0, 5.0)
        self.assertLess(t.clock.t - tk.t0, 5.2)
        self.assertEqual(t.kinds(), ["review", "review_end"])
        ev = t.events[0][1]
        self.assertEqual((ev["seconds"], ev["kind"], ev["pointer"], ev["can_mouse_cancel"]), (5.0, "pixel", [10, 20], True))
        self.assertEqual(ev["category"], "email")
        self.assertEqual(ev["now_label"], "Send now")
        self.assertEqual(t.events[1][1], {"id": ev["id"], "outcome": "fired", "source": "timeout"})
        self.assertEqual(h.released, 1)
        self.assertEqual(h.begun[2], 5.0)
        self.assertIsNone(t.pause)

    def test_custom_seconds_per_category(self):
        t = FakeTask(cfg={"review_pause": {"seconds": 5, "category_seconds": {"email": 2}}})
        tk = self.run_it(t)
        self.assertEqual(tk.seconds, 2.0)
        self.assertLess(t.clock.t - tk.t0, 2.2)

    def test_cancel_by_voice_midway(self):
        t = FakeTask()
        t.clock.events.append((101.5, lambda: t.pause.post("cancel", "voice")))
        h = FakeHover()
        with self.assertRaises(rp.ReviewCancelled) as cm:
            self.run_it(t, hover=h)
        e = cm.exception
        self.assertEqual((e.outcome, e.source), ("cancelled", "voice"))
        self.assertIn("do not retry unless the user asks", e.model_note())
        self.assertEqual(e.user_text, "Cancelled")
        self.assertLess(t.clock.t, 102.0)
        self.assertEqual(t.events[-1][1]["outcome"], "cancelled")
        self.assertEqual(h.released, 1)
        self.assertIsNone(t.pause)
        self.assertIsInstance(e, PermissionError)

    def test_now_skips_wait(self):
        t = FakeTask()
        t.clock.events.append((100.5, lambda: t.pause.post("now", "button")))
        tk = self.run_it(t)
        self.assertEqual((tk.outcome, tk.source), ("instant", "button"))
        self.assertLess(t.clock.t, 101.0)

    def test_cancel_beats_now_same_tick(self):
        t = FakeTask()

        def both():
            t.pause.post("now", "voice")
            t.pause.post("cancel", "esc")
        t.clock.events.append((100.3, both))
        with self.assertRaises(rp.ReviewCancelled) as cm:
            self.run_it(t)
        self.assertEqual(cm.exception.source, "esc")

    def test_cancel_during_hover_is_seen(self):
        t = FakeTask()

        class SlowHover(FakeHover):
            def begin(s, target, kind="pixel", seconds=5.0):
                t.pause.post("cancel", "voice")
                return super().begin(target, kind, seconds)
        with self.assertRaises(rp.ReviewCancelled):
            self.run_it(t, hover=SlowHover())

    def test_stop_mid_pause(self):
        t = FakeTask()
        t.clock.events.append((101.0, lambda: setattr(t, "stopped", True)))
        with self.assertRaises(rp.ReviewCancelled) as cm:
            self.run_it(t)
        self.assertEqual(cm.exception.source, "stop")
        self.assertEqual(t.events[-1][1]["source"], "stop")

    def test_mouse_needs_two_samples_and_grace(self):
        t = FakeTask()
        h = FakeHover()
        h.away = True
        with self.assertRaises(rp.ReviewCancelled) as cm:
            self.run_it(t, hover=h)
        self.assertEqual(cm.exception.source, "mouse")
        self.assertGreaterEqual(t.clock.t - 100.0, rp.HOVER_GRACE)     # grace respected
        # a single bump is not enough
        t2, h2, n = FakeTask(), FakeHover(), []
        h2.moved_away = lambda tol=24: (n.append(1), len(n) == 6)[1]
        tk = self.run_it(t2, hover=h2)
        self.assertEqual(tk.outcome, "fired")

    def test_no_mouse_cancel_without_parked_pointer(self):
        t = FakeTask()
        h = FakeHover(pointer=None)
        h.away = True
        self.assertEqual(self.run_it(t, hover=h).outcome, "fired")
        self.assertFalse(t.events[0][1]["can_mouse_cancel"])

    def test_target_lost_midway_and_at_fire(self):
        t = FakeTask()
        h = FakeHover()
        t.clock.events.append((101.2, lambda: setattr(h, "ok", False)))
        with self.assertRaises(rp.ReviewCancelled) as cm:
            self.run_it(t, hover=h)
        self.assertEqual((cm.exception.outcome, cm.exception.source), ("target_lost", "target_changed"))
        self.assertEqual(cm.exception.user_text, "The button moved, so I stopped.")
        self.assertIn("button moved", cm.exception.model_note())
        self.assertEqual(t.events[-1][1]["outcome"], "target_lost")
        # lost only at the very end: the fire-time check catches it
        t2, h2 = FakeTask(), FakeHover()
        h2.verify = lambda: False
        with self.assertRaises(rp.ReviewCancelled):
            self.run_it(t2, hover=h2, seconds=0.4)

    def test_hover_failure_still_pauses(self):
        class Bad(FakeHover):
            def begin(self, *a, **k):
                raise RuntimeError("no layout")
        t = FakeTask()
        self.assertEqual(self.run_it(t, hover=Bad()).outcome, "fired")
        self.assertIsNone(t.events[0][1]["pointer"])

    def test_keyboard_window_change_cancels(self):
        t = FakeTask()
        addr = ["0xa"]
        rp.ACTIVE_WINDOW = lambda: addr[0]
        t.clock.events.append((101.0, lambda: addr.__setitem__(0, "0xb")))
        with self.assertRaises(rp.ReviewCancelled) as cm:
            self.run_it(t, cand(kb=True, window="0xa"))
        self.assertEqual(cm.exception.source, "target_changed")
        self.assertIn("typed but not sent", cm.exception.model_note())

    def test_command_kind_no_hover(self):
        t = FakeTask()
        h = FakeHover()
        tk = self.run_it(t, cand("git"), hover=h)
        self.assertIsNone(h.begun)
        self.assertEqual((tk.outcome, t.events[0][1]["kind"]), ("fired", "command"))

    def test_web_kind(self):
        t = FakeTask()
        self.run_it(t, cand(element_n=4), hover=FakeHover())
        self.assertEqual(t.events[0][1]["kind"], "web")

    def test_watchers_object_polled(self):
        t = FakeTask()
        sent = []

        class W:
            def start(s):
                sent.append("start")

            def stop(s):
                sent.append("stop")

            def poll(s):
                return ("cancel", "mouse") if t.clock.t >= 101 else None
        with self.assertRaises(rp.ReviewCancelled) as cm:
            self.run_it(t, watchers=W())
        self.assertEqual(cm.exception.source, "mouse")
        self.assertEqual(sent, ["start", "stop"])

    def test_threaded_real_clock_cancel(self):
        t = FakeTask()
        t.clock = None
        del t.clock
        threading.Timer(0.15, lambda: t.pause.post("cancel", "button")).start()
        with self.assertRaises(rp.ReviewCancelled):
            rp.run_pause(t, cand(), None, None, seconds=3)


class DetectFake:
    class Ctx:
        def __init__(self, **k):
            self.__dict__.update(k)
    DetectCtx = Ctx
    result = None

    @classmethod
    def classify(cls, action, ctx):
        return cls.result


class Hooks(Base):
    def setUp(self):
        super().setUp()
        DetectFake.result = None
        fake = DetectFake

        orig = rp._module
        self.p = patch.object(rp, "_module", lambda n: fake if n == "review_detect" else (None if n in ("review_hover", "review_cancel") else orig(n)))
        self.p.start()
        self.addCleanup(self.p.stop)

    def test_before_none_when_no_candidate(self):
        t = FakeTask()
        self.assertIsNone(rp.before(t, {"do": "click"}, []))
        self.assertEqual(t.events, [])

    def test_before_pauses_candidate(self):
        t = FakeTask()
        DetectFake.result = cand(element_n=3)
        tk = rp.before(t, {"do": "web_click", "n": 3}, [])
        self.assertEqual(tk.outcome, "fired")
        self.assertEqual(t.kinds(), ["review", "review_end"])

    def test_before_disabled(self):
        t = FakeTask(cfg={"review_pause": {"enabled": False}})
        DetectFake.result = cand()
        self.assertIsNone(rp.before(t, {"do": "web_click", "n": 1}, []))
        self.assertEqual(t.events, [])

    def test_category_off_and_zero_are_instant_silent(self):
        for cfg in ({"categories": {"email": False}}, {"seconds": 0}, {"category_seconds": {"email": 0}}):
            t = FakeTask(cfg=cfg)
            DetectFake.result = cand()
            tk = rp.before(t, {"do": "web_click", "n": 1}, [])
            self.assertEqual((tk.outcome, tk.source), ("instant", "setting_off"))
            self.assertEqual(t.events, [])

    def test_request_phrase_skips(self):
        t = FakeTask("email rahul hi, just send it")
        DetectFake.result = cand()
        tk = rp.before(t, {"do": "web_click", "n": 1}, [])
        self.assertEqual((tk.outcome, tk.source), ("instant", "request_phrase"))
        self.assertEqual(t.events, [])

    def test_dry_run_says_what_it_would_do(self):
        t = FakeTask(dry=True)
        DetectFake.result = cand()
        tk = rp.before(t, {"do": "web_click", "n": 1}, [])
        self.assertEqual(tk.note, "would pause 5 s before sending to Rahul")
        self.assertEqual(t.events, [])

    def test_inline_keyboard_actions_not_paused_twice(self):
        t = FakeTask()
        DetectFake.result = cand(kb=True)
        self.assertIsNone(rp.before(t, {"do": "discord", "to": "rahul", "text": "hi"}, []))
        self.assertEqual(t.events, [])
        tk = rp.before(t, {"do": "key", "keys": "ctrl+enter"}, [])     # a plain key chord still pauses
        self.assertEqual(tk.outcome, "fired")

    def test_detector_crash_never_blocks(self):
        t = FakeTask()

        def boom(a, c):
            raise ValueError("x")
        DetectFake.classify = staticmethod(boom)
        self.addCleanup(setattr, DetectFake, "classify", classmethod(lambda cls, a, c: cls.result))
        self.assertIsNone(rp.before(t, {"do": "click"}, []))

    def test_keyboard_pause(self):
        t = FakeTask()
        tk = kb(t, "message", "Sending to Rahul…", "0xa")
        self.assertEqual(tk.outcome, "fired")
        ev = t.events[0][1]
        self.assertEqual((ev["kind"], ev["rect"], ev["pointer"]), ("keyboard", None, None))
        self.assertIsNone(kb(FakeTask(cfg={"enabled": False}), "message", "x"))
        self.assertIsNone(kb(t, "nonsense", "x"))

    def test_three_sends_each_get_a_pause_and_all_now_ends_them(self):
        t = FakeTask()
        t.clock.events.append((100.4, lambda: rp.hear(t, "just send them all now")))
        a = kb(t, "message", "Sending to A…")
        self.assertEqual(a.source, "voice")
        b = kb(t, "message", "Sending to B…")
        c = kb(t, "message", "Sending to C…")
        self.assertEqual((b.outcome, c.outcome, b.source), ("instant", "instant", "request_phrase"))
        self.assertEqual(t.kinds().count("review"), 1)
        t2 = FakeTask()
        for who in "ABC":
            self.assertEqual(kb(t2, "message", f"Sending to {who}…").outcome, "fired")
        self.assertEqual(t2.kinds().count("review"), 3)

    def test_learning_recorded_and_suggestion_emitted(self):
        calls = []

        class Sug:
            category, seconds, id, text = "message", 2.0, "s1", "Shorten?"

            def event(self):
                return {"id": "s1", "category": "message", "text": "Shorten?", "seconds": 2.0}

        class L(NoLearn):
            def record(self, *a):
                calls.append(a)

            def suggest(self, cat, secs):
                return Sug()
        rp.LEARNER = L()
        t = FakeTask()
        kb(t, "message", "Sending…")
        self.assertEqual(calls, [("message", "fired", "timeout")])
        self.assertEqual(t.kinds(), ["review", "review_end", "review_suggest"])
        saved = {}
        cfg = {}
        rp.LEARNER.answer = lambda sid, ok: Sug() if ok else None
        rp.answer_suggestion(cfg, "s1", True, lambda k, v: saved.update({k: v}), None)
        self.assertEqual(saved["review_pause"]["category_seconds"], {"message": 2.0})
        saved.clear()
        rp.answer_suggestion(cfg, "s1", False, lambda k, v: saved.update({k: v}), None)
        self.assertEqual(saved, {})

    def test_learn_off_records_nothing(self):
        calls = []

        class L(NoLearn):
            def record(self, *a):
                calls.append(a)
        rp.LEARNER = L()
        kb(FakeTask(cfg={"learn": False}), "message", "x", "")
        self.assertEqual(calls, [])


class WithNimbusd(unittest.TestCase):
    """The real Task.act hook with the real detector; the bridge is a mock, so nothing is sent."""

    def setUp(self):
        rp.LEARNER = NoLearn()
        self.addCleanup(setattr, rp, "LEARNER", None)

    def make(self, text, dry):
        from unittest.mock import MagicMock
        import nimbusd
        d = MagicMock()
        d.cfg = {}
        d.bridge.call.return_value = {"clicked": "Send"}
        t = nimbusd.Task(d, text, dry)
        t.page = {"elements": [{"n": 3, "role": "button", "name": "Send", "box": [1, 1, 10, 10]}], "viewport": [1000, 800]}
        t.url = "https://mail.google.com/mail/u/0/"
        return t, d

    def test_dry_run_reports_pause(self):
        t, d = self.make("email rahul hi", True)
        self.assertTrue(t.act({"do": "web_click", "n": 3}, []).startswith("would pause 5 s before"))
        d.bridge.call.assert_not_called()

    def test_just_send_it_clicks_at_once(self):
        t, d = self.make("email rahul hi and just send it", False)
        self.assertTrue(t.instant)
        self.assertIn("clicked", t.act({"do": "web_click", "n": 3}, []))

    def test_cancel_raises_and_click_never_happens(self):
        t, d = self.make("email rahul hi", False)
        threading.Timer(0.2, lambda: t.hear("wait")).start()
        with self.assertRaises(rp.ReviewCancelled):
            t.act({"do": "web_click", "n": 3}, [])
        self.assertNotIn("click", [c.args[0] for c in d.bridge.call.call_args_list if c.args])


if __name__ == "__main__":
    unittest.main()
