"""Workflows compose other skills: here run_tool is stubbed so each step's order, arguments, approval, stop and failure
handling are checked without Premiere."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402
from editing import workflows as W  # noqa: E402
from editing.core import Context, NeedsApproval, SkillError, match  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402


def stub(fail=(), on_call=None, qc_errors=0, shorts_opens=None):
    calls = []

    def open_seq(ctx, name):
        if ctx is not None:
            ctx.fake.timeline["name"] = name      # what Premiere would report for the open sequence
            ctx.stale()

    def run_tool(name, args, ctx=None):
        calls.append((name, dict(args)))
        if on_call:
            on_call(name, ctx)
        if name in fail:
            raise SkillError(f"{name} broke")
        if name == "sequences_duplicate":
            open_seq(ctx, args["name"])
            return {"message": "Duplicated", "name": args["name"]}
        if name == "takes_keep_best":
            open_seq(ctx, args["name"])      # the real skill copies the sequence again and opens the copy
        if name == "sequences_switch":
            open_seq(ctx, args["name"])
        if name == "shorts_make" and shorts_opens:
            open_seq(ctx, shorts_opens)
        if name == "qc_run":
            return {"message": "ok", "counts": {"error": qc_errors, "warning": 0, "info": 0}}
        return {"message": f"{name} done"}
    return calls, run_tool


def ctx_for(approved=True, stopped=None, text=""):
    fake = FakePremiere(make_timeline(video=[[("A", 0, 60)]], audio=[[("A", 0, 60)]], name="Ep 12"))
    ctx = fake.context(approved=approved, stopped=stopped, text=text)
    ctx.fake = fake
    return ctx


class Podcast(unittest.TestCase):
    def test_asks_once_then_runs_every_step_in_order(self):
        calls, rt = stub()
        with mock.patch.object(W, "run_tool", rt):
            with self.assertRaises(NeedsApproval) as q:
                W.op_podcast(ctx_for(approved=False))
            self.assertEqual(calls, [])                      # nothing ran before the yes
            self.assertGreater(len(q.exception.details), 8)
            r = W.op_podcast(ctx_for())
        names = [c[0] for c in calls]
        self.assertEqual(names[0], "sequences_duplicate")
        self.assertEqual(names.index("takes_keep_best") < names.index("fillers_remove") < names.index("silence_remove")
                         < names.index("loudness_match") < names.index("captions_add") < names.index("qc_run")
                         < names.index("shorts_make") < names.index("export_sequence"), True)
        self.assertEqual(dict(calls)["silence_remove"]["in_place"], True)
        self.assertEqual(dict(calls)["fillers_remove"]["duplicate"], False)
        self.assertEqual(dict(calls)["shorts_make"]["count"], 5)
        self.assertTrue(r["ok"])
        self.assertEqual(r["working"], "Ep 12 (episode) (best takes)")   # follows the copy takes_keep_best opened
        self.assertEqual(r["counts"]["done"], len(r["steps"]))
        self.assertEqual(r["card"]["type"], "info")

    def test_options_remove_steps(self):
        calls, rt = stub()
        with mock.patch.object(W, "run_tool", rt):
            W.op_podcast(ctx_for(), shorts=0, captions="false", export=False, retakes=False, ducking=False)
        names = [c[0] for c in calls]
        for gone in ("shorts_make", "captions_add", "export_sequence", "takes_keep_best", "ducking_apply"):
            self.assertNotIn(gone, names)

    def test_optional_step_failure_is_skipped_not_fatal(self):
        calls, rt = stub(fail=("ducking_apply", "captions_add"))
        with mock.patch.object(W, "run_tool", rt):
            r = W.op_podcast(ctx_for())
        st = {s["key"]: s["status"] for s in r["steps"]}
        self.assertEqual((st["ducking"], st["captions"], st["export"]), ("skipped", "skipped", "done"))
        self.assertIn("ducking_apply broke", r["message"])
        self.assertTrue(r["ok"])

    def test_copy_failure_stops_everything(self):
        calls, rt = stub(fail=("sequences_duplicate",))
        with mock.patch.object(W, "run_tool", rt):
            with self.assertRaises(SkillError):
                W.op_podcast(ctx_for())
        self.assertEqual([c[0] for c in calls], ["sequences_duplicate"])

    def test_stop_between_steps(self):
        n = {"i": 0}

        def stopped():
            return n["i"] >= 3
        calls, rt = stub(on_call=lambda name, ctx: n.__setitem__("i", n["i"] + 1))
        with mock.patch.object(W, "run_tool", rt):
            r = W.op_podcast(ctx_for(stopped=stopped))
        self.assertTrue(r["stopped"])
        self.assertFalse(r["ok"])
        self.assertEqual(len(calls), 3)
        self.assertEqual(r["counts"]["not_run"], len(r["steps"]) - 3)
        self.assertIn("stopped on request", r["message"])

    def test_returns_to_the_episode_before_exporting(self):
        calls, rt = stub(shorts_opens="Short 5")
        with mock.patch.object(W, "run_tool", rt):
            W.op_podcast(ctx_for())
        names = [c[0] for c in calls]
        self.assertLess(names.index("shorts_make"), names.index("sequences_switch"))
        self.assertLess(names.index("sequences_switch"), names.index("export_sequence"))
        # must return to the sequence the retakes step opened, not the first copy
        self.assertEqual(dict(calls)["sequences_switch"]["name"], "Ep 12 (episode) (best takes)")


class TalkingHead(unittest.TestCase):
    def test_steps(self):
        calls, rt = stub()
        with mock.patch.object(W, "run_tool", rt):
            r = W.op_talking_head(ctx_for())
        self.assertEqual([c[0] for c in calls], ["sequences_duplicate", "fillers_remove", "silence_remove", "cleanup_audio",
                                                 "loudness_match", "qc_run"])
        self.assertEqual(dict(calls)["loudness_match"]["target_lufs"], -14.0)
        self.assertTrue(r["ok"])

    def test_asks_first(self):
        with self.assertRaises(NeedsApproval):
            W.op_talking_head(ctx_for(approved=False))


class Youtube(unittest.TestCase):
    def test_runs_checks_then_queues(self):
        calls, rt = stub()
        with mock.patch.object(W, "run_tool", rt):
            r = W.op_prepare_youtube(ctx_for())
        self.assertEqual([c[0] for c in calls], ["qc_run", "loudness_sequence", "loudness_find_clipping", "export_check", "export_sequence"])
        self.assertEqual(dict(calls)["export_sequence"]["mode"], "ame")
        self.assertTrue(r["ok"])

    def test_qc_errors_block_the_export(self):
        calls, rt = stub(qc_errors=2)
        with mock.patch.object(W, "run_tool", rt):
            r = W.op_prepare_youtube(ctx_for())
        self.assertNotIn("export_sequence", [c[0] for c in calls])
        self.assertFalse(r["ok"])
        self.assertIn("2 errors", r["message"])
        calls, rt = stub(qc_errors=2)
        with mock.patch.object(W, "run_tool", rt):
            r = W.op_prepare_youtube(ctx_for(), force=True)
        self.assertIn("export_sequence", [c[0] for c in calls])

    def test_qc_that_did_not_run_blocks_the_export(self):
        calls, rt = stub(fail=("qc_run",))
        with mock.patch.object(W, "run_tool", rt):
            r = W.op_prepare_youtube(ctx_for())
        self.assertNotIn("export_sequence", [c[0] for c in calls])
        self.assertFalse(r["ok"])

    def test_report_only_needs_no_yes(self):
        calls, rt = stub()
        with mock.patch.object(W, "run_tool", rt):
            r = W.op_prepare_youtube(ctx_for(approved=False), export=False)
        self.assertNotIn("export_sequence", [c[0] for c in calls])


class Routing(unittest.TestCase):
    def test_commands_route(self):
        for name in ("workflows_podcast_episode", "workflows_talking_head_cleanup", "workflows_prepare_youtube"):
            c = next(c for c in editing.COMMANDS if c.name == name)
            self.assertTrue(c.examples)
            for ex in c.examples:
                m = match(ex)
                self.assertTrue(m and m[0].name == name, (ex, m and m[0].name))

    def test_tools_registered_and_found(self):
        for t in ("workflows_podcast_episode", "workflows_talking_head_cleanup", "workflows_prepare_youtube"):
            self.assertIn(t, editing.TOOLS)
        self.assertEqual(editing.find_tools("turn podcast into episode with shorts and captions")[0]["name"], "workflows_podcast_episode")

    def test_command_reads_shorts_count(self):
        seen = {}
        with mock.patch.object(W, "op_podcast", lambda ctx, **kw: seen.update(kw) or {"say": "ok"}):
            c, slots = match("turn this podcast into a polished episode, three vertical shorts, captions")
            c.handler(ctx_for(text="turn this podcast into a polished episode, three vertical shorts, captions"), **slots)
        self.assertEqual(seen["shorts"], 3)


if __name__ == "__main__":
    unittest.main()
