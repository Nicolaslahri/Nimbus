# SPDX-License-Identifier: MIT
"""r50: the variant question (numbered options, answered by number / size / brand / something else), product photos from the
page, and the flow's refine loop."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))
import shopcore_fakes as K  # noqa: E402
from shop import choice as ch  # noqa: E402
from shop import flow as F  # noqa: E402
from shop import intent as I  # noqa: E402
from shop.cart import Candidate, parse_candidates, pick_best  # noqa: E402
from wallet import events  # noqa: E402

O = [ch.Option("Amul Taaza Toned Milk", "500 ml", 3000), ch.Option("Amul Taaza Toned Milk", "1 L", 5600),
     ch.Option("Mother Dairy Toned Milk", "500 ml", 2900), ch.Option("Nandini Milk", "1 L", 5200)]


def kind(text):
    r = ch.interpret(text, O, "milk")
    return r.kind, r.index if r.kind == "pick" else r.query


class Reading(unittest.TestCase):
    def test_numbers_in_english_and_hindi(self):
        for t, i in (("1", 0), ("one", 0), ("number 2", 1), ("the second one", 1), ("2nd", 1), ("two", 1), ("3", 2),
                     ("ek", 0), ("do", 1), ("teen", 2), ("char", 3), ("the last one", 3), ("option three", 2), ("yes", 0)):
            self.assertEqual(kind(t), ("pick", i), t)

    def test_a_number_that_is_not_in_the_list_is_not_a_pick(self):
        for t in ("5", "paanch", "number nine"):
            self.assertEqual(ch.interpret(t, O, "milk").kind, "unclear", t)

    def test_size_and_brand(self):
        self.assertEqual(kind("Nandini 1 litre"), ("pick", 3))
        self.assertEqual(kind("Amul 1 litre"), ("pick", 1))
        self.assertEqual(kind("Mother Dairy"), ("pick", 2))
        self.assertEqual(kind("nandini"), ("pick", 3))
        # "1 litre" fits two options: narrow with a new search on the same site, never a guess
        self.assertEqual(kind("1 litre"), ("refine", "milk 1 litre"))
        self.assertEqual(kind("the Amul one"), ("refine", "Amul"))          # two Amuls

    def test_something_else_entirely_is_a_new_search(self):
        self.assertEqual(kind("no, get Mother Dairy full cream milk"), ("refine", "Mother Dairy full cream milk"))
        self.assertEqual(kind("actually curd"), ("refine", "curd"))

    def test_cancel(self):
        for t in ("cancel", "stop", "never mind", "no", "nahi", "forget it"):
            self.assertEqual(ch.interpret(t, O, "milk").kind, "cancel", t)

    def test_question_is_numbered_short_and_a_question(self):
        q = ch.question_text("milk", O)
        self.assertIn("1, Amul Taaza Toned Milk, 500 ml, Rs 30", q)
        self.assertIn("4, Nandini Milk, 1 L, Rs 52", q)
        self.assertTrue(q.endswith("Which one?"))
        from voice.listening.followup import looks_like_question
        self.assertTrue(looks_like_question(q))

    def test_options_are_the_pages_top_five_without_duplicates(self):
        cs = [Candidate(f"p{i}", f"Milk {i % 3}", 1000, "1 L") for i in range(9)]
        self.assertEqual(len(ch.distinct([(c, None) for c in cs])), 3)
        cs = [Candidate(f"p{i}", f"Milk {i}", 1000 + i, "1 L") for i in range(9)]
        self.assertEqual(len(ch.distinct(cs)), 5)


class Images(unittest.TestCase):
    def test_only_https_public_hosts(self):
        good = "https://cdn.shop.example/p/1.jpg?w=200"
        self.assertEqual(ch.clean_image_url(good), good)
        for bad in ("http://cdn.shop.example/a.jpg", "data:image/png;base64,AAAA", "javascript:alert(1)", "https://127.0.0.1/a.png",
                    "https://localhost/a.png", "https://[::1]/a.png", "https://u:p@cdn.example.com/a.png", "https://intranet/a.png",
                    "https://cdn.example.com/a b.png", "https://x.example.com/" + "a" * 500, "", None, 5):
            self.assertEqual(ch.clean_image_url(bad), "", bad)

    def test_candidates_carry_the_photo_and_survive_without_one(self):
        cs = parse_candidates([{"id": "a", "title": "Amul Milk 1 L", "price": "56", "image": "https://cdn.shop.example/a.jpg"},
                               {"id": "b", "title": "Nandini Milk 1 L", "price": "52", "image": "http://insecure.example/b.jpg"},
                               {"id": "c", "title": "Mother Dairy Milk", "price": "50"}])
        self.assertEqual([c.image for c in cs], ["https://cdn.shop.example/a.jpg", "", ""])

    def test_the_event_schema_keeps_a_card_image(self):
        out = events.sanitize("confirm_card", {"id": "c1", "image": "https://cdn.shop.example/a.jpg", "junk": "x"})
        self.assertEqual(out["image"], "https://cdn.shop.example/a.jpg")
        self.assertNotIn("junk", out)


def two_milks(d):
    d.catalog["milk"] = [{"id": "a", "title": "Amul Gold Milk 500 ml", "price": "33", "image": "https://cdn.shop.example/gold.jpg"},
                         {"id": "b", "title": "Amul Taaza Milk 500 ml", "price": "27", "image": "https://cdn.shop.example/taaza.jpg"}]
    d.catalog["curd"] = [{"id": "c", "title": "Mother Dairy Curd 400 g", "price": "35", "image": "https://cdn.shop.example/curd.jpg"}]


class FlowRefine(unittest.TestCase):
    def go(self, answers, item="milk 500 ml"):
        d = K.FakeDriver()
        two_milks(d)
        ui = K.FakeUi()
        asked = []

        def ans(ranked):
            asked.append([c.title for c, _ in ranked])
            a = answers.pop(0)
            return a(ranked) if callable(a) else a
        ui.ask_answer = ans
        rig = K.Rig(driver=d, ui=ui, intent=K.make_intent(items=(I.ItemSpec(item, 1, "500 ml" if "500" in item else None),)))
        return rig, rig.run(), asked

    def test_a_pick_by_number_adds_that_product_and_the_card_shows_its_photo(self):
        rig, res, asked = self.go([lambda ranked: ranked[1][0]])
        self.assertEqual(res.status, "placed")
        self.assertEqual(len(asked), 1)
        card = next(d for ev, d in rig.events if ev == "confirm_card")
        self.assertEqual(card["image"], "https://cdn.shop.example/" + ("gold" if rig.driver.cart[0]["id"] == "a" else "taaza") + ".jpg")

    def test_something_else_searches_again_on_the_same_site_and_orders_that(self):
        rig, res, asked = self.go([F.Refine("curd")])
        self.assertEqual(res.status, "placed", res.reason)
        self.assertEqual([c[1] for c in rig.driver.calls if c[0] == "search"], ["milk 500 ml", "curd"])
        self.assertEqual(rig.driver.cart[0]["id"], "c")
        card = next(d for ev, d in rig.events if ev == "confirm_card")
        self.assertEqual(card["image"], "https://cdn.shop.example/curd.jpg")
        self.assertEqual([o for o in rig.driver.calls if o[0] == "open"][0][1], K.ORIGIN)     # never left the site

    def test_refine_then_ask_again_then_pick(self):
        d = K.FakeDriver()
        two_milks(d)
        d.catalog["toned"] = [{"id": "t1", "title": "Mother Dairy Toned Milk 500 ml", "price": "28"},
                              {"id": "t2", "title": "Mother Dairy Toned Milk 1 L", "price": "55"}]
        ui = K.FakeUi()
        seq = [F.Refine("toned"), lambda ranked: ranked[0][0]]
        ui.ask_answer = lambda ranked: (seq[0](ranked) if callable(seq[0]) else seq[0]) if len(seq) == 1 else seq.pop(0)
        rig = K.Rig(driver=d, ui=ui, intent=K.make_intent(items=(I.ItemSpec("milk 500 ml", 1, "500 ml"),)))
        res = rig.run()
        self.assertEqual(res.status, "placed", res.reason)
        self.assertTrue(rig.driver.cart[0]["id"].startswith("t"))

    def test_endless_refining_stops(self):
        rig, res, asked = self.go([F.Refine("curd")] * 10, item="curd")
        self.assertIn(res.status, ("placed", "cancelled", "failed"))
        d = K.FakeDriver()
        d.catalog["milk"] = [{"id": "a", "title": "Amul Gold Milk 500 ml", "price": "33"}, {"id": "b", "title": "Amul Taaza Milk 500 ml", "price": "27"}]
        ui = K.FakeUi()
        ui.ask_answer = lambda ranked: F.Refine("milk")
        rig = K.Rig(driver=d, ui=ui, intent=K.make_intent(items=(I.ItemSpec("milk 500 ml", 1, "500 ml"),)))
        res = rig.run()
        self.assertEqual((res.status, res.reason), ("cancelled", "no_pick"))
        self.assertEqual(len([c for c in d.calls if c[0] == "search"]), F.MAX_REFINES + 1)

    def test_no_photo_is_fine(self):
        d = K.FakeDriver()
        d.catalog["milk"] = [{"id": "a", "title": "Amul Gold Milk 500 ml", "price": "33"}, {"id": "b", "title": "Amul Taaza Milk 500 ml", "price": "27"}]
        ui = K.FakeUi()
        ui.ask_answer = lambda ranked: ranked[0][0]
        rig = K.Rig(driver=d, ui=ui, intent=K.make_intent(items=(I.ItemSpec("milk 500 ml", 1, "500 ml"),)))
        self.assertEqual(rig.run().status, "placed")
        card = next(dd for ev, dd in rig.events if ev == "confirm_card")
        self.assertNotIn("image", card)

    def test_one_clear_match_asks_nothing(self):
        d = K.FakeDriver()
        rig = K.Rig(driver=d, intent=K.make_intent(items=(I.ItemSpec("bread", 1),)))
        self.assertEqual(rig.run().status, "placed")
        self.assertNotIn("ask_pick", rig.ui.events)


if __name__ == "__main__":
    unittest.main()
