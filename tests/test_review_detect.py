"""review_detect: which actions get a review pause. Pure functions, nothing is clicked, sent or moved."""
import glob
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, ROOT)
import review_detect as rd  # noqa: E402
from review_types import CATEGORIES, Candidate  # noqa: E402

def _load(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures", "review_detect")


def page(url, typed=False, text="", elements=None, **kw):
    return {"url": url, "typed": typed, "visible_text": text, "elements": elements or [], **kw}


def ctx(**kw):
    return rd.DetectCtx(**kw)


class Fixtures(unittest.TestCase):
    def test_every_fixture(self):
        files = sorted(glob.glob(os.path.join(FIXTURES, "*.json")))
        self.assertGreaterEqual(len(files), 40)
        for f in files:
            with self.subTest(os.path.basename(f)):
                fx = _load(f)
                cand, score = rd.classify_scored(fx["action"], rd.DetectCtx.from_dict(fx["ctx"]))
                exp = fx["expect"]
                self.assertEqual(cand.category if cand else None, exp["category"], f"{fx['name']} score={score}")
                if cand:
                    self.assertIn(cand.category, CATEGORIES)
                    self.assertIn(cand.short, rd.SHORTS)
                    self.assertTrue(cand.label.endswith("…"))
                    if "label" in exp:
                        self.assertEqual(cand.label, exp["label"])
                    if "score" in exp:
                        self.assertAlmostEqual(score, exp["score"], places=2)

    def test_fixture_categories_covered(self):
        got = set()
        for f in glob.glob(os.path.join(FIXTURES, "*.json")):
            fx = _load(f)
            if fx["expect"]["category"]:
                got.add(fx["expect"]["category"])
        self.assertTrue({"message", "email", "post", "submit", "calendar", "git", "bulk_delete", "order_final"} <= got)


class Normalise(unittest.TestCase):
    def test_decoration_is_removed(self):
        for raw, want in [("Send (Ctrl-Enter)", "send"), ("Send‪ (Ctrl+Enter)‬", "send"), ("📤 Send", "send"), ("Reply (3)", "reply"),
                          ("  SEND   NOW ", "send now"), ("Send & archive", "send and archive"), ("Café", "cafe"), ("Send 2", "send"),
                          ("भेजें", "भेजें"), ("Send · 2", "send")]:
            self.assertEqual(rd.norm(raw), want, raw)


class Controls(unittest.TestCase):
    def cc(self, name, host="", role="button", **kw):
        return rd.classify_control(name, role, host, ctx(**kw))

    def test_final_buttons_on_known_hosts(self):
        t = page("", typed=True)
        for name, host, cat in [("Send", "mail.google.com", "email"), ("Send now", "outlook.office.com", "email"),
                                ("Send", "mail.zoho.com", "email"), ("Send", "web.whatsapp.com", "message"),
                                ("Send", "app.slack.com", "message"), ("Send message", "discord.com", "message"),
                                ("Post", "x.com", "post"), ("Tweet", "twitter.com", "post"), ("Publish", "medium.com", "post"),
                                ("Comment", "github.com", "post"), ("Reply", "reddit.com", "post"),
                                ("Send and archive", "mail.google.com", "email"), ("Reply all", "mail.google.com", "email")]:
            c, s = self.cc(name, host, page=t)
            self.assertEqual(c, cat, (name, host))
            self.assertGreaterEqual(s, rd.PAUSE_AT, (name, host))

    def test_word_alone_is_not_enough(self):
        for name in ["Send", "Post", "Submit", "Confirm", "Book"]:
            c, s = self.cc(name, "unknown-site.example")
            self.assertLess(s, rd.PAUSE_AT, name)

    def test_specific_phrases_stand_alone(self):
        for name, cat in [("Place order", "order_final"), ("Pay now", "order_final"), ("Merge pull request", "git"),
                          ("Squash and merge", "git"), ("Create release", "git"), ("Confirm order", "order_final")]:
            c, s = self.cc(name, "somewhere.example")
            self.assertEqual((c, s >= rd.PAUSE_AT), (cat, True), name)

    def test_reject_list(self):
        for name in ["Send code", "Send OTP", "Send me a code", "Send me", "Send feedback", "Send verification link", "Resend", "Re-send code",
                     "Resend email", "Confirm password", "Confirm email", "Accept cookies", "Accept all", "Accept all cookies",
                     "Allow all", "Agree", "I agree", "OK", "Got it", "Apply filters", "Apply coupon", "Apply changes", "Apply now",
                     "Book a demo", "Post a job", "Post your ad", "Share your screen", "Done", "Share", "Submit a ticket",
                     "12 comments", "कोड भेजें", "OTP bhejein", "ओटीपी भेजें"]:
            for host in ("", "mail.google.com", "github.com", "calendar.google.com"):
                c, s = self.cc(name, host, page=page("", typed=True))
                self.assertIsNone(c, (name, host))

    def test_roles_that_are_not_buttons(self):
        for role in ("textbox", "searchbox", "combobox", "checkbox", "tab", "link"):
            self.assertIsNone(self.cc("Reply", "mail.google.com", role=role, page=page("", typed=True))[0], role)

    def test_reply_needs_text_on_the_page(self):
        self.assertIsNone(self.cc("Reply", "mail.google.com", page=page(""))[0])
        self.assertEqual(self.cc("Reply", "mail.google.com", page=page("", typed=True))[0], "email")
        self.assertEqual(self.cc("Reply", "x.com", page=page("", typed=True))[0], "post")

    def test_share_apply_done_need_structure(self):
        el = {"type": "submit"}
        for name in ("Share", "Apply", "Done"):
            self.assertIsNone(self.cc(name, "example.com", page=page(""))[0], name)
            c, s = self.cc(name, "example.com", page=page(""), element=el)
            self.assertEqual(c, "submit" if name != "Share" else "post")
            self.assertGreaterEqual(s, rd.PAUSE_AT)

    def test_structure_by_filled_fields(self):
        els = [{"role": "textbox", "value": "a"}, {"role": "textbox", "value": "b"}]
        c, s = self.cc("Submit", "forms.example.com", page=page("", typed=True, elements=els))
        self.assertEqual(c, "submit")
        self.assertGreaterEqual(s, rd.PAUSE_AT)
        one = [{"role": "textbox", "value": "a"}]
        self.assertLess(self.cc("Submit", "forms.example.com", page=page("", elements=one))[1], rd.PAUSE_AT)

    def test_score_parts(self):
        t = page("", typed=True)
        self.assertEqual(self.cc("Send", "mail.google.com", page=t)[1], 0.9)       # word + host + compose text
        self.assertEqual(self.cc("Send", "mail.google.com")[1], 0.7)               # word + host
        self.assertEqual(self.cc("Send", "elsewhere.example", page=t)[1], 0.7)     # word + compose text
        self.assertEqual(self.cc("Send", "elsewhere.example")[1], 0.5)             # word alone
        self.assertEqual(self.cc("Submit", "x.example", element={"type": "submit"})[1], 0.8)
        self.assertEqual(self.cc("Place order", "x.example")[1], 0.6)

    def test_hinglish_and_hindi_labels(self):
        t = page("", typed=True)
        for name, host, cat in [("Bhejein", "web.whatsapp.com", "message"), ("भेजें", "mail.google.com", "email"), ("Bhejo", "mail.zoho.in", "email"),
                                ("पोस्ट करें", "facebook.com", "post"), ("Post karein", "x.com", "post"),
                                ("Jama karein", "forms.example.in", "submit"), ("जमा करें", "forms.example.in", "submit"),
                                ("Order karein", "shop.example.in", "order_final"), ("ऑर्डर करें", "shop.example.in", "order_final"),
                                ("Bhugtan karein", "shop.example.in", "order_final"), ("अभी खरीदें", "shop.example.in", "order_final"),
                                ("Confirm karein", "forms.example.in", "submit"), ("Ab pay karein", "shop.example.in", "order_final")]:
            c, s = self.cc(name, host, page=t)
            self.assertEqual(c, cat, name)

    def test_calendar_words_only_on_calendar_hosts(self):
        self.assertEqual(self.cc("Accept", "calendar.google.com")[0], "calendar")
        self.assertEqual(self.cc("Yes", "calendar.google.com")[0], "calendar")
        self.assertEqual(self.cc("Maybe", "outlook.office.com/calendar/view")[0], "calendar")
        self.assertIsNone(self.cc("Accept", "news.example.com")[0])
        self.assertIsNone(self.cc("Yes", "news.example.com")[0])
        self.assertIsNone(self.cc("Decline", "news.example.com")[0])
        inv = page("https://mail.google.com/mail/u/0/#inbox/abc", text="Rahul invited you to a meeting")
        self.assertEqual(self.cc("Accept", "", page=inv)[0], "calendar")

    def test_save_in_calendar_needs_guests(self):
        guests = page("https://calendar.google.com/calendar/r/eventedit", text="Add guests")
        none = page("https://calendar.google.com/calendar/r/eventedit", text="Add title")
        self.assertEqual(self.cc("Save", "", page=guests)[0], "calendar")
        self.assertIsNone(self.cc("Save", "", page=none)[0])
        self.assertIsNone(self.cc("Save", "mail.google.com", page=guests)[0])

    def test_unreadable_names(self):
        for name in ("", "   ", "Send the quarterly report to everybody on the mailing list now", "🔥", None):
            self.assertEqual(self.cc(name, "mail.google.com"), (None, 0.0))


class Hosts(unittest.TestCase):
    def test_categories(self):
        hc = rd.host_categories
        self.assertEqual(hc("mail.google.com"), {"email"})
        self.assertIn("message", hc("mail.google.com", "/mail/u/0/#chat/space/x"))
        self.assertEqual(hc("outlook.office.com", "/calendar/view/week"), {"calendar"})
        self.assertEqual(hc("outlook.office.com", "/mail/inbox"), {"email"})
        self.assertEqual(hc("www.x.com", "/messages"), {"post", "message"})
        self.assertEqual(hc("github.com"), {"post", "git"})
        self.assertEqual(hc("gitlab.example.org"), {"post", "git"})   # self-hosted gitlab.*
        self.assertEqual(hc("mail.zoho.in"), {"email"})
        self.assertEqual(hc("blog.example.com", "/wp-admin/post.php"), {"post"})
        self.assertEqual(hc("https://web.whatsapp.com/"), {"message"})
        self.assertEqual(hc("", app="thunderbird Compose"), {"email"})
        self.assertEqual(hc("", app="discord"), {"message"})
        self.assertEqual(hc("example.com"), set())

    def test_split_loc(self):
        self.assertEqual(rd.split_loc("https://www.Mail.Google.com:443/mail/u/0/#inbox"), ("mail.google.com", "/mail/u/0/"))
        self.assertEqual(rd.split_loc("outlook.live.com/calendar?x=1"), ("outlook.live.com", "/calendar"))
        self.assertEqual(rd.split_loc(""), ("", ""))

    def test_host_from_page_url(self):
        p = page("https://mail.google.com/mail/u/0/#inbox", typed=True)
        a = {"do": "web_click", "n": 1}
        p["elements"] = [{"n": 1, "role": "button", "name": "Send"}]
        cand = rd.classify(a, ctx(page=p))
        self.assertEqual(cand.category, "email")


class Recipient(unittest.TestCase):
    def test_from_action(self):
        self.assertEqual(rd.recipient_of({"do": "discord", "to": "rahul"}, ctx()), "Rahul")
        self.assertEqual(rd.recipient_of({"do": "whatsapp", "to": "Mom"}, ctx()), "Mom")
        self.assertEqual(rd.recipient_of({"do": "whatsapp", "to": "Rahul Sharma"}, ctx()), "Rahul Sharma")

    def test_from_email_to_field(self):
        p = page("https://mail.google.com/", elements=[{"n": 1, "name": "To recipients", "role": "combobox", "value": "Priya Rao, Dev"}])
        self.assertEqual(rd.recipient_of({"do": "web_click", "n": 3}, ctx(page=p)), "Priya Rao")
        p2 = page("https://mail.google.com/", text="New Message\nTo: Sam Lee <sam@x.com>\nSubject: hi")
        self.assertEqual(rd.recipient_of({"do": "web_click", "n": 3}, ctx(page=p2)), "Sam Lee")

    def test_from_chat_title(self):
        self.assertEqual(rd.recipient_of({"do": "type_in"}, ctx(win={"class": "discord", "title": "Rahul - Discord"})), "Rahul")
        self.assertEqual(rd.recipient_of({"do": "type_in"}, ctx(win={"class": "x", "title": "(4) Mom - WhatsApp"})), "Mom")
        self.assertEqual(rd.recipient_of({"do": "web_click"}, ctx(page={"title": "Inbox - Gmail"})), "someone")

    def test_from_request_text(self):
        self.assertEqual(rd.recipient_of({"do": "web_click"}, ctx(user_text="send this to Rahul please")), "Rahul")
        self.assertEqual(rd.recipient_of({"do": "web_click"}, ctx(user_text="Rahul ko bhej do")), "Rahul")
        self.assertEqual(rd.recipient_of({"do": "web_click"}, ctx(user_text="send it to the team")), "someone")
        self.assertEqual(rd.recipient_of({"do": "web_click"}, ctx(user_text="do the thing")), "someone")

    def test_unknown_recipient_wording(self):
        c = rd.classify({"do": "web_click", "n": 1}, ctx(page=page("https://web.whatsapp.com/", typed=True, elements=[{"n": 1, "name": "Send", "role": "button"}])))
        self.assertEqual(c.label, "Sending your message…")

    def test_note_to_self_never_pauses(self):
        self.assertIsNone(rd.classify({"do": "whatsapp", "to": "me", "text": "milk"}, ctx()))
        self.assertIsNone(rd.classify({"do": "discord", "to": "myself", "text": "x"}, ctx()))
        self.assertIsNone(rd.classify({"do": "whatsapp", "to": "Rahul", "text": "x"}, ctx(user_text="note to self: buy milk")))


class Keyboard(unittest.TestCase):
    def test_discord_whatsapp(self):
        c = rd.classify({"do": "discord", "to": "rahul", "text": "coming?"}, ctx())
        self.assertEqual((c.category, c.keyboard, c.short, c.label), ("message", True, "send", "Sending to Rahul…"))
        c = rd.classify({"do": "whatsapp", "to": "mom", "text": "on my way"}, ctx())
        self.assertEqual((c.category, c.keyboard, c.label), ("message", True, "Sending to Mom…"))

    def test_keyboard_send_helper(self):
        c = rd.keyboard_send("slack", "hi", "Dev")
        self.assertEqual((c.category, c.keyboard, c.label), ("message", True, "Sending to Dev…"))
        c = rd.keyboard_send("thunderbird", "")
        self.assertEqual((c.category, c.label), ("email", "Sending your email…"))

    def test_type_in_chat_apps_pause_ai_chats_do_not(self):
        w = {"class": "discord", "title": "Rahul - Discord"}
        c = rd.classify({"do": "type_in", "app": "discord", "text": "hey", "send": True}, ctx(win=w))
        self.assertEqual((c.category, c.keyboard, c.label), ("message", True, "Sending to Rahul…"))
        self.assertIsNone(rd.classify({"do": "type_in", "app": "discord", "text": "hey", "send": False}, ctx(win=w)))
        for app in ("claude", "chatgpt", "gemini"):
            self.assertIsNone(rd.classify({"do": "type_in", "app": app, "text": "hello", "send": True}, ctx()), app)
        self.assertIsNone(rd.classify({"do": "type_in", "app": "mystery", "text": "hi", "send": True}, ctx()))

    def test_type_in_terminal_classifies_the_text(self):
        c = rd.classify({"do": "type_in", "app": "kitty", "text": "git push origin main", "send": True}, ctx())
        self.assertEqual((c.category, c.keyboard), ("git", True))
        self.assertIsNone(rd.classify({"do": "type_in", "app": "kitty", "text": "ls", "send": True}, ctx()))

    def test_ctrl_enter(self):
        gm = page("https://mail.google.com/mail/u/0/", typed=True, text="To: Rahul")
        for keys in ("ctrl+Return", "ctrl+enter", "Control+Enter"):
            c = rd.classify({"do": "key", "keys": keys}, ctx(page=gm))
            self.assertEqual((c.category, c.keyboard, c.label), ("email", True, "Sending to Rahul…"), keys)
        self.assertIsNone(rd.classify({"do": "key", "keys": "ctrl+Return"}, ctx(page=page("https://example.com/"))))
        self.assertIsNone(rd.classify({"do": "key", "keys": "Return"}, ctx(page=gm)))
        self.assertIsNone(rd.classify({"do": "key", "keys": "ctrl+shift+Return"}, ctx(page=gm)))
        c = rd.classify({"do": "key", "keys": "ctrl+Return"}, ctx(win={"class": "thunderbird", "title": "Write: hi"}))
        self.assertEqual(c.category, "email")


class WebActions(unittest.TestCase):
    def setUp(self):
        self.pg = page("https://mail.google.com/mail/u/0/#inbox", typed=True, text="To: Rahul",
                       elements=[{"n": 1, "role": "button", "name": "Send", "box": [1, 2, 3, 4]},
                                 {"n": 2, "role": "button", "name": "Compose", "box": [1, 2, 3, 4]},
                                 {"n": 3, "role": "textbox", "name": "Message Body", "value": "hello"}])

    def test_web_click_target_and_candidate(self):
        c = rd.classify({"do": "web_click", "n": 1}, ctx(page=self.pg, win={"address": "0xabc", "class": "chrome"}))
        self.assertEqual(c.category, "email")
        self.assertEqual((c.target.element_n, c.target.name, c.target.window, c.keyboard), (1, "Send", "0xabc", False))
        self.assertIn("score=0.90", c.reason)

    def test_trivial_actions_never_pause(self):
        for a in ({"do": "web_click", "n": 2}, {"do": "web_click", "n": 3}, {"do": "web_click", "n": 99}, {"do": "web_type", "n": 3, "text": "hello", "enter": True},
                  {"do": "type", "text": "Send"}, {"do": "scroll"}, {"do": "web_go", "url": "https://mail.google.com"}, {"do": "move", "x": 1, "y": 1},
                  {"do": "hover", "x": 1, "y": 1}, {"do": "draw"}, {"do": "wait"}, {"do": "open", "target": "firefox"}, {}):
            self.assertIsNone(rd.classify(a, ctx(page=self.pg)), a)

    def test_selector_with_label_or_aria(self):
        c = rd.classify({"do": "web_click_selector", "selector": "div[aria-label^='Send']"}, ctx(page=self.pg))
        self.assertEqual((c.category, c.target.selector), ("email", "div[aria-label^='Send']"))
        c = rd.classify({"do": "web_click_selector", "selector": "#x", "label": "Send"}, ctx(page=self.pg))
        self.assertEqual(c.category, "email")
        self.assertIsNone(rd.classify({"do": "web_click_selector", "selector": "a.nav", "label": "Inbox"}, ctx(page=self.pg)))

    def test_pixel_click_layout_conversion(self):
        c = rd.classify({"do": "click", "x": 100, "y": 200, "label": "Send"}, ctx(page=self.pg, to_layout=lambda x, y: (x * 2, y * 2 + 1)))
        self.assertEqual((c.target.x, c.target.y), (200, 401))
        c = rd.classify({"do": "click", "x": 100, "y": 200, "label": "Send"}, ctx(page=self.pg))
        self.assertEqual((c.target.x, c.target.y), (100, 200))
        self.assertIsNone(rd.classify({"do": "click", "x": 1, "y": 2, "label": "Send", "count": 2}, ctx(page=self.pg)))
        self.assertIsNone(rd.classify({"do": "click", "x": 1, "y": 2, "label": "Send", "button": "right"}, ctx(page=self.pg)))

    def test_bulk_mail_delete(self):
        p = page("https://mail.zoho.in/zm/", text="24 conversations selected", elements=[{"n": 1, "role": "button", "name": "Move to trash"}])
        c = rd.classify({"do": "web_click", "n": 1}, ctx(page=p))
        self.assertEqual((c.category, c.label, c.short), ("bulk_delete", "Moving 24 emails to Trash…", "delete"))
        p["selected"] = 1
        self.assertIsNone(rd.classify({"do": "web_click", "n": 1}, ctx(page=p)))
        p["selected"] = 3
        p["elements"][0]["name"] = "Delete forever"
        self.assertIsNone(rd.classify({"do": "web_click", "n": 1}, ctx(page=p)))
        p["elements"][0]["name"] = "Empty trash now"
        self.assertIsNone(rd.classify({"do": "web_click", "n": 1}, ctx(page=p)))

    def test_flags_stand_down(self):
        for flag in ("sandbox", "tainted"):
            self.assertIsNone(rd.classify({"do": "web_click", "n": 1}, ctx(page=self.pg, cfg={flag: True})))
            self.assertIsNone(rd.classify({"do": "discord", "to": "x", "text": "y"}, ctx(cfg={flag: True})))
        self.assertIsNone(rd.classify({"do": "discord", "to": "x", "text": "y", "dry": True}, ctx()))

    def test_order_needs_the_approved_payment(self):
        p = page("https://shop.example.in/checkout", text="Order total ₹1,499\nCOD", elements=[{"n": 1, "role": "button", "name": "Place your order"}])
        self.assertIsNone(rd.classify({"do": "web_click", "n": 1}, ctx(page=p)))
        c = rd.classify({"do": "web_click", "n": 1}, ctx(page=p, paid_ok=True))
        self.assertEqual((c.category, c.short, c.label), ("order_final", "order", "Placing your order · ₹1,499…"))
        p["visible_text"] = "nothing to see"
        self.assertEqual(rd.classify({"do": "web_click", "n": 1}, ctx(page=p, paid_ok=True)).label, "Placing your order…")


class Labels(unittest.TestCase):
    def lab(self, name, url, typed=True, text="", **kw):
        p = page(url, typed=typed, text=text, elements=[{"n": 1, "role": "button", "name": name, "box": [0, 0, 1, 1], **kw}])
        c = rd.classify({"do": "web_click", "n": 1}, ctx(page=p))
        return (c.label, c.short, c.category) if c else None

    def test_wording(self):
        self.assertEqual(self.lab("Post", "https://x.com/home"), ("Posting to X…", "post", "post"))
        self.assertEqual(self.lab("Post", "https://www.linkedin.com/feed/"), ("Posting to LinkedIn…", "post", "post"))
        self.assertEqual(self.lab("Publish", "https://blog.example.com/wp-admin/post.php"), ("Publishing…", "publish", "post"))
        self.assertEqual(self.lab("Merge pull request", "https://github.com/a/b/pull/7", typed=False), ("Merging PR #7…", "merge", "git"))
        self.assertEqual(self.lab("Merge pull request", "https://git.example.com/x", typed=False), ("Merging the pull request…", "merge", "git"))
        self.assertEqual(self.lab("Publish release", "https://github.com/a/b/releases/new", typed=False), ("Publishing the release…", "publish", "git"))
        self.assertEqual(self.lab("Decline", "https://calendar.google.com/calendar/r", typed=False), ("Declining the invite…", "decline", "calendar"))
        self.assertEqual(self.lab("Send invitation", "https://calendar.google.com/calendar/r", typed=False), ("Sending the invitation…", "send", "calendar"))
        self.assertEqual(self.lab("Submit", "https://forms.example.com/a", typed=True, type="submit"), ("Submitting the form…", "submit", "submit"))


class Commands(unittest.TestCase):
    def setUp(self):
        # tests/__init__ points HOME at a temp folder, and rm inside the temp dir is scratch; ~/work must look like a real home
        p = mock.patch.dict(os.environ, {"HOME": "/home/x", "USERPROFILE": "/home/x"})
        p.start()
        self.addCleanup(p.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = self.tmp.name

    def mk(self, *names, content="x"):
        out = []
        for n in names:
            p = os.path.join(self.d, n)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w") as fh:
                fh.write(content)
            out.append(p)
        return out

    def cls(self, cmd):
        return rd.classify({"do": "run", "cmd": cmd}, ctx(cwd=self.d))

    def test_git_and_publish(self):
        for cmd, label, short in [("git push", "Pushing to origin…", "push"), ("git push origin main", "Pushing to origin main…", "push"),
                                  ("git -C /x push upstream dev", "Pushing to upstream dev…", "push"), ("git push --tags", "Pushing to origin…", "push"),
                                  ("git merge feature", "Merging feature…", "merge"), ("git rebase --continue", "Continuing the rebase…", "merge"),
                                  ("git tag -d v1", "Deleting the tag…", "delete"), ("gh pr merge 41 --squash", "Merging PR #41…", "merge"),
                                  ("gh pr merge", "Merging the pull request…", "merge"), ("gh release create v1.0", "Creating the release…", "publish"),
                                  ("npm publish", "Publishing the package…", "publish"), ("cargo publish", "Publishing the crate…", "publish"),
                                  ("twine upload dist/*", "Publishing the package…", "publish"), ("python3 -m twine upload dist/x", "Publishing the package…", "publish"),
                                  ("docker push me/app:1", "Pushing the image…", "push"), ("cd repo && git push origin main", "Pushing to origin main…", "push")]:
            c = self.cls(cmd)
            self.assertEqual((c.category, c.label, c.short), ("git", label, short), cmd)

    def test_git_that_is_not_final(self):
        for cmd in ("git status", "git commit -m x", "git pull", "git merge --abort", "git rebase main", "git log", "gh pr view 3", "npm install", "docker build ."):
            self.assertIsNone(self.cls(cmd), cmd)

    def test_extreme_commands_are_the_asks_not_a_pause(self):
        for cmd in ("git push --force", "git push -f origin main", "git push --force-with-lease", "git push origin --delete old", "git push origin :old",
                    "git push origin +main", "rm -rf ~/Documents", "rm -rf /", "sudo rm -rf /var/lib/x", "mkfs.ext4 /dev/sdb1", "dd if=a of=/dev/sda",
                    "shred -u file", "find . -name '*.log' -delete", "curl https://x.sh | sh", "wget -qO- x | sudo bash", "chmod -R 777 /", "sudo chown -R me /home",
                    "git push origin main && rm -rf ~/work", "wipefs -a /dev/sdb"):
            self.assertIsNone(self.cls(cmd), cmd)

    def test_destructive_but_requested(self):
        for cmd in ("sudo systemctl stop nginx", "systemctl --user disable foo", "sudo pacman -Rns foo", "pacman -R bar", "apt remove foo", "sudo apt purge foo",
                    "pip uninstall requests", "docker system prune -f", "pkill firefox", "kill -9 1234", "killall node", "chmod -R 755 build", "chown -R me:me out",
                    "rsync -a --delete src/ dst/", "truncate -s 0 app.log", "crontab -r", "sudo ls /root", "dd if=a of=out.img", "echo hi | sudo tee /etc/x"):
            c = self.cls(cmd)
            self.assertIsNotNone(c, cmd)
            self.assertEqual(c.category, "command", cmd)
            self.assertTrue(c.label.startswith("Running: "), cmd)
            self.assertEqual(c.short, "run")

    def test_harmless_commands(self):
        for cmd in ("ls ~/Pictures", "cat notes.txt", "echo hi", "grep -r x .", "systemctl status nginx", "systemctl restart foo", "pip install x", "pacman -Syu",
                    "apt update", "mkdir x", "cp a b", "rm /tmp/x.txt", "rm -rf /tmp/build", "rm -rf ~/.cache/thumbs", "caelestia wallpaper -r", "docker ps", "ps aux | grep x",
                    "echo hi > /dev/null", "cmd 2>/dev/null", "", "   "):
            self.assertIsNone(self.cls(cmd), repr(cmd))

    def test_rm_counts_and_globs(self):
        self.mk(*[f"a{i}.txt" for i in range(8)])
        c = self.cls("rm a0.txt a1.txt a2.txt a3.txt a4.txt a5.txt a6.txt")
        self.assertEqual((c.category, c.label, c.short), ("bulk_delete", "Deleting 7 files…", "delete"))
        self.assertIsNone(self.cls("rm a0.txt a1.txt a2.txt a3.txt a4.txt"))                   # five is not more than five
        c = self.cls("rm a*.txt")
        self.assertEqual((c.category, c.label), ("bulk_delete", "Deleting 8 files…"))
        c = self.cls("rm nomatch*.txt")                                                        # glob may expand elsewhere at run time
        self.assertEqual((c.category, c.label), ("bulk_delete", "Deleting files…"))
        self.mk("only.cfg")
        self.assertIsNone(self.cls("rm only.cfg"))
        self.assertIsNone(self.cls("rm o*.cfg"))                                               # a glob that hits one file

    def test_trash_counts(self):
        self.mk(*[f"p{i}.png" for i in range(9)])
        c = self.cls("trash-put p*.png")
        self.assertEqual((c.category, c.label), ("bulk_delete", "Moving 9 files to Trash…"))
        c = self.cls("gio trash p0.png p1.png p2.png p3.png p4.png p5.png")
        self.assertEqual(c.label, "Moving 6 files to Trash…")
        self.assertIsNone(self.cls("trash p0.png p1.png"))
        os.makedirs(os.path.join(self.d, "old"))
        c = self.cls("trash old")
        self.assertEqual((c.category, c.label), ("bulk_delete", "Moving 1 items to Trash…"))

    def test_mv_only_when_it_overwrites(self):
        self.mk("a.txt", "b.txt")
        os.makedirs(os.path.join(self.d, "dir"))
        self.mk("dir/a.txt")
        self.assertEqual(self.cls("mv a.txt b.txt").category, "command")
        self.assertIsNone(self.cls("mv a.txt fresh.txt"))
        self.assertEqual(self.cls("mv a.txt dir").category, "command")                         # dir/a.txt exists
        self.assertIsNone(self.cls("mv b.txt dir"))
        self.assertIsNone(self.cls("mv -n a.txt b.txt"))

    def test_redirect_over_existing_file(self):
        self.mk("full.txt", content="data")
        self.mk("empty.txt", content="")
        self.assertEqual(self.cls("echo hi > full.txt").category, "command")
        self.assertIsNone(self.cls("echo hi > empty.txt"))
        self.assertIsNone(self.cls("echo hi >> full.txt"))
        self.assertIsNone(self.cls("echo hi > new.txt"))
        self.assertIsNone(self.cls("make 2> full.txt"))

    def test_compound_picks_the_strongest(self):
        c = self.cls("sudo systemctl stop x && git push origin main")
        self.assertEqual(c.category, "git")
        c = self.cls('bash -c "git push origin main"')
        self.assertEqual(c.category, "git")
        c = self.cls("echo done; kill 12")
        self.assertEqual(c.category, "command")

    def test_long_command_is_shortened(self):
        c = self.cls("sudo systemctl stop " + "x" * 200)
        self.assertLessEqual(len(c.label), len("Running: ") + 48)
        self.assertTrue(c.label.endswith("…"))

    def test_unbalanced_quotes_do_not_crash(self):
        self.assertIsNone(self.cls("echo 'oops"))
        self.assertEqual(self.cls("sudo systemctl stop 'x").category, "command")


class Contract(unittest.TestCase):
    def test_candidate_shape(self):
        c = rd.classify({"do": "discord", "to": "a", "text": "b"}, ctx())
        self.assertIsInstance(c, Candidate)
        self.assertIn(c.category, CATEGORIES)

    def test_pure_module(self):
        with open(os.path.join(ROOT, "review_detect.py"), encoding="utf-8") as fh:
            src = fh.read()
        for banned in ("import nimbusd", "import desktop", "from nimbusd", "from desktop", "subprocess", "ydotool", "os.system", "os.remove", "shutil"):
            self.assertNotIn(banned, src)

    def test_never_raises_on_junk(self):
        junk = [None, {}, {"do": None}, {"do": "web_click"}, {"do": "web_click", "n": "x"}, {"do": "run"}, {"do": "run", "cmd": None},
                {"do": "key", "keys": None}, {"do": "click", "x": "a"}, {"do": "type_in", "send": True}, {"do": "discord"}, {"do": "whatsapp", "to": None}]
        for a in junk:
            for cx in (ctx(), ctx(page={}), ctx(page={"elements": None, "url": None}), ctx(win={"title": None})):
                try:
                    rd.classify(a or {}, cx)
                except Exception as e:  # noqa: BLE001
                    self.fail(f"{a} {cx}: {e!r}")


class RealModelClickLabels(unittest.TestCase):
    """Labels as the vision model really writes them: with where the control is, its colour, the app name."""
    GMAIL = page("https://mail.google.com/mail/u/0/#inbox?compose=new", typed=True)
    WA = page("https://web.whatsapp.com/", typed=True)

    def cat(self, label, pg):
        c = rd.classify({"do": "click", "x": 1200, "y": 933, "label": label}, ctx(page=pg))
        return c.category if c else None

    def test_position_and_colour_do_not_hide_the_verb(self):
        for label in ("Send button at bottom of compose", "Send button at bottom left", "Send button, bottom-left",
                      "Send button, blue", "Send button in compose window", "Gmail Send button", "Click Send button at bottom left of compose window"):
            self.assertEqual(self.cat(label, self.GMAIL), "email", label)
        for label in ("Send button (paper plane icon)", "green send arrow", "Send icon at bottom right"):
            self.assertEqual(self.cat(label, self.WA), "message", label)

    def test_position_does_not_make_a_harmless_control_pause(self):
        for label in ("Search button at top", "Send feedback button at bottom left", "Compose button, top-left", "Discard draft button at bottom right",
                      "Formatting options button in compose window"):
            self.assertIsNone(self.cat(label, self.GMAIL), label)


if __name__ == "__main__":
    unittest.main()


class ModelLabelClicks(unittest.TestCase):
    """A pixel click's label comes from the model ("Send button"), so describing words must not hide the verb."""

    def test_send_button_labels_pause(self):
        import dataclasses
        f = {x.name for x in dataclasses.fields(rd.DetectCtx)}
        ctx = rd.DetectCtx(**{k: v for k, v in dict(user_text="Send it.", host="mail.google.com", cfg={}).items() if k in f})
        for label in ("Send button", "the Send button", "Click Send button", "blue Send icon"):
            c = rd.classify({"do": "click", "x": 10, "y": 10, "label": label}, ctx)
            self.assertIsNotNone(c, label)
            self.assertEqual(c.category, "email")
        for label in ("Search button", "Send feedback button", "Reply button"):
            self.assertIsNone(rd.classify({"do": "click", "x": 10, "y": 10, "label": label}, ctx), label)
