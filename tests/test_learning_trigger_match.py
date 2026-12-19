"""trigger_match: normalisation, exact / template / fuzzy tiers, scope ranking, hot-index sync, latency."""
import os
import random
import statistics
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from learning import trigger_match as tm  # noqa: E402
from learning.core import Draft, Kind, Status, Trust  # noqa: E402
from learning.testing import skill_draft, temp_learner, user_ctx  # noqa: E402


def put(L, trigger, scope="global", status=Status.active, trust=Trust.USER_VOICE, kind=Kind.skill, **kw):
    d = skill_draft(trigger, scope=scope)
    from learning.core import Item, new_id, triggers_norm
    it = Item(new_id(L.clock()), kind, scope, d.text, triggers_norm(trigger), d.body, trust, status, "test",
              created=L.clock(), last_used=kw.pop("last_used", 0.0), **kw)
    L.store.put(it, "test", "t")
    return it


class Normalise(unittest.TestCase):
    def test_fillers_and_punctuation(self):
        self.assertEqual(tm.normalise("Hey Nimbus, can you please open the Settings!"), "open the settings")
        self.assertEqual(tm.normalise("open settings please"), "open settings")
        self.assertEqual(tm.normalise("Could you play jazz, thanks"), "play jazz")
        self.assertEqual(tm.normalise("please"), "please")          # never normalised to nothing by fillers alone
        self.assertEqual(tm.normalise(""), "")

    def test_number_words(self):
        self.assertEqual(tm.normalise("set volume to twenty five"), "set volume to 25")
        self.assertEqual(tm.normalise("volume twenty-five"), "volume 25")
        self.assertEqual(tm.normalise("one hundred and five"), "105")
        self.assertEqual(tm.normalise("set a timer for ten minutes"), "set a timer for 10 minutes")
        self.assertEqual(tm.normalise("two hundred"), "200")

    def test_hindi_aliases(self):
        self.assertEqual(tm.normalise("spotify kholo"), "open spotify")
        self.assertEqual(tm.normalise("Spotify khol do"), "open spotify")
        self.assertEqual(tm.normalise("volume badhao"), "volume up")
        self.assertEqual(tm.normalise("gaana chalao"), "play song")
        self.assertEqual(tm.normalise("chrome band karo"), "close chrome")
        self.assertEqual(tm.normalise("mute karo"), "mute")
        self.assertEqual(tm.normalise("स्पॉटिफ़ाई खोलो").split()[0], "open")

    def test_idempotent_and_slots_kept(self):
        for s in ["Hey Nimbus can you play {thing} on Spotify please", "spotify kholo", "twenty five percent",
                  "OK, open the {app}!", "wi-fi off", "don't stop"]:
            n = tm.normalise(s)
            self.assertEqual(tm.normalise(n), n, s)
        self.assertEqual(tm.normalise("Play {Thing} on Spotify"), "play {thing} on spotify")

    def test_unicode_not_split(self):
        self.assertEqual(tm.normalise("खोलो"), "open")
        self.assertEqual(tm.normalise("café ouvert"), "café ouvert")


class Template(unittest.TestCase):
    def test_compile(self):
        rx, slots = tm.compile_template("play {thing} on spotify")
        self.assertEqual(slots, ["thing"])
        m = rx.match("play lo fi beats on spotify")
        self.assertEqual(m.group("thing"), "lo fi beats")
        self.assertIsNone(rx.match("play on spotify"))
        self.assertIsNone(rx.match("please play jazz on youtube"))

    def test_repeated_and_multi_slots(self):
        rx, slots = tm.compile_template("copy {a} to {b}")
        self.assertEqual(slots, ["a", "b"])
        self.assertEqual(rx.match("copy x to y").groupdict(), {"a": "x", "b": "y"})
        rx, slots = tm.compile_template("swap {a} with {a}")
        self.assertEqual(slots, ["a"])
        self.assertTrue(rx.match("swap q with q"))
        self.assertFalse(rx.match("swap q with r"))

    def test_all_slot_template_rejected(self):
        with self.assertRaises(ValueError):
            tm.compile_template("{a} {b}")


