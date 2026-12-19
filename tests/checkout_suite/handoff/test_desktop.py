"""Desktop: accessibility tree -> FormGraph, password signal only from is-password, wallet-only fills."""
import os
import re
import unittest

from tests.checkout_suite.handoff import support as S
from tests.checkout_suite.handoff.support import FakeClock

from checkout import desktop
from checkout.desktop import (DesktopObservation, build_form_graph, discover_backends, discover_repo_hooks,
                              observe_desktop, plan_desktop_fill)
from checkout.handoff import detect_handoffs
from checkout.types import HandoffKind as K
from checkout.wallet_bridge import FillRole, StubItem, StubWallet

HERE = os.path.dirname(__file__)


def tree_login(pw_flag=True, role_pw="edit"):
    return {"role": "window", "name": "Sign in - Acme", "children": [
        {"role": "text", "name": "Welcome back"},
        {"role": "edit", "name": "Email", "automation_id": "txtEmail", "value": "someone@example.com",
         "showing": True, "enabled": True, "box": [10, 10, 200, 30]},
        {"role": "text", "name": "Secret word"},
        {"role": role_pw, "name": "Secret word", "automation_id": "txtPw", "is_password": pw_flag,
         "value": "hunter2hunter2", "showing": True, "enabled": True},
        {"role": "check box", "name": "Remember me", "checked": True},
        {"role": "button", "name": "Sign in", "showing": True},
    ]}


