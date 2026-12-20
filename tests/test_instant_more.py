"""Instant coverage for the commands that used to cost a model round trip (speed-regress, group B)."""
import os
import tempfile
import time
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("NIMBUS_LOG", os.path.join(tempfile.gettempdir(), "nimbus-test.log"))

import hinglish  # noqa: E402
import instant_more as im  # noqa: E402
import terminal_apps  # noqa: E402

EL = [
    {"n": 1, "role": "button", "name": "Add a walk-in"},
    {"n": 2, "role": "link", "name": "Today"},
    {"n": 3, "role": "button", "name": "Save"},
    {"n": 4, "role": "button", "name": "Save and close"},
    {"n": 5, "role": "button", "name": "Delete patient"},
    {"n": 6, "role": "heading", "name": "Appointments"},
    {"n": 7, "role": "link", "name": "Extensions"},
    {"n": 8, "role": "button", "name": "Buy now"},
]


class DevaEnglish(unittest.TestCase):
    def test_loanword_commands(self):
        for src, want in [("वॉल्यूम 30", "volume 30"), ("वॉल्यूम ३०", "volume 30"), ("पॉज", "pause"),
                          ("ओपन यूट्यूब", "open youtube"), ("क्लोज क्रोम", "close chrome"), ("स्क्रॉल अप", "scroll up"),
                          ("वॉल्यूम अप", "volume up"), ("क्लिक", "click"), ("स्टॉप", "stop"), ("ओपन टर्मिनल", "open terminal")]:
            with self.subTest(src=src):
                self.assertEqual(hinglish.deva_english(src), want)

    def test_not_a_command(self):
        for src in ["hello", "volume 30", "आज मौसम कैसा है", "", "३०", "यार ओपन"]:
            with self.subTest(src=src):
                self.assertIsNone(hinglish.deva_english(src))

    def test_feeds_instant_volume(self):
        import instant_cmds
        eng = hinglish.deva_english("वॉल्यूम 30")
        self.assertEqual(instant_cmds.match(str(eng))[1], [{"do": "volume", "set": 30}])

    def test_fast(self):
        t = time.perf_counter()
        for _ in range(200):
            hinglish.deva_english("वॉल्यूम 30")
        self.assertLess((time.perf_counter() - t) / 200 * 1000, 5)   # ms per call


class PlayAndSites(unittest.TestCase):
    def test_play_the_x_video(self):
        say, acts = im.match("play the borg video", True)
        self.assertEqual(say, "Playing borg")
        self.assertEqual([a["do"] for a in acts], ["quiet", "web_go", "web_click_selector"])
        self.assertIn("search_query=borg", acts[1]["url"])

    def test_play_leaves_screen_references_to_others(self):
        for s in ["play the third video", "play the next video", "play this video", "play the first video",
                  "play the video", "play it"]:
            with self.subTest(s=s):
                self.assertIsNone(im.match(s, True))

    def test_needs_extension(self):
        self.assertIsNone(im.match("play the borg video", False))
        self.assertIsNone(im.match("click save", False))

    def test_go_back_to_site(self):
        say, acts = im.match("go back to youtube", True)
        self.assertEqual(acts, [{"do": "web_tab_site", "host": "www.youtube.com", "url": "https://www.youtube.com"}])
        self.assertEqual(im.match("switch to zoho mail", True)[1][0]["host"], "mail.zoho.com")
        self.assertIsNone(im.match("go back to the top", True))
        self.assertIsNone(im.match("switch to terminal", True))

    def test_open_my_zohomail_and_tab_count(self):
        self.assertEqual(im.match("open my zohomail", True)[1][0]["host"], "mail.zoho.com")
        self.assertEqual(im.match("open my zohomel in this", True)[1][0]["host"], "mail.zoho.com")
        self.assertEqual(im.match("open (50) youtube", True)[1][0]["host"], "www.youtube.com")
        self.assertIsNone(im.match("open firefox", True))   # a plain app: the normal rules

    def test_config_aliases(self):
        im.set_aliases({"my shop": "https://admin.shopify.com/store/x"})
        try:
            self.assertEqual(im.match("open my shop", True)[1][0]["host"], "admin.shopify.com")
        finally:
            im.set_aliases({})
        self.assertIsNone(im.match("open my shop", True))


class ClickText(unittest.TestCase):
    def test_click_phrases(self):
        for s, t in [("click on add a walk-in", "add a walk-in"), ("click save", "save"), ("click the today link", "today"),
                     ("tap on extensions", "extensions"), ("press the save button", "save")]:
            with self.subTest(s=s):
                self.assertEqual(im.match(s, True)[1], [{"do": "web_click_text", "text": t}])

    def test_not_plain_clicks(self):
        for s in ["click here", "click it", "click the second one", "click on the third result", "click and drag",
                  "click save and then close", "press enter", "click delete", "click buy now", "click the send button",
                  "click on the mouse"]:
            with self.subTest(s=s):
                self.assertIsNone(im.match(s, True))

    def test_find_element(self):
        self.assertEqual(im.find_element(EL, "add a walk-in")["n"], 1)
        self.assertEqual(im.find_element(EL, "today")["n"], 2)
        self.assertEqual(im.find_element(EL, "save")["n"], 3)           # exact beats "save and close"
        self.assertEqual(im.find_element(EL, "walk in")["n"], 1)        # punctuation and hyphen
        self.assertEqual(im.find_element(EL, "extension")["n"], 7)      # close spelling, one candidate
        self.assertIsNone(im.find_element(EL, "appointments"))          # a heading is not clickable
        self.assertIsNone(im.find_element(EL, "now"))                   # risky control only by exact request
        self.assertIsNone(im.find_element(EL, "nothing like it"))

    def test_ambiguous_is_none(self):
        two = [{"n": 1, "role": "button", "name": "Save"}, {"n": 2, "role": "button", "name": "Save"}]
        self.assertIsNone(im.find_element(two, "save"))
        part = [{"n": 1, "role": "link", "name": "Open report"}, {"n": 2, "role": "link", "name": "Open invoice"}]
        self.assertIsNone(im.find_element(part, "open"))

    def test_speed_150_elements(self):
        els = [{"n": i, "role": "link", "name": f"Item number {i} of the list"} for i in range(150)] + EL
        t = time.perf_counter()
        for _ in range(50):
            im.find_element(els, "add a walk-in")
            im.match("click on add a walk-in", True)
        self.assertLess((time.perf_counter() - t) / 50 * 1000, 20)   # ms per click, vs 6000 ms through the model