class Tiers(unittest.TestCase):
    def test_exact(self):
        with temp_learner() as L:
            a = put(L, "open firefox")
            put(L, "open chrome")
            hits = tm.match("Please open Firefox!", [a] + L.store.find(Kind.skill))
            self.assertEqual([(h.item_id, h.tier, h.score) for h in hits], [(a.id, "exact", 1.0)])

    def test_template_slots_keep_original_case(self):
        with temp_learner() as L:
            a = put(L, "play {thing} on spotify")
            hits = tm.match("can you play The Weeknd on Spotify", [a])
            self.assertEqual(len(hits), 1)
            self.assertEqual(hits[0].tier, "template")
            self.assertEqual(hits[0].slots, {"thing": "The Weeknd"})
            self.assertEqual(tm.match("play on spotify", [a]), [])
            self.assertEqual(tm.match("play jazz on youtube", [a]), [])

    def test_template_slot_with_number_words_recovers_original(self):
        with temp_learner() as L:
            a = put(L, "play {band}")
            h = tm.match("play One Direction", [a])[0]
            self.assertEqual(h.slots["band"], "One Direction")

    def test_more_specific_template_wins(self):
        with temp_learner() as L:
            a = put(L, "play {x}")
            b = put(L, "play {x} on spotify")
            hits = tm.match("play jazz on spotify", [a, b])
            self.assertEqual(hits[0].item_id, b.id)
            self.assertEqual(hits[0].slots["x"], "jazz")

    def test_exact_beats_template(self):
        with temp_learner() as L:
            a = put(L, "play {x}")
            b = put(L, "play music")
            self.assertEqual(tm.match("play music", [a, b])[0].item_id, b.id)

    def test_inactive_items_ignored(self):
        with temp_learner() as L:
            a = put(L, "open firefox", status=Status.disabled)
            b = put(L, "open firefox", status=Status.candidate)
            self.assertEqual(tm.match("open firefox", [a, b]), [])

    def test_hindi_matches_english_trigger(self):
        with temp_learner() as L:
            a = put(L, "open spotify")
            self.assertEqual(tm.match("spotify kholo", [a])[0].tier, "exact")


class Fuzzy(unittest.TestCase):
    PHRASES = ["open the settings app", "turn on the living room lights", "show me the weather forecast",
               "play some relaxing jazz music", "set a timer for 10 minutes", "turn off wifi", "volume up",
               "send a message to mom", "take a screenshot of the screen", "what is on my calendar today"]

    def items(self, L):
        return [put(L, p) for p in self.PHRASES]

    def test_close_variant_is_fuzzy_above_threshold(self):
        with temp_learner() as L:
            its = self.items(L)
            hits = tm.match("show me the weather forecasts", its)
            self.assertEqual(len(hits), 1)
            self.assertEqual(hits[0].tier, "fuzzy")
            self.assertGreaterEqual(hits[0].score, tm.FUZZY_MIN)
            self.assertLess(hits[0].score, 1.0)

    def test_never_fuzzy_below_threshold(self):
        rnd = random.Random(7)
        words = "open close show turn play set take send what the a on off up down music jazz wifi lights timer " \
                "settings app screen mom message weather forecast living room calendar today".split()
        with temp_learner() as L:
            its = self.items(L)
            for _ in range(400):
                q = " ".join(rnd.choice(words) for _ in range(rnd.randint(2, 6)))
                for h in tm.match(q, its, suggestions=True):
                    if h.tier == "fuzzy":
                        self.assertGreaterEqual(h.score, tm.FUZZY_MIN, q)
                    elif h.tier == "suggest":
                        self.assertTrue(tm.SUGGEST_MIN <= h.score < tm.FUZZY_MIN, (q, h.score))
                for h in tm.match(q, its):
                    self.assertNotEqual(h.tier, "suggest")

    def test_prefix_filter_equals_brute_force(self):
        rnd = random.Random(11)
        base = [" ".join(rnd.choice("alpha beta gamma delta omega sigma kappa lambda theta zeta".split())
                         for _ in range(rnd.randint(2, 5))) for _ in range(150)]
        with temp_learner() as L:
            its = {put(L, p).id: p for p in dict.fromkeys(base)}
            items = L.store.find(Kind.skill, limit=1000)
            for _ in range(150):
                q = rnd.choice(base)
                if rnd.random() < .7:                       # typo / token tweak
                    q = q[:-1] if rnd.random() < .5 else q + rnd.choice([" x", "s", "a"])
                got = {h.item_id for h in tm.match(q, items, suggestions=True, limit=1000) if h.tier != "exact"}
                nq = tm.normalise(q)
                if any(tm.normalise(p) == nq for p in its.values()):
                    continue
                sc = {i: tm.fuzzy_score(nq, tm.normalise(p)) for i, p in its.items()}
                want = {i for i, v in sc.items() if v >= tm.FUZZY_MIN} or \
                    {i for i, v in sc.items() if tm.SUGGEST_MIN <= v}
                self.assertEqual(got, want, q)

    def test_meaning_flips_are_refused(self):
        with temp_learner() as L:
            on = put(L, "turn on the wifi and bluetooth now please do it")
            self.assertEqual(tm.match("turn off the wifi and bluetooth now please do it", [on],
                                      suggestions=True), [])
            vol = put(L, "set the living room volume to 50 percent")
            self.assertEqual(tm.match("set the living room volume to 60 percent", [vol], suggestions=True), [])
            neg = put(L, "send the report to the whole team")
            self.assertEqual(tm.match("do not send the report to the whole team", [neg], suggestions=True), [])

    def test_did_you_mean_band(self):
        with temp_learner() as L:
            a = put(L, "take a screenshot of the screen")
            hits = tm.did_you_mean("take a screenshot of the whole screen", [a])
            self.assertEqual([h.tier for h in hits], ["suggest"])
            self.assertTrue(0.75 <= hits[0].score < 0.88)
            self.assertEqual(tm.match("take a screenshot of the whole screen", [a]), [])   # not auto-matched

    def test_unrelated_gives_nothing(self):
        with temp_learner() as L:
            self.assertEqual(tm.match("what is the capital of france", self.items(L), suggestions=True), [])


