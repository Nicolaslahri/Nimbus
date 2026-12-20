import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import itertools
import socket
import unittest
from unittest import mock

import numpy as np

from camera import consent, router
from camera import features as feat
from camera.broker import CameraBroker
from camera.fakes import FakeCapture, synthetic_frame
from camera.features import lens_translate as lt
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # noqa: E702  (camera_testkit sits beside this file)
from camera_testkit import CamCase

MENU = ["Croissant au beurre\t2,40 €", "Pain au chocolat\t2,60 €", "Jus d'orange pressé\t4,50 €"]


def blurry():
    return np.full((120, 160, 3), 128, np.uint8)


def crisp():
    img = np.zeros((120, 160, 3), np.uint8)
    img[::2] = 255
    return img


class FakeOcrVision:
    def __init__(self, result):
        self.result = result
        self.calls = 0

    def ocr(self, image, *, feature_id="ocr"):
        self.calls += 1
        self.shape = image.shape
        return self.result

    def ask(self, *a, **k):
        raise AssertionError("the picture must not go to a model here")


class PhraseTable(unittest.TestCase):
    def test_target_language_table(self):
        table = [
            ("translate this", "translate", None),
            ("Translate this to Hindi", "translate", "Hindi"),
            ("translate this into French", "translate", "French"),
            ("what does this say in French", "translate", "French"),
            ("what does this say in English?", "translate", "English"),
            ("what does this say", "translate", None),
            ("nimbus, translate that to Japanese please".replace(" please", ""), "translate", "Japanese"),
            ("read this in Spanish", "translate", "Spanish"),
            ("say it out loud", "aloud", None),
            ("read it aloud", "aloud", None),
        ]
        for text, kind, lang in table:
            with self.subTest(text):
                r = lt.parse_phrase(text)
                self.assertIsNotNone(r)
                self.assertEqual((r.kind, r.target), (kind, lang))

    def test_read_in_language_also_speaks(self):
        self.assertTrue(lt.parse_phrase("read this in German").spoken)
        self.assertFalse(lt.parse_phrase("translate this to German").spoken)

    def test_other_sentences_do_not_match(self):
        for t in ("translate the meeting notes into a summary", "what does this word mean", "turn the camera off", "read my email"):
            with self.subTest(t):
                self.assertIsNone(lt.parse_phrase(t))

    def test_registered_phrases_route_here(self):
        self.assertIn(lt.FEATURE_ID, feat.registry)
        for t in ("translate this", "what does this say in French", "say it out loud"):
            self.assertEqual(feat.match_phrase(t)[0].id, lt.FEATURE_ID)


class Sharpest(unittest.TestCase):
    def test_picks_the_sharpest(self):
        frames = [blurry(), crisp(), synthetic_frame("text")]
        self.assertIs(lt.sharpest(frames), frames[1])
        self.assertGreater(lt.sharpness(crisp()), lt.sharpness(blurry()))

    def test_empty_and_tiny(self):
        self.assertIsNone(lt.sharpest([]))
        self.assertEqual(lt.sharpness(np.zeros((2, 2, 3), np.uint8)), 0.0)


class Prompt(unittest.TestCase):
    def test_prompt_keeps_order_and_prices(self):
        system, user = lt.build_prompt(MENU, "English", "French")
        pos = [user.index(l) for l in MENU]
        self.assertEqual(pos, sorted(pos))
        for price in ("2,40 €", "2,60 €", "4,50 €"):
            self.assertIn(price, user)
        self.assertIn("English", system)
        self.assertIn("prices", system)
        self.assertIn("1|Croissant", user)

    def test_answer_maps_back_in_order_and_restores_dropped_prices(self):
        answer = "1|Butter croissant\t2,40 €\n2|Chocolate pastry\n3|Fresh orange juice\t4,50 €"
        out = lt.parse_answer(answer, MENU)
        self.assertEqual(out[0], "Butter croissant\t2,40 €")
        self.assertTrue(out[1].endswith("2,60 €"))      # the model dropped it, the original price is put back
        self.assertEqual(len(out), 3)

    def test_missing_line_keeps_original(self):
        self.assertEqual(lt.parse_answer("1|Hello", ["Bonjour", "Merci"]), ["Hello", "Merci"])

    def test_language_guess(self):
        self.assertEqual(lt.guess_language("खोलने के बाद फ्रिज में रखें"), "Hindi")
        self.assertEqual(lt.guess_language("Jus d'orange pressé avec du sucre et de la glace"), "French")
        self.assertIsNone(lt.guess_language("Cola 2.50"))


