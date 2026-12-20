"""A11: send the active comp to Premiere as a rendered ProRes file (ae/roundtrip.py, host/nimbus/roundtrip.jsx).

Mocks match the documented shapes: ae.render.render/status (contract A10), Premiere nimbusBatch/premiere.call, the
ae2pr/pr2ae handoff files. Nothing here runs real After Effects or Premiere."""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
import json
import ntpath
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from ae import core, roundtrip as rt
from ae.core import Context, SkillError, match, run_command, run_tool

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _text(p):
    with open(p, encoding="utf-8") as f:
        return f.read()


def _put(p, data):
    with open(p, "wb") as f:
        f.write(data)


def _get(p):
    with open(p, "rb") as f:
        return f.read()


def _load(p):
    return json.loads(_text(p))


def comp(**kw):
    return dict({"id": 7, "name": "Lower Third", "width": 1920, "height": 1080, "fps": 29.97, "duration": 10.0,
                 "workStart": 0.0, "workEnd": 4.0, "numLayers": 2}, **kw)


def info(cover=None, layers=None, comments=None, **kw):
    layers = layers if layers is not None else [{"index": 1, "name": "Title", "enabled": True, "cover": ""},
                                               {"index": 2, "name": cover or "Shape", "enabled": True, "cover": "solid" if cover else ""}]
    return dict({"comp": comp(), "project": {"path": "C:\\Work\\p.aep", "saved": True, "dirty": False}, "layers": layers,
                 "opaqueCover": cover, "comments": comments or [], "caps": {"comment": True}}, **kw)


class FakeAE:
    def __init__(self, i=None, **handlers):
        self.i, self.calls, self.handlers = i or info(), [], handlers

    def __call__(self, fn, args=None, timeout=30.0):
        self.calls.append(fn)
        if fn in self.handlers:
            return self.handlers[fn](args)
        if fn == "aeRoundtripInfo":
            return self.i
        if fn == "aeRoundtripSaveProject":
            return {"path": "C:\\Work\\p.aep", "compName": self.i["comp"]["name"], "compId": 7, "saved": True}
        raise AssertionError(fn)

    def ctx(self):
        return Context(call=self)


class FakeRender:
    """ae.render as written (A10): render() queues and never overwrites an explicit path (adds _v2); status() returns the
    public record (id, state, out, result, error); the file appears when the job is done."""

    def __init__(self, events, polls=1, fail=None):
        self.events, self.polls, self.fail, self.jobs, self.n, self.seen = events, polls, fail, {}, 0, []

    def render(self, ctx, comp, template, out_path=None, wait=False, work_area=False):
        self.n += 1
        jid = f"r{self.n}"
        out, k = out_path, 1
        while os.path.exists(out):
            k += 1
            out = os.path.splitext(out_path)[0] + f"_v{k}.mov"
        self.jobs[jid] = {"out": out, "left": self.polls}
        self.seen.append((comp["name"], template, out_path, wait, work_area))
        self.events.append("render")
        return {"id": jid, "state": "queued", "out": out, "result": None, "error": ""}

    def status(self, jid):
        j = self.jobs[jid]
        self.events.append("status")
        if self.fail:
            return {"id": jid, "state": "failed", "error": self.fail}
        if j["left"] > 0:
            j["left"] -= 1
            return {"id": jid, "state": "rendering", "out": j["out"], "result": None}
        with open(j["out"], "wb") as f:
            f.write(b"prores")
        return {"id": jid, "state": "done", "out": j["out"], "result": j["out"], "error": ""}


