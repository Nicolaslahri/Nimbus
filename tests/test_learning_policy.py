import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import itertools
import unittest

from learning import policy
from learning.core import Draft, Kind, Op, Origin
from learning.testing import model_ctx, skill_draft, temp_learner, user_ctx


def mk(L, app="", incog=False):
    return user_ctx(L, "x", Origin.user_voice, app=app, incognito=incog)


class Matrix(unittest.TestCase):
    def test_full_matrix(self):
        with temp_learner(register=policy) as L:
            P = L.service("policy")
            for mode, op, incog, dis in itertools.product(policy.MODES, policy.OPS, (False, True), (False, True)):
                L.set_mode(mode)
                P.set_app_disabled("gimp", dis)
                ctx = mk(L, "gimp", incog)
                if mode == "off" or dis:
                    exp = False
                elif op == "read":
                    exp = True
                elif incog:
                    exp = False
                elif mode == "observe":
                    exp = op == "trace"
                else:
                    exp = True
                self.assertEqual(policy.allow(mode, ctx, op), exp, (mode, op, incog, dis))
                self.assertEqual(policy.allow(None, ctx, op), exp, ("None", mode, op, incog, dis))

    def test_global_incognito_switch(self):
        with temp_learner(register=policy) as L:
            c = mk(L)
            self.assertTrue(policy.allow(None, c, "write"))
            policy.incognito(on=True)
            self.assertFalse(policy.allow(None, c, "write"))
            self.assertTrue(policy.allow(None, c, "read"))
            self.assertTrue(L.incognito())                 # same key core reads
            policy.incognito(on=False)
            self.assertTrue(policy.allow(None, c, "write"))

    def test_bad_inputs_fail_closed(self):
        with temp_learner(register=policy) as L:
            c = mk(L)
            self.assertFalse(policy.allow("on", c, "delete"))
            self.assertFalse(policy.allow("bogus", c, "read"))
            L.store.kv_set("mode", "garbage")
            self.assertEqual(policy.get_mode(), "off")
            self.assertFalse(policy.allow(None, c, "read"))
            with self.assertRaises(ValueError):
                policy.set_mode("sure")


class Switches(unittest.TestCase):
    def test_persist_across_reopen_and_case(self):
        with temp_learner(register=policy) as L:
            policy.set_mode("ask")
            policy.set_app_disabled("  Firefox ")
            self.assertEqual(L.service("policy").disabled_apps(), ["firefox"])
            self.assertTrue(L.service("policy").app_disabled("FIREFOX"))
            self.assertEqual(L.store.kv_get("mode"), "ask")
            self.assertFalse(L.service("policy").app_disabled(""))
            policy.set_app_disabled("firefox", False)
            self.assertEqual(L.service("policy").disabled_apps(), [])
            with self.assertRaises(ValueError):
                policy.set_app_disabled("  ")

    def test_needs_card_only_in_ask(self):
        with temp_learner(register=policy) as L:
            P = L.service("policy")
            for m in policy.MODES:
                policy.set_mode(m)
                self.assertEqual(P.needs_card(), m == "ask")


class Thresholds(unittest.TestCase):
    def test_defaults_override_validate(self):
        with temp_learner(register=policy) as L:
            P = L.service("policy")
            self.assertEqual(policy.thresholds(), policy.DEFAULTS)
            self.assertEqual(P.set_threshold("promote_active_uses", "5"), 5)
            self.assertEqual(P.threshold("promote_active_uses"), 5)
            for bad in (0, -1, 10 ** 9, "x", float("nan"), True):
                with self.assertRaises(ValueError):
                    P.set_threshold("promote_active_uses", bad)
            with self.assertRaises(ValueError):
                P.set_threshold("nope", 1)
            with self.assertRaises(KeyError):
                P.threshold("nope")
            L.store.kv_set(policy.K_THRESH, {"idle_seconds": "junk", "snapshots_kept": 3, "zzz": 1})
            t = P.thresholds()
            self.assertEqual(t["idle_seconds"], policy.DEFAULTS["idle_seconds"])   # corrupt override ignored
            self.assertEqual(t["snapshots_kept"], 3)
            self.assertNotIn("zzz", t)
            P.reset_threshold()
            self.assertEqual(policy.thresholds(), policy.DEFAULTS)


class WithCore(unittest.TestCase):
    def test_propose_modes_and_apps(self):
        with temp_learner(register=policy) as L:
            d = skill_draft("open notes")
            self.assertEqual(L.propose(user_ctx(L, "when I say open notes open notes"), d).op, Op.ADD)
            L.service("policy").set_app_disabled("gimp")
            v = L.propose(user_ctx(L, "teach", app="gimp"), skill_draft("fade layer"))
            self.assertEqual(v.op, Op.REJECT)
            # scope targeting a disabled app is rejected even from another foreground app
            v = L.propose(user_ctx(L, "teach", app="firefox"), skill_draft("fade layer", scope="app:gimp"))
            self.assertEqual(v.op, Op.REJECT)
            self.assertEqual(L.propose(user_ctx(L, "teach", app="firefox"), skill_draft("go home")).op, Op.ADD)

    def test_ask_mode_surfaces_card(self):
        with temp_learner(register=policy) as L:
            policy.set_mode("ask")
            L.host.confirm_answer = False
            v = L.propose(user_ctx(L, "teach"), skill_draft("hello there"))
            self.assertEqual(len(L.host.confirms), 1)          # card shown before any write
            self.assertNotEqual(v.op, Op.ADD)
            self.assertEqual(L.store.find(Kind.skill), [])
            L.host.confirm_answer = True
            self.assertEqual(L.propose(user_ctx(L, "teach"), skill_draft("hello there")).op, Op.ADD)

    def test_observe_keeps_only_model_candidates(self):
        with temp_learner(register=policy) as L:
            policy.set_mode("observe")
            self.assertEqual(L.propose(user_ctx(L, "teach"), skill_draft("abc def")).op, Op.REJECT)
            self.assertTrue(L.service("policy").allow(model_ctx(L), Draft(Kind.lesson, "t")) is True)

    def test_off_and_incognito_reject(self):
        with temp_learner(register=policy) as L:
            policy.set_mode("off")
            self.assertEqual(L.propose(user_ctx(L, "t"), skill_draft("abc def")).op, Op.REJECT)
            policy.set_mode("on")
            policy.incognito(on=True)
            self.assertEqual(L.propose(user_ctx(L, "t"), skill_draft("abc def")).op, Op.REJECT)

    def test_service_form_reasons(self):
        with temp_learner(register=policy) as L:
            P = L.service("policy")
            d = Draft(Kind.fact, "tea")
            self.assertIs(P.allow(mk(L), d), True)
            policy.set_mode("off")
            self.assertIsInstance(P.allow(mk(L), d), str)


class FailClosed(unittest.TestCase):
    def test_unreadable_store_blocks_everything(self):
        with temp_learner(register=policy) as L:
            pol = L.service("policy")

            def boom(*a, **k):
                raise RuntimeError("db gone")
            L.store.kv_get = boom
            self.assertEqual(pol.get_mode(), "off")
            self.assertTrue(pol.incognito())
            self.assertTrue(pol.app_disabled("anything"))
            self.assertFalse(pol.allow(None, None, "read"))


if __name__ == "__main__":
    unittest.main()