class BuildGraphTests(unittest.TestCase):
    def test_roles_map_to_nodes(self):
        g = build_form_graph(tree_login(), app="Acme.exe", title="Sign in - Acme", platform="uia")
        self.assertEqual(g.source, "a11y")
        self.assertEqual(g.url_origin, "app:acme")
        fields = [n for n in g.nodes if n.kind == "field"]
        self.assertEqual([n.label for n in fields], ["Email", "Secret word"])
        self.assertEqual([n.kind for n in g.nodes if n.kind in ("button", "choice")], ["choice", "button"])
        self.assertTrue(all(n.frame_origin == "app:acme" for n in g.nodes))
        self.assertTrue(all(n.autocomplete == () for n in fields))  # no autocomplete in native apps

    def test_password_signal_only_from_is_password(self):
        g = build_form_graph(tree_login(pw_flag=True), app="acme", platform="uia")
        pw = [n for n in g.nodes if n.kind == "field" and n.input_type == "password"]
        self.assertEqual(len(pw), 1)
        self.assertEqual(pw[0].ident, "txtPw")
        # a field NAMED password but without the a11y state is not a password field
        t = tree_login(pw_flag=False)
        t["children"][3]["name"] = "Password"
        g2 = build_form_graph(t, app="acme", platform="uia")
        self.assertEqual([n for n in g2.nodes if n.input_type == "password"], [])

    def test_atspi_password_text_role_is_the_a11y_state(self):
        t = {"role": "frame", "name": "w", "children": [{"role": "password text", "name": "pin", "editable": True}]}
        g = build_form_graph(t, app="x", platform="atspi")
        self.assertEqual([n.input_type for n in g.nodes], ["password"])

    def test_reader_without_signal_never_marks_passwords(self):
        g = build_form_graph(tree_login(pw_flag=True), app="acme", platform="atspi", password_signal=False)
        self.assertTrue(all(n.input_type != "password" for n in g.nodes))
        self.assertTrue(all(n.attr("pw_signal") == "none" for n in g.nodes if n.kind == "field"))

    def test_values_never_in_graph(self):
        g = build_form_graph(tree_login(), app="acme", platform="uia")
        blob = repr(g)
        self.assertNotIn("someone@example.com", blob)
        self.assertNotIn("hunter2", blob)
        em, pw = [n for n in g.nodes if n.kind == "field"]
        self.assertTrue(em.has_value)
        self.assertEqual(em.value_len, len("someone@example.com"))
        self.assertTrue(pw.has_value)
        self.assertEqual(pw.value_len, 0)  # not even the length of a password

    def test_atspi_text_role_is_a_field_only_when_editable(self):
        t = {"role": "frame", "children": [{"role": "text", "name": "Street", "editable": True},
                                           {"role": "text", "name": "Static words", "editable": False}]}
        g = build_form_graph(t, app="x", platform="atspi")
        self.assertEqual([(n.kind, n.label or n.text) for n in g.nodes], [("field", "Street"), ("text", "Static words")])

    def test_uia_text_is_static_text(self):
        g = build_form_graph({"role": "Window", "children": [{"role": "Text", "name": "Shipping address"}]},
                             app="x", platform="uia")
        self.assertEqual([(n.kind, n.text) for n in g.nodes], [("text", "Shipping address")])

    def test_nearby_label_for_unnamed_edit(self):
        t = {"role": "window", "children": [{"role": "Text", "name": "Mobile number"}, {"role": "Edit", "name": ""}]}
        g = build_form_graph(t, app="x", platform="uia")
        self.assertEqual(g.nodes[-1].nearby, "Mobile number")

    def test_labelled_by_and_combo_options(self):
        t = {"role": "window", "children": [
            {"role": "edit", "name": "", "labelled_by": "Card number"},
            {"role": "combo box", "name": "State", "children": [{"role": "list item", "name": "Delhi"},
                                                                  {"role": "list item", "name": "Goa"}]}]}
        g = build_form_graph(t, app="x", platform="atspi")
        self.assertEqual(g.nodes[0].label, "Card number")
        self.assertEqual(g.nodes[1].options, ("Delhi", "Goa"))
        self.assertEqual(g.nodes[1].tag, "select")

    def test_hidden_and_disabled_flags(self):
        t = {"role": "window", "children": [{"role": "edit", "name": "a", "offscreen": True},
                                            {"role": "edit", "name": "b", "enabled": False},
                                            {"role": "edit", "name": "c", "read_only": True}]}
        a, b, c = build_form_graph(t, app="x", platform="uia").nodes
        self.assertFalse(a.visible)
        self.assertTrue(b.disabled)
        self.assertTrue(c.readonly)

    def test_bounded(self):
        kids = [{"role": "button", "name": f"b{i}"} for i in range(2000)]
        g = build_form_graph({"role": "window", "children": kids}, app="x", platform="uia")
        self.assertLessEqual(len(g.nodes), desktop.MAX_NODES)
        deep = cur = {"role": "pane", "children": []}
        for _ in range(500):
            nxt = {"role": "pane", "children": []}
            cur["children"].append(nxt)
            cur = nxt
        cur["children"].append({"role": "edit", "name": "too deep"})
        self.assertEqual(build_form_graph(deep, app="x", platform="uia").nodes, ())

    def test_empty_tree(self):
        self.assertEqual(build_form_graph(None, app="x").nodes, ())

    def test_stable_nids(self):
        a = build_form_graph(tree_login(), app="acme", platform="uia")
        b = build_form_graph(tree_login(), app="acme", platform="uia")
        self.assertEqual([n.nid for n in a.nodes], [n.nid for n in b.nodes])
        self.assertEqual(len({n.nid for n in a.nodes}), len(a.nodes))


class HandoffOnDesktopTests(unittest.TestCase):
    def test_otp_and_qr_in_native_app(self):
        t = {"role": "window", "name": "Pay", "children": [
            {"role": "Text", "name": "Enter the OTP sent to your phone"}, {"role": "Edit", "name": "OTP"},
            {"role": "Image", "name": "UPI QR code"}, {"role": "Text", "name": "Scan to pay INR 200.00 with UPI"}]}
        g = build_form_graph(t, app="shopapp", platform="uia")
        found = {s.kind for s in detect_handoffs(g)}
        self.assertIn(K.OTP, found)
        self.assertIn(K.UPI_QR, found)