class FakePremiere:
    def __init__(self, events, up=True, tracks=None, items=None, place_ok=True):
        self.events, self.up, self.calls = events, up, []
        self.tracks = tracks if tracks is not None else [{"index": 0, "clips": [{"start": 0, "end": 30}]}, {"index": 1, "clips": []}]
        self.items, self.place_ok = items if items is not None else [{"index": 4, "name": "p_Lower Third-7.mov"}], place_ok

    def ping(self):
        self.events.append("ping")
        return self.up

    def map_path(self, p):
        return p

    def call(self, fn, args=None, timeout=30.0):
        self.calls.append((fn, args))
        self.events.append("premiere:" + fn)
        if fn == "importAEComp":
            return {"message": "imported"}
        assert fn == "nimbusBatch", fn
        out = []
        for s in json.loads(args["stepsJson"]):
            f, a = s["fn"], s["args"]
            if f == "getTimelineState":
                d = {"videoTracks": self.tracks}
            elif f == "importMedia":
                d = {"imported": True, "name": "p_Lower Third-7.mov", "verified": True}
            elif f == "getProjectItems":
                d = {"items": self.items}
            elif f == "getPlayheadPosition":
                d = {"seconds": 12.0}
            elif f == "overwriteClip":
                d = {"verified": self.place_ok, "vTrackIndex": a["vTrackIndex"]}
            elif f == "getClipsOnTrack":
                d = {"clips": [{"start": 12.0, "end": 16.0}] if self.place_ok else []}
            elif f in ("refreshMedia", "replaceMedia"):
                d = {"refreshed": True}
            else:
                raise AssertionError(f)
            out.append({"ok": True, "data": d})
        return {"results": out}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ae_rt_")
        self.env = mock.patch.dict(os.environ, {"HOME": self.tmp, "USERPROFILE": self.tmp}, clear=False)
        self.env.start()
        for k in ("NIMBUS_HANDOFF_DIR", "NIMBUS_AE_RENDER_DIR"):
            os.environ.pop(k, None)
        self.events = []
        self.render = FakeRender(self.events)
        self.pm = FakePremiere(self.events)
        self.links = {}
        self.patches = [mock.patch.object(rt, "_render_module", lambda: self.render),
                        mock.patch.object(rt, "_PREMIERE", self.pm),
                        mock.patch.object(rt, "_aelink", lambda name: self.links.get(name)),
                        mock.patch.object(rt, "_premiere_ctx", lambda pm: "PCTX"),
                        mock.patch.object(rt, "_SPAWN", lambda fn: fn()),
                        mock.patch.object(rt, "_SLEEP", lambda s: None)]
        for p in self.patches:
            p.start()
        rt.LAST.clear()
        rt.PENDING.clear()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def manifests(self):
        return sorted(os.listdir(rt.handoff_dir()))


class Manifest(Base):
    def test_schema_and_ids(self):
        i = info()
        m = rt.build_manifest(i, os.path.join(rt.renders_dir(), "x.mov"), True, {"placeAt": 12.5, "track": 1, "handoff": "20261201-aaaaaa"})
        self.assertEqual(list(m), list(rt.AE2PR_KEYS))
        self.assertEqual((m["version"], m["comp"], m["alpha"], m["width"], m["height"]), (1, "Lower Third", True, 1920, 1080))
        self.assertEqual((m["placeAt"], m["track"], m["sourceHandoff"]), (12.5, 1, "20261201-aaaaaa"))
        self.assertAlmostEqual(m["duration"], 4.0)                       # the work area, not the comp length
        p = rt.write_manifest(m)
        self.assertEqual(os.path.basename(p), f"ae2pr-{m['id']}.json")
        self.assertEqual(_load(p), m)
        self.assertEqual([f for f in os.listdir(rt.handoff_dir()) if f.endswith(".tmp")], [])
        self.assertEqual(len({rt.new_id() for _ in range(200)}), 200)

    def test_nulls_when_not_from_premiere(self):
        m = rt.build_manifest(info(), "f.mov", False)
        self.assertEqual((m["placeAt"], m["track"], m["sourceHandoff"]), (None, None, None))
        rt.validate_ae2pr(m)

    def test_validation_names_the_problem(self):
        good = rt.build_manifest(info(), "f.mov", True)
        for patch, word in [({"version": 2}, "version"), ({"id": "a/b"}, "id"), ({"file": " "}, "file"), ({"alpha": "yes"}, "alpha"),
                            ({"fps": 0}, "fps"), ({"track": -1}, "track"), ({"track": 1.5}, "track"), ({"placeAt": -2}, "placeAt"),
                            ({"width": 0}, "width"), ({"sourceHandoff": 5}, "sourceHandoff")]:
            with self.assertRaises(SkillError, msg=word) as e:
                rt.validate_ae2pr(dict(good, **patch))
            self.assertIn(word, str(e.exception))
        d = dict(good)
        del d["comp"]
        with self.assertRaises(SkillError):
            rt.validate_ae2pr(d)
        with self.assertRaises(SkillError):
            rt.write_manifest(dict(good, id="../evil"))
        self.assertEqual(self.manifests(), [])


class Alpha(Base):
    def test_opaque_cover_means_no_alpha(self):
        self.assertEqual(rt.detect_alpha(info(cover="BG Solid")), (False, '"BG Solid" covers the whole frame'))

    def test_no_cover_means_alpha(self):
        self.assertEqual(rt.detect_alpha(info())[0], True)
        self.assertEqual(rt.detect_alpha(info(layers=[]))[1], "the comp is empty")

    def test_user_forces_win(self):
        self.assertEqual(rt.detect_alpha(info(cover="BG"), True), (True, "you asked for alpha"))
        self.assertEqual(rt.detect_alpha(info(), False), (False, "you asked for no alpha"))

    def test_template_follows_alpha(self):
        for cover, template in ((None, "prores4444"), ("BG", "prores422")):
            self.events.clear()
            self.render.seen.clear()
            rt.send(FakeAE(info(cover=cover)).ctx(), wait=True)
            self.assertEqual(self.render.seen[-1][1], template)
        rt.send(FakeAE(info(cover="BG")).ctx(), alpha=True, wait=True)
        self.assertEqual(self.render.seen[-1][1], "prores4444")