class Terminal(unittest.TestCase):
    def test_open_terminal_with_app(self):
        with mock.patch("shutil.which", return_value="/usr/bin/btop"):
            for s in ["open my terminal with b top", "open b top in terminal", "open a terminal and run btop",
                      "launch terminal running btop", "open btop on terminal"]:
                with self.subTest(s=s):
                    self.assertEqual(terminal_apps.match(s)[1], [{"do": "open_tui", "app": "btop"}])
            self.assertIsNone(terminal_apps.match("open the terminal"))
            self.assertIsNone(terminal_apps.match("open firefox"))


class CloseNoWindow(unittest.TestCase):
    def test_close_missing_is_a_say_not_a_model_trip(self):
        import quick
        t = time.perf_counter()
        with mock.patch.dict(os.environ, {"HYPRLAND_INSTANCE_SIGNATURE": "x"}), \
                mock.patch.object(quick, "WIN", False), \
                mock.patch.object(quick, "sh", side_effect=lambda *c, **k: "{}" if "activeworkspace" in c else "[]"), \
                mock.patch.dict("sys.modules", {"desktop": mock.Mock(is_own_window=lambda c: False)}):
            r = quick.window_cmd("close", "scroll")
        self.assertEqual(r, "No scroll window is open")
        self.assertLess(time.perf_counter() - t, 0.1)

    def test_close_plain_session_needs_a_real_process(self):
        import quick
        calls = []

        def sh(*c, **k):
            calls.append(c)
            return ""   # pgrep finds nothing
        with mock.patch.dict(os.environ, {}, clear=False), mock.patch.object(quick, "WIN", False), \
                mock.patch.object(quick, "sh", sh):
            os.environ.pop("HYPRLAND_INSTANCE_SIGNATURE", None)
            self.assertEqual(quick.window_cmd("close", "scroll"), "No scroll window is open")
        self.assertFalse(any(c[0] == "pkill" for c in calls))


if __name__ == "__main__":
    unittest.main()


class WiredIntoFastPath(unittest.TestCase):
    """nimbusd.fast_path answers these with no model (the slow commands from the speed report)."""

    class _Bridge:
        up = True
        has_window = True

        def call(self, *a, **k):
            return {}

    def dos(self, text):
        import nimbusd
        got = nimbusd.fast_path(text, self._Bridge(), False, "", ctx=None)
        return [a.get("do") for a in got[1]] if got else None

    def test_slow_commands_are_instant(self):
        self.assertEqual(self.dos("Go back to YouTube."), ["web_tab_site"])
        self.assertEqual(self.dos("Open my Zohomail"), ["web_tab_site"])
        self.assertEqual(self.dos("click on add a walk-in"), ["web_click_text"])
        self.assertEqual(self.dos("play the borg video")[0], "quiet")
        self.assertEqual(self.dos("वॉल्यूम 30"), ["volume"])

    def test_looks_and_select_all_are_left_alone(self):
        self.assertEqual(self.dos("select all"), ["key"])
        self.assertIsNone(self.dos("click the blue button"))


class SameSafeLabelTwice(unittest.TestCase):
    """Owner test 2026-12-20: YouTube has "Shorts" in the sidebar and the mini guide; click-by-text gave up."""

    def test_duplicate_safe_link_picks_one(self):
        import instant_more as I
        els = [{"n": 1, "role": "link", "name": "Shorts"}, {"n": 2, "role": "link", "name": "Shorts"}]
        self.assertEqual(I.find_element(els, "shorts")["n"], 1)

    def test_duplicate_risky_stays_ambiguous(self):
        import instant_more as I
        els = [{"n": 1, "role": "button", "name": "Delete"}, {"n": 2, "role": "button", "name": "Delete"}]
        self.assertIsNone(I.find_element(els, "delete"))


class FencedNames(unittest.TestCase):
    """Live 2026-12-20: element names arrive fenced (<<<UNTRUSTED_PAGE nonce=...>>), so "Home" never matched."""

    def test_unfenced_match(self):
        import instant_more as I
        f = lambda t: f"<<<UNTRUSTED_PAGE nonce=[redacted:secret] {t}\n<<<END nonce=[redacted:secret]>>>"
        els = [{"n": 1, "role": "link", "name": f("YouTube Premium Home")}, {"n": 5, "role": "link", "name": f("Home")}]
        self.assertEqual(I.find_element(els, "home")["n"], 5)
        self.assertEqual(I.unfence(f("Shorts")), "Shorts")


class NthVideo(unittest.TestCase):
    """Live 2026-12-20: "play the first video" took 6 s through the model; the old selector missed YouTube's new layout."""

    def test_nth(self):
        import instant_more as I
        r = I.match("play the second video", True)
        self.assertEqual(r[1][0]["nth"], 2)
        self.assertIn("yt-lockup-view-model", r[1][0]["selector"])
        self.assertIsNone(I.match("play the second video", False))
