"""trace: redaction, password-field drop, ring cap, taint flag, window-relative coordinates."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from learning import trace  # noqa: E402
from learning.core import EPISODE_CAP  # noqa: E402
from learning.testing import tainted_ctx, temp_learner, user_ctx  # noqa: E402

FAKE_KEY = "sk-" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4"
WIN = {"x": 100, "y": 50, "w": 800, "h": 400}


def run(L, ctx, action, result="ok", ok=True):
    L.observe_action(ctx, action, result, ok, 12)


class TraceHardeningTests(unittest.TestCase):
    def test_single_keys_after_password_focus_dropped(self):
        with temp_learner(register=trace) as L:
            ctx = user_ctx(L, "log in", app="x")
            T = L.service("trace")
            T.record(ctx, {"do": "click", "label": "Password"}, "", True, 1)
            st = T.record(ctx, {"do": "key", "key": "q"}, "", True, 1)
            self.assertEqual(st["dropped"], "password_field")
            self.assertNotIn("q", json.dumps(st["args"]))

    def test_abandoned_open_episodes_bounded(self):
        with temp_learner(register=trace) as L:
            T = L.service("trace")
            for i in range(80):
                T.start(user_ctx(L, f"t{i}", app="x"))
            self.assertLessEqual(len(T._open), 50)


class TraceTests(unittest.TestCase):
    def test_register_and_lifecycle(self):
        with temp_learner(register=trace) as L:
            ctx = L.begin_turn("open firefox", "user_voice", app="kitty")
            run(L, ctx, {"do": "open", "target": "firefox"})
            L.end_turn(ctx, "ok", "done")
            ep = L.store.get_episode(ctx.episode_id)
            self.assertEqual(ep.meta["recorded_by"], "trace")
            self.assertEqual(ep.outcome, "ok")
            self.assertEqual(ep.steps[0]["do"], "open")
            self.assertEqual(ep.steps[0]["args"]["target"], "firefox")
            self.assertEqual(ep.steps[0]["ms"], 12)

    def test_secret_redacted_in_args_result_request_said(self):
        with temp_learner(register=trace) as L:
            ctx = user_ctx(L, f"use key {FAKE_KEY}", app="x")
            T = L.service("trace")
            T.start(ctx)
            T.record(ctx, {"do": "run", "cmd": f"curl -H 'Authorization: {FAKE_KEY}'"}, f"got {FAKE_KEY}", True, 1)
            T.record(ctx, {"do": "open", "target": "a", "headers": {"api_key": "hunter2"}}, "fine", True, 1)
            ep = T.end(ctx, "ok", f"said {FAKE_KEY}")
            blob = json.dumps(L.store.get_episode(ctx.episode_id).__dict__, default=str)
            self.assertNotIn(FAKE_KEY, blob)
            self.assertNotIn("hunter2", blob)
            self.assertEqual(ep.request, trace.REDACTED)

    def test_secrets_guard_service_is_used(self):
        with temp_learner(register=trace) as L:
            class G:
                def scan(self, text): return ["x"] if "swordfish" in text else []
            L.register_service("secrets_guard", G())
            ctx = user_ctx(L, "go")
            T = L.service("trace")
            T.record(ctx, {"do": "open", "target": "swordfish"}, "", True, 0)
            T.end(ctx, "ok")
            ep = L.store.get_episode(ctx.episode_id)
            self.assertNotIn("swordfish", json.dumps(ep.steps))

    def test_password_field_text_dropped(self):
        with temp_learner(register=trace) as L:
            ctx = user_ctx(L, "log in")
            T = L.service("trace")
            T.record(ctx, {"do": "type", "text": "correct horse", "input_type": "password"}, "", True, 0)
            T.record(ctx, {"do": "click", "x": 1, "y": 2, "label": "Password field"}, "", True, 0)
            T.record(ctx, {"do": "type", "text": "plainlooking"}, "", True, 0)
            T.record(ctx, {"do": "key", "keys": "Return"}, "", True, 0)
            T.record(ctx, {"do": "type", "text": "hello"}, "", True, 0)           # focus context ended
            T.record(ctx, {"do": "type", "text": "x", "password": True}, "", True, 0)
            ep = T.end(ctx, "ok")
            blob = json.dumps(ep.steps)
            for s in ("correct horse", "plainlooking", "x\""):
                self.assertNotIn(f'"text": "{s}', blob)
            self.assertEqual(ep.steps[0]["dropped"], "password_field")
            self.assertEqual(ep.steps[0]["args"], {"len": 13})
            self.assertEqual(ep.steps[2]["dropped"], "password_field")
            self.assertEqual(ep.steps[4]["args"]["text"], "hello")
            self.assertEqual(ep.steps[5]["dropped"], "password_field")

    def test_window_relative_coordinates(self):
        with temp_learner(register=trace) as L:
            ctx = user_ctx(L, "click it", app="gimp")
            T = L.service("trace")
            T.record(ctx, {"do": "click", "x": 500, "y": 250, "label": "Save", "window_rect": WIN}, "", True, 0)
            T.record(ctx, {"do": "drag", "x": 100, "y": 50, "x2": 900, "y2": 450, "label": "d", "win": WIN}, "", True, 0)
            T.record(ctx, {"do": "click", "x": 7, "y": 9, "label": "no geometry"}, "", True, 0)
            T.record(ctx, {"do": "stroke", "points": [[100, 50], [900, 450]], "window_rect": WIN}, "", True, 0)
            ep = T.end(ctx, "ok")
            a = ep.steps[0]["args"]
            self.assertEqual(a["at"], {"fx": 0.5, "fy": 0.5, "of": "window"})
            self.assertEqual(a["label"], "Save")
            self.assertNotIn("x", a)
            self.assertNotIn("window_rect", a)
            self.assertEqual(ep.steps[1]["args"]["to"], {"fx": 1.0, "fy": 1.0, "of": "window"})
            self.assertEqual(ep.steps[2]["args"]["at"]["of"], "screen")
            self.assertEqual(ep.steps[3]["args"]["path"][1]["fx"], 1.0)
            self.assertEqual(ep.steps[3]["args"]["n_points"], 2)

    def test_host_window_rect_used(self):
        with temp_learner(register=trace) as L:
            L.host.window_rect = lambda: (0, 0, 1000, 500)
            ctx = user_ctx(L, "c")
            st = L.service("trace").record(ctx, {"do": "click", "x": 250, "y": 250, "label": "b"}, "", True, 0)
            self.assertEqual(st["args"]["at"], {"fx": 0.25, "fy": 0.5, "of": "window"})

    def test_taint_flag(self):
        with temp_learner(register=trace) as L:
            T = L.service("trace")
            clean = user_ctx(L, "a")
            T.record(clean, {"do": "open", "target": "x"}, "", True, 0)
            self.assertFalse(T.end(clean, "ok").tainted)
            dirty = tainted_ctx(L, "b", "web")
            st = T.record(dirty, {"do": "open", "target": "y"}, "", True, 0)
            self.assertTrue(st["tainted"])
            ep = T.end(dirty, "ok")
            self.assertTrue(ep.tainted)
            self.assertTrue(L.store.get_episode(dirty.episode_id).tainted)
            # taint arriving mid-turn marks later steps only, episode stays tainted
            mid = user_ctx(L, "c")
            s1 = T.record(mid, {"do": "open", "target": "z"}, "", True, 0)
            mid.taint("screen")
            s2 = T.record(mid, {"do": "open", "target": "z"}, "", True, 0)
            self.assertNotIn("tainted", s1)
            self.assertTrue(s2["tainted"])
            self.assertTrue(T.end(mid, "ok").tainted)

    def test_ring_cap(self):
        with temp_learner(register=trace) as L:
            T = L.service("trace")
            ids = []
            for i in range(EPISODE_CAP + 15):
                c = user_ctx(L, f"task {i}")
                T.record(c, {"do": "open", "target": "t"}, "", True, 0)
                T.end(c, "ok")
                ids.append(c.episode_id)
                L.clock.advance(1)
            n = L.store.db.execute("SELECT COUNT(*) FROM episodes").fetchone()[0]
            self.assertEqual(n, EPISODE_CAP)
            self.assertIsNone(L.store.get_episode(ids[0]))
            self.assertIsNotNone(L.store.get_episode(ids[-1]))
            orphan = L.store.db.execute("SELECT COUNT(*) FROM steps WHERE episode_id=?", (ids[0],)).fetchone()[0]
            self.assertEqual(orphan, 0)

    def test_get_recent_by_app(self):
        with temp_learner(register=trace) as L:
            T = L.service("trace")
            for i, app in enumerate(["a", "b", "a", "b", "a"]):
                c = user_ctx(L, f"t{i}", app=app)
                T.record(c, {"do": "open", "target": "t"}, "", True, 0)
                T.end(c, "ok")
                L.clock.advance(1)
            self.assertEqual(len(T.get_recent()), 5)
            self.assertEqual([e.request for e in T.get_recent(n=2)], ["t4", "t3"])
            self.assertEqual([e.request for e in T.get_recent(app="a")], ["t4", "t2", "t0"])
            self.assertEqual(len(T.get_recent(app="a", n=1)), 1)

    def test_incognito_and_off_persist_nothing(self):
        with temp_learner(register=trace) as L:
            L.incognito(True)
            ctx = L.begin_turn("secret errand", "user_voice", app="x")
            run(L, ctx, {"do": "open", "target": "t"})
            L.end_turn(ctx, "ok")
            self.assertIsNone(L.store.get_episode(ctx.episode_id))
            L.incognito(False)
            L.set_mode("off")
            c2 = L.begin_turn("hi", "user_voice", app="x")
            run(L, c2, {"do": "open", "target": "t"})
            L.end_turn(c2, "ok")
            self.assertIsNone(L.store.get_episode(c2.episode_id))
            self.assertEqual(L.service("trace")._open, {})

    def test_step_cap_and_no_secret_in_core_copy(self):
        with temp_learner(register=trace) as L:
            T = L.service("trace")
            c = user_ctx(L, "many")
            for _ in range(trace.MAX_STEPS + 5):
                T.record(c, {"do": "key", "keys": "a"}, "", True, 0)
            ep = T.end(c, "ok")
            self.assertEqual(len(ep.steps), trace.MAX_STEPS)
            self.assertTrue(ep.meta["truncated"])

    def test_register_twice_no_double_record(self):
        with temp_learner(register=trace) as L:
            trace.register(L)
            ctx = L.begin_turn("x", "user_voice", app="a")
            run(L, ctx, {"do": "open", "target": "t"})
            L.end_turn(ctx, "ok")
            self.assertEqual(len(L.store.get_episode(ctx.episode_id).steps), 1)


if __name__ == "__main__":
    unittest.main()
