"""verify: every expectation kind against a FakeHost, unknown handling, redaction, combine precedence."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from learning import verify  # noqa: E402
from learning.core import FakeHost, Signal  # noqa: E402
from learning.testing import fake_episode, temp_learner, user_ctx  # noqa: E402
from learning.verify import VerifyResult, check, combine, snapshot, step_expect, suggest_postcondition  # noqa: E402


class H(FakeHost):
    """FakeHost plus the optional probes verify reads."""

    def __init__(self, **kw):
        probes = {k: kw.pop(k) for k in ("files", "procs", "page", "elements", "clip", "exit") if k in kw}
        super().__init__("/tmp/x", **kw)
        self.files, self.procs, self.page = probes.get("files", {}), probes.get("procs", set()), probes.get("page")
        self.elements, self.clip, self.exit = probes.get("elements", set()), probes.get("clip"), probes.get("exit")

    def file_stat(self, path): return self.files.get(path)
    def process_running(self, name): return name in self.procs
    def page_text(self): return self.page
    def element_present(self, sel): return sel in self.elements
    def clipboard(self): return self.clip
    def last_exit_code(self): return self.exit


class KindTests(unittest.TestCase):
    def test_window_title(self):
        h = H(window=("firefox", "Inbox - Mozilla Firefox"))
        self.assertIs(check({"kind": "window_title_re", "pattern": r"inbox.*firefox"}, h).ok, True)
        self.assertIs(check({"kind": "window_title_re", "pattern": r"^Settings"}, h).ok, False)
        self.assertIs(check({"kind": "window_title_re", "pattern": r"^Settings", "negate": True}, h).ok, True)
        self.assertIsNone(check({"kind": "window_title_re", "pattern": "x"}, H()).ok)   # no window

    def test_url(self):
        h = H(url="https://github.com/a/b?token=1")
        r = check({"kind": "url_re", "pattern": r"github\.com/a"}, h)
        self.assertTrue(r)
        self.assertNotIn("token", r.evidence)          # query string never in evidence
        self.assertIs(check({"kind": "url_re", "pattern": "gitlab"}, h).ok, False)
        self.assertIsNone(check({"kind": "url_re", "pattern": "x"}, H(url=None)).ok)

    def test_file_exists(self):
        h = H(files={"/a/b.txt": {"mtime": 1, "size": 3}})
        self.assertTrue(check({"kind": "file_exists", "path": "/a/b.txt"}, h))
        self.assertIs(check({"kind": "file_exists", "path": "/a/c.txt"}, h).ok, False)
        self.assertIsNone(check({"kind": "file_exists", "path": "/a"}, FakeHost("/tmp/x")).ok)  # no probe

    def test_file_changed(self):
        h = H(files={"/f": {"mtime": 1, "size": 3}})
        ex = snapshot({"kind": "file_changed", "path": "/f"}, h)
        self.assertIs(check(ex, h).ok, False)           # nothing happened yet
        h.files["/f"] = {"mtime": 2, "size": 3}
        self.assertTrue(check(ex, h))
        self.assertIsNone(check({"kind": "file_changed", "path": "/f"}, h).ok)   # no baseline
        gone = {"kind": "file_changed", "path": "/new", "before": None}          # absent before
        self.assertIs(check(gone, h).ok, False)
        h.files["/new"] = {"mtime": 5, "size": 1}
        self.assertTrue(check(gone, h))

    def test_exit_code(self):
        h = H()
        self.assertTrue(check({"kind": "exit_code"}, h, {"exit_code": 0}))
        self.assertIs(check({"kind": "exit_code"}, h, {"exit_code": 2}).ok, False)
        self.assertTrue(check({"kind": "exit_code", "equals": [0, 1]}, h, {"result": {"exit_code": "1"}}))
        self.assertTrue(check({"kind": "exit_code"}, H(exit=0)))
        self.assertIsNone(check({"kind": "exit_code"}, h).ok)
        self.assertIsNone(check({"kind": "exit_code"}, h, {"exit_code": "boom"}).ok)

    def test_process(self):
        h = H(procs={"spotify"})
        self.assertTrue(check({"kind": "process_running", "name": "spotify"}, h))
        self.assertIs(check({"kind": "process_running", "name": "vlc"}, h).ok, False)
        self.assertIsNone(check({"kind": "process_running", "name": "x"}, FakeHost("/tmp/x")).ok)

    def test_page_text(self):
        h = H(page="Order confirmed. Thank you!")
        self.assertTrue(check({"kind": "page_text", "pattern": r"order\s+confirmed"}, h))
        self.assertTrue(check({"kind": "page_text", "contains": "THANK YOU"}, h))
        self.assertIs(check({"kind": "page_text", "contains": "error"}, h).ok, False)
        self.assertIs(check({"kind": "page_text", "contains": "error", "negate": True}, h).ok, True)
        self.assertIsNone(check({"kind": "page_text", "contains": "x"}, H(page=None)).ok)

    def test_element_present(self):
        h = H(elements={"#send"})
        self.assertTrue(check({"kind": "element_present", "selector": "#send"}, h))
        self.assertIs(check({"kind": "element_present", "selector": "#nope"}, h).ok, False)

    def test_clipboard_changed_and_privacy(self):
        h = H(clip="old text")
        ex = snapshot({"kind": "clipboard_changed"}, h)
        self.assertNotIn("old text", str(ex))           # only a fingerprint is kept
        self.assertIs(check(ex, h).ok, False)
        h.clip = "hunter2-new secret text"
        r = check(ex, h)
        self.assertTrue(r)
        self.assertNotIn("hunter2", r.evidence)
        self.assertIsNone(check({"kind": "clipboard_changed"}, h).ok)   # no baseline

    def test_bad_input_never_raises(self):
        h = H(window=("a", "b"))
        for bad in (None, {}, {"kind": "nope"}, "x", {"kind": "url_re"}, {"kind": "url_re", "pattern": "("}):
            self.assertIsNone(check(bad, h).ok)

    def test_redos_pattern_rejected(self):
        h = H(window=("a", "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa!"))
        self.assertIsNone(check({"kind": "window_title_re", "pattern": r"(a+)+$"}, h).ok)
        self.assertIsNone(check({"kind": "window_title_re", "pattern": "a" * 400}, h).ok)

    def test_probe_exception_is_unknown(self):
        class Boom(H):
            def process_running(self, n): raise RuntimeError("x")
        self.assertIsNone(check({"kind": "process_running", "name": "x"}, Boom()).ok)

    def test_secret_in_evidence_redacted(self):
        key = "sk-" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4"
        r = check({"kind": "window_title_re", "pattern": "tok"}, H(window=("a", f"tok {key}")))
        self.assertTrue(r.ok)
        self.assertNotIn(key, r.evidence)


class StepTests(unittest.TestCase):
    def test_step_expect(self):
        h = H(window=("kitty", "build done"), files={"/o": {"mtime": 1, "size": 1}})
        s = {"do": "run", "expect": [{"kind": "window_title_re", "pattern": "done"}, {"kind": "file_exists", "path": "/o"}]}
        self.assertTrue(step_expect(s, h))
        s["expect"].append({"kind": "exit_code"})        # unknown, no code
        self.assertIsNone(step_expect(s, h).ok)
        s["exit_code"] = 0
        self.assertTrue(step_expect(s, h))
        s["expect"].append({"kind": "file_exists", "path": "/missing"})
        self.assertIs(step_expect(s, h).ok, False)       # a failure beats everything
        self.assertIsNone(step_expect({"do": "open"}, h).ok)
        self.assertIs(step_expect({"expect": {"kind": "exit_code"}, "result": {"exit_code": 3}}, h).ok, False)


class SuggestTests(unittest.TestCase):
    def test_suggestions(self):
        with temp_learner() as L:
            ep = fake_episode(L, steps=[{"do": "open", "args": {"target": "firefox"}, "ok": True}])
            self.assertEqual(suggest_postcondition(ep), {"kind": "window_title_re", "pattern": "firefox"})
            ep = fake_episode(L, steps=[{"do": "open", "args": {"target": "https://a.b.com/x?q=1"}, "ok": True}])
            self.assertEqual(suggest_postcondition(ep), {"kind": "url_re", "pattern": r"a\.b\.com"})
            ep = fake_episode(L, steps=[{"do": "open", "args": {"target": "x"}, "ok": True},
                                        {"do": "save", "args": {"path": "/tmp/r.pdf"}, "ok": True}])
            self.assertEqual(suggest_postcondition(ep), {"kind": "file_exists", "path": "/tmp/r.pdf"})
            ep = fake_episode(L, steps=[{"do": "run", "args": {"cmd": "make"}, "exit_code": 0, "ok": True}])
            self.assertEqual(suggest_postcondition(ep)["kind"], "exit_code")

    def test_refuses(self):
        with temp_learner() as L:
            self.assertIsNone(suggest_postcondition(fake_episode(L, tainted=True)))
            self.assertIsNone(suggest_postcondition(fake_episode(L, outcome="failed")))
            self.assertIsNone(suggest_postcondition(fake_episode(L, steps=[{"do": "type", "args": {"text": "hi"}}])))
            self.assertIsNone(suggest_postcondition(None))
            ep = fake_episode(L, steps=[{"do": "open", "args": {"target": "a"}, "ok": False}])
            self.assertIsNone(suggest_postcondition(ep))

    def test_two_arg_form_used_by_induce(self):
        with temp_learner(register=verify) as L:
            ep = fake_episode(L, outcome="success", steps=[{"do": "open", "args": {"target": "firefox"}, "ok": True}])
            steps = [{"do": "open", "args": {"target": "firefox"}}]
            self.assertEqual(L.service("verify").suggest_postcondition(steps, ep)["kind"], "window_title_re")
            slotted = [{"do": "open", "args": {"target": "{app}"}}]
            self.assertIsNone(L.service("verify").suggest_postcondition(slotted, ep))

    def test_overlapping_alternation_regex_refused(self):
        self.assertIsNone(verify.safe_regex("(a|aa)+$"))
        self.assertIsNotNone(verify.safe_regex("firefox|chrome"))

    def test_suggestion_passes_own_check(self):
        with temp_learner() as L:
            ep = fake_episode(L, steps=[{"do": "open", "args": {"target": "C++ (v2)"}, "ok": True}])
            ex = suggest_postcondition(ep)
            self.assertTrue(check(ex, H(window=("a", "my c++ (v2) window"))))


class CombineTests(unittest.TestCase):
    OK, BAD, UNK = VerifyResult(True), VerifyResult(False), VerifyResult(None)
    good = [Signal("thanks", 1.0), Signal("accept", 1.0)]
    bad = [Signal("undo", 1.0)]

    def test_hard_fail_beats_positive_signals(self):
        self.assertEqual(combine([self.BAD], self.good), "fail")
        self.assertEqual(combine([self.OK, self.BAD], self.good), "fail")

    def test_hard_pass_beats_negative_signals(self):
        self.assertEqual(combine([self.OK], self.bad), "success")
        self.assertEqual(combine([self.UNK, self.OK], self.bad), "success")

    def test_weak_only(self):
        self.assertEqual(combine([], self.good), "success")
        self.assertEqual(combine([self.UNK], self.bad), "fail")
        self.assertEqual(combine([], [Signal("thanks", 0.3)]), "unknown")
        self.assertEqual(combine([], [Signal("thanks", 1.0), Signal("undo", 1.0)]), "unknown")
        self.assertEqual(combine([], []), "unknown")
        self.assertEqual(combine(None, None), "unknown")
        self.assertEqual(combine([], [Signal("weird", 5)]), "unknown")

    def test_accepts_bools_and_dicts(self):
        self.assertEqual(combine([True, {"ok": False}]), "fail")
        self.assertEqual(combine([True]), "success")

    def test_signal_strength_clamped(self):
        self.assertEqual(combine([], [Signal("undo", 1e9)]), "fail")
        self.assertEqual(combine([], [Signal("thanks", -5)]), "unknown")


class ServiceTests(unittest.TestCase):
    def test_service_and_feedback(self):
        with temp_learner(register=verify) as L:
            svc = L.service("verify")
            L.host.window = ("a", "Done")
            self.assertTrue(svc.check({"kind": "window_title_re", "pattern": "done"}))
            ctx = L.begin_turn("x", "user_voice")
            calls = []
            L.feedback = lambda c, k, **kw: calls.append(k)
            self.assertEqual(svc.feedback(ctx, [VerifyResult(False)], [Signal("thanks", 2)]), "fail")
            self.assertEqual(svc.feedback(ctx, [VerifyResult(None)]), "unknown")
            self.assertEqual(calls, ["verifier_fail"])


if __name__ == "__main__":
    unittest.main()
