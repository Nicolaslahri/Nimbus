"""Tracks skill: pure planning, command routing, and handlers against FakePremiere."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import premiere  # noqa: E402
from editing import core, tracks  # noqa: E402,F401
from editing.core import NeedsApproval, SkillError, match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402


def timeline(**kw):
    video = kw.pop("video", [[("A", 0, 5), ("B", 5, 9)], [("Over", 2, 4)], []])
    audio = kw.pop("audio", [[("A", 0, 5)], []])
    return make_timeline(video=video, audio=audio, **kw)


def fake_with_tracks(tl=None):
    """A FakePremiere whose nimbusTracksSet really changes the timeline it reports."""
    fake = FakePremiere(tl or timeline())

    def set_ops(args):
        out = []
        for op in json.loads(args["opsJson"]):
            t = fake.timeline["tracks"][op["kind"]][op["index"]]
            for key in ("locked", "muted", "targeted", "name"):
                if key in op:
                    t[key] = op[key]
            out.append({"kind": op["kind"], "index": op["index"], "errors": [], "verified": True})
        return {"results": out}
    fake.on("nimbusTracksSet", set_ops)
    return fake


def say(fake, text):
    got = match(text)
    assert got, f"{text!r} did not match any command"
    return run_command(*got, ctx=fake.context(text=text))


class Parsing(unittest.TestCase):
    def test_refs(self):
        self.assertEqual(tracks.parse_ref("V2"), ("video", 1, None))
        self.assertEqual(tracks.parse_ref("a 1"), ("audio", 0, None))
        self.assertEqual(tracks.parse_ref("video track 3"), ("video", 2, None))
        self.assertEqual(tracks.parse_ref("track 2"), (None, 1, None))
        self.assertEqual(tracks.parse_ref("Music")[2], "Music")

    def test_split_list(self):
        self.assertEqual(tracks.split_list("v2 and a1"), ["v2", "a1"])
        self.assertEqual(tracks.split_list("v1, v2 and a1"), ["v1", "v2", "a1"])
        self.assertEqual(tracks.split_list(["v1"]), ["v1"])

    def test_resolve_errors_name_what_exists(self):
        tl = timeline()
        self.assertEqual(tracks.resolve(tl, "a2"), ("audio", 1))
        with self.assertRaises(SkillError) as e:
            tracks.resolve(tl, "v9")
        self.assertIn("3 video tracks", str(e.exception))

    def test_resolve_by_name(self):
        tl = timeline()
        tl["tracks"]["audio"][1]["name"] = "Music"
        self.assertEqual(tracks.resolve(tl, "music"), ("audio", 1))
        with self.assertRaises(SkillError):
            tracks.resolve(tl, "nothing here")

    def test_expand_all(self):
        tl = timeline()
        self.assertEqual(len(tracks.expand_spec(tl, "all")), 5)
        self.assertEqual(tracks.expand_spec(tl, "all audio tracks"), [("audio", 0), ("audio", 1)])
        self.assertEqual(tracks.expand_spec(tl, "all", all_kind="audio"), [("audio", 0), ("audio", 1)])

    def test_label_uses_custom_name(self):
        self.assertEqual(tracks.label({"index": 1, "name": "Video 2"}, "video"), "V2")
        self.assertEqual(tracks.label({"index": 1, "name": "B-Roll"}, "video"), "V2 (B-Roll)")

    def test_fmt_time(self):
        self.assertEqual(tracks.fmt_time(5), "0:05")
        self.assertEqual(tracks.fmt_time(65.5), "1:05.5")


class Planning(unittest.TestCase):
    def test_flag_skips_already_set(self):
        tl = timeline()
        tl["tracks"]["video"][0]["locked"] = True
        ops, already = tracks.plan_flag(tl, "locked", True, [("video", 0), ("video", 1)])
        self.assertEqual(ops, [{"kind": "video", "index": 1, "locked": True}])
        self.assertEqual(already, [("video", 0)])

    def test_targets_only_leaves_other_kind(self):
        tl = timeline()  # everything targeted by default in make_timeline
        ops, _ = tracks.plan_targets(tl, [("video", 1)], "only")
        self.assertEqual({(o["kind"], o["index"]) for o in ops}, {("video", 0), ("video", 2)})
        self.assertTrue(all(o["targeted"] is False for o in ops))

    def test_targets_two_kinds(self):
        tl = timeline()
        for t in tl["tracks"]["video"] + tl["tracks"]["audio"]:
            t["targeted"] = False
        ops, _ = tracks.plan_targets(tl, [("video", 1), ("audio", 0)], "only")
        self.assertEqual({(o["kind"], o["index"]) for o in ops}, {("video", 1), ("audio", 0)})

    def test_targets_clear_and_remove(self):
        tl = timeline()
        ops, _ = tracks.plan_targets(tl, [], "clear")
        self.assertEqual(len(ops), 5)
        ops, _ = tracks.plan_targets(tl, [("video", 0)], "remove")
        self.assertEqual(ops, [{"kind": "video", "index": 0, "targeted": False}])

    def test_overlap_detection(self):
        tl = timeline()
        v2 = tl["tracks"]["video"][1]
        self.assertEqual(len(tracks.overlapping(v2, 3, 6)), 1)
        self.assertEqual(tracks.overlapping(v2, 4, 6), [])      # touching is free
        self.assertEqual(tracks.overlapping(v2, 0, 2), [])

    def test_plan_move_free_busy_and_same_track(self):
        tl = timeline()
        clips = [dict(tl["tracks"]["video"][0]["clips"][0], track=0, trackType="video"),
                 dict(tl["tracks"]["video"][0]["clips"][1], track=0, trackType="video")]
        plan = tracks.plan_move(tl, clips, "video", 1)         # V2 holds 'Over' at 2-4: A (0-5) collides, B (5-9) is free
        self.assertEqual([m["name"] for m in plan["moves"]], ["B"])
        self.assertIn("busy", plan["blocked"][0][1])
        plan = tracks.plan_move(tl, clips, "video", 0)
        self.assertEqual(plan["skipped"], ["A", "B"])

    def test_plan_move_speed_change_blocked(self):
        tl = timeline()
        c = dict(tl["tracks"]["video"][0]["clips"][1], track=0, trackType="video", speed=2.0)
        plan = tracks.plan_move(tl, [c], "video", 2)
        self.assertEqual(plan["moves"], [])
        self.assertIn("speed", plan["blocked"][0][1])

    def test_plan_move_clips_colliding_with_each_other(self):
        tl = make_timeline(video=[[("A", 0, 4)], [("B", 2, 6)], []])
        clips = [dict(tl["tracks"]["video"][0]["clips"][0], track=0, trackType="video"),
                 dict(tl["tracks"]["video"][1]["clips"][0], track=1, trackType="video")]
        plan = tracks.plan_move(tl, clips, "video", 2)
        self.assertEqual(len(plan["moves"]), 1)
        self.assertEqual(len(plan["blocked"]), 1)

    def test_empty_tracks_keeps_one_of_each(self):
        tl = make_timeline(video=[[], [], []], audio=[[("A", 0, 1)], []])
        found = tracks.empty_tracks(tl)
        self.assertEqual(found["video"], [1, 2])
        self.assertEqual(found["audio"], [1])


class Routing(unittest.TestCase):
    def test_phrases(self):
        cases = {
            "target v2 and a1": "tracks_cmd_target", "target only a2": "tracks_cmd_target",
            "also target a2": "tracks_cmd_target_add", "untarget v1": "tracks_cmd_untarget",
            "clear all targets": "tracks_cmd_target_clear", "lock v1": "tracks_cmd_lock",
            "lock all video tracks": "tracks_cmd_lock", "unlock everything": "tracks_cmd_unlock",
            "lock everything except v2": "tracks_cmd_lock_except",             "unmute all audio": "tracks_cmd_unmute", "hide v2": "tracks_cmd_mute", "solo a1 and a2": "tracks_cmd_solo", "mute a1 and a2": "tracks_cmd_mute",
            "rename v2 to b-roll": "tracks_cmd_rename", "add a video track": "tracks_cmd_add",
            "add 2 audio tracks": "tracks_cmd_add", "delete v3": "tracks_cmd_delete",
            "delete empty tracks": "tracks_cmd_delete_empty", "put this clip on track 2": "tracks_cmd_move",
            "move this up a track": "tracks_cmd_move_step", "which tracks are locked": "tracks_cmd_status",
            "sync lock status": "tracks_cmd_sync_status", "turn sync lock off": "tracks_cmd_sync_set",
            "please lock v1 and v2": "tracks_cmd_lock",
        }
        for text, name in cases.items():
            got = match(text)
            self.assertIsNotNone(got, text)
            self.assertEqual(got[0].name, name, text)

    def test_not_stolen_by_plain_phrases(self):
        for t in ("mute", "lock", "add a marker", "target"):
            got = match(t)
            self.assertTrue(got is None or not got[0].name.startswith("tracks_"), t)

    def test_slots(self):
        c, slots = match("target v2 and a1")
        self.assertEqual(slots["tracks"], "v2 and a1")
        c, slots = match("add 3 audio tracks")
        self.assertEqual((slots["kind"], slots["n"]), ("audio", "3"))


class Handlers(unittest.TestCase):
    def test_lock_one_round_trip_and_state(self):
        fake = fake_with_tracks()
        msg = say(fake, "lock v1")
        self.assertEqual(msg, "Locked V1")
        self.assertTrue(fake.timeline["tracks"]["video"][0]["locked"])
        self.assertEqual([f for f, _ in fake.calls].count("nimbusTracksSet"), 1)
        self.assertLessEqual(len(fake.calls), 2)

    def test_lock_already_locked_makes_no_change_call(self):
        fake = fake_with_tracks()
        fake.timeline["tracks"]["video"][0]["locked"] = True
        msg = say(fake, "lock v1")
        self.assertIn("already locked", msg)
        self.assertEqual(fake.called("nimbusTracksSet"), [])

    def test_unlock_all(self):
        fake = fake_with_tracks()
        for t in fake.timeline["tracks"]["video"]:
            t["locked"] = True
        msg = say(fake, "unlock all video tracks")
        self.assertEqual(msg, "Unlocked V1, V2 and V3")

    def test_lock_except(self):
        fake = fake_with_tracks()
        say(fake, "lock everything except v2 and a1")
        locked = {(k, t["index"]) for k in ("video", "audio") for t in fake.timeline["tracks"][k] if t["locked"]}
        self.assertEqual(locked, {("video", 0), ("video", 2), ("audio", 1)})

    def test_mute_audio_and_hide_video_wording(self):
        fake = fake_with_tracks()
        self.assertEqual(say(fake, "mute a1 and a2"), "Muted A1 and A2")
        self.assertEqual(say(fake, "hide v2"), "Hid V2")
        self.assertEqual(say(fake, "unmute a1 and a2"), "Unmuted A1 and A2")
        self.assertEqual(run_tool("tracks_mute", {"tracks": "a1"}, ctx=fake.context()), "Muted A1")

    def test_mute_all_means_audio(self):
        fake = fake_with_tracks()
        say(fake, "mute all")
        self.assertTrue(all(t["muted"] for t in fake.timeline["tracks"]["audio"]))
        self.assertFalse(any(t["muted"] for t in fake.timeline["tracks"]["video"]))

    def test_solo_sends_ops_and_rejects_video(self):
        fake = fake_with_tracks()
        calls = []
        fake.on("nimbusTracksSet", lambda a: calls.append(a) or {"results": [{"kind": "audio", "index": 0, "errors": [], "verified": True}]})
        self.assertEqual(say(fake, "solo a1 and a2"), "Soloed A1 and A2")
        self.assertEqual(json.loads(calls[0]["opsJson"])[0]["solo"], True)
        with self.assertRaises(SkillError):
            run_tool("tracks_solo", {"tracks": "v1"}, ctx=fake.context())

    def test_unverified_change_is_not_claimed(self):
        fake = fake_with_tracks()
        fake.on("nimbusTracksSet", {"results": [{"kind": "video", "index": 0, "errors": ["lock did not change"], "verified": False}]})
        with self.assertRaises(SkillError) as e:
            say(fake, "lock v1")
        self.assertIn("did not confirm", str(e.exception))

    def test_target_only(self):
        fake = fake_with_tracks()
        msg = say(fake, "target v2 and a1")
        self.assertTrue(msg.startswith("Targeted V2 and A1"))
        self.assertIn("untargeted", msg)
        t = fake.timeline["tracks"]
        self.assertEqual([x["targeted"] for x in t["video"]], [False, True, False])
        self.assertEqual([x["targeted"] for x in t["audio"]], [True, False])

    def test_target_already(self):
        fake = fake_with_tracks()
        for k in ("video", "audio"):
            for t in fake.timeline["tracks"][k]:
                t["targeted"] = (k, t["index"]) in {("video", 1), ("audio", 0)}
        self.assertIn("already targeted", say(fake, "target v2 and a1"))
        self.assertEqual(fake.called("nimbusTracksSet"), [])

    def test_target_clear(self):
        fake = fake_with_tracks()
        say(fake, "clear all targets")
        self.assertFalse(any(t["targeted"] for k in ("video", "audio") for t in fake.timeline["tracks"][k]))

    def test_rename_keeps_user_capitalisation(self):
        fake = fake_with_tracks()
        msg = say(fake, "Rename V2 to B-Roll")
        self.assertEqual(msg, "Renamed V2 to 'B-Roll'")
        self.assertEqual(fake.timeline["tracks"]["video"][1]["name"], "B-Roll")

    def test_add_tracks(self):
        fake = fake_with_tracks()
        fake.on("nimbusTracksAdd", lambda a: {"kind": a["kind"], "requested": a["count"], "added": a["count"], "firstIndex": 3,
                                              "total": 5, "verified": True, "named": []})
        self.assertEqual(say(fake, "add 2 video tracks"), "Added 2 video tracks (V4 and V5)")
        self.assertEqual(fake.called("nimbusTracksAdd")[0]["count"], 2)
        self.assertEqual(say(fake, "add a video track"), "Added 1 video track (V4)")

    def test_add_track_failure(self):
        fake = fake_with_tracks()
        fake.on("nimbusTracksAdd", {"kind": "video", "requested": 1, "added": 0, "firstIndex": 3, "total": 3, "verified": False, "named": []})
        with self.assertRaises(SkillError):
            say(fake, "add a video track")

    def test_delete_empty_track_no_approval(self):
        fake = fake_with_tracks()
        fake.on("nimbusTracksDelete", {"kind": "video", "requested": 1, "removed": 1, "total": 2, "names": ["V3"], "verified": True})
        self.assertEqual(say(fake, "delete v3"), "Deleted V3")

    def test_delete_with_clips_needs_approval(self):
        fake = fake_with_tracks()
        fake.on("nimbusTracksDelete", {"kind": "video", "requested": 1, "removed": 1, "total": 2, "names": ["V2"], "verified": True})
        with self.assertRaises(NeedsApproval) as e:
            say(fake, "delete v2")
        self.assertIn("1 clip", e.exception.details[0])
        self.assertEqual(fake.called("nimbusTracksDelete"), [])
        self.assertEqual(run_tool("tracks_delete", {"tracks": "v2"}, ctx=fake.context(approved=True)), "Deleted V2")

    def test_cannot_delete_last_track(self):
        fake = fake_with_tracks(make_timeline(video=[[]], audio=[[]]))
        with self.assertRaises(SkillError):
            run_tool("tracks_delete", {"tracks": "v1"}, ctx=fake.context())

    def test_delete_locked_refused(self):
        fake = fake_with_tracks()
        fake.timeline["tracks"]["video"][2]["locked"] = True
        with self.assertRaises(SkillError):
            run_tool("tracks_delete", {"tracks": "v3"}, ctx=fake.context())

    def test_delete_empty(self):
        fake = fake_with_tracks()
        fake.on("nimbusTracksDelete", lambda a: {"kind": a["kind"], "requested": len(json.loads(a["indexesJson"])),
                                                 "removed": len(json.loads(a["indexesJson"])), "total": 1, "names": [], "verified": True})
        msg = say(fake, "delete empty tracks")
        self.assertEqual(msg, "Deleted V3; Deleted A2")

    def test_status_and_info(self):
        fake = fake_with_tracks()
        fake.timeline["tracks"]["video"][0]["locked"] = True
        self.assertEqual(say(fake, "which tracks are locked"), "Locked: V1")
        self.assertEqual(say(fake, "which tracks are muted"), "No tracks are muted")
        info = run_tool("tracks_info", {}, ctx=fake.context())
        self.assertEqual(info["video"][0]["locked"], True)
        self.assertEqual(info["audio"][0]["clips"], 1)

    def test_sync_lock_status_and_unavailable(self):
        fake = fake_with_tracks()
        fake.on("nimbusTracksSync", {"available": True, "tracks": [{"kind": "video", "index": 0, "syncLocked": True},
                                                                  {"kind": "audio", "index": 0, "syncLocked": False}], "errors": []})
        self.assertEqual(say(fake, "sync lock status"), "Sync lock on: V1; off: A1")
        fake.on("nimbusTracksSync", {"available": False, "tracks": [{"kind": "video", "index": 0, "syncLocked": None}], "errors": []})
        self.assertIn("does not report", say(fake, "sync lock status"))
        with self.assertRaises(SkillError):
            say(fake, "turn sync lock on")

    def test_ripple_report(self):
        fake = fake_with_tracks()
        fake.timeline["tracks"]["video"][0]["locked"] = True
        out = run_tool("tracks_ripple_report", {"after": 1}, ctx=fake.context())
        self.assertIn("Protected by lock: V1", out)
        self.assertIn("V2 (1 clip)", out)


class MoveClips(unittest.TestCase):
    def setUp(self):
        self.tl = make_timeline(video=[[("A", 0, 5), ("B", 5, 9)], [("Over", 2, 4)], []], audio=[[("A", 0, 5)], []], selected=("B",))
        # make_timeline selects by clip name on every track, so audio 'A' stays unselected
        self.fake = fake_with_tracks(self.tl)
        self.moves = []

        def move(a):
            mv = json.loads(a["movesJson"])
            self.moves.extend(mv)
            return {"results": [{"name": m["name"], "from": m["from"], "to": m["to"], "ok": True, "error": ""} for m in mv],
                    "sideEffects": 0, "verified": True}
        self.fake.on("nimbusTracksMove", move)

    def test_move_selected_to_free_track(self):
        msg = say(self.fake, "put this clip on v3")
        self.assertEqual(msg, "Moved 'B' to V3")
        self.assertEqual(self.moves, [{"kind": "video", "from": 0, "to": 2, "start": 5.0, "end": 9.0, "name": "B"}])

    def test_bare_track_number_uses_clip_kind_video(self):
        self.assertEqual(say(self.fake, "put this clip on track 3"), "Moved 'B' to V3")

    def test_busy_destination_names_the_blocker(self):
        self.tl["tracks"]["video"][1]["clips"].append({"name": "Block", "start": 6.0, "end": 7.0, "inPoint": 0, "outPoint": 1,
                                                       "index": 1, "selected": False, "enabled": True, "speed": 1.0,
                                                       "mediaPath": "x", "nodeId": "n"})
        with self.assertRaises(SkillError) as e:
            say(self.fake, "move this to v2")
        self.assertIn("busy", str(e.exception))
        self.assertIn("Block", str(e.exception))
        self.assertEqual(self.fake.called("nimbusTracksMove"), [])

    def test_already_there(self):
        self.assertEqual(say(self.fake, "put this on v1"), "Already on V1")

    def test_up_a_track(self):
        self.assertEqual(say(self.fake, "move this up a track"), "Moved 'B' to V2")

    def test_down_from_bottom_refused(self):
        with self.assertRaises(SkillError):
            say(self.fake, "send this down one track")

    def test_missing_track_refused_then_created(self):
        with self.assertRaises(SkillError) as e:
            say(self.fake, "put this clip on v5")
        self.assertIn("there is no V5", str(e.exception))
        added = []
        def add(a):
            for i in (3, 4):
                self.fake.timeline["tracks"]["video"].append({"index": i, "name": f"V{i + 1}", "locked": False, "muted": False,
                                                              "targeted": True, "clips": []})
            added.append(a)
            return {"kind": "video", "requested": a["count"], "added": a["count"],
                                                                       "firstIndex": 3, "total": 5, "verified": True, "named": []}
        self.fake.on("nimbusTracksAdd", add)
        out = run_tool("tracks_move_clips", {"to_track": "v5", "create": True}, ctx=self.fake.context())
        self.assertEqual(added[0]["count"], 2)
        self.assertEqual(out, "Moved 'B' to V5")

    def test_locked_destination_refused_or_unlocked_and_relocked(self):
        self.fake.timeline["tracks"]["video"][2]["locked"] = True
        with self.assertRaises(SkillError) as e:
            say(self.fake, "put this on v3")
        self.assertIn("locked", str(e.exception))
        out = run_tool("tracks_move_clips", {"to_track": "v3", "unlock": True}, ctx=self.fake.context())
        self.assertIn("locked again", out)
        sets = [json.loads(a["opsJson"])[0]["locked"] for a in self.fake.called("nimbusTracksSet")]
        self.assertEqual(sets, [False, True])

    def test_effects_need_approval(self):
        def move(a):
            if not a["allowLoss"]:
                raise premiere.PremiereError("EFFECTS: 'B': Gaussian Blur")
            return {"results": [{"name": "B", "from": 0, "to": 2, "ok": True, "error": ""}], "sideEffects": 0, "verified": True}
        self.fake.on("nimbusTracksMove", move)
        with self.assertRaises(NeedsApproval) as e:
            say(self.fake, "put this on v3")
        self.assertIn("Gaussian Blur", e.exception.details[0])
        out = run_tool("tracks_move_clips", {"to_track": "v3"}, ctx=self.fake.context(approved=True))
        self.assertEqual(out, "Moved 'B' to V3")

    def test_relock_even_when_move_fails(self):
        self.fake.timeline["tracks"]["video"][2]["locked"] = True
        self.fake.on("nimbusTracksMove", lambda a: (_ for _ in ()).throw(premiere.PremiereError("OCCUPIED: V3 already has 'Z' there")))
        with self.assertRaises(SkillError) as e:
            run_tool("tracks_move_clips", {"to_track": "v3", "unlock": True}, ctx=self.fake.context())
        self.assertEqual(str(e.exception), "V3 already has 'Z' there")
        self.assertEqual([json.loads(a["opsJson"])[0]["locked"] for a in self.fake.called("nimbusTracksSet")], [False, True])

    def test_failed_clip_reported_not_claimed(self):
        self.fake.on("nimbusTracksMove", {"results": [{"name": "B", "from": 0, "to": 2, "ok": False, "error": "place failed"}],
                                          "sideEffects": 0, "verified": True})
        with self.assertRaises(SkillError) as e:
            say(self.fake, "put this on v3")
        self.assertIn("place failed", str(e.exception))

    def test_side_effects_are_surfaced(self):
        self.fake.on("nimbusTracksMove", {"results": [{"name": "B", "from": 0, "to": 2, "ok": True, "error": ""}],
                                          "sideEffects": 1, "verified": False})
        self.assertIn("also changed 1 clip", say(self.fake, "put this on v3"))

    def test_playhead_clip_when_nothing_selected(self):
        tl = make_timeline(video=[[("A", 0, 5)], []], playhead=2.0)
        fake = fake_with_tracks(tl)
        fake.on("nimbusTracksMove", {"results": [{"name": "A", "from": 0, "to": 1, "ok": True, "error": ""}], "sideEffects": 0, "verified": True})
        self.assertEqual(say(fake, "move this to v2"), "Moved 'A' to V2")

    def test_nothing_to_move(self):
        fake = fake_with_tracks(make_timeline(video=[[("A", 0, 5)], []], playhead=7.0))
        with self.assertRaises(SkillError):
            say(fake, "move this to v2")

    def test_audio_clip_goes_to_audio_track(self):
        tl = make_timeline(video=[[("A", 0, 5)]], audio=[[("M", 0, 5)], []], selected=("M",))
        # selected flags every clip named M; video clip A is not selected
        fake = fake_with_tracks(tl)
        fake.on("nimbusTracksMove", lambda a: {"results": [{"name": "M", "from": 0, "to": 1, "ok": True, "error": ""}], "sideEffects": 0, "verified": True})
        self.assertEqual(say(fake, "move this to track 2"), "Moved 'M' to A2")
        self.assertEqual(fake.called("nimbusTracksMove")[0]["movesJson"].count('"audio"'), 1)


if __name__ == "__main__":
    unittest.main()
