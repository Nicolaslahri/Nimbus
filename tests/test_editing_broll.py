"""B-roll skill: matching, planning and allocation without Premiere, then handlers against FakePremiere."""
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402
from editing import broll  # noqa: E402
from editing.core import HISTORY, NeedsApproval, SkillError, match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402


def item(name, bin_="B-Roll", dur=10.0, path=None, meta="", **kw):
    return dict({"name": name, "nodeId": "n-" + name, "mediaPath": path or f"/footage/{bin_}/{name}", "bin": bin_,
                 "duration": dur, "offline": False, "meta": meta}, **kw)


def speech(text, start=0.0, step=0.5):
    """Words said one every `step` seconds: [{w, s, e}] in source time."""
    return [{"w": w, "s": start + i * step, "e": start + i * step + step * 0.9} for i, w in enumerate(text.split())]


FOOTAGE = [item("serum_pour_01.mp4", "Products/Serum"), item("serum_drop_02.mp4", "Products/Serum", dur=4.0),
           item("coffee_beans.mov", "Food", dur=8.0), item("city_drone.mp4", "B-Roll/Drone", dur=12.0),
           item("logo.png", "Graphics", dur=0), item("song.wav", "Audio", dur=100), item("old.mp4", "Food", dur=9, offline=True)]
TALK = "i love this serum it is great and my morning coffee beans taste nice but the serum is better"