class SourceHandoff(Base):
    def test_parse_variants(self):
        for text, want in [("pr2ae:20261201-abc123", "20261201-abc123"), ("Nimbus pr2ae-20261201-abc123", "20261201-abc123"),
                           ("pr2ae=x1", "x1"), ("from pr2ae-20261201-abc123.json", "20261201-abc123"), ("pr2ae handoff h9", "h9"),
                           ('{"handoff": "h2"}', "h2"), ("handoff: h3", "h3"), ("nothing here", None)]:
            self.assertEqual(rt.parse_source_handoff([text]), want, text)
        self.assertIsNone(rt.parse_source_handoff([]))
        self.assertEqual(rt.parse_source_handoff(["x", "pr2ae:late"]), "late")

    def write_pr2ae(self, hid="h1"):
        doc = {"version": 1, "id": hid, "created": "t", "premiereProject": "p", "sequence": {"name": "s", "fps": 25, "width": 1920, "height": 1080},
               "clips": [{"name": "a", "mediaPath": "m", "inPoint": 0, "outPoint": 1, "start": 20.0, "end": 24.0, "track": 2, "trackType": "video"},
                         {"name": "b", "mediaPath": "m", "inPoint": 0, "outPoint": 1, "start": 8.0, "end": 12.0, "track": 3, "trackType": "video"}]}
        with open(os.path.join(rt.handoff_dir(), f"pr2ae-{hid}.json"), "w") as f:
            json.dump(doc, f)

    def test_placeat_and_track_come_from_the_pr2ae_file(self):
        self.write_pr2ae()
        s = rt.source_of(info(comments=["pr2ae:h1"]))
        self.assertEqual(s, {"handoff": "h1", "placeAt": 8.0, "track": 2})
        rt.send(FakeAE(info(comments=["pr2ae:h1"])).ctx(), place=False, wait=True)
        m = rt.read_manifests()[0][1]
        self.assertEqual((m["sourceHandoff"], m["placeAt"], m["track"]), ("h1", 8.0, 2))

    def test_a12_comment_tag_carries_everything(self):
        c = 'nimbus-handoff {"id":"h7","placeAt":12.5,"track":1}'
        self.assertEqual(rt.source_of(info(comments=["Made by Nimbus", c])), {"handoff": "h7", "placeAt": 12.5, "track": 1})
        self.assertEqual(rt.parse_source_handoff([c]), "h7")
        from ae import handoff                                           # A12's own formatter feeds our reader
        self.assertEqual(rt.source_of(info(comments=[handoff.format_comment("h8", 3, 0)])), {"handoff": "h8", "placeAt": 3, "track": 0})
        m = rt.build_manifest(info(), "f.mov", True, rt.source_of(info(comments=[c])))
        self.assertEqual((m["sourceHandoff"], m["placeAt"], m["track"]), ("h7", 12.5, 1))

    def test_bad_tag_is_ignored(self):
        self.assertEqual(rt.source_of(info(comments=["nimbus-handoff {oops"]))["handoff"], None)

    def test_unknown_or_missing_file_keeps_nulls(self):
        self.assertEqual(rt.source_of(info(comments=["pr2ae:gone"])), {"handoff": "gone", "placeAt": None, "track": None})
        self.assertEqual(rt.source_of(info(comments=["pr2ae:../x"]))["placeAt"], None)
        self.assertEqual(rt.source_of(info()), {"handoff": None, "placeAt": None, "track": None})