class DesktopFillTests(unittest.TestCase):
    def setUp(self):
        items = [StubItem("login:acme", "acme", {FillRole.USERNAME: "CANARY-user-9f", FillRole.PASSWORD: "CANARY-pw-9f"},
                          bound_hosts=("app:acme",)),
                 StubItem("login:web", "web", {FillRole.PASSWORD: "CANARY-pw-web"}, bound_hosts=("acme.com",))]
        self.w = StubWallet(items, clock=FakeClock())
        self.g = build_form_graph(tree_login(), app="Acme.exe", platform="uia")
        self.email, self.pw = [n for n in self.g.nodes if n.kind == "field"]

    def test_fill_plan_obtains_ticket_not_value(self):
        p = plan_desktop_fill(self.w, "login:acme", "auth.password", self.pw, self.g, platform="uia")
        self.assertTrue(p.ok, p.reason)
        self.assertEqual(p.method, "uia_value_pattern")
        self.assertNotIn("CANARY", repr(p))
        p2 = plan_desktop_fill(self.w, "login:acme", "username", self.email, self.g, platform="atspi")
        self.assertEqual(p2.method, "atspi_editable_text")

    def test_password_role_needs_a11y_password_field(self):
        p = plan_desktop_fill(self.w, "login:acme", "password", self.email, self.g)
        self.assertEqual((p.ok, p.reason), (False, "password_signal_missing"))
        p = plan_desktop_fill(self.w, "login:acme", "username", self.pw, self.g)
        self.assertEqual((p.ok, p.reason), (False, "password_field_for_non_password_role"))

    def test_hidden_disabled_and_cvv_refused(self):
        import dataclasses
        for n, reason in ((dataclasses.replace(self.email, visible=False), "hidden_field"),
                          (dataclasses.replace(self.email, disabled=True), "field_not_writable"),
                          (dataclasses.replace(self.email, readonly=True), "field_not_writable")):
            self.assertEqual(plan_desktop_fill(self.w, "login:acme", "username", n, self.g).reason, reason)
        self.assertEqual(plan_desktop_fill(self.w, "login:acme", "cc-csc", self.email, self.g).reason,
                         "cvv_secure_input_only")

    def test_web_bound_item_cannot_fill_native_app(self):
        p = plan_desktop_fill(self.w, "login:web", "password", self.pw, self.g)
        self.assertEqual((p.ok, p.reason), (False, "origin_not_authorised"))

    def test_web_graph_is_not_a_desktop_target(self):
        web = S.G(S.fld("x", input_type="password"), origin="https://acme.com")
        p = plan_desktop_fill(self.w, "login:web", "password", web.nodes[0], web)
        self.assertEqual(p.reason, "not_a_desktop_origin")

    def test_no_clipboard_in_desktop_module(self):
        with open(desktop.__file__, encoding="utf-8") as fh:
            src = fh.read()
        for bad in ("pyperclip", "wl-copy", "wl-paste", "xclip", "xsel", "clip.exe", "Set-Clipboard", "GetClipboard",
                    "OpenClipboard", "SetClipboardData", "clipboard", "Clipboard", "pyautogui", "keyboard.write",
                    "SendKeys", "send_keys", "xdotool", "wtype", "ydotool"):
            self.assertNotIn(bad, src, bad)


