"""Realism pass (shard 4): inputs copied from what the daemon really hears and sees, not tidy test phrases.

Speech comes from real speech-to-text lines in nimbus.log (no capitals or punctuation guarantees, "please" at the
end, quotes, Hinglish). Windows use real Hyprland classes and real titles. Screens are built by the real
desktop.Screen from a hyprctl monitors reply (2560x1440 at scale 1.333, and an ultrawide). Nothing here touches a
real window, a compositor or the model."""
import os
import sys
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("NIMBUS_LOG", os.path.join(tempfile.gettempdir(), "nimbus-test-realism4.log"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import desktop  # noqa: E402
import nimbusd  # noqa: E402
import review_pause as rp  # noqa: E402
import screen_gate  # noqa: E402
import vision_answer as va  # noqa: E402
import where_is  # noqa: E402
from drawing.geometry import Box  # noqa: E402

NO_BRIDGE = mock.Mock(up=False)


def real_screen(width, height, scale, x=0, y=0, name="DP-1"):
    mon = {"name": name, "x": x, "y": y, "width": width, "height": height, "scale": scale, "focused": True}
    with mock.patch.object(desktop, "WIN", False), mock.patch.object(desktop, "hypr", lambda *a: [mon]):
        return desktop.Screen()


def fast(phrase, windows=(), ctx=None):
    with mock.patch.object(desktop, "list_windows", return_value=list(windows)), \
            mock.patch.object(nimbusd, "find_app_window", return_value=None):
        return nimbusd.fast_path(phrase, NO_BRIDGE, ctx=ctx)


class WhereIsSpeech(unittest.TestCase):
    def test_politeness_and_quotes_do_not_end_up_in_the_target(self):
        for text, want in [("Show me where the clock is, please.", "clock"), ("where is the Send button please", "Send"),
                           ("where is the 'Send' button", "Send"), ('Where is the "Compose" button?', "Compose"),
                           ("highlight the Reply button for me", "Reply"), ("point at the inbox now", "inbox"),
                           ("Nimbus, show me where the volume icon is", "volume"), ("where's my cursor", "cursor")]:
            self.assertEqual(where_is.parse(text), want, text)

    def test_apostrophes_inside_a_name_survive(self):
        self.assertEqual(where_is.parse("show me where the Don't Allow button is"), "Don't Allow")

    def test_not_screen_requests_heard_for_real(self):
        for text in ("Where is that guy?", "Where's that guy?", "Let's go out, where are you?", "Who is she?",
                     "Where are you going from?"):
            self.assertIsNone(where_is.parse(text), text)


class WhereIsWindows(unittest.TestCase):
    WINS = [
        {"id": "0x1", "app": "google-chrome", "title": "(2) Discord | #general - Google Chrome", "box": [10, 10, 900, 700],
         "lat": [10, 10], "lsize": [900, 700]},
        {"id": "0x2", "app": "discord", "title": "#general - Discord", "box": [900, 10, 600, 700], "lat": [900, 10], "lsize": [600, 700]},
        {"id": "0x3", "app": "nimbus", "title": "nimbus", "box": [600, 1000, 700, 60], "lat": [600, 1000], "lsize": [700, 60]},
        {"id": "0x4", "app": "spotify", "title": "Spotify Premium", "box": None, "lat": [3840, 0], "lsize": [800, 600]},
    ]

    def test_the_discord_app_beats_a_chrome_tab_about_discord(self):
        b = where_is.window_finder(self.WINS)("discord")
        self.assertEqual((b.x, b.w), (900, 600))

    def test_a_window_on_another_monitor_is_not_pointed_at(self):
        self.assertIsNone(where_is.window_finder(self.WINS)("spotify"))

    def test_our_own_bar_is_not_a_window_to_find(self):
        self.assertIsNone(where_is.window_finder(self.WINS)("bar"))
        self.assertIsNotNone(where_is.window_finder(self.WINS)("nimbus"))


class ScreenScale(unittest.TestCase):
    """The monitor Nimbus runs on: 2560x1440 at scale 1.333 is 1920x1080 layout points, shown as a 1568 px image."""

    def test_box_round_trips_through_the_real_screen(self):
        sc = real_screen(2560, 1440, 1.333)
        self.assertEqual((sc.w, sc.h), (1920, 1080))
        a = where_is.action_for(Box(1332, 1024, 90, 30, "DP-1", "a11y"), sc, "Send")
        px, py = a["at"]["px"]
        lx, ly = sc.to_layout(px, py)
        self.assertLessEqual(abs(lx - 1332), 2)
        self.assertLessEqual(abs(ly - 1024), 2)
        self.assertEqual(a["at"]["wh"], [round(90 * sc.k), round(30 * sc.k)])

    def test_second_monitor_offset(self):
        sc = real_screen(2560, 1440, 1.333, x=1920)
        a = where_is.action_for(Box(1920 + 100, 50, 80, 24, "DP-2", "a11y"), sc, "clock")
        self.assertEqual(a["at"]["px"], [round(100 * sc.k), round(50 * sc.k)])
        self.assertIsNone(where_is.action_for(Box(100, 50, 80, 24, "DP-1", "a11y"), sc, "clock"))   # on the other monitor

    def test_ultrawide_right_half_lands_in_the_lower_part(self):
        sc = real_screen(3440, 1440, 1.0)
        self.assertTrue(sc.split)
        a = where_is.action_for(Box(3000, 100, 80, 24, "DP-1", "a11y"), sc, "clock")
        self.assertGreater(a["at"]["px"][1], sc.hh)


class SpokenPoliteness(unittest.TestCase):
    CHROME = {"address": "0xf", "class": "google-chrome", "title": "Inbox (3) - nick@gmail.com - Gmail - Google Chrome",
              "at": [0, 0], "size": [1920, 1080], "workspace": "1", "recent": 0}

    def test_please_and_thanks_at_the_end(self):
        for p, want in [("Close this window, please", [{"do": "close_window"}]), ("close it please", [{"do": "close_window"}]),
                        ("Could you close this?", [{"do": "close_window"}]), ("Please close this window", [{"do": "close_window"}]),
                        ("Switch to workspace 2, please.", [{"do": "workspace", "n": 2}]),
                        ("next workspace, thanks", [{"do": "workspace", "rel": "next"}])]:
            self.assertEqual(fast(p, [self.CHROME])[1], want, p)

    def test_politeness_does_not_invent_a_command(self):
        self.assertIsNone(fast("could you tell me a joke", [self.CHROME]))
        self.assertIsNone(fast("please", [self.CHROME]))

    def test_pause_the_youtube_video(self):
        for p in ("Pause the YouTube video", "pause the youtube video."):
            r = fast(p)
            self.assertEqual(r[1], [{"do": "media", "action": "pause", "hint": "youtube"}], p)
        self.assertEqual(fast("Now Play It")[1][0]["action"], "play")

    def test_workspace_numbers_as_heard(self):
        self.assertEqual(fast("Workspace 2")[1], [{"do": "workspace", "n": 2}])
        self.assertEqual(fast("workspace two")[1], [{"do": "workspace", "n": 2}])


class PremiereFront(unittest.TestCase):
    def test_real_premiere_windows(self):
        for w in ({"app": "Adobe Premiere Pro.exe", "title": "Adobe Premiere Pro 2025 - D:\\Edits\\Reel_final.prproj *"},
                  {"class": "Premiere Pro", "title": "Adobe Premiere Pro - C:\\Users\\nick\\Videos\\Edit.prproj"}):
            self.assertTrue(nimbusd.premiere_front(w), w)

    def test_a_browser_tab_about_premiere_is_not_premiere(self):
        for w in ({"app": "google-chrome", "title": "Premiere Pro proxies tutorial - YouTube"},
                  {"app": "firefox", "title": "Adobe Premiere Pro - Wikipedia - Mozilla Firefox"},
                  {"app": "zen", "title": "Premiere Pro - Reddit"}):
            self.assertFalse(nimbusd.premiere_front(w), w)


class DescribeAsSpoken(unittest.TestCase):
    def test_phrases_that_mean_describe_the_screen(self):
        for t in ("Tell me what's on my screen.", "what am i looking at here", "What does it say?", "what is this error message",
                  "what do you see on my screen?", "what can you see", "read this to me", "What is written here",
                  "Can you tell me what is on my screen", "What's on my screen, please."):
            self.assertTrue(va.describe_only(t), t)

    def test_phrases_that_only_sound_like_it(self):
        for t in ("What is that?", "Who is she?", "what do you see in me", "what can you do", "Why is this Kala?",
                  "what's on my screen then close it", "Read this message and reply yes"):
            self.assertFalse(va.describe_only(t), t)


class ReviewPauseAsSpoken(unittest.TestCase):
    def test_cancel(self):
        for t in ("Stop.", "Wait, wait, wait.", "No, don't send it.", "रुको", "ruko zara", "Actually no", "Actually, wait",
                  "Let me check first", "let me read it first", "Not now.", "Hold on a second."):
            self.assertTrue(rp.parse_cancel(t), t)

    def test_not_a_cancel(self):
        for t in ("Send it", "Don't wait, send it", "ruk mat", "No problem", "No thanks", "Looks good, send it", "Now"):
            self.assertFalse(rp.parse_cancel(t), t)

    def test_approvals_while_the_pill_is_up(self):
        for t in ("Looks good", "Looks good, send it", "Perfect", "Good. Send it.", "Haan bhej do", "भेज दो", "Yeah, send it", "Send it please"):
            self.assertTrue(rp.parse_instant(t, "now").instant, t)

    def test_not_approvals(self):
        for t in ("No", "Not now", "Don't send", "Wait", "Looks bad", "Good morning"):
            self.assertFalse(rp.parse_instant(t, "now").instant, t)

    def test_request_wording(self):
        self.assertTrue(rp.parse_instant("Send the email to Manish right now", "request").instant)
        self.assertFalse(rp.parse_instant("Write email to Manish Verma", "request").instant)
        self.assertFalse(rp.parse_instant("Send it tomorrow", "request").instant)


class ScreenGateAsSpoken(unittest.TestCase):
    def test_system_state_in_real_wording(self):
        for t in ("what's the volume?", "What is my Volume?", "Set volume to 50%", "Turn the volume up.", "awaaz kam karo"):
            self.assertFalse(screen_gate.needs_screen(t, 0, []), t)

    def test_screen_requests_in_real_wording(self):
        for t in ("What is that?", "Who is she?", "Click on OK", "agree to this pop-up.", "Minimize it", "Close this reddit tab",
                  "Write e-mail to Manish Verma", "skip this song"):
            self.assertTrue(screen_gate.needs_screen(t, 0, []), t)

    def test_model_step_labels_never_empty(self):
        for lab in ("Click Send button", "Click Reply button", "Click Manish Kumar suggestion"):
            self.assertTrue(nimbusd.Task.__new__(nimbusd.Task).label({"do": "click", "x": 1332, "y": 1024, "label": lab}).strip())


if __name__ == "__main__":
    unittest.main()