class Flow(Base):
    def test_renders_to_a_stable_path_in_our_folder(self):
        text = rt.send(FakeAE().ctx(), place=False, wait=True)
        out = self.render.seen[0][2]
        self.assertTrue(rt.is_ours(out))
        self.assertEqual(os.path.basename(out), "p_Lower Third-7.mov")
        self.assertIs(self.render.seen[0][4], True)                       # work area only: the manifest duration and alpha guess assume it
        self.assertIs(self.render.seen[0][3], False)                      # wait=False into ae.render, we poll ourselves
        self.assertIn("not a live link", text)
        self.assertEqual(len(self.manifests()), 1)

    def test_send_returns_at_once_and_finishes_in_the_background(self):
        later = []
        with mock.patch.object(rt, "_SPAWN", lambda fn: later.append(fn)):
            said = rt.send(FakeAE().ctx())
        self.assertIn("Rendering Lower Third as ProRes 4444", said)
        self.assertIn("not a live link", said)
        self.assertEqual(self.manifests(), [])
        self.assertIn("still rendering", rt.where())
        later[0]()                                                       # the first job finishes
        msgs = []
        ctx = FakeAE().ctx()
        ctx.progress = msgs.append
        later.clear()
        with mock.patch.object(rt, "_SPAWN", lambda fn: later.append(fn)):
            rt.send(ctx)
        later[0]()
        self.assertEqual(len(msgs), 1)
        self.assertEqual(rt.PENDING, {})

    def test_place_render_present_gets_the_manifest(self):
        got = {}
        self.links["place_render"] = lambda ctx, m: got.update(ctx=ctx, m=m) or 'Placed "Lower Third" on V2 at 12 s.'
        text = rt.send(FakeAE().ctx(), wait=True)
        self.assertEqual(got["ctx"], "PCTX")
        self.assertEqual(got["m"]["comp"], "Lower Third")
        self.assertTrue(got["m"]["alpha"])
        self.assertIn('Placed "Lower Third" on V2', text)
        self.assertEqual(self.pm.calls, [])                            # the Premiere skill did the work, no catalog calls

    def test_place_render_absent_falls_back_to_catalog_calls(self):
        text = rt.send(FakeAE().ctx(), wait=True)
        names = [c[0] for c in self.pm.calls]
        self.assertEqual(names, ["nimbusBatch", "nimbusBatch"])         # read+import, then place+read back
        first = [s["fn"] for s in json.loads(self.pm.calls[0][1]["stepsJson"])]
        self.assertEqual(first, ["getTimelineState", "importMedia", "getProjectItems", "getPlayheadPosition"])
        imp = json.loads(self.pm.calls[0][1]["stepsJson"])[1]["args"]
        self.assertEqual(imp["binPath"], "")                         # root: overwriteClip only reaches top-level items
        ow = json.loads(self.pm.calls[1][1]["stepsJson"])[0]["args"]
        # no placeAt in the manifest: playhead 12 s; V1 is busy there, V2 (index 1) is the first free track
        self.assertEqual((ow["projectItemIndex"], ow["time"], ow["vTrackIndex"]), (4, 12.0, 1))
        self.assertIn("Placed", text)
        self.assertIn("UNVERIFIED", text)
        self.assertEqual(rt.LAST["state"], "placed")

    def test_fallback_goes_above_the_source_track(self):
        SourceHandoff.write_pr2ae(self)                          
        self.pm.tracks = [{"index": i, "clips": []} for i in range(6)]
        rt.send(FakeAE(info(comments=["pr2ae:h1"])).ctx(), wait=True)
        ow = json.loads(self.pm.calls[1][1]["stepsJson"])[0]["args"]
        self.assertEqual((ow["time"], ow["vTrackIndex"]), (8.0, 3))     # above the lowest source track (2), at the earliest clip

    def test_fallback_no_free_track_and_item_in_a_bin(self):
        self.pm.tracks = [{"index": 0, "clips": [{"start": 0, "end": 99}]}]
        text = rt.send(FakeAE().ctx(), wait=True)
        self.assertIn("no free video track", text)
        self.assertEqual(rt.LAST["state"], "imported")
        self.pm.tracks = [{"index": 0, "clips": []}]
        self.pm.items = [{"index": 0, "name": "Some Bin"}]
        self.pm.calls.clear()
        text = rt.send(FakeAE().ctx(), wait=True)
        self.assertIn("top-level project items", text)
        self.assertEqual(len(self.pm.calls), 1)                          # never tried to overwrite a guess

    def test_fallback_unverified_readback(self):
        self.pm.place_ok = False
        text = rt.send(FakeAE().ctx(), wait=True)
        self.assertEqual(rt.LAST["state"], "unverified")
        self.assertIn("could not read it back", text)

    def test_premiere_down_says_where_the_file_is(self):
        self.pm.up = False
        text = rt.send(FakeAE().ctx(), wait=True)
        self.assertEqual(self.pm.calls, [])
        self.assertIn("bring in the after effects render", text)
        self.assertIn(rt.read_manifests()[0][1]["file"], text)
        self.assertEqual(rt.LAST["state"], "down")
        self.assertEqual(len(self.manifests()), 1)                       # the manifest is there for Premiere to pick up

    def test_place_failure_does_not_lose_the_render(self):
        def boom(ctx, m):
            raise SkillError("no active sequence")
        self.links["place_render"] = boom
        text = rt.send(FakeAE().ctx(), wait=True)
        self.assertIn("no active sequence", text)
        self.assertEqual(rt.LAST["state"], "error")
        self.assertEqual(len(self.manifests()), 1)

    def test_old_editing_context_falls_back_instead_of_crashing(self):
        def old(ctx, m):
            raise AttributeError("no playhead")
        self.links["place_render"] = old
        text = rt.send(FakeAE().ctx(), wait=True)
        self.assertEqual(len(self.pm.calls), 2)
        self.assertIn("Placed", text)

    def test_no_render_skill_is_said_plainly(self):
        with mock.patch.object(rt, "_render_module", lambda: None):
            with self.assertRaises(SkillError) as e:
                rt.send(FakeAE().ctx())
        self.assertIn("ae.render", str(e.exception))
        self.assertEqual(self.manifests(), [])

    def test_failed_render_writes_nothing(self):
        self.render.fail = "output module template missing"
        text = rt.send(FakeAE().ctx(), wait=True)
        self.assertIn("output module template missing", text)
        self.assertEqual(self.manifests(), [])
        self.assertEqual(self.pm.calls, [])
        self.assertEqual(rt.LAST["state"], "failed")

    def test_done_but_empty_file_is_a_failure(self):
        class Empty(FakeRender):
            def status(self, jid):
                open(self.jobs[jid]["out"], "wb").close()
                return {"id": jid, "state": "done"}
        self.render = Empty(self.events)
        text = rt.send(FakeAE().ctx(), wait=True)
        self.assertIn("missing or empty", text)
        self.assertEqual(self.manifests(), [])

    def test_second_send_never_overwrites(self):
        rt.send(FakeAE().ctx(), place=False, wait=True)
        rt.send(FakeAE().ctx(), place=False, wait=True)
        self.assertEqual(sorted(os.listdir(rt.renders_dir())), ["p_Lower Third-7.mov", "p_Lower Third-7_v2.mov"])
        self.assertEqual(len(self.manifests()), 2)

    def test_no_comp_open(self):
        with self.assertRaises(SkillError):
            rt.send(Context(call=FakeAE(aeRoundtripInfo=lambda a: {"comp": None})))