class DiscoveryTests(unittest.TestCase):
    def test_hooks_discovery_never_raises(self):
        hooks = discover_repo_hooks(refresh=True)
        self.assertEqual(set(hooks), {"winsys", "win_uia", "a11y"})

    def test_discover_backends_is_a_list_and_observe_degrades_to_none(self):
        self.assertIsInstance(discover_backends(), list)

        class Empty:
            platform = "uia"
            password_signal = True

            def available(self):
                return True

            def read(self, window=None):
                return None
        self.assertIsNone(observe_desktop(readers=[Empty()]))

    def test_observe_uses_first_reader_with_a_tree_and_reports_signal(self):
        class R:
            platform = "uia"
            password_signal = False
            app = "Acme"
            title = "Sign in"

            def read(self, window=None):
                return tree_login()
        obs = observe_desktop(readers=[R()])
        self.assertIsInstance(obs, DesktopObservation)
        self.assertIn("no_is_password_signal", obs.warnings)
        self.assertFalse(obs.password_signal)
        self.assertEqual(obs.graph.url_origin, "app:acme")

    def test_atspi_reader_unavailable_off_linux_is_quiet(self):
        r = desktop.AtspiReader(atspi=False)
        self.assertFalse(r.available())
        self.assertIsNone(r.read())
        u = desktop.UiaReader(auto=False)
        self.assertFalse(u.available())
        self.assertIsNone(u.read())

    def test_atspi_reader_walks_a_fake_tree(self):
        class St:
            def __init__(self, s): self.s = s
            def contains(self, x): return x in self.s

        class Acc:
            def __init__(self, role, name, kids=(), states=("ENABLED", "SHOWING"), n=0):
                self.role, self.name, self.kids, self.states, self.n = role, name, list(kids), set(states), n
            def get_role_name(self): return self.role
            def get_name(self): return self.name
            def get_description(self): return ""
            def get_state_set(self): return St(self.states)
            def get_child_count(self): return len(self.kids)
            def get_child_at_index(self, i): return self.kids[i]
            def get_relation_set(self): return []
            def get_component_iface(self): raise RuntimeError
            def get_text_iface(self): return self

        class Text:
            @staticmethod
            def get_character_count(a): return a.n

        class StateType:
            ACTIVE, ENABLED, SENSITIVE, SHOWING, EDITABLE, CHECKED, SELECTED, FOCUSED = (
                "ACTIVE", "ENABLED", "SENSITIVE", "SHOWING", "EDITABLE", "CHECKED", "SELECTED", "FOCUSED")

        class Atspi:
            pass
        Atspi.StateType, Atspi.Text = StateType, Text
        pw = Acc("password text", "Secret", states=("ENABLED", "SHOWING", "EDITABLE"), n=12)
        win = Acc("frame", "Login", [Acc("label", "Sign in"), pw], states=("ACTIVE", "ENABLED", "SHOWING"))
        app = Acc("application", "acme", [win])
        Atspi.get_desktop = staticmethod(lambda i: Acc("desktop", "", [app]))
        r = desktop.AtspiReader(atspi=Atspi)
        tree = r.read()
        self.assertEqual(r.app, "acme")
        g = build_form_graph(tree, app=r.app, title=r.title, platform="atspi")
        f = [n for n in g.nodes if n.kind == "field"][0]
        self.assertEqual(f.input_type, "password")
        self.assertEqual(f.value_len, 0)


class DesktopCorpusTests(unittest.TestCase):
    def test_native_checkout_fixture(self):
        import json
        base = os.path.join(S.ROOT, "tests", "fixtures", "checkout", "5", "desktop-a11y", "native-checkout")
        with open(base + ".json") as fh:
            meta = json.load(fh)
        with open(base + ".html", encoding="utf-8") as fh:
            html = fh.read()
        rows = []
        for line in re.findall(r"^\s+([a-z ]+?)(?: name=(?:\"([^\"]*)\"|(\S+)))?(?: value=\"[^\"]*\")?(?: \"([^\"]*)\")?\s*$",
                               re.search(r"<pre>(.*?)</pre>", html, re.S).group(1), re.M):
            role, n1, n2, n3 = line
            rows.append({"role": role.strip(), "name": n1 or n2 or n3})
        g = build_form_graph({"role": "window", "name": "Checkout", "children": rows}, app="shop", platform="uia")
        fields = [n for n in g.nodes if n.kind == "field"]
        self.assertEqual([n.label for n in fields], ["Full name", "Street", "State", "PIN code"])
        self.assertTrue(all(n.input_type != "password" for n in g.nodes))
        try:
            from checkout.classify import classify_graph
        except Exception:
            self.skipTest("classifier not available")
        sems = {c.node.label: c.semantic.name for c in classify_graph(g) if c.node.kind == "field"}
        want = {f["selector"].split("name=")[1].strip("'\"]"): f["semantic"] for f in meta["fields"]}
        hit = sum(1 for k, v in want.items() if sems.get(k, "").split(".")[-1].replace("postal_code", "pincode") in
                  (v.split(".")[-1].replace("postal_code", "pincode"), ))
        print(f"\n[desktop corpus] a11y fields classified: {hit}/{len(want)} -> {sems}")
        self.assertGreaterEqual(hit, 3)


