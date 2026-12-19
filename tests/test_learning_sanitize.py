"""sanitize: caps, action vocabulary, slot injection, URL schemes, path traversal, and the core integration."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from learning import sanitize as S  # noqa: E402
from learning.core import Draft, Kind, Op, Origin, Status  # noqa: E402
from learning.testing import skill_draft, temp_learner, tainted_ctx, user_ctx  # noqa: E402


def step(do, **args):
    return {"do": do, "args": args}


class Helpers(unittest.TestCase):
    def test_strip_control(self):
        self.assertEqual(S.strip_control("a\x00b\x1b[31mc\x7f"), "ab[31mc")
        self.assertEqual(S.strip_control("a\nb\tc"), "a b c")
        self.assertEqual(S.strip_control("ig​nore ‮evil"), "ignore evil")
        self.assertEqual(S.strip_control(None), "")

    def test_clamp(self):
        self.assertEqual(S.clamp("  a   b \n c ", 50), "a b c")
        self.assertEqual(len(S.clamp("x" * 1000, 400)), 400)
        self.assertEqual(S.clamp("abc", 0), "")


class Params(unittest.TestCase):
    def ok(self, v, t):
        return S.validate_param("p", v, t)

    def test_name(self):
        self.assertTrue(self.ok("Mom", "name"))
        self.assertTrue(self.ok("my project 2", "name"))
        for bad in ("; rm -rf /", "a && b", "x|y", "$(id)", "`id`", "a\nb", "-rf", "", "x" * 81, "a'b", "a>b"):
            self.assertFalse(self.ok(bad, "name"), bad)
        self.assertFalse(self.ok(5, "name"))

    def test_url(self):
        for good in ("https://example.com/a?b=1", "http://example.com", "youtube.com/results?q=x", "localhost:8080/x"):
            self.assertTrue(self.ok(good, "url"), good)
        for bad in ("javascript:alert(1)", "JaVaScRiPt:alert(1)", "data:text/html,<b>", "file:///etc/passwd",
                    "ftp://x.com", "vbscript:x", "https://user:pw@evil.com", "http://exa mple.com", "https://x.com/\x00",
                    "http:///nohost", "", "https://x.com/<script>", "mailto:a@b.c"):
            self.assertFalse(self.ok(bad, "url"), bad)

    def test_number(self):
        for good in (3, 2.5, "12", "-4", "0.5"):
            self.assertTrue(self.ok(good, "number"), good)
        for bad in (True, "1; ls", "abc", "", float("nan"), float("inf"), "1e999", None):
            self.assertFalse(self.ok(bad, "number"), bad)

    def test_path(self):
        for good in ("~/Pictures/a.png", "/home/me/file name.txt", "docs/x"):
            self.assertTrue(self.ok(good, "path"), good)
        for bad in ("../etc/passwd", "a/../../b", "..\\win", "%2e%2e/x", "/a/%2E%2e/b", "a;b", "a|b", "$(x)", "-rf",
                    "a\x00b", "file:///etc/passwd", ""):
            self.assertFalse(self.ok(bad, "path"), bad)
        self.assertTrue(self.ok("a/..b/c", "path"))  # '..b' is a legal name

    def test_text(self):
        self.assertTrue(self.ok("Hello; world $5 'quoted'", "text"))
        self.assertFalse(self.ok("a\x00b", "text"))
        self.assertFalse(self.ok("a\x1b[2J", "text"))
        self.assertFalse(self.ok("hid‮den", "text"))
        self.assertFalse(self.ok("x" * 401, "text"))

    def test_unknown_type_and_bad_name(self):
        self.assertFalse(S.validate_param("p", "x", "weird"))
        self.assertFalse(S.validate_param("Bad Name", "x", "name"))
        self.assertFalse(S.validate_param("p;rm", "x", "name"))

    def test_extra_types(self):
        self.assertTrue(self.ok("lo-fi beats", "urlpart"))
        self.assertFalse(self.ok("x&redirect=evil", "urlpart"))
        self.assertFalse(self.ok("https://evil.com", "urlpart"))
        self.assertTrue(self.ok("ctrl+shift+t", "keys"))
        self.assertFalse(self.ok("ctrl; ls", "keys"))
        self.assertTrue(self.ok("firefox", "target"))
        self.assertFalse(self.ok("javascript:alert(1)", "target"))
        self.assertFalse(self.ok("../../x", "target"))


class Steps(unittest.TestCase):
    def test_ok(self):
        self.assertEqual(S.validate_steps([step("open", target="firefox"), step("key", keys="ctrl+l")]), [])
        self.assertEqual(S.validate_steps([{"do": "click", "x": 10, "y": 20, "label": "Save"}]), [])

    def test_unknown_verb(self):
        e = S.validate_steps([step("rm_rf_everything")])
        self.assertTrue(e and "unknown action" in e[0])
        self.assertTrue(S.validate_steps([{"do": "learn", "args": {}}]))  # replay may not write memory
        self.assertTrue(S.validate_steps([step("remember", text="x")]))

    def test_vocab_param(self):
        self.assertEqual(S.validate_steps([step("zap")], vocab={"zap"}), [])
        self.assertTrue(S.validate_steps([step("open", target="x")], vocab={"zap"}))

    def test_step_shape(self):
        self.assertTrue(S.validate_steps([]))
        self.assertTrue(S.validate_steps("open firefox"))
        self.assertTrue(S.validate_steps(["open"]))
        self.assertTrue(S.validate_steps([{"args": {}}]))
        self.assertTrue(S.validate_steps([{"do": "open", "call": "x"}]))
        self.assertTrue(S.validate_steps([{"do": "open", "args": "x"}]))
        self.assertTrue(S.validate_steps([{"do": "open", "args": {}, "Evil Key": 1}]))
        self.assertTrue(S.validate_steps([{"do": "{verb}", "args": {}}]))

    def test_step_cap(self):
        twelve = [step("key", keys="a")] * 12
        self.assertEqual(S.validate_steps(twelve), [])
        e = S.validate_steps(twelve + [step("key", keys="b")])
        self.assertTrue(e and "too many steps" in e[0])

    def test_cap_after_expansion(self):
        lib = {"a": [step("key", keys="a")] * 8, "b": [{"call": "a"}, step("key", keys="b")] * 1}
        steps = [{"call": "a"}, {"call": "b"}]
        self.assertTrue(any("too many" in x for x in S.validate_steps(steps, resolver=lib.get)))
        self.assertEqual(S.validate_steps([{"call": "a"}], resolver=lib.get), [])
        self.assertTrue(any("unknown skill" in x for x in S.validate_steps([{"call": "zzz"}], resolver=lib.get)))

    def test_call_cycle_and_depth(self):
        lib = {"a": [{"call": "b"}], "b": [{"call": "a"}]}
        self.assertTrue(any("itself" in x for x in S.validate_steps([{"call": "a"}], resolver=lib.get)))
        deep = {"a": [{"call": "b"}], "b": [{"call": "c"}], "c": [{"call": "d"}], "d": [{"call": "e"}],
                "e": [step("key", keys="x")]}
        self.assertTrue(any("deep" in x for x in S.validate_steps([{"call": "a"}], resolver=deep.get)))

    def test_literal_url_scheme(self):
        self.assertTrue(S.validate_steps([step("web_go", url="javascript:alert(1)")]))
        self.assertTrue(S.validate_steps([step("web_go", url="file:///etc/passwd")]))
        self.assertTrue(S.validate_steps([step("open", target="data:text/html,x")]))
        self.assertEqual(S.validate_steps([step("web_go", url="youtube.com/results?search_query=lofi", new_tab=True)]), [])
        self.assertEqual(S.validate_steps([step("open", target="downloads")]), [])

    def test_literal_path_traversal(self):
        self.assertTrue(S.validate_steps([step("open", file="../../etc/passwd")]))
        self.assertTrue(S.validate_steps([step("open", target="../../etc/passwd")]))

    def test_control_chars_in_args(self):
        self.assertTrue(S.validate_steps([step("type", text="a\x00b")]))
        self.assertTrue(S.validate_steps([step("type", text="hi‮evil")]))

    def test_nesting_and_types(self):
        deep = {"a": {"b": {"c": {"d": {"e": {"f": {"g": 1}}}}}}}
        self.assertTrue(S.validate_steps([{"do": "open", "args": deep}]))
        self.assertTrue(S.validate_steps([step("open", target=object())]))

    def test_rev(self):
        self.assertEqual(S.validate_steps([{"do": "volume", "args": {"change": 5}, "rev": step("volume", change=-5)}]), [])
        self.assertTrue(S.validate_steps([{"do": "volume", "args": {}, "rev": step("nuke")}]))


class SlotInjection(unittest.TestCase):
    def test_slot_in_shell_command_refused(self):
        e = S.validate_steps([step("run", cmd="ls {dir}")])
        self.assertTrue(e and "not allowed" in e[0])
        self.assertTrue(S.validate_steps([step("open", cmd="x {a}")]))

    def test_slot_types_by_position(self):
        t = S.slot_types([step("web_go", url="youtube.com/results?search_query={q}"), step("open", target="{app}"),
                          step("click", x="{x}", y="{y}"), step("open", file="{f}"), step("type", text="Hi {who}"),
                          step("key", keys="{k}"), step("discord", to="{person}", text="{msg}")])
        self.assertEqual(t, {"q": "urlpart", "app": "target", "x": "number", "y": "number", "f": "path",
                             "who": "text", "k": "keys", "person": "name", "msg": "text"})

    def test_slot_cannot_start_a_url(self):
        self.assertTrue(S.validate_steps([step("web_go", url="{host}/path")]))
        self.assertEqual(S.validate_steps([step("web_go", url="{u}")]), [])  # whole value: validated as a url

    def test_number_slot_cannot_be_embedded(self):
        self.assertTrue(S.validate_steps([step("click", x="{x}0; ls", y=1)]))

    def test_malformed_slot(self):
        self.assertTrue(S.validate_steps([step("type", text="a {b")]))
        self.assertTrue(S.validate_steps([step("type", text="{A}")]))  # uppercase is not a slot: stray brace

    def test_replay_values_blocked(self):
        steps = [step("open", target="{app}"), step("web_go", url="duckduckgo.com/?q={q}"), step("click", x="{x}", y=5),
                 step("open", file="{f}")]
        good = {"app": "firefox", "q": "lofi beats", "x": "40", "f": "~/Pictures/a.png"}
        self.assertEqual(S.check_params(steps, good), [])
        for key, val in (("app", "firefox; rm -rf ~"), ("app", "javascript:alert(1)"), ("q", "a&redirect=https://evil"),
                         ("q", "https://evil.com"), ("x", "5; reboot"), ("f", "../../.ssh/id_rsa"),
                         ("f", "a|b"), ("app", "$(curl evil)"), ("app", "`id`"), ("q", "x\x00y")):
            bad = dict(good, **{key: val})
            self.assertTrue(S.check_params(steps, bad), f"{key}={val!r}")

    def test_unslotted_param_still_checked_as_text(self):
        self.assertTrue(S.check_params([step("open", target="x")], {"extra": "a\x00b"}))
        self.assertEqual(S.check_params([step("open", target="x")], {"extra": "fine"}), [])

    def test_stricter_type_wins_when_reused(self):
        t = S.slot_types([step("type", text="{v}"), step("click", x="{v}", y=1)])
        self.assertEqual(t["v"], "number")


class Drafts(unittest.TestCase):
    def draft(self, **kw):
        base = dict(kind=Kind.skill, text="open firefox", trigger="open browser",
                    body={"steps": [step("open", target="firefox")]}, scope="global", source="test")
        base.update(kw)
        return Draft(**base)

    def test_ok_returns_none(self):
        self.assertIsNone(S.validate(self.draft()))

    def test_text_cap(self):
        self.assertIsNone(S.validate(self.draft(text="x" * 400)))
        v = S.validate(self.draft(text="x" * 401))
        self.assertEqual(v.op, Op.REJECT)
        self.assertIn("text too long", v.reason)

    def test_trigger_cap(self):
        self.assertIsNone(S.validate(self.draft(trigger="y" * 120)))
        self.assertIn("trigger too long", S.validate(self.draft(trigger="y" * 121)).reason)
        self.assertIn("trigger too long", S.validate(self.draft(trigger=["ok", "y" * 121])).reason)
        self.assertIn("too many triggers", S.validate(self.draft(trigger=[f"t{i}" for i in range(13)])).reason)

    def test_step_cap(self):
        s12 = [step("key", keys="a")] * 12
        self.assertIsNone(S.validate(self.draft(body={"steps": s12})))
        self.assertIn("too many steps", S.validate(self.draft(body={"steps": s12 + [step("key", keys="b")]})).reason)

    def test_body_cap(self):
        ok = {"steps": [step("open", target="firefox")], "note": "n" * 7000}
        self.assertIsNone(S.validate(self.draft(body=ok)))
        big = {"steps": [step("open", target="firefox")], "note": "n" * 9000}
        self.assertIn("body too big", S.validate(self.draft(body=big)).reason)
        multibyte = {"note": "é" * 5000}  # 5000 chars but 10000 bytes
        self.assertIn("body too big", S.validate(self.draft(body=multibyte, kind=Kind.fact)).reason)

    def test_body_not_json(self):
        self.assertIn("plain JSON", S.validate(self.draft(body={"steps": [], "x": object()}, kind=Kind.fact)).reason)
        self.assertIn("plain JSON", S.validate(self.draft(body={"x": float("nan")}, kind=Kind.fact)).reason)

    def test_unknown_verb_rejected(self):
        v = S.validate(self.draft(body={"steps": [step("format_disk")]}))
        self.assertEqual(v.op, Op.REJECT)
        self.assertIn("unknown action", v.reason)

    def test_slot_injection_rejected(self):
        d = self.draft(trigger="list {dir}", body={"steps": [step("run", cmd="ls {dir}")]})
        self.assertIn("not allowed", S.validate(d).reason)

    def test_undeclared_slot(self):
        d = self.draft(trigger="open browser", body={"steps": [step("open", target="{app}")]})
        self.assertIn("not in the trigger", S.validate(d).reason)
        self.assertIsNone(S.validate(self.draft(trigger="open {app}", body={"steps": [step("open", target="{app}")]})))
        self.assertIsNone(S.validate(self.draft(body={"steps": [step("open", target="{app}")], "params": {"app": "name"}})))

    def test_not_a_draft(self):
        self.assertEqual(S.validate("hello").op, Op.REJECT)
        self.assertEqual(S.validate(None).op, Op.REJECT)

    def test_empty_text(self):
        self.assertIn("empty", S.validate(self.draft(text="  \n ")).reason)

    def test_two_arg_form_cleans_and_raises(self):
        c = user_ctx_stub()
        dirty = self.draft(text="open\x00 fire‮fox\n now", trigger=["open\tbrowser"],
                           body={"steps": [{"do": "open", "args": {"target": "firefox"}, "ok": True, "ms": 12, "result": "x"}]})
        out = S.validate(c, dirty)
        self.assertEqual(out.text, "open firefox now")
        self.assertEqual(out.trigger, ["open browser"])
        self.assertNotIn("ok", out.body["steps"][0])
        self.assertNotIn("result", out.body["steps"][0])
        self.assertIsNone(S.validate(c, self.draft()))
        with self.assertRaises(ValueError):
            S.validate(c, self.draft(text="x" * 500))

    def test_label_kept_on_steps(self):
        out = S.validate(None, self.draft(body={"steps": [{"do": "click", "x": 1, "y": 2, "label": "Save"}]}))
        self.assertIsNone(out)


def user_ctx_stub():
    return object()


class WithCore(unittest.TestCase):
    def test_register_and_propose(self):
        with temp_learner(register=S) as L:
            self.assertTrue(L.has_service("sanitize"))
            ctx = user_ctx(L, "remember this", Origin.user_voice)
            good = L.propose(ctx, skill_draft("open my browser"))
            self.assertNotEqual(good.op, Op.REJECT, good)
            bad = L.propose(ctx, skill_draft("do bad", steps=[{"do": "format_disk", "args": {}}]))
            self.assertEqual(bad.op, Op.REJECT)
            self.assertIn("invalid", bad.reason)
            long = L.propose(ctx, skill_draft("long one", text="x" * 450))
            self.assertEqual(long.op, Op.REJECT)

    def test_core_rejects_slot_injection_end_to_end(self):
        with temp_learner(register=S) as L:
            ctx = user_ctx(L, "teach", Origin.user_voice)
            d = skill_draft("list {dir}", steps=[{"do": "run", "args": {"cmd": "ls {dir}"}}])
            v = L.propose(ctx, d)
            self.assertEqual(v.op, Op.REJECT)
            self.assertIn("not allowed", v.reason)

    def test_tainted_context_cannot_bypass(self):
        with temp_learner(register=S) as L:
            v = L.propose(tainted_ctx(L, "x"), skill_draft("evil", steps=[{"do": "web_go", "args": {"url": "javascript:alert(1)"}}]))
            self.assertEqual(v.op, Op.REJECT)

    def test_register_idempotent(self):
        with temp_learner() as L:
            S.register(L)
            S.register(L)
            self.assertIs(L.service("sanitize"), S)


class FailClosed(unittest.TestCase):
    def test_huge_int_is_rejected_not_crashed(self):
        d = skill_draft("scroll", steps=[{"do": "scroll", "dy": 10 ** 400}])
        self.assertIsNotNone(S.validate(d))
        with self.assertRaises(ValueError):
            S.validate(None, d)
        self.assertFalse(S.validate_param("n", 10 ** 400, "number"))

    def test_script_schemes_are_not_urls(self):
        for u in ("javascript:1", "data:text/html,x", "file:///etc/passwd", " JavaScript:alert"):
            self.assertFalse(S.validate_param("u", u, "url"), u)


if __name__ == "__main__":
    unittest.main()
