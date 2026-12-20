"""Hindi / Hinglish commands: the phrase corpus, Devanagari, English left alone, and the real instant-command path."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import time
import unittest
from unittest import mock

import hinglish
import quick

# (what the user says, the English command it becomes)
ROMAN = [
    # music and media
    ("gaana chalao", "play music"), ("gana bajao", "play music"), ("music chalu karo", "play music"),
    ("please gaana laga do", "play music"), ("video chalao", "play video"), ("chalao", "play"),
    ("gaana band karo", "pause"), ("gaana roko", "pause"), ("music roko", "pause"), ("gaana pause karo", "pause"),
    ("video pause karo", "pause video"), ("agla gaana", "next"), ("next gaana chalao", "next"),
    ("pichla gaana", "previous"), ("song change karo", "next"), ("gaana dobara chalao", "restart the song"),
    ("gaana shuru se chalao", "restart the song"), ("ye kaun sa gaana hai", "what song is this"),
    ("10 second aage jao", "skip forward 10 seconds"), ("10 sec peeche jao", "go back 10 seconds"),
    ("shuffle on karo", "turn on shuffle"),
    ("Kesariya chalao", "play Kesariya"), ("Arijit Singh ke gaane chalao", "play Arijit Singh"),
    ("Tum Hi Ho sunao", "play Tum Hi Ho"), ("lofi music chalao", "play lofi"),
    ("YouTube pe Kesariya chalao", "play Kesariya on youtube"),
    ("Kesariya YouTube pe bajao", "play Kesariya on youtube"),
    ("Spotify par Tum Hi Ho lagao", "play Tum Hi Ho on spotify"),
    # volume
    ("volume badhao", "volume up"), ("volume badha do", "volume up"), ("arre bhai volume thoda badha do", "volume up"),
    ("awaaz badhao", "volume up"), ("volume tez karo", "volume up"), ("volume kam karo", "volume down"),
    ("awaz kam kar do", "volume down"), ("awaz thodi kam karo", "volume down"), ("volume 50 karo", "set volume to 50"),
    ("volume 30 pe set karo", "set volume to 30"), ("volume full karo", "set volume to 100"), ("mute karo", "mute"),
    ("sound band karo", "mute"), ("unmute karo", "unmute"), ("brightness badhao", "brightness up"),
    ("roshni kam karo", "brightness down"), ("brightness 50 karo", "set brightness to 50"),
    # apps, tabs, windows
    ("YouTube kholo", "open YouTube"), ("youtube khol do", "open youtube"), ("Chrome open karo", "open Chrome"),
    ("mujhe YouTube kholna hai", "open YouTube"), ("Spotify chalao", "open Spotify"), ("settings kholo", "open settings"),
    ("wifi settings kholo", "open wifi settings"), ("Chrome band karo", "close Chrome"),
    ("chrome ko force quit karo", "force quit chrome"), ("naya tab kholo", "new tab"), ("nayi tab kholo", "new tab"),
    ("tab band karo", "close this tab"), ("window band karo", "close this window"), ("agla tab", "next tab"),
    ("neeche scroll karo", "scroll down"), ("upar scroll karo", "scroll up"), ("refresh karo", "refresh"),
    ("wapas jao", "go back"), ("fullscreen karo", "fullscreen"), ("sab select karo", "select all"),
    ("copy karo", "copy"), ("undo karo", "undo"), ("workspace 2 pe jao", "go to workspace 2"),
    # timers, alarms, reminders
    ("5 minute ka timer lagao", "set a timer for 5 minutes"), ("timer 10 minute ka lagao", "set a timer for 10 minutes"),
    ("10 minute ka timer set karo", "set a timer for 10 minutes"), ("30 second ka timer", "set a timer for 30 seconds"),
    ("ek ghante ka timer laga do", "set a timer for 1 hour"), ("dedh ghante ka timer", "set a timer for 90 minutes"),
    ("adha ghanta ka timer lagao", "set a timer for 30 minutes"), ("timer lagao 15 minute ke liye", "set a timer for 15 minutes"),
    ("mujhe 5 minute mein jaga dena", "set a timer for 5 minutes"),
    ("subah 7 baje ka alarm lagao", "set an alarm for 7 am"), ("kal subah 6 baje alarm lagao", "set an alarm for 6 am"),
    ("raat 11 baje ka alarm", "set an alarm for 11 pm"), ("dopahar 2 baje alarm lagao", "set an alarm for 2 pm"),
    ("saade 6 baje alarm lagao", "set an alarm for 6:30"),
    ("10 minute baad yaad dilana ki chai bana lo", "remind me in 10 minutes to chai bana lo"),
    ("2 ghante baad yaad dilana", "set a timer for 2 hours"),
    ("timer band karo", "cancel the timer"), ("sab alarm hata do", "cancel all alarms"),
    # weather, time, date, calendar
    ("kal ka weather", "weather tomorrow"), ("kal ka mausam", "weather tomorrow"), ("aaj ka mausam kaisa hai", "weather today"),
    ("mausam kaisa hai", "weather"), ("Delhi ka mausam", "weather in Delhi"), ("Mumbai mein mausam kaisa hai", "weather in Mumbai"),
    ("Pune ka weather", "weather in Pune"), ("kal ka mausam kaisa rahega", "weather tomorrow"),
    ("kya aaj baarish hogi", "is it going to rain today"), ("kya kal barish hogi", "is it going to rain tomorrow"),
    ("aaj kitni garmi hai", "weather today"), ("chhata le jaana chahiye kya", "do i need an umbrella"),
    ("kitne baje hain", "what time is it"), ("time kya hua hai", "what time is it"), ("abhi kya time hua hai", "what time is it"),
    ("aaj kya tareekh hai", "what's the date"), ("aaj ki date kya hai", "what's the date"), ("aaj kaun sa din hai", "what day is it"),
    ("aaj ka schedule", "what's on my calendar today"), ("kal meri meetings kya hain", "what's on my calendar tomorrow"),
    ("agli meeting kab hai", "when's my next meeting"),
    # system
    ("wifi band karo", "turn off wifi"), ("bluetooth chalu karo", "turn on bluetooth"), ("night light on karo", "turn on night light"),
    ("dnd on karo", "turn dnd on"), ("disturb mat karo", "turn dnd on"), ("mic mute karo", "mute my mic"),
    ("screen lock karo", "lock the screen"), ("laptop sleep karo", "sleep"), ("shutdown karo", "shutdown"),
    ("screenshot lo", "take a screenshot"), ("window ka screenshot lo", "take a screenshot of the window"),
    ("battery kitni hai", "battery"), ("cpu kitna use ho raha hai", "cpu"), ("ip address kya hai", "ip address"),
    # maths, units, notes, search
    ("2 plus 2 kitna hota hai", "2 plus 2"), ("10 gunaa 5 kitna hota hai", "10 times 5"),
    ("100 bhaag 4 kitna hota hai", "100 divided by 4"), ("5 ka 20 percent kitna hota hai", "20 percent of 5"),
    ("5 ka square root kya hai", "square root of 5"),
    ("100 dollar kitne rupaye hote hain", "convert 100 dollars to rupees"), ("5 km ko miles mein badlo", "convert 5 km to miles"),
    ("note karo ki kal doodh lana hai", "take a note kal doodh lana hai"), ("hello world note kar lo", "take a note hello world"),
    ("yaad rakho ki mera bag kala hai", "remember that mera bag kala hai"), ("mere notes dikhao", "show my notes"),
    ("main Delhi mein rehta hoon", "i live in Delhi"), ("clipboard mein kya hai", "what's in my clipboard"),
    ("google pe cricket score search karo", "google cricket score"), ("cricket score google karo", "google cricket score"),
    ("YouTube pe lofi search karo", "search youtube for lofi"),
    # several things in one go
    ("gaana chalao aur volume badhao", "play music and then volume up"),
    ("volume badhao phir gaana roko", "volume up and then pause"),
]

DEVANAGARI = [
    ("गाना चलाओ", "play music"), ("गाना बजाओ", "play music"), ("गाना बंद करो", "pause"), ("गाना रोको", "pause"),
    ("अगला गाना", "next"), ("अगला टैब", "next tab"), ("वॉल्यूम बढ़ाओ", "volume up"), ("आवाज़ बढ़ाओ", "volume up"),
    ("आवाज़ कम करो", "volume down"), ("वॉल्यूम 50 करो", "set volume to 50"), ("म्यूट करो", "mute"),
    ("यूट्यूब खोलो", "open youtube"), ("क्रोम खोलो", "open chrome"), ("क्रोम बंद करो", "close chrome"),
    ("5 मिनट का टाइमर लगाओ", "set a timer for 5 minutes"), ("टाइमर 10 मिनट का लगाओ", "set a timer for 10 minutes"),
    ("५ मिनट का टाइमर लगाओ", "set a timer for 5 minutes"),
    ("कल का मौसम", "weather tomorrow"), ("कल का वेदर", "weather tomorrow"), ("आज का मौसम कैसा है", "weather today"),
    ("मौसम कैसा है", "weather"), ("दिल्ली का मौसम", "weather in Delhi"), ("मुंबई में मौसम कैसा है", "weather in Mumbai"),
    ("कल दिल्ली में बारिश होगी क्या", "is it going to rain in Delhi tomorrow"),
    ("कितने बजे हैं", "what time is it"), ("सुबह 7 बजे का अलार्म लगाओ", "set an alarm for 7 am"),
    ("कल सुबह 6 बजे का अलार्म लगाओ", "set an alarm for 6 am"), ("स्क्रीनशॉट लो", "take a screenshot"),
    ("स्क्रीन लॉक करो", "lock the screen"), ("वाईफाई बंद करो", "turn off wifi"), ("ब्राइटनेस बढ़ाओ", "brightness up"),
    ("यूट्यूब पर केसरिया चलाओ", "play kesariya on youtube"), ("स्पॉटिफाई पर तुम ही हो चलाओ", "play tum hi ho on spotify"),
    ("अरिजीत सिंह के गाने चलाओ", "play arijit singh"), ("आज का शेड्यूल", "what's on my calendar today"),
    ("नोट करो कि दूध लाना है", "take a note dudh lana hai"),
    ("5 मिनट बाद याद दिलाना कि चाय बनानी है", "remind me in 5 minutes to chay banani hai"),
]

ENGLISH = [
    "remind me in 10 minutes to call mom", "play kesariya on youtube", "send a message to Rahul on whatsapp saying I am late",
    "open the file called notes", "what's the time", "turn on do not disturb", "mute my mic", "set an alarm for 7 am",
    "close this window", "take a screenshot of the area", "what is the capital of France", "translate good morning to Hindi",
    "tell me a joke", "open Chrome and go to youtube", "type hello in the terminal", "scroll down a bit",
    "turn the volume up by 20", "switch to workspace 3", "how many kilometers in a mile", "what's 15 percent of 200",
    "play the next song", "click the blue button", "search for python tutorials on youtube", "google best pizza near me",
    "I live in Pune", "remember that my wifi password is on the fridge", "tell me about the weather in Delhi tomorrow",
    "lock the screen", "pause the video", "a song by Arijit Singh", "open settings", "close discord", "force quit firefox",
    "call me back in five minutes", "me and my friend are playing", "weather tomorrow", "set a timer for 5 minutes",
    "play some music", "turn it up", "how do I do a for loop", "kal", "hai", "ka", "band", "timer", "volume",
]


class Corpus(unittest.TestCase):
    def check(self, table):
        for said, want in table:
            with self.subTest(said):
                self.assertEqual(hinglish.normalize(said), want)

    def test_roman(self):
        self.check(ROMAN)

    def test_devanagari(self):
        self.check(DEVANAGARI)

    def test_spelling_variants(self):
        self.check([("gaana chalao", "play music"), ("gana chalaao", "play music"), ("ganaa chalao", "play music"),
                    ("Volume Badhaao", "volume up"), ("volume badhao!", "volume up"), ("  volume   badhao  ", "volume up"),
                    ("Nimbus, volume badhao", "volume up"), ("hey nimbus gaana roko", "pause"),
                    ("volume badhao na", "volume up"), ("volume badhao yaar", "volume up"),
                    ("awaaz kam kijiye", "volume down"), ("youtube kholiye", "open youtube"),
                    ("5 mint ka timer lagao", "set a timer for 5 minutes"), ("5 minat ka taimar lagao", "set a timer for 5 minutes")])

    def test_english_untouched(self):
        for e in ENGLISH:
            with self.subTest(e):
                self.assertIsNone(hinglish.normalize(e))

    def test_not_a_command(self):
        for t in ["", "   ", "namaste", "Peru ki capital kya hai", "mujhe kuch samajh nahi aaya", "kal main office jaunga",
                  "x" * 300]:
            with self.subTest(t):
                self.assertIsNone(hinglish.normalize(t))

    def test_result_is_marked_and_never_translated_twice(self):
        out = hinglish.normalize("gaana chalao")
        self.assertIsInstance(out, hinglish.Translated)
        self.assertIsNone(hinglish.normalize(out))
        for said, want in ROMAN + DEVANAGARI:  # English output must not look like Hinglish to the rules
            with self.subTest(said):
                self.assertIsNone(hinglish.normalize(str(want)))

    def test_fast(self):
        phrases = [s for s, _ in ROMAN + DEVANAGARI]
        t0 = time.perf_counter()
        for _ in range(3):
            for p in phrases:
                hinglish.normalize(p)
        per = (time.perf_counter() - t0) / (3 * len(phrases))
        self.assertLess(per, 0.005, f"{per * 1000:.2f} ms a phrase")


class Transliteration(unittest.TestCase):
    def test_words(self):
        for deva, latin in [("गाना", "gana"), ("चलाओ", "chalao"), ("कितना", "kitna"), ("मौसम", "mausam"), ("केसरिया", "kesariya"),
                            ("है", "hai"), ("में", "mein"), ("५ मिनट", "5 minute"), ("English words stay", "English words stay")]:
            with self.subTest(deva):
                self.assertEqual(hinglish.transliterate(deva), latin)


class Durations(unittest.TestCase):
    def test_units(self):
        self.assertEqual(hinglish._fmt_dur(3600), "1 hour")
        self.assertEqual(hinglish._fmt_dur(90), "90 seconds")
        self.assertEqual(hinglish._fmt_dur(5400), "90 minutes")
        self.assertEqual(hinglish._parse_dur("1 ghanta 30 minute"), 5400)
        self.assertEqual(hinglish._parse_dur("dhai ghante"), 9000)


class InstantCommands(unittest.TestCase):
    """The converted phrase must reach the real handlers, not just look right."""

    def quick(self, said):
        got = quick.match(said)
        self.assertIsNotNone(got, said)
        return got[1]

    def test_quick_match_takes_hinglish(self):
        a = self.quick("5 minute ka timer lagao")
        self.assertEqual((a["do"], a["secs"]), ("timer", 300))
        self.assertEqual(self.quick("kal ka weather")["do"], "weather")
        self.assertEqual(self.quick("kal ka weather")["day"], "tomorrow")
        self.assertEqual(self.quick("Delhi ka mausam")["where"], "Delhi")
        self.assertEqual(self.quick("kitne baje hain")["do"], "say_time")
        self.assertEqual(self.quick("aaj ka schedule")["do"], "agenda")
        self.assertEqual(self.quick("wifi band karo")["on"], False)
        a = self.quick("10 minute baad yaad dilana ki chai bana lo")
        self.assertEqual((a["do"], a["spec"]["text"]), ("rem_add", "Chai bana lo"))
        self.assertAlmostEqual(a["spec"]["trigger"]["at"] - time.time(), 600, delta=30)
        self.assertEqual(self.quick("100 dollar kitne rupaye hote hain")["do"], "convert")
        self.assertEqual(self.quick("कल का मौसम")["day"], "tomorrow")

    def fast(self, said, up=True):
        import nimbusd
        with mock.patch.object(nimbusd, "spotify_installed", return_value=False):
            return nimbusd.fast_path(said, mock.Mock(up=up))

    def test_fast_path_actions(self):
        self.assertEqual(self.fast("volume badhao")[1], [{"do": "volume", "change": 10}])
        self.assertEqual(self.fast("volume kam karo")[1], [{"do": "volume", "change": -10}])
        self.assertEqual(self.fast("volume 50 karo")[1], [{"do": "volume", "set": 50}])
        self.assertEqual(self.fast("mute karo")[1], [{"do": "volume", "mute": "on"}])
        self.assertEqual(self.fast("gaana band karo")[1][0]["action"], "pause")
        self.assertEqual(self.fast("agla gaana")[1][0]["action"], "next")
        self.assertEqual(self.fast("gaana chalao")[1][0]["action"], "play")
        self.assertEqual(self.fast("YouTube kholo")[1][0]["url"], "https://www.youtube.com")
        self.assertEqual(self.fast("naya tab kholo")[1], [{"do": "key", "keys": "ctrl+t"}])
        self.assertEqual(self.fast("workspace 2 pe jao")[1], [{"do": "workspace", "n": 2}])
        play = self.fast("YouTube pe Kesariya chalao")[1]
        self.assertIn("search_query=kesariya", play[1]["url"])
        self.assertEqual(self.fast("कल का मौसम")[1][0]["args"]["day"], "tomorrow")

    def test_several_clauses_in_one_go(self):
        say, acts = self.fast("gaana chalao aur volume badhao")
        self.assertEqual([a["do"] for a in acts], ["media", "volume"])

    def test_english_still_works(self):
        self.assertEqual(self.fast("volume up")[1], [{"do": "volume", "change": 10}])
        self.assertEqual(self.fast("what's the weather tomorrow")[1][0]["args"]["day"], "tomorrow")

    def test_looks_like_command_for_voice(self):
        import nimbusd
        for said in ["gaana chalao", "volume badhao", "YouTube kholo", "कल का मौसम"]:
            with self.subTest(said):
                self.assertTrue(nimbusd.looks_like_command(said, mock.Mock(up=True)))


if __name__ == "__main__":
    unittest.main()