class Ordering(Base):
    def test_job_finish_callback_order(self):
        real_write = rt.write_manifest

        def logged(doc, path=None):
            self.events.append("manifest")
            self.assertTrue(os.path.isfile(doc["file"]), "the file must exist before the manifest is written")
            return real_write(doc, path)
        self.render.polls = 2
        with mock.patch.object(rt, "write_manifest", logged):
            rt.send(FakeAE().ctx(), wait=True)
        # render queued, polled until done (rendering, rendering, done), manifest, then Premiere (ping first, then calls)
        self.assertEqual(self.events[:4], ["render", "status", "status", "status"])
        self.assertEqual(self.events[4:], ["manifest", "ping", "premiere:nimbusBatch", "premiere:nimbusBatch"])

    def test_nothing_touches_premiere_before_the_render_is_done(self):
        self.render.fail = "boom"
        rt.send(FakeAE().ctx(), wait=True)
        self.assertNotIn("ping", self.events)

    def test_progress_called_once_after_everything(self):
        msgs = []
        ctx = FakeAE().ctx()
        ctx.progress = lambda t: msgs.append((t, list(self.events)))
        rt.send(ctx, wait=True)
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0][1][-1], "premiere:nimbusBatch")


class Update(Base):
    def test_update_overwrites_our_own_file_and_asks_premiere_to_refresh(self):
        rt.send(FakeAE().ctx(), place=False, wait=True)
        before = rt.read_manifests()[0]
        out = before[1]["file"]
        os.replace(before[0], before[0] + ".placed")                    # Premiere already placed it
        self.render.seen.clear()
        self.pm.items = [{"index": 2, "name": "p_Lower Third-7.mov"}]
        self.pm.calls.clear()
        text = rt.update(FakeAE(info(cover="BG")).ctx(), wait=True)
        self.assertEqual(self.render.seen[0][2], out[:-4] + ".new.mov")  # rendered beside, then swapped over our own file
        self.assertEqual(self.render.seen[0][1], "prores4444")           # keeps the format Premiere already has
        files = sorted(os.listdir(rt.handoff_dir()))
        self.assertEqual(files, [os.path.basename(before[0]) + ".placed"])  # same manifest id, still placed, no second one
        steps = [s["fn"] for s in json.loads(self.pm.calls[-1][1]["stepsJson"])]
        self.assertEqual(steps, ["refreshMedia", "replaceMedia"])
        self.assertEqual(json.loads(self.pm.calls[-1][1]["stepsJson"])[1]["args"]["newFilePath"], out)
        self.assertIn("refresh", text)
        self.assertEqual(os.listdir(rt.renders_dir()), ["p_Lower Third-7.mov"])          # no _v2, no .new leftover
        self.assertEqual(rt.read_manifests()[0][1]["file"], out)

    def test_update_when_the_old_file_is_locked_keeps_both_and_says_so(self):
        rt.send(FakeAE().ctx(), place=False, wait=True)
        out = rt.read_manifests()[0][1]["file"]
        with mock.patch("os.replace", side_effect=PermissionError("in use")):
            text = rt.update(FakeAE().ctx(), wait=True)
        self.assertIn("could not replace", text)
        self.assertIn(".new.mov", text)
        self.assertTrue(os.path.isfile(out))
        self.assertEqual(rt.LAST["state"], "failed")

    def test_update_clears_a_stale_staging_file(self):
        rt.send(FakeAE().ctx(), place=False, wait=True)
        out = rt.read_manifests()[0][1]["file"]
        stale = out[:-4] + ".new.mov"
        _put(stale, b"old attempt")
        rt.update(FakeAE().ctx(), wait=True)
        self.assertEqual(self.render.seen[-1][2], stale)                # not rendered into _v2
        self.assertEqual(os.listdir(rt.renders_dir()), ["p_Lower Third-7.mov"])

    def test_update_item_in_a_bin_is_a_manual_refresh(self):
        rt.send(FakeAE().ctx(), place=False, wait=True)
        self.pm.items = [{"index": 0, "name": "After Effects"}]
        text = rt.update(FakeAE().ctx(), wait=True)
        self.assertIn("Refresh Media", text)

    def test_update_without_a_previous_render(self):
        with self.assertRaises(SkillError) as e:
            rt.update(FakeAE().ctx())
        self.assertIn("send to premiere", str(e.exception))

    def test_update_never_touches_a_file_outside_our_folder(self):
        outside = os.path.join(self.tmp, "mine.mov")
        _put(outside, b"user media")
        m = rt.build_manifest(info(), outside, True)
        rt.write_manifest(m)
        with self.assertRaises(SkillError):
            rt.update(FakeAE().ctx())
        self.assertEqual(_get(outside), b"user media")
        self.assertEqual(self.render.seen, [])

    def test_update_premiere_down(self):
        rt.send(FakeAE().ctx(), place=False, wait=True)
        self.pm.up = False
        text = rt.update(FakeAE().ctx(), wait=True)
        self.assertIn("Refresh Media", text)