class Scope(unittest.TestCase):
    def test_app_beats_global(self):
        with temp_learner() as L:
            g = put(L, "new tab", trust=Trust.USER_VOICE)
            a = put(L, "new tab", scope="app:firefox", trust=Trust.USER_CONFIRMED)
            hits = tm.match("new tab", [g, a], app="Firefox")
            self.assertEqual([h.item_id for h in hits], [a.id, g.id])
            self.assertEqual([h.scope_rank for h in hits], [2, 0])
            self.assertEqual([h.item_id for h in tm.match("new tab", [g, a], app="kitty")], [g.id])
            self.assertEqual([h.item_id for h in tm.match("new tab", [g, a])], [g.id])

    def test_other_app_scope_excluded(self):
        with temp_learner() as L:
            a = put(L, "save all", scope="app:gimp")
            self.assertEqual(tm.match("save all", [a], app="firefox"), [])

    def test_ties_by_trust_then_conf_then_recency(self):
        with temp_learner() as L:
            lo = put(L, "go home", trust=Trust.USER_CONFIRMED)
            hi = put(L, "go home", trust=Trust.USER_VOICE)
            self.assertEqual(tm.match("go home", [lo, hi])[0].item_id, hi.id)
            weak = put(L, "go back", alpha=1.0, beta=5.0)
            strong = put(L, "go back", alpha=20.0, beta=1.0)
            self.assertEqual(tm.match("go back", [weak, strong])[0].item_id, strong.id)
            old = put(L, "go up", last_used=100.0)
            new = put(L, "go up", last_used=900.0)
            self.assertEqual(tm.match("go up", [old, new])[0].item_id, new.id)


class EvidenceDoesNotRebuild(unittest.TestCase):
    def test_feedback_keeps_index_and_hit_carries_fresh_item(self):
        with temp_learner(register=tm) as L:
            svc = L.service("matcher")
            a = put(L, "open firefox")
            svc.match("open firefox")
            n = svc.rebuilds + svc.patches
            L._evidence(a.id, "e1", 1, 1.0, "success")
            L._evidence(a.id, "e2", 1, 1.0, "success")
            hit = svc.match("open firefox")[0]
            self.assertEqual(svc.rebuilds + svc.patches, n)            # evidence is not a structural change
            self.assertEqual(hit.item.uses, 2)                         # ... and the hit is not a stale copy
            L.store.put(L.store.get(a.id).replace(trigger_norm="open chrome"), "test", "edit")
            self.assertEqual(svc.match("open firefox"), [])
            self.assertGreater(svc.rebuilds + svc.patches, n)

    def test_template_slot_count_and_long_text_are_bounded(self):
        with self.assertRaises(ValueError):
            tm.compile_template("a {b} c {d} e {f} g {h} i {j}")
        with temp_learner() as L:
            put(L, "play {x} on spotify")
            long = "play " + "word " * 60 + "on spotify"
            self.assertEqual(tm.match(long, L.store.find(kind=None, limit=10)), [])


