import json, os, sys, tempfile, time, unittest, unittest.mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import memory


class MemoryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        memory.PATH = os.path.join(self.tmp, "memory.json")
        p = unittest.mock.patch.object(memory, "REVIEW_LEARNED", False)  # these test the store; the review queue has its own tests
        p.start()
        self.addCleanup(p.stop)

    def raw(self):
        return json.load(open(memory.PATH))

    def test_dedupe_newer_wins_keeps_importance(self):
        memory.remember("Prefers Celsius for temperatures")
        memory.remember("prefers celsius temperatures always.", "learned")
        self.assertEqual(len(memory.facts()), 1)
        f = self.raw()["facts"][0]
        self.assertEqual(f["source"], "user")

    def test_secrets_not_stored(self):
        for t in ("my password is hunter2", "api key: abc", "token = xyz", "card 4111 1111 1111 1111",
                  "key sk-abcdefghijklmnopqrstuv"):
            self.assertEqual(memory.remember(t), "", t)
        self.assertEqual(memory.facts(), [])

    def test_length_cap(self):
        t = memory.remember("likes " + "very long words " * 40)
        self.assertLessEqual(len(t), memory.MAX_FACT_CHARS)

    def test_expiry_short_lived_and_stale(self):
        memory.remember("Has a dentist appointment tomorrow", "learned")
        f = self.raw()["facts"][0]
        self.assertIn("expires", f)
        f["expires"] = "2000-01-01"
        old = {"text": "Likes jazz", "at": "2000-01-01", "source": "learned", "importance": 1}
        mine = {"text": "Likes tea", "at": "2000-01-01", "source": "user", "importance": 1}
        json.dump({"facts": [f, old, mine], "slots": {}}, open(memory.PATH, "w"))
        self.assertEqual(memory.facts(), ["Likes tea"])
        self.assertEqual(memory.clean(), 2)

    def test_importance(self):
        memory.remember("Their birthday is in March", "learned")
        memory.remember("Watched a film", "learned")
        imps = {f["text"]: f["importance"] for f in self.raw()["facts"]}
        self.assertEqual(imps["Their birthday is in March"], 3)
        self.assertEqual(imps["Watched a film"], 1)

    def test_cap_drops_lowest_score_not_oldest(self):
        memory.remember("Their name is Nicolas")
        for i in range(memory.MAX_FACTS + 5):
            memory.remember(f"Trivia item{i} zebra{i}x quark{i}y", "learned")
        fs = memory.facts()
        self.assertLessEqual(len(fs), memory.MAX_FACTS)
        self.assertIn("Their name is Nicolas", fs)

    def test_prompt_budget_and_relevance(self):
        for i in range(60):
            memory.remember(f"Filler fact number{i} about thing{i}y", "learned")
        memory.remember("Uses the Tokyo office wifi", "learned")
        out = memory.for_model("what is the tokyo wifi", budget=300)
        self.assertLessEqual(sum(len(x) for x in out["facts"]), 300)
        self.assertTrue(any("Tokyo" in x for x in out["facts"]))

    def test_for_model_labels_and_hides_urls(self):
        memory.remember("Likes dark mode")
        memory.set_slot("calendar_url", "https://secret/x.ics")
        memory.set_slot("weather_place", "Paris")
        out = memory.for_model()
        self.assertTrue(out["facts"][0].startswith("The user said:"))
        self.assertEqual(out["settings"], {"weather_place": "Paris"})

    def test_forget_specific_and_not_all_caps_trap(self):
        memory.remember("Likes all caps in titles")
        memory.remember("Owns a red bike")
        gone = memory.forget("that I like all caps")
        self.assertEqual(gone, ["Likes all caps in titles"])
        self.assertEqual(memory.facts(), ["Owns a red bike"])
        self.assertEqual(memory.forget("zzz nothing"), [])

    def test_forget_everything_and_restore(self):
        memory.remember("Owns a red bike")
        memory.set_slot("weather_place", "Paris")
        self.assertEqual(len(memory.forget("everything")), 2)
        self.assertEqual(memory.summary(), [])
        self.assertEqual(memory.restore_wipe(), 1)
        self.assertEqual(memory.facts(), ["Owns a red bike"])
        self.assertEqual(memory.slot("weather_place"), "Paris")
        self.assertEqual(memory.restore_wipe(), 0)

    def test_summary_most_important_first(self):
        memory.remember("Watched a film", "learned")
        memory.remember("Their name is Nicolas")
        self.assertEqual(memory.summary()[0], "Their name is Nicolas")

    def test_corrupt_file_kept_not_wiped(self):
        open(memory.PATH, "w").write("{broken")
        self.assertEqual(memory.facts(), [])
        self.assertTrue(os.path.exists(memory.PATH + ".corrupt"))
        json.dump({"facts": ["junk", {"text": "ok fact"}], "slots": []}, open(memory.PATH, "w"))
        self.assertEqual(memory.facts(), ["ok fact"])

    def test_legacy_facts_without_importance(self):
        json.dump({"facts": [{"text": "Old fact here", "at": "2024-01-01", "source": "user"}], "slots": {}},
                  open(memory.PATH, "w"))
        self.assertEqual(memory.for_model()["facts"], ["The user said: Old fact here"])


if __name__ == "__main__":
    unittest.main()