class ImportComp(Base):
    def test_uses_the_premiere_skill_when_present(self):
        got = {}
        self.links["import_comp"] = lambda ctx, aep, comp_name, bin: got.update(a=(aep, comp_name, bin)) or "Imported comp."
        text = rt.import_comp(FakeAE().ctx())
        self.assertEqual(got["a"], ("C:\\Work\\p.aep", "Lower Third", "After Effects Renders"))
        self.assertEqual(text, "Imported comp.")

    def test_raw_call_when_skill_missing_is_marked_unverified(self):
        ae = FakeAE()
        text = rt.import_comp(ae.ctx())
        self.assertEqual(ae.calls, ["aeRoundtripSaveProject"])
        self.assertEqual(self.pm.calls[0][0], "importAEComp")
        self.assertEqual(self.pm.calls[0][1]["compName"], "Lower Third")
        self.assertIn("UNVERIFIED", text)

    def test_premiere_down(self):
        self.pm.up = False
        self.assertIn("Premiere is not answering", rt.import_comp(FakeAE().ctx()))

    def test_unsupported_function_is_reported(self):
        def nope(fn, args=None, timeout=30.0):
            raise RuntimeError("Unsupported command: importAEComp")
        self.pm.call = nope
        self.assertIn("needs the Premiere worktree", rt.import_comp(FakeAE().ctx()))

    def test_unsaved_project_is_refused_by_the_host(self):
        def err(a):
            raise SkillError("save the project once first")
        with self.assertRaises(SkillError):
            rt.import_comp(FakeAE(aeRoundtripSaveProject=err).ctx())


class OtherProject(Base):
    def test_same_comp_name_in_another_project_is_not_updated(self):
        rt.send(FakeAE().ctx(), wait=True)
        other = info(project={"path": "D:\\Other\\q.aep", "saved": True, "dirty": False})
        with self.assertRaises(rt.SkillError):
            rt.update(FakeAE(other).ctx(), wait=True)
        self.assertNotEqual(rt.render_path(comp(), True, "C:\\Work\\p.aep"), rt.render_path(comp(), True, "D:\\Other\\q.aep"))


class Where(Base):
    def test_before_anything(self):
        self.assertIn("send to premiere", rt.where())

    def test_after_a_send_and_after_a_restart(self):
        self.pm.up = False                                              # not placed: Premiere must be told to bring it in
        rt.send(FakeAE().ctx(), wait=True)
        self.assertIn("p_Lower Third-7.mov", rt.where())
        rt.LAST.clear()
        self.assertIn("bring in the after effects render", rt.where())
        self.assertIn("not a live link", rt.where())

    def test_a_placed_render_is_marked_placed_so_bring_in_does_not_place_it_twice(self):
        rt.send(FakeAE().ctx(), wait=True)
        self.assertEqual(rt.LAST["state"], "placed")
        self.assertTrue(all(n.endswith(".json.placed") for n in self.manifests()), self.manifests())
        rt.LAST.clear()
        self.assertIn("already placed", rt.where())


