import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import unittest

from learning import induce
from learning.core import Kind, Op, Status, Trust
from learning.testing import FakeBrain, fake_episode, temp_learner

OK = {"verified": True}


def st(do, ok=True, **args):
    return {"do": do, "args": args, "ok": ok}


def ep(L, req, steps, app="", **kw):
    kw.setdefault("meta", dict(OK))
    return fake_episode(L, req, app, steps, "ok", **kw)


class InduceTests(unittest.TestCase):
    def test_dead_ends_removed(self):
        with temp_learner(register=induce) as L:
            steps = [st("web_go", url="https://a.example/"), st("web_back"),
                     st("click", ok=False, label="Nope", role="button"),
                     st("click", role="button", label="Save", index=7, at={"fx": 0.1, "fy": 0.2}),
                     st("key", keys="a"), st("key", keys="ctrl+z"),
                     st("screenshot"), st("wait", ms=100)]
            d = induce.induce(ep(L, "save the file", steps, app="Kate"), learner=L)
            self.assertIsNotNone(d)
            self.assertEqual([s["do"] for s in d.body["steps"]], ["click"])
            a = d.body["steps"][0]["args"]
            self.assertEqual(a["sel"], {"role": "button", "name": "Save"})
            self.assertNotIn("index", a)
            self.assertNotIn("at", a)
            self.assertEqual((d.kind, d.source, d.scope), (Kind.skill, "induced", "app:kate"))
            self.assertEqual(d.body["precondition"], {"app": "Kate"})

    def test_pixel_only_click_refused(self):
        with temp_learner(register=induce) as L:
            e = ep(L, "x", [st("click", at={"fx": 0.3, "fy": 0.4})])
            self.assertIsNone(induce.induce(e, learner=L))

    def test_two_run_invariants_and_slots(self):
        with temp_learner(register=induce) as L:
            def run(q, extra):
                s = [st("open", target="https://music.example/"), st("click", role="searchbox", label="Search"),
                     st("type", text=q)]
                return s[:2] + extra + s[2:] + [st("key", keys="Enter")]
            a = ep(L, "play lofi on music", run("lofi", [st("click", label="Cookie banner", role="button")]))
            b = ep(L, "play jazz on music", run("jazz", []))
            d, why = induce.explain(a, [b], learner=L)
            self.assertIsNotNone(d, why)
            self.assertEqual([s["do"] for s in d.body["steps"]], ["open", "click", "type", "key"])
            self.assertEqual(d.body["steps"][2]["args"]["text"], "{text}")
            self.assertEqual(d.body["runs"], 2)
            self.assertEqual(d.triggers(), ["play {text} on music"])
            self.assertEqual(d.body["slots"]["text"]["examples"], ["lofi", "jazz"])
            # the cookie banner click is not an invariant
            self.assertFalse(any((s["args"].get("sel") or {}).get("name") == "Cookie banner" for s in d.body["steps"]))

    def test_single_run_builtin_slot_from_request(self):
        with temp_learner(register=induce) as L:
            e = ep(L, "search cats", [st("web_go", url="https://s.example/results?search_query=cats")])
            d = induce.induce(e, learner=L)
            self.assertIn("{query}", d.body["steps"][0]["args"]["url"])
            self.assertEqual(d.triggers(), ["search {query}"])

    def test_unrelated_runs_ignored(self):
        with temp_learner(register=induce) as L:
            a = ep(L, "open firefox", [st("open", target="firefox")])
            b = ep(L, "mute", [st("volume", mute="toggle")])
            d = induce.induce(a, [b], learner=L)
            self.assertEqual(d.body["runs"], 1)

    def test_tainted_refused(self):
        with temp_learner(register=induce) as L:
            s = [st("open", target="firefox")]
            self.assertIsNone(induce.induce(ep(L, "open firefox", s, tainted=True), learner=L))
            s2 = [dict(s[0], tainted=True)]
            self.assertIsNone(induce.induce(ep(L, "open firefox", s2), learner=L))
            self.assertIsNone(induce.induce(ep(L, "open firefox", s, meta={"verified": True, "taint": ["screen"]}), learner=L))
            self.assertIsNone(induce.submit(ep(L, "open firefox", s, tainted=True), learner=L))
            self.assertEqual(L.store.find(Kind.skill), [])

    def test_tainted_other_run_ignored(self):
        with temp_learner(register=induce) as L:
            a = ep(L, "open firefox", [st("open", target="firefox")])
            b = ep(L, "open evil", [st("open", target="evil")], tainted=True)
            self.assertEqual(induce.induce(a, [b], learner=L).body["runs"], 1)

    def test_needs_success_and_evidence(self):
        with temp_learner(register=induce) as L:
            s = [st("open", target="firefox")]
            self.assertIsNone(induce.induce(ep(L, "r", s, meta={}), learner=L))              # no evidence
            e = fake_episode(L, "r", "", s, "failed", meta=dict(OK))
            self.assertIsNone(induce.induce(e, learner=L))
            e = ep(L, "r", s, meta={}, feedback=[{"kind": "confirm_yes"}])
            self.assertIsNotNone(induce.induce(e, learner=L))
            e = ep(L, "r", s, feedback=[{"kind": "undo"}])
            self.assertIsNone(induce.induce(e, learner=L))
            e = ep(L, "r", s, skill_used="X")
            self.assertIsNone(induce.induce(e, learner=L))

    def test_secrets_refuse(self):
        with temp_learner(register=induce) as L:
            e = ep(L, "login", [{"do": "type", "args": {"len": 8}, "dropped": "password_field", "ok": True}])
            self.assertIsNone(induce.induce(e, learner=L))
            e = ep(L, "t", [st("type", text="sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123456789")])
            self.assertIsNone(induce.induce(e, learner=L))

    def test_no_brain_fallback_and_brain_naming(self):
        with temp_learner(register=induce) as L:
            e = ep(L, "open the terminal", [st("open", target="kitty")])
            d = induce.induce(e, learner=L)                     # FakeHost has no replies -> brain raises
            self.assertEqual(d.body["name"], "open-the-terminal")
            self.assertEqual(len(L.host.brain_calls), 1)
        with temp_learner(register=induce) as L:
            FakeBrain(['{"name": "Launch Terminal!", "description": "x"}']).install(L.host)
            e = ep(L, "open the terminal", [st("open", target="kitty")])
            self.assertEqual(induce.induce(e, learner=L).body["name"], "open-the-terminal")   # invalid name rejected
        with temp_learner(register=induce) as L:
            fb = FakeBrain(['{"name": "launch-terminal", "description": "Opens kitty."}']).install(L.host)
            e = ep(L, "open the terminal", [st("open", target="kitty")])
            d = induce.induce(e, learner=L)
            self.assertEqual(d.body["name"], "launch-terminal")
            self.assertIn("Opens kitty.", d.text)
            self.assertEqual(len(fb.calls), 1)
        with temp_learner(register=induce) as L:
            e = ep(L, "open the terminal", [st("open", target="kitty")])
            self.assertEqual(induce.induce(e, learner=L, use_brain=False).body["name"], "open-the-terminal")
            self.assertEqual(L.host.brain_calls, [])

    def test_services_postcondition_and_param_infer(self):
        with temp_learner(register=induce) as L:
            class V:
                def suggest_postcondition(self, steps, e): return {"kind": "window_title", "contains": "Firefox"}
            class P:
                def infer(self, req, steps, others):
                    steps[0]["args"]["target"] = "{browser}"
                    return {"steps": steps, "slots": {"browser": {"examples": ["firefox"], "ask": False}}}
            L.register_service("verify", V())
            L.register_service("param_infer", P())
            d = induce.induce(ep(L, "open firefox", [st("open", target="firefox")]), learner=L)
            self.assertEqual(d.body["postcondition_suggestion"]["contains"], "Firefox")
            self.assertEqual(d.body["steps"][0]["args"]["target"], "{browser}")
            self.assertIn("browser", d.body["slots"])

    def test_submit_lands_candidate_model_obs(self):
        with temp_learner(register=induce) as L:
            e = ep(L, "open firefox", [st("open", target="firefox")])
            v = induce.submit(e, learner=L)
            self.assertIn(v.op, (Op.ADD, Op.QUARANTINE))
            if v.op == Op.ADD:
                it = L.store.get(v.item_id)
                self.assertEqual((it.kind, it.source), (Kind.skill, "induced"))
                self.assertLessEqual(it.trust, Trust.MODEL_OBS)
                self.assertIn(it.status, (Status.candidate, Status.probation))
                self.assertNotEqual(it.status, Status.active)


if __name__ == "__main__":
    unittest.main()