class HotIndex(unittest.TestCase):
    def test_register_and_rebuild_on_change(self):
        with temp_learner(register=tm) as L:
            svc = L.service("matcher")
            self.assertIsInstance(svc, tm.Matcher)
            self.assertEqual(svc.match("open firefox"), [])
            a = put(L, "open firefox")
            self.assertEqual([h.item_id for h in svc.match("please open firefox")], [a.id])
            rebuilds = svc.rebuilds + svc.patches
            svc.match("open firefox")
            svc.match("open firefox")
            self.assertEqual(svc.rebuilds + svc.patches, rebuilds)    # unchanged store: no rebuild
            L.store.set_status(a.id, Status.disabled, "test", "t")
            self.assertEqual(svc.match("open firefox"), [])
            self.assertGreater(svc.rebuilds + svc.patches, rebuilds)
            L.store.undo(1)
            self.assertEqual([h.item_id for h in svc.match("open firefox")], [a.id])

    def test_register_twice_ok(self):
        with temp_learner(register=tm) as L:
            tm.register(L)
            self.assertTrue(L.has_service("matcher"))

    def test_best_and_match_ctx(self):
        with temp_learner(register=tm) as L:
            a = put(L, "play {x} on spotify")
            svc = L.service("matcher")
            ctx = user_ctx(L, "play Daft Punk on spotify")
            h = svc.best(ctx)
            self.assertEqual((h.item_id, h.tier, h.slots), (a.id, "template", {"x": "Daft Punk"}))
            self.assertIsNone(svc.best(user_ctx(L, "something else entirely")))

    def test_finds_items_via_store_for_all_kinds_wanted(self):
        with temp_learner(register=tm) as L:
            put(L, "my name", kind=Kind.fact)                      # facts are not instant-path items
            self.assertEqual(L.service("matcher").match("my name"), [])


class Latency(unittest.TestCase):
    def test_2000_rules_under_5ms(self):
        rnd = random.Random(3)
        verbs = "open close play show send find create delete rename move copy start stop mute check list".split()
        objs = "mail calendar music browser terminal folder photo video note timer alarm wifi screen report file".split()
        extra = "now today later home work quick daily weekly".split()
        with temp_learner(register=tm) as L:
            made = set()
            with L.store.batch("bulk"):
                while len(made) < 2000:
                    if rnd.random() < 0.15:
                        p = f"{rnd.choice(verbs)} {{thing}} in {rnd.choice(objs)} {rnd.choice(extra)}"
                    else:
                        p = f"{rnd.choice(verbs)} {rnd.choice(objs)} {rnd.choice(extra)} {rnd.choice(extra)}"
                    if p not in made:
                        made.add(p)
                        put(L, p)
            svc = L.service("matcher")
            t0 = time.perf_counter()
            svc.match("open mail")
            build = time.perf_counter() - t0
            self.assertEqual(svc.stats()["phrases"] + svc.stats()["templates"], 2000)
            queries = ["open mail now today", "open music zzz later", "open calender now today",
                       "send report to someone special please", "play {thing} in browser home".replace("{thing}", "jazz"),
                       "check the wifi status of the router", "rename photo quick daily", "xyzzy plugh",
                       "open mail now tody", "delete the whole terminal folder now"]
            times = []
            for _ in range(5):
                for q in queries:
                    t = time.perf_counter()
                    svc.match(q, suggestions=True)
                    times.append(time.perf_counter() - t)
            worst, med = max(times), statistics.median(times)
            print(f"\n  trigger_match 2000 rules: build {build * 1000:.0f} ms, median {med * 1000:.2f} ms, "
                  f"max {worst * 1000:.2f} ms")
            self.assertLess(med, 0.005)
            self.assertLess(sorted(times)[int(len(times) * .95)], 0.005)


if __name__ == "__main__":
    unittest.main()