class Pure(unittest.TestCase):
    def test_stem_and_tokens(self):
        self.assertEqual(broll.stem("Serums,"), "serum")
        self.assertEqual(broll.stem("serum's"), "serum")
        self.assertEqual(broll.stem("berries"), "berry")
        self.assertEqual(broll.stem("boxes"), "box")
        self.assertEqual(broll.stem("glass"), "glass")
        self.assertEqual(broll.tokens("Serum_Pour-03.mov"), ["serum", "pour"])
        self.assertEqual(broll.tokens("CoffeeBeans_final_v2.mp4"), ["coffee", "bean"])
        self.assertEqual(broll.tokens("B-Roll"), [])

    def test_kind_and_usable(self):
        self.assertEqual(broll.kind_of(item("a.mp4")), "video")
        self.assertEqual(broll.kind_of(item("logo.PNG")), "still")
        self.assertEqual(broll.kind_of(item("song.wav")), "audio")
        self.assertTrue(broll.usable(item("a.mp4")))
        self.assertFalse(broll.usable(item("a.mp4", offline=True)))
        self.assertFalse(broll.usable(item("song.wav")))
        self.assertFalse(broll.usable(item("tiny.mp4", dur=0.2)))
        self.assertTrue(broll.usable(item("logo.png", dur=0)))

    def test_bin_matches(self):
        self.assertTrue(broll.bin_matches("Products/Serum", "serum"))
        self.assertTrue(broll.bin_matches("Products/Serum", "Products/Serum"))
        self.assertTrue(broll.bin_matches("Products/Serum/Close ups", "products"))
        self.assertTrue(broll.bin_matches("Products/Serum", "serums"))
        self.assertFalse(broll.bin_matches("Products/Serum", "coffee"))
        self.assertFalse(broll.bin_matches("", "serum"))

    def test_map_words_follows_in_point_start_and_speed(self):
        clip = {"start": 100.0, "inPoint": 10.0, "outPoint": 20.0, "speed": 2.0}
        words = [{"w": "a", "s": 9.0, "e": 9.5}, {"w": "b", "s": 12.0, "e": 13.0}, {"w": "c", "s": 19.5, "e": 21.0},
                 {"w": "d", "s": 25.0, "e": 26.0}]
        got = broll.map_words(words, clip)
        self.assertEqual([w["w"] for w in got], ["b", "c"])
        self.assertAlmostEqual(got[0]["s"], 101.0)
        self.assertAlmostEqual(got[0]["e"], 101.5)
        self.assertAlmostEqual(got[1]["e"], 105.0)       # cut off at the clip's out point

    def test_find_mentions_plural_phrase_and_clusters(self):
        words = [dict(w, ) for w in speech("Serums are great. The serum, really! coffee beans and Coffee Bean")]
        got = broll.find_mentions(words, ["serum"])
        self.assertEqual([m["text"] for m in got], ["Serums", "serum,"])
        got = broll.find_mentions(words, ["coffee bean"])
        self.assertEqual(len(got), 2)
        self.assertEqual(got[0]["text"], "coffee beans")
        both = broll.find_mentions(words, ["serum", "coffee beans"])
        self.assertEqual(len(both), 4)
        cl = broll.cluster_mentions(broll.find_mentions(words, ["serum"]), gap=3.0)
        self.assertEqual(len(cl), 1)
        self.assertEqual(cl[0]["count"], 2)
        self.assertEqual(len(broll.cluster_mentions(broll.find_mentions(words, ["serum"]), gap=0.1)), 2)

    def test_normalize_mappings(self):
        m = broll.normalize_mappings([{"topic": "serum", "bin": "Products/Serum"},
                                      {"topic": "coffee", "keywords": "coffee, beans", "items": "coffee_beans"}])
        self.assertEqual(m[0]["keywords"], ["serum"])
        self.assertEqual(m[1]["keywords"], ["coffee", "beans"])
        self.assertEqual(m[1]["items"], ["coffee_beans"])
        self.assertEqual(broll.normalize_mappings({"serum": "Products"})[0]["bin"], "Products")
        self.assertEqual(broll.normalize_mappings('[{"topic":"a","bin":"B"}]')[0]["topic"], "a")
        for bad in ([], None, [{"topic": "x"}], ["serum"], [{"bin": "Foo"}], "nonsense"):
            with self.assertRaises(SkillError):
                broll.normalize_mappings(bad)

    def test_pool_for_mapping(self):
        pool = broll.pool_for_mapping({"topic": "serum", "bin": "Serum", "items": []}, FOOTAGE)
        self.assertEqual([i["name"] for i in pool], ["serum_drop_02.mp4", "serum_pour_01.mp4"])
        pool = broll.pool_for_mapping({"topic": "x", "bin": "", "items": ["coffee_beans"]}, FOOTAGE)
        self.assertEqual([i["name"] for i in pool], ["coffee_beans.mov"])
        # offline, audio-only and wrong-bin footage never qualify
        pool = broll.pool_for_mapping({"topic": "food", "bin": "Food", "items": []}, FOOTAGE)
        self.assertEqual([i["name"] for i in pool], ["coffee_beans.mov"])

    def test_topics_from_footage(self):
        words = [{"w": w, "s": i, "e": i + 0.5} for i, w in enumerate(TALK.split())]
        topics = {t["topic"]: [i["name"] for i in t["pool"]] for t in broll.auto_topics(FOOTAGE, words)}
        self.assertIn("serum", topics)
        self.assertIn("coffee", topics)
        self.assertIn("bean", topics)
        self.assertNotIn("drone", topics)
        self.assertEqual(topics["serum"], ["serum_drop_02.mp4", "serum_pour_01.mp4"])     # name + bin match ties: natural order
        # a word said all the time is not a topic
        spam = [{"w": "serum", "s": i, "e": i + 0.4} for i in range(40)]
        self.assertEqual([t["topic"] for t in broll.auto_topics(FOOTAGE, spam)], [])

    def test_topic_pool_ranks_name_over_bin(self):
        items = [item("a.mp4", "Coffee"), item("coffee_pour.mp4", "Misc"), item("zzz.mp4", "Other")]
        self.assertEqual([i["name"] for i in broll.topic_pool(["coffee"], items)], ["coffee_pour.mp4", "a.mp4"])

    def test_allocator_never_repeats_footage(self):
        a = broll.Allocator(min_len=1.5)
        clip = item("x.mp4", dur=7.0)
        got = [a.take([clip], 3.0) for _ in range(4)]
        self.assertEqual([g[1] for g in got[:2]], [0.0, 3.25])          # next piece starts after the last plus a pad
        self.assertAlmostEqual(got[1][2], 3.0)
        self.assertIsNone(got[2])                                       # 6.5..7 is too short to use
        # footage already on the timeline is off limits
        a = broll.Allocator({broll.media_key(clip): [(0.0, 5.0)]}, 1.5)
        t = a.take([clip], 3.0)
        self.assertEqual(t[1], 5.0)
        self.assertAlmostEqual(t[2], 2.0)                                # shortened to what is left
        still = item("logo.png", dur=0)
        a = broll.Allocator()
        self.assertIsNotNone(a.take([still], 3.0))
        self.assertIsNone(a.take([still], 3.0))

    def test_allocator_prefers_fresh_footage(self):
        a = broll.Allocator(min_len=1.5)
        big, small = item("big.mp4", dur=30), item("small.mp4", dur=3)
        a.take([big], 2.0)
        self.assertEqual(a.take([big, small], 2.0)[0]["name"], "small.mp4")

    def test_best_gap_and_overlaps(self):
        self.assertTrue(broll.overlaps([(5, 8)], 7, 9))
        self.assertFalse(broll.overlaps([(5, 8)], 8, 9))
        self.assertEqual(broll.best_gap([(5, 6)], 4, 10, 1.5, near=9), (6, 10))
        self.assertEqual(broll.best_gap([(5, 9)], 4, 10, 1.5, near=5), None)
        self.assertEqual(broll.best_gap([], 4, 10, 1.5, near=5), (4, 10))

    def test_choose_track_never_covers_a_graphic(self):
        def tr(i, clips=(), locked=False):
            return {"index": i, "name": f"V{i + 1}", "locked": locked,
                    "clips": [{"start": s, "end": e, "enabled": True} for s, e in clips]}
        tracks = [tr(0, [(0, 30)]), tr(1), tr(2)]
        self.assertEqual(broll.choose_track(tracks, 0, 5, 8, 1.5, {}, 5)[:2], (1, (5, 8)))
        # V2 has a lower third at 6-9: window is trimmed on V2, not moved up to V3 (which would hide it)
        tracks = [tr(0, [(0, 30)]), tr(1, [(6, 9)]), tr(2)]
        idx, win, _ = broll.choose_track(tracks, 0, 4, 10, 1.5, {}, 4.5)
        self.assertEqual((idx, win), (1, (4, 6)))
        idx, win, why = broll.choose_track(tracks, 0, 6.5, 8.5, 1.5, {}, 6.5)
        self.assertIsNone(idx)
        self.assertIn("graphic", why)
        # a locked, empty V2 is stepped over: nothing is hidden by using V3
        tracks = [tr(0, [(0, 30)]), tr(1, locked=True), tr(2)]
        self.assertEqual(broll.choose_track(tracks, 0, 5, 8, 1.5, {}, 5)[0], 2)
        # no upper track at all: a new one
        self.assertEqual(broll.choose_track([tr(0, [(0, 30)])], 0, 5, 8, 1.5, {}, 5)[0], 1)
        # shots planned earlier count as occupied
        self.assertEqual(broll.choose_track([tr(0, [(0, 30)]), tr(1)], 0, 5, 8, 1.5, {1: [(4, 6.5)]}, 7)[:2], (1, (6.5, 8)))