class Phrases(Base):
    PHRASES = {"send to premiere": "ae_send_to_premiere", "send this comp to premiere": "ae_send_to_premiere",
               "Send it to Premiere Pro!": "ae_send_to_premiere", "premiere me bhej do": "ae_send_to_premiere",
               "hey nimbus send to premiere": "ae_send_to_premiere",
               "render with alpha and put it in premiere": "ae_send_to_premiere_alpha",
               "send this comp to premiere with alpha": "ae_send_to_premiere_alpha",
               "send to premiere without alpha": "ae_send_to_premiere_opaque",
               "update the premiere render": "ae_update_premiere_render", "re-render it for premiere": "ae_update_premiere_render",
               "import this comp into premiere": "ae_import_comp_to_premiere",
               "where did the render go": "ae_where_render", "where's the render": "ae_where_render"}

    def test_routes(self):
        for p, n in self.PHRASES.items():
            m = match(p)
            self.assertTrue(m, p)
            self.assertEqual(m[0].name, n, p)

    def test_examples_route_to_their_command(self):
        for c in core.COMMANDS:
            if c.module == "ae.roundtrip":
                for ex in c.examples:
                    self.assertEqual(match(ex)[0].name, c.name, ex)

    def test_does_not_steal(self):
        for p in ("where is the playhead", "what comp is this", "send an email to premiere pro support", "import footage", "fade this out"):
            m = match(p)
            self.assertTrue(m is None or m[0].module != "ae.roundtrip", p)

    def test_alpha_phrases_force_alpha(self):
        run_command(*match("render with alpha and put it in premiere"), ctx=FakeAE(info(cover="BG")).ctx())
        self.assertEqual(self.render.seen[-1][1], "prores4444")
        run_command(*match("send to premiere without alpha"), ctx=FakeAE(info()).ctx())
        self.assertEqual(self.render.seen[-1][1], "prores422")

    def test_phrase_runs_the_flow(self):
        out = run_command(*match("send to premiere"), ctx=FakeAE().ctx())
        self.assertIn("not a live link", out)
        self.assertEqual(len(self.render.seen), 1)


class Tool(Base):
    def test_actions(self):
        r = run_tool("ae_send_to_premiere", {"action": "send", "wait": True, "place": False}, FakeAE().ctx())
        self.assertEqual(r["action"], "send")
        self.assertIn("not a live link", r["limit"])
        self.assertEqual(run_tool("ae_send_to_premiere", {"action": "where"}, FakeAE().ctx())["action"], "where")
        run_tool("ae_send_to_premiere", {"action": "send", "alpha": "false", "wait": True}, FakeAE(info()).ctx())
        self.assertEqual(self.render.seen[-1][1], "prores422")
        run_tool("ae_send_to_premiere", {"action": "send", "alpha": "true", "wait": True}, FakeAE(info(cover="BG")).ctx())
        self.assertEqual(self.render.seen[-1][1], "prores4444")
        with self.assertRaises(SkillError):
            run_tool("ae_send_to_premiere", {"action": "teleport"}, FakeAE().ctx())

    def test_probe_lists_unverified_calls(self):
        r = run_tool("ae_send_to_premiere", {"action": "probe"}, FakeAE().ctx())
        self.assertTrue(r["render"])
        self.assertTrue(r["premiere"])
        self.assertFalse(r["place_render"])
        self.assertTrue(any("refreshMedia" in u for u in r["unverified"]))
        self.assertEqual(r["host"], {"comment": True})
        with mock.patch.object(rt, "_render_module", lambda: None):
            self.assertFalse(run_tool("ae_send_to_premiere", {"action": "probe"}, FakeAE().ctx())["render"])

    def test_registered(self):
        self.assertIn("ae_send_to_premiere", core.TOOLS)
        self.assertEqual([t["name"] for t in core.find_tools("send comp to premiere with alpha")][:1], ["ae_send_to_premiere"])