if __name__ == "__main__":
    unittest.main()


class BackendTests(unittest.TestCase):
    class Reader:
        platform = "uia"
        password_signal = True
        app = "Acme"
        title = "Sign in"

        def __init__(self):
            self.refs = {"email": object(), "pw": object(), "btn": object()}

        def read(self, window=None):
            t = tree_login()
            t["children"][1]["_ref"] = self.refs["email"]
            t["children"][3]["_ref"] = self.refs["pw"]
            t["children"][5]["_ref"] = self.refs["btn"]
            return t

    class Exec:
        def __init__(self):
            self.log = []

        def click(self, ref):
            self.log.append(("click", ref))

        def set_text(self, ref, text):
            self.log.append(("set_text", ref, text))

    class Writer:
        def __init__(self):
            self.calls = []

        def write(self, nonce, ref, origin):
            self.calls.append((nonce, ref, origin))
            return True

    def setUp(self):
        from checkout.desktop import DesktopBackend
        self.r, self.ex, self.wr = self.Reader(), self.Exec(), self.Writer()
        self.b = DesktopBackend([self.r], self.ex, self.wr)
        self.g = self.b.observe()
        self.email, self.pw = [n for n in self.g.nodes if n.kind == "field"]
        self.btn = [n for n in self.g.nodes if n.kind == "button"][0]

    def act(self, op, nid="", role="", text=""):
        from checkout.types import Action
        self.b.perform(Action(op, nid=nid, role=role, text=text))

    def test_refs_stay_out_of_the_graph(self):
        self.assertNotIn("object at", repr(self.g))

    def test_click_and_wait(self):
        self.act("wait")
        self.act("click", self.btn.nid)
        self.assertEqual(self.ex.log, [("click", self.r.refs["btn"])])

    def test_wallet_fill_hands_only_the_ticket_to_the_secure_writer(self):
        self.act("fill_wallet", self.pw.nid, "password", "ticket-nonce")
        self.assertEqual(self.wr.calls, [("ticket-nonce", self.r.refs["pw"], "app:acme")])
        self.assertEqual(self.ex.log, [])  # never through the plain executor

    def test_wallet_fill_refusals(self):
        from checkout.desktop import DesktopUnsupported
        bad = [("fill_wallet", self.email.nid, "password", "n"), ("fill_wallet", self.pw.nid, "username", "n"),
               ("fill_wallet", self.email.nid, "cc-csc", "n"), ("fill_wallet", self.email.nid, "username", ""),
               ("fill_wallet", "nope", "username", "n"), ("fill_wallet", self.btn.nid, "username", "n"),
               ("fill_intent", self.pw.nid, "", "x"), ("teleport", self.btn.nid, "", "")]
        for op, nid, role, text in bad:
            with self.assertRaises(DesktopUnsupported, msg=(op, nid, role)):
                self.act(op, nid, role, text)
        self.assertEqual((self.wr.calls, self.ex.log), ([], []))

    def test_fill_intent_non_secret_field(self):
        self.act("fill_intent", self.email.nid, text="a plain value")
        self.assertEqual(self.ex.log, [("set_text", self.r.refs["email"], "a plain value")])

    def test_perform_before_observe_and_no_tree(self):
        from checkout.desktop import DesktopBackend, DesktopUnsupported
        b = DesktopBackend([], None, None)
        with self.assertRaises(DesktopUnsupported):
            b.observe()
        with self.assertRaises(DesktopUnsupported):
            b.perform(__import__("checkout.types", fromlist=["Action"]).Action("click", nid="x"))

    def test_driver_glue_accepts_the_backend(self):
        from checkout.drivers import DesktopDriver
        d = DesktopDriver(self.b)
        self.assertEqual(d.observe().url_origin, "app:acme")