class Run(CamCase):
    def setUp(self):
        super().setUp()
        self.registry = dict(feat.registry)
        self.addCleanup(lambda: (feat.registry.clear(), feat.registry.update(self.registry)))
        consent.grant(lt.FEATURE_ID)
        lt._last.update(text="", target="")
        frames = itertools.cycle([blurry(), crisp(), blurry()])
        self.broker = CameraBroker(capture_factory=lambda w, h, fps: FakeCapture(frames), emit=lambda ev, d: self.events.append((ev, d)),
                                   threaded=True)
        self.addCleanup(self.broker.shutdown)
        self.said, self.cards, self.statuses = [], [], []
        self.chat_calls = []

    def ctx(self, vision, settings=None):
        return feat.FeatureContext(broker=self.broker, vision=vision, say=self.said.append, card=self.cards.append,
                                   draw=lambda d: None, status=self.statuses.append, confirm=lambda q: False,
                                   settings=lambda k, d=None: (settings or {}).get(k, d))

    def chat(self, system, user, *, cloud):
        self.chat_calls.append((system, user, cloud))
        return "1|Butter croissant\t2,40 €\n2|Chocolate pastry\t2,60 €\n3|Squeezed orange juice\t4,50 €"

    def test_happy_path_card_and_cleanup(self):
        v = FakeOcrVision(lt.OcrResult(MENU, 0.92, "French"))
        res = lt.run(self.ctx(v), "translate this", chat=self.chat)
        self.assertTrue(res.ok)
        card = self.cards[0]
        self.assertEqual((card["type"], card["icon"], card["tone"], card["title"]), ("info", "translate", "#92d6ff", "Translation"))
        self.assertEqual(card["footnote"], "Camera used for 2 s, nothing saved")
        self.assertEqual([b["label"] for b in card["buttons"]], ["Copy", "Read aloud"])
        self.assertEqual(card["original"], "\n".join(MENU))
        self.assertIn("Butter croissant\t2,40 €", card["translation"])
        self.assertEqual(self.chat_calls[0][2], False)
        self.assertEqual(self.broker.active_leases(), [])          # ref count 0
        self.assertFalse(self.broker.is_active())
        self.assertEqual(v.shape, (120, 160, 3))

    def test_ocr_runs_on_the_sharpest_frame(self):
        seen = []
        v = FakeOcrVision(lt.OcrResult(MENU, 0.9, "French"))
        orig = v.ocr
        v.ocr = lambda img, **k: (seen.append(lt.sharpness(img)), orig(img, **k))[1]
        lt.run(self.ctx(v), "translate this", chat=self.chat)
        self.assertGreater(seen[0], lt.sharpness(blurry()))

    def test_target_from_phrase_then_setting_then_english(self):
        v = FakeOcrVision(lt.OcrResult(MENU, 0.9, "French"))
        lt.run(self.ctx(v), "translate this to Hindi", chat=self.chat)
        self.assertIn("Hindi", self.chat_calls[-1][0])
        lt.run(self.ctx(v, {"target_language": "German"}), "translate this", chat=self.chat)
        self.assertIn("German", self.chat_calls[-1][0])
        lt.run(self.ctx(v), "translate this", chat=self.chat)
        self.assertIn("English", self.chat_calls[-1][0])

    def test_low_confidence_never_calls_the_translator(self):
        for result in (lt.OcrResult(MENU, 0.2, "French"), lt.OcrResult([], 0.9), "~~ ;; ||"):
            self.chat_calls.clear()
            self.said.clear()
            res = lt.run(self.ctx(FakeOcrVision(result)), "translate this", chat=self.chat)
            self.assertFalse(res.ok)
            self.assertEqual(self.chat_calls, [])
            self.assertEqual(self.cards, [])
            self.assertEqual(self.said, ["I could not read this clearly, hold it steadier or closer"])
            self.assertEqual(self.broker.active_leases(), [])

    def test_cloud_off_asserts_no_network(self):
        def boom(*a, **k):
            raise AssertionError("network used")
        with mock.patch.object(socket.socket, "connect", boom), mock.patch.object(socket, "create_connection", boom):
            res = lt.run(self.ctx(FakeOcrVision(lt.OcrResult(MENU, 0.9, "French"))), "translate this", chat=self.chat)
        self.assertTrue(res.ok)
        self.assertEqual(self.chat_calls[0][2], False)
        self.assertNotIn("cloud", " ".join(self.statuses).lower())

    def test_default_chat_refuses_a_cloud_endpoint_without_consent(self):
        from camera import vision
        cloud_ep = vision.Endpoint("gpt-x", "https://api.example.com/v1", "k", cloud=True)
        with mock.patch.object(vision, "default_endpoints", lambda cloud: cloud_ep), \
                mock.patch("urllib.request.urlopen", side_effect=AssertionError("network used")):
            with self.assertRaises(Exception) as cm:
                lt.default_chat("s", "u", cloud=False)
        self.assertIn("consent", str(cm.exception))

    def test_cloud_flag_is_passed_only_with_consent_and_says_so(self):
        consent.set_cloud(lt.FEATURE_ID, True, ("gpt-x", "api.example.com"))
        lt.run(self.ctx(FakeOcrVision(lt.OcrResult(MENU, 0.9, "French"))), "translate this", chat=self.chat)
        self.assertTrue(self.chat_calls[0][2])
        self.assertTrue(any("cloud" in s.lower() for s in self.statuses))

    def test_only_text_reaches_the_translator(self):
        lt.run(self.ctx(FakeOcrVision(lt.OcrResult(MENU, 0.9, "French"))), "translate this", chat=self.chat)
        system, user, _ = self.chat_calls[0]
        self.assertTrue(isinstance(system, str) and isinstance(user, str))

    def test_already_in_target_language_skips_the_translator(self):
        res = lt.run(self.ctx(FakeOcrVision(lt.OcrResult(["Keep refrigerated"], 0.9, "English"))), "translate this", chat=self.chat)
        self.assertTrue(res.ok)
        self.assertEqual(self.chat_calls, [])
        self.assertIn("already in English", self.said[-1])

    def test_say_it_out_loud_follows_up_and_needs_no_camera(self):
        self.assertFalse(lt.run(self.ctx(FakeOcrVision(None)), "say it out loud").ok)   # nothing yet
        lt.run(self.ctx(FakeOcrVision(lt.OcrResult(MENU, 0.9, "French"))), "translate this", chat=self.chat)
        opened = self.broker.stats()["leases_opened"]
        self.said.clear()
        res = lt.run(self.ctx(FakeOcrVision(None)), "say it out loud")
        self.assertTrue(res.ok)
        self.assertIn("Butter croissant", self.said[0])
        self.assertEqual(self.broker.stats()["leases_opened"], opened)

    def test_read_in_language_speaks_the_translation(self):
        lt.run(self.ctx(FakeOcrVision(lt.OcrResult(MENU, 0.9, "French"))), "read this in English", chat=self.chat)
        self.assertIn("Butter croissant", self.said[-1])

    def test_routes_through_the_router_and_closes_the_camera(self):
        out = []
        router._env.update(emit=lambda ev, d: out.append((ev, d)), broker=self.broker,
                           vision=FakeOcrVision(lt.OcrResult(MENU, 0.9, "French")))
        self.addCleanup(router._env.update, dict(emit=None, broker=None, vision=None, confirm=None))
        with mock.patch.object(lt, "default_chat", self.chat):
            self.assertTrue(router.route("translate this to English", sync=True))
        self.assertTrue(any(ev == "card" and d.get("title") == "Translation" for ev, d in out))
        self.assertEqual(self.broker.active_leases(), [])

    def test_without_consent_the_camera_stays_shut(self):
        consent.revoke(lt.FEATURE_ID)
        out = []
        router._env.update(emit=lambda ev, d: out.append((ev, d)), broker=self.broker, vision=FakeOcrVision(None))
        self.addCleanup(router._env.update, dict(emit=None, broker=None, vision=None, confirm=None))
        self.assertTrue(router.route("translate this", sync=True))
        self.assertEqual(self.broker.stats()["leases_opened"], 0)


if __name__ == "__main__":
    unittest.main()