def dlg(start=0.0, end=60.0, track=0):
    return {"start": start, "end": end, "track": track}


def tracks_v(*upper):
    base = {"index": 0, "name": "V1", "locked": False, "clips": [{"start": 0, "end": 60, "enabled": True}]}
    out = [base]
    for i, clips in enumerate(upper, 1):
        out.append({"index": i, "name": f"V{i + 1}", "locked": False,
                    "clips": [{"start": s, "end": e, "enabled": True} for s, e in clips]})
    return out


def cl(topic, start, end=None, text=None):
    return {"topic": topic, "start": start, "end": end if end is not None else start + 0.5, "text": text or topic}


class Planning(unittest.TestCase):
    def pool(self, *names, dur=10.0):
        return [item(n, dur=dur) for n in names]

    def test_shot_starts_before_the_word_and_is_frame_exact(self):
        p = broll.plan_broll([cl("serum", 10.0)], {"serum": self.pool("a.mp4")}, [dlg()], tracks_v(), 25.0)
        s = p.placements[0]
        self.assertAlmostEqual(s.start, 9.72)                    # 10.0 - 0.3 lead, snapped to 25 fps
        self.assertEqual(s.track, 1)
        self.assertGreaterEqual(s.duration, 1.5)
        self.assertLessEqual(s.duration, 4.5)
        self.assertAlmostEqual(s.duration * 25, round(s.duration * 25))
        self.assertAlmostEqual(s.start * 25, round(s.start * 25))

    def test_shot_stays_inside_the_dialogue_clip(self):
        p = broll.plan_broll([cl("serum", 29.2)], {"serum": self.pool("a.mp4")}, [dlg(0, 30)], tracks_v(), 30.0)
        self.assertEqual(p.placements, [])
        self.assertIn("end of the clip", p.skipped[0][2])
        p = broll.plan_broll([cl("serum", 70)], {"serum": self.pool("a.mp4")}, [dlg(0, 30)], tracks_v(), 30.0)
        self.assertIn("nobody is talking", p.skipped[0][2])
        p = broll.plan_broll([cl("serum", 5), cl("serum", 36)], {"serum": self.pool("a.mp4", "b.mp4")},
                             [dlg(0, 30), dlg(33, 60)], tracks_v(), 30.0)
        for s in p.placements:                                   # a shot never straddles the cut between clips
            self.assertTrue(s.end <= 30.0 + 1e-6 or s.start >= 33.0 - 1e-6)

    def test_no_overlap_and_gap_between_shots(self):
        clusters = [cl("serum", 10), cl("serum", 11), cl("coffee", 14.5), cl("coffee", 30)]
        pools = {"serum": self.pool("a.mp4", "b.mp4"), "coffee": self.pool("c.mp4", "d.mp4")}
        p = broll.plan_broll(clusters, pools, [dlg()], tracks_v(), 30.0)
        sh = p.placements
        for x, y in zip(sh, sh[1:]):
            self.assertGreaterEqual(y.start, x.end + broll.MIN_GAP - 1e-6)
        self.assertGreaterEqual(p.covered, 1)                    # the 12 s mention was said under the first shot

    def test_no_duplicate_footage(self):
        clusters = [cl("serum", 10), cl("serum", 30), cl("serum", 50)]
        pool = {"serum": [item("a.mp4", dur=3.0), item("b.mp4", dur=3.0)]}
        p = broll.plan_broll(clusters, pool, [dlg()], tracks_v(), 30.0)
        self.assertEqual(len(p.placements), 2)                   # only two clips of footage; the third mention is skipped
        self.assertEqual({s.item["name"] for s in p.placements}, {"a.mp4", "b.mp4"})
        self.assertIn("no unused footage", p.skipped[0][2])
        # footage already on the timeline counts as used
        used = {broll.media_key(pool["serum"][0]): [(0.0, 4.0)]}
        p = broll.plan_broll(clusters, pool, [dlg()], tracks_v(), 30.0, used=used)
        self.assertEqual([s.item["name"] for s in p.placements], ["b.mp4"])

    def test_one_long_clip_gives_different_pieces(self):
        pool = {"serum": [item("long.mp4", dur=20.0)]}
        p = broll.plan_broll([cl("serum", 10), cl("serum", 30)], pool, [dlg()], tracks_v(), 30.0, max_len=3.0)
        ins = [s.in_seconds for s in p.placements]
        self.assertEqual(len(ins), 2)
        self.assertGreaterEqual(ins[1], ins[0] + p.placements[0].duration)

    def test_graphics_are_not_covered(self):
        # a lower third sits on V2 from 9.5 to 13: the shot is trimmed to the clear part of V2 or dropped
        p = broll.plan_broll([cl("serum", 10)], {"serum": self.pool("a.mp4")}, [dlg()], tracks_v([(9.5, 13)]), 30.0)
        self.assertEqual(p.placements, [])
        self.assertIn("graphic", p.skipped[0][2])
        p = broll.plan_broll([cl("serum", 10)], {"serum": self.pool("a.mp4")}, [dlg()], tracks_v([(12, 20)]), 30.0)
        self.assertEqual(len(p.placements), 1)
        s = p.placements[0]
        self.assertEqual(s.track, 1)
        self.assertLessEqual(s.end, 12.0 + 1e-6)

    def test_pace_limits_coverage(self):
        clusters = [cl("serum", 5 + i * 8, 7 + i * 8) for i in range(7)]
        pool = {"serum": self.pool(*[f"{i}.mp4" for i in range(7)])}
        light = broll.plan_broll(clusters, pool, [dlg(0, 60)], tracks_v(), 30.0, pace="light")
        busy = broll.plan_broll(clusters, pool, [dlg(0, 60)], tracks_v(), 30.0, pace="busy")
        self.assertLessEqual(sum(s.duration for s in light.placements), 0.3 * 60 + 1e-6)
        self.assertGreater(len(busy.placements), len(light.placements))
        self.assertTrue(any("enough B-roll" in w for _, _, w in light.skipped))

    def test_per_topic_cap_and_still_images(self):
        p = broll.plan_broll([cl("logo", 5), cl("logo", 20)], {"logo": [item("logo.png", "G", dur=0)]}, [dlg()],
                             tracks_v(), 30.0)
        self.assertEqual(len(p.placements), 1)                   # a still is used once
        p = broll.plan_broll([cl("s", 5 + i * 8) for i in range(5)], {"s": self.pool(*[f"{i}.mp4" for i in range(5)])},
                             [dlg()], tracks_v(), 30.0, per_topic=2)
        self.assertEqual(len(p.placements), 2)

    def test_dialogue_on_v2_puts_broll_on_v3(self):
        tracks = tracks_v([(0, 60)])
        p = broll.plan_broll([cl("serum", 10)], {"serum": self.pool("a.mp4")}, [dlg(track=1)], tracks, 30.0)
        self.assertEqual(p.placements[0].track, 2)