class WindowsPaths(Base):
    WIN = "C:\\Users\\Nic Lahri\\Videos\\After Effects\\Lower Third-7.mov"

    def test_basename_handles_both_styles(self):
        self.assertEqual(rt.basename(self.WIN), "Lower Third-7.mov")
        self.assertEqual(rt.basename("/home/x/a b.mov"), "a b.mov")
        self.assertEqual(rt.basename("D:/clips/x.mov"), "x.mov")
        self.assertEqual(ntpath.basename(self.WIN), "Lower Third-7.mov")

    def test_safe_name_strips_what_windows_forbids(self):
        for bad in ('a:b', 'a/b', 'a\\b', 'a*b', 'a?b', 'a"b', 'a<b>', 'a|b'):
            n = rt.safe_name(bad)
            self.assertFalse(set(n) & set('<>:"/\\|?*'), (bad, n))
        self.assertEqual(rt.safe_name("..."), "comp")
        self.assertEqual(rt.safe_name("Lower  Third"), "Lower Third")
        self.assertEqual(rt.safe_name("Fête déjà-vu 日本"), "Fête déjà-vu 日本")
        self.assertLessEqual(len(rt.safe_name("x" * 200)), 60)

    def test_comp_name_with_odd_characters_renders_to_a_valid_path(self):
        c = comp(name='Intro: v2 / "final"?')
        p = rt.render_path(c, True)
        self.assertEqual(os.path.dirname(p), rt.renders_dir())
        self.assertTrue(rt.is_ours(p))
        self.assertFalse(set(os.path.basename(p)) & set('<>:"/\\|?*'))

    def test_windows_file_path_round_trips_through_the_manifest(self):
        m = rt.build_manifest(info(), self.WIN, True)
        p = rt.write_manifest(m)
        back = _load(p)
        self.assertEqual(back["file"], self.WIN)
        self.assertEqual(rt.read_manifests()[0][1]["file"], self.WIN)
        raw = _text(p)
        self.assertIn("\\\\", raw)                                        # JSON-escaped backslashes

    def test_is_ours_rejects_look_alikes(self):
        d = rt.renders_dir()
        self.assertFalse(rt.is_ours(os.path.join(d, "sub", "x.mov")))
        self.assertFalse(rt.is_ours(os.path.join(d, "x.txt")))
        self.assertFalse(rt.is_ours(os.path.join(d + "-other", "x.mov")))
        self.assertTrue(rt.is_ours(os.path.join(d, "x.MOV")))

    def test_premiere_sees_the_path_mapped(self):
        self.pm.map_path = lambda p: "Z:" + p.replace("/", "\\")
        rt.send(FakeAE().ctx(), wait=True)
        imp = json.loads(self.pm.calls[0][1]["stepsJson"])[1]["args"]["filePath"]
        self.assertTrue(imp.startswith("Z:"))

    def test_unicode_home_and_spaces(self):
        odd = os.path.join(self.tmp, "Nicolás Lahri")
        with mock.patch.dict(os.environ, {"HOME": odd, "USERPROFILE": odd}):
            m = rt.build_manifest(info(), os.path.join(rt.renders_dir(), "a.mov"), False)
            p = rt.write_manifest(m)
            self.assertTrue(os.path.isfile(p))
            self.assertIn("Nicolás Lahri", p)


class SmokeChecks(Base):
    """The laptop smoke file imports and its offline-safe checks run against a fake host."""

    def load(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("smoke_ae_roundtrip", os.path.join(ROOT, "tools", "smoke_checks", "ae_roundtrip.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def call(self, i=None):
        ae = FakeAE(i or info())
        return lambda fn, args=None, timeout=30: ae(fn, args, timeout)

    def test_checks_are_declared_like_the_runner_expects(self):
        mod = self.load()
        self.assertEqual(mod.APP, "ae")
        for name, fn, opts in mod.CHECKS:
            self.assertTrue(callable(fn) and isinstance(name, str) and "mutates" in opts and "needs" in opts, name)
        self.assertIn("place_scratch", [fn.__name__ for _, fn, _ in mod.CHECKS])

    def test_info_manifest_probe_and_save(self):
        mod = self.load()
        aep = os.path.join(self.tmp, "p.aep")
        _put(aep, b"aep")
        ae = FakeAE(info(), aeRoundtripSaveProject=lambda a: {"path": aep, "compName": "Lower Third", "compId": 7, "saved": True})
        call = lambda fn, args=None, timeout=30: ae(fn, args, timeout)  # noqa: E731
        self.assertIn("alpha guess WITH", mod.info_call(call))
        self.assertIn("ae2pr-", mod.manifest_write(call))
        self.assertIn("calls still unverified", mod.probe(call))
        self.assertIn("saved", mod.save_for_premiere(call))
        self.assertEqual(self.manifests(), [])                              # the smoke wrote into its own temp folder

    def test_skips_when_nothing_is_open_or_premiere_is_down(self):
        mod = self.load()

        def nocomp(fn, args=None, timeout=30):
            raise SkillError("open a composition")
        self.assertEqual(mod.info_call(nocomp)[0], "skip")
        with mock.patch("premiere.ping", return_value=False):               # never touch the real Premiere socket
            self.assertEqual(mod.place_scratch(self.call())[0], "skip")


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class HostScript(unittest.TestCase):
    def test_node_host_tests(self):
        p = subprocess.run(["node", os.path.join(ROOT, "tests", "ae_roundtrip.cjs")], capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)


if __name__ == "__main__":
    unittest.main()