# ---------------------------------------------------------------- handlers against FakePremiere

def place_ok(args):
    spec = json.loads(args["specJson"])
    rows = [{"ok": True, "verified": True, "name": i["name"], "start": i["start"], "track": i["track"],
             "actualStart": i["start"], "length": i["duration"], "marksRestored": True} for i in spec["items"]]
    return {"results": rows, "placed": len(rows), "total": len(rows), "addedTracks": 0, "undoSteps": len(rows),
            "audioUntouched": True}


def fake(**kw):
    tl = kw.pop("timeline", None) or make_timeline(
        video=[[("Talk", 0, 60)]], audio=[[("Talk", 0, 60)]], fps=25.0, playhead=20.0,
        **kw)
    tl["tracks"]["video"][0]["clips"][0]["mediaPath"] = "/media/talk.mp4"
    f = FakePremiere(tl)
    f.on("nimbusBrollIndex", {"items": FOOTAGE, "bins": {"Products": 0, "Products/Serum": 2, "Food": 2, "B-Roll/Drone": 1}})
    f.on("nimbusBrollPlace", place_ok)
    return f


def run(text, f, **kw):
    cmd, slots = match(text)
    return run_command(cmd, slots, f.context(**kw))


class Handlers(unittest.TestCase):
    def setUp(self):
        self.patch = mock.patch.object(broll, "transcribe_source", lambda path, progress=None, stopped=None: speech(TALK, 4.0))
        self.patch.start()
        self.addCleanup(self.patch.stop)
        HISTORY.items.clear()

    def test_registered(self):
        for t in ("broll_place", "broll_here", "broll_index"):
            self.assertIn(t, editing.TOOLS)
        self.assertEqual(editing.LOAD_ERRORS.get("broll"), None)

    def test_auto_asks_first_with_the_whole_plan(self):
        f = fake()
        with self.assertRaises(NeedsApproval) as e:
            run("add b-roll", f)
        self.assertIn("B-roll clip", e.exception.summary)
        self.assertTrue(any("serum" in d.lower() for d in e.exception.details))
        self.assertEqual(f.called("nimbusBrollPlace"), [])        # nothing placed before the yes
        self.assertEqual([c for c, _ in f.calls], ["nimbusTimeline", "nimbusBrollIndex"])   # two round trips to plan

    def test_auto_places_in_one_call_and_counts_undo_steps(self):
        f = fake()
        msg = run("add b-roll", f, approved=True)
        self.assertTrue(msg.startswith("Placed"), msg)
        self.assertIn("V2", msg)
        spec = json.loads(f.called("nimbusBrollPlace")[0]["specJson"])
        self.assertEqual(len(f.called("nimbusBrollPlace")), 1)
        self.assertGreaterEqual(len(spec["items"]), 2)
        names = [i["name"] for i in spec["items"]]
        self.assertEqual(len(names), len(set(i["mediaPath"] + str(i["inSeconds"]) for i in spec["items"])))
        self.assertEqual(HISTORY.items[-1][0], "Add B-roll")
        self.assertEqual(HISTORY.items[-1][1], len(spec["items"]))
        for i in spec["items"]:                                   # all inside the dialogue, on a track above it
            self.assertGreaterEqual(i["track"], 1)
            self.assertLessEqual(i["start"] + i["duration"], 60.0)
        self.assertNotIn("song.wav", json.dumps(spec))
        self.assertNotIn("old.mp4", json.dumps(spec))

    def test_dry_run_changes_nothing(self):
        f = fake()
        msg = run("plan b-roll", f)
        self.assertTrue(msg.startswith("B-roll plan:"))
        self.assertEqual(f.called("nimbusBrollPlace"), [])
        self.assertEqual(HISTORY.items, [])

    def test_explicit_mappings_tool(self):
        f = fake()
        maps = [{"topic": "serum", "bin": "Products/Serum"}, {"topic": "coffee", "keywords": ["coffee beans"], "bin": "Food"}]
        msg = run_tool("broll_place", {"mappings": maps, "approved": True}, f.context(approved=True))
        self.assertIn("serum", msg)
        self.assertIn("coffee", msg)
        spec = json.loads(f.called("nimbusBrollPlace")[0]["specJson"])
        paths = {i["mediaPath"] for i in spec["items"]}
        self.assertTrue(all("Serum" in p or "Food" in p for p in paths))
        self.assertFalse(any("Drone" in p for p in paths))

    def test_mapping_to_missing_bin_suggests_one(self):
        f = fake()
        with self.assertRaises(SkillError) as e:
            run_tool("broll_place", {"mappings": [{"topic": "serum", "bin": "Serums Close"}]}, f.context(approved=True))
        self.assertIn("serum", str(e.exception).lower())
        with self.assertRaises(SkillError) as e:
            run_tool("broll_place", {"mappings": [{"topic": "x", "bin": "Nothing"}]}, f.context(approved=True))
        self.assertIn("no usable footage", str(e.exception))

    def test_topic_command(self):
        f = fake()
        msg = run("add b-roll of the coffee", f, approved=True)
        self.assertIn("coffee", msg)
        spec = json.loads(f.called("nimbusBrollPlace")[0]["specJson"])
        self.assertTrue(all("coffee" in i["name"] for i in spec["items"]))
        with self.assertRaises(SkillError) as e:
            run("add b-roll of sailing boats", fake(), approved=True)
        self.assertIn("nothing in the project", str(e.exception))

    def test_topic_never_spoken(self):
        with mock.patch.object(broll, "transcribe_source", lambda *a, **k: speech("hello there how are you today", 0)):
            with self.assertRaises(SkillError) as e:
                run("add b-roll of the coffee", fake(), approved=True)
        self.assertIn("did not hear", str(e.exception))

    def test_selected_clip_scopes_the_dialogue(self):
        tl = make_timeline(video=[[("Talk", 0, 30), ("Other", 30, 60)]], audio=[[("Talk", 0, 60)]], fps=25.0, selected=("Other",))
        for c in tl["tracks"]["video"][0]["clips"]:
            c["mediaPath"] = "/media/" + c["name"] + ".mp4"
        f = fake(timeline=tl)
        calls = []
        def tr(path, progress=None, stopped=None):
            calls.append(path)
            return speech(TALK, 1.0)
        with mock.patch.object(broll, "transcribe_source", tr):
            run("add b-roll", f, approved=True)
        self.assertEqual(calls, ["/media/Other.mp4"])
        for i in json.loads(f.called("nimbusBrollPlace")[0]["specJson"])["items"]:
            self.assertGreaterEqual(i["start"], 30.0)

    def test_existing_broll_footage_is_not_reused(self):
        tl = make_timeline(video=[[("Talk", 0, 60)], [{"name": "serum_pour_01.mp4", "start": 50, "end": 55, "inPoint": 0.0,
                                                       "outPoint": 5.0, "mediaPath": FOOTAGE[0]["mediaPath"]}]],
                           audio=[[("Talk", 0, 60)]], fps=25.0)
        f = fake(timeline=tl)
        run("add b-roll", f, approved=True)
        spec = json.loads(f.called("nimbusBrollPlace")[0]["specJson"])
        for i in spec["items"]:
            if i["mediaPath"] == FOOTAGE[0]["mediaPath"]:
                self.assertGreaterEqual(i["inSeconds"], 5.0)

    def test_partial_failure_is_reported_not_hidden(self):
        f = fake()
        def half(args):
            r = place_ok(args)
            r["results"][0] = {"ok": False, "error": "V2 is locked"}
            r["placed"] -= 1
            r["undoSteps"] -= 1
            return r
        f.on("nimbusBrollPlace", half)
        msg = run("add b-roll", f, approved=True)
        self.assertIn("failed", msg)
        self.assertIn("V2 is locked", msg)

    def test_nothing_placed_raises(self):
        f = fake()
        f.on("nimbusBrollPlace", lambda a: {"results": [{"ok": False, "error": "footage not found in the project"}
                                                       for _ in json.loads(a["specJson"])["items"]], "undoSteps": 0})
        with self.assertRaises(SkillError) as e:
            run("add b-roll", f, approved=True)
        self.assertIn("footage not found", str(e.exception))
        self.assertEqual(HISTORY.items, [])

    def test_unverified_placement_is_said_plainly(self):
        f = fake()
        def off(args):
            r = place_ok(args)
            r["results"][0].update(verified=False, note="landed at 3 s")
            return r
        f.on("nimbusBrollPlace", off)
        self.assertIn("did not land exactly", run("add b-roll", f, approved=True))

    def test_audio_change_is_flagged(self):
        f = fake()
        f.on("nimbusBrollPlace", lambda a: dict(place_ok(a), audioUntouched=False))
        self.assertIn("audio tracks changed", run("add b-roll", f, approved=True))

    def test_no_footage_and_no_dialogue(self):
        f = fake()
        f.on("nimbusBrollIndex", {"items": [], "bins": {}})
        with self.assertRaises(SkillError):
            run("add b-roll", f, approved=True)
        with self.assertRaises(SkillError):
            run("add b-roll", FakePremiere(make_timeline()).on("nimbusBrollIndex", {"items": FOOTAGE, "bins": {}}), approved=True)

    def test_bad_arguments(self):
        for kw in ({"pace": "frantic"}, {"min_seconds": 5, "max_seconds": 2}):
            with self.assertRaises(SkillError):
                run_tool("broll_place", dict(kw, topic="coffee"), fake().context(approved=True))

    def test_here_places_one_clip_at_playhead(self):
        f = fake()
        msg = run("put b-roll here", f)
        self.assertTrue(msg.startswith("Placed 1 B-roll clip on V2"), msg)
        spec = json.loads(f.called("nimbusBrollPlace")[0]["specJson"])
        self.assertEqual(spec["items"][0]["start"], 20.0)
        self.assertEqual(spec["items"][0]["duration"], 3.0)
        self.assertIn("B-Roll", spec["items"][0]["mediaPath"])    # prefers the B-roll bin
        msg = run("add b-roll at the playhead for 2 seconds", f)
        self.assertEqual(json.loads(f.calls[-1][1]["specJson"])["items"][0]["duration"], 2.0)

    def test_here_tool_with_bin_and_track(self):
        f = fake()
        run_tool("broll_here", {"seconds": 2, "bin": "Food", "at": 5, "track": "v3"}, f.context())
        it = json.loads(f.called("nimbusBrollPlace")[0]["specJson"])["items"][0]
        self.assertEqual((it["track"], it["start"]), (2, 5.0))
        self.assertIn("coffee", it["name"])
        with self.assertRaises(SkillError):
            run_tool("broll_here", {"bin": "Atlantis"}, fake().context())
        tl = make_timeline(video=[[("Talk", 0, 60)], [("Gfx", 4, 9)]], fps=25.0)
        with self.assertRaises(SkillError):
            run_tool("broll_here", {"at": 5, "track": "v2"}, fake(timeline=tl).context())

    def test_index_listing(self):
        f = fake()
        msg = run("what b-roll do i have", f)
        self.assertIn("5 usable", msg)                           # serum x2, coffee, drone, still; audio and offline excluded
        self.assertIn("Products/Serum: 2 clips", msg)
        self.assertIn("Food: 1 clip", msg)
        self.assertIn("2 clips", run_tool("broll_index", {"bin": "serum"}, f.context()))
        with self.assertRaises(SkillError):
            run_tool("broll_index", {"bin": "Atlantis"}, f.context())


if __name__ == "__main__":
    unittest.main()
