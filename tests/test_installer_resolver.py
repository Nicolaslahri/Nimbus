"""Universal installer: intent, search, ranking, trust, runner, ledger and the api front door (no real installs)."""
import io
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock

os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from installer import api, intent, resolve, runner, search, trust  # noqa: E402
from installer.ledger import Ledger, make_undo  # noqa: E402
from installer.testing import FakeCtx  # noqa: E402
from installer.types import TIER_A, TIER_B, TIER_C, Candidate, Outcome, UndoRecord  # noqa: E402


class StubBackend:
    """A backend whose search results and outcomes are scripted. No process is started."""
    os = ("linux", "windows")

    def __init__(self, kind, cands=(), install_ok=True, verify_ok=True, needs_terminal=""):
        self.kind = kind
        self.cands = list(cands)
        self.install_ok, self.verify_ok, self.needs_terminal = install_ok, verify_ok, needs_terminal
        self.installed, self.removed = [], []

    def available(self, ctx):
        return True

    def search(self, ctx, query, limit=5):
        return list(self.cands)

    def install(self, ctx, cand):
        self.installed.append(cand.name)
        if self.needs_terminal:
            return Outcome(False, "needs your password", needs_terminal=self.needs_terminal)
        if not self.install_ok:
            return Outcome(False, "boom", detail="line1\nline2")
        return Outcome(True, f"Installed {cand.title or cand.name} via {self.kind}.",
                       undo=make_undo(self.kind, cand.name, "linux", [[self.kind, "rm", cand.name]], title=cand.title))

    def verify(self, ctx, cand):
        return (self.verify_ok and cand.name in self.installed), ""

    def uninstall(self, ctx, undo):
        self.removed.append(undo.name)
        return Outcome(True, f"Removed {undo.name}.")


def cand(kind, name, title="", tier=TIER_A, **meta):
    return Candidate(kind, name, title=title or name, source=kind, tier=tier, meta=meta)


class IntentGate(unittest.TestCase):
    YES = {
        "install obs": ("", "obs"),
        "set up ffmpeg": ("", "ffmpeg"),
        "get me the dark reader extension": ("chrome-ext", "dark reader"),
        "add the prettier extension to vs code": ("vscode-ext", "prettier"),
        "install the roboto font": ("font", "roboto"),
        "install the python package for excel files": ("python", "excel files"),
        "get the premiere plugin X": ("adobe-ext", None),
        "get https://github.com/foo/bar running": ("repo", "foo/bar"),
        "get that github repo running": ("repo", None),
        "I need something to record my screen": ("", "record my screen"),
        "get me the vimium extension for chrome": ("chrome-ext", "vimium"),
        "download the inter font": ("font", "inter"),
    }
    NO = ["add milk to my shopping list", "set up a meeting at 5", "get me a coffee", "download my invoice",
          "how do I install docker", "what is the weather", "open obs", "play some music", "download the report from my email",
          "set up a reminder for tomorrow", "undo that"]

    def test_positive_phrases(self):
        for text, (kind, q) in self.YES.items():
            with self.subTest(text):
                self.assertTrue(intent.looks_like_install(text))
                it = intent.parse_rules(text)
                self.assertEqual(it.kind_hint, kind)
                if q:
                    self.assertEqual(it.queries[-1], q)

    def test_negative_phrases(self):
        for text in self.NO:
            with self.subTest(text):
                self.assertFalse(intent.looks_like_install(text))

    def test_remove_and_undo(self):
        self.assertEqual(intent.parse_rules("uninstall obs").action, "remove")
        self.assertTrue(intent.looks_like_install("uninstall obs"))
        self.assertTrue(intent.looks_like_undo("undo that"))
        self.assertTrue(intent.looks_like_undo("remove it"))
        self.assertEqual(intent.parse_rules("undo that").action, "undo")

    def test_editor_and_browser_words(self):
        self.assertEqual(intent.parse_rules("add prettier to cursor").editor, "cursor")
        self.assertEqual(intent.parse_rules("get dark reader for brave").browser, "brave")

    def test_model_names_what_to_search_never_a_command(self):
        asked = []

        def ask(prompt):
            asked.append(prompt)
            return {"answer": '{"queries": ["obs-studio", "simplescreenrecorder"], "kind_hint": "app", "goal": "screen recorder"}'}
        it = intent.resolve_intent("I need something to record my screen", ask, "Arch")
        self.assertEqual(it.queries[:2], ["obs-studio", "simplescreenrecorder"])
        self.assertEqual(it.goal, "screen recorder")
        self.assertIn("never write shell", asked[0])

    def test_model_failure_falls_back_to_rules(self):
        def ask(prompt):
            raise RuntimeError("offline")
        it = intent.resolve_intent("I need something to record my screen", ask)
        self.assertEqual(it.queries[-1], "record my screen")

    def test_model_skipped_for_simple_names(self):
        called = []
        intent.resolve_intent("install obs", lambda p: called.append(p) or {})
        self.assertEqual(called, [])

    def test_model_json_inside_text(self):
        self.assertEqual(intent.unwrap('Sure: {"queries": ["x"]}'), {"queries": ["x"]})
        self.assertIsNone(intent.unwrap({"answer": "no json"}))


class TrustTiers(unittest.TestCase):
    def test_aur_votes_and_staleness(self):
        now = 2_000_000_000
        self.assertEqual(trust.tier_of(cand("aur", "x", votes=3, last_modified=now), now)[0], TIER_C)
        self.assertEqual(trust.tier_of(cand("aur", "x", votes=900, last_modified=now - 400 * 86400), now)[0], TIER_C)
        self.assertEqual(trust.tier_of(cand("aur", "x", votes=900, last_modified=now - 5 * 86400), now)[0], TIER_B)

    def test_never_raises_a_tier(self):
        self.assertEqual(trust.tier_of(cand("pacman", "git", tier=TIER_C))[0], TIER_C)
        self.assertEqual(trust.tier_of(cand("pacman", "git"))[0], TIER_A)

    def test_unsigned_things_are_c(self):
        self.assertEqual(trust.tier_of(cand("appimage", "x"))[0], TIER_C)
        self.assertEqual(trust.tier_of(cand("appimage", "x", sha256="ab", vendor=True))[0], TIER_A)
        self.assertEqual(trust.tier_of(cand("msi", "x", signed=False))[0], TIER_C)
        self.assertEqual(trust.tier_of(cand("github-repo", "a/b", stars=4))[0], TIER_C)
        self.assertEqual(trust.tier_of(cand("github-repo", "a/b", stars=4, exact=True))[0], TIER_B)
        self.assertEqual(trust.tier_of(cand("pip", "x", releases=1))[0], TIER_C)

    def test_os_critical(self):
        self.assertTrue(trust.os_critical("glibc"))
        self.assertFalse(trust.os_critical("obs-studio"))


class Ranking(unittest.TestCase):
    def test_official_beats_aur_and_exact_beats_loose(self):
        cs = [cand("aur", "obs-studio-git", "OBS Studio git", TIER_B, votes=500),
              cand("pacman", "obs-studio", "OBS Studio", description="Live streaming"),
              cand("flatpak", "com.obsproject.Studio", "OBS Studio", description="Live streaming")]
        top, alts = resolve.pick(cs, ["obs"])
        self.assertEqual((top.kind, top.name), ("pacman", "obs-studio"))
        self.assertEqual(alts[0].kind, "flatpak")

    def test_windows_winget_over_scoop_over_choco(self):
        cs = [cand("choco", "vlc"), cand("scoop", "vlc"), cand("winget", "VideoLAN.VLC", "VLC")]
        order = [c.kind for c in resolve.rank(cs, ["vlc"])]
        self.assertEqual(order, ["winget", "scoop", "choco"])

    def test_tier_a_loose_beats_tier_c_exact_only_when_close(self):
        c_exact = cand("aur", "foo", tier=TIER_C)
        a_loose = cand("pacman", "foo-tools")
        top, _ = resolve.pick([c_exact, a_loose], ["foo"])
        self.assertEqual(top.kind, "pacman")

    def test_irrelevant_dropped(self):
        ranked = resolve.rank([cand("pacman", "zzz"), cand("pacman", "obs-studio")], ["obs"])
        self.assertEqual([c.name for c in ranked], ["obs-studio"])

    def test_model_breaks_close_calls_but_cannot_pick_worse_tier(self):
        a = cand("pacman", "vlc-a", "VLC player")
        b = cand("flatpak", "org.vlc", "VLC player")
        top, _ = resolve.pick([a, b], ["vlc"], ask=lambda p: {"pick": 1})
        self.assertIn(top.name, ("vlc-a", "org.vlc"))
        c = cand("aur", "vlc-git", "VLC player", TIER_C)
        top, _ = resolve.pick([a, c], ["vlc"], ask=lambda p: {"pick": 1})
        self.assertEqual(top.name, "vlc-a")

    def test_no_candidates(self):
        self.assertEqual(resolve.pick([], ["x"]), (None, []))


class SearchFanOut(unittest.TestCase):
    def test_hint_selects_backends_and_failures_are_isolated(self):
        ctx = FakeCtx()
        good = StubBackend("pacman", [cand("pacman", "obs-studio")])
        bad = StubBackend("flatpak")
        bad.search = mock.Mock(side_effect=RuntimeError("down"))
        fonts = StubBackend("font", [cand("font", "roboto")])
        self.assertEqual({b.kind for b in search.eligible([good, bad, fonts], ctx, "")}, {"pacman", "flatpak"})
        self.assertEqual([b.kind for b in search.eligible([good, bad, fonts], ctx, "font")], ["font"])
        out = search.search_all(ctx, [good, bad], ["obs"])
        self.assertEqual([c.name for c in out], ["obs-studio"])

    def test_dedupes_and_applies_trust(self):
        ctx = FakeCtx()
        b = StubBackend("aur", [cand("aur", "x", tier=TIER_B, votes=1), cand("aur", "x", tier=TIER_B, votes=1)])
        out = search.search_all(ctx, [b], ["x", "y"])
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0].tier, TIER_C)
        self.assertIn("votes", out[0].why_tier)


class InstallerFlow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.ledger = Ledger(os.path.join(self.tmp, "installed.json"))
        self.ctx = FakeCtx()

    def run_it(self, backends, text="install obs", gate=None):
        it = intent.parse_rules(text)
        inst = runner.Installer(self.ctx, backends, self.ledger, gate)
        return inst, inst.install(it)

    def test_tier_a_installs_without_asking_and_writes_ledger(self):
        asked = []
        pac = StubBackend("pacman", [cand("pacman", "obs-studio", "OBS Studio")])
        _, res = self.run_it([pac], gate=lambda c: asked.append(c) or True)
        self.assertTrue(res.ok)
        self.assertEqual(pac.installed, ["obs-studio"])
        self.assertEqual(len(asked), 1)
        self.assertEqual(self.ledger.last()["title"], "OBS Studio")
        self.assertIn(("Installing OBS Studio…", None), self.ctx.progress_log)

    def test_declined_gate_installs_nothing(self):
        pac = StubBackend("pacman", [cand("pacman", "obs-studio")])
        _, res = self.run_it([pac], gate=lambda c: False)
        self.assertTrue(res.declined)
        self.assertEqual(pac.installed, [])
        self.assertIsNone(self.ledger.last())

    def test_verify_failure_retries_next_candidate_once(self):
        a = StubBackend("pacman", [cand("pacman", "obs-studio", "OBS Studio")], verify_ok=False)
        b = StubBackend("flatpak", [cand("flatpak", "com.obsproject.Studio", "OBS Studio")])
        _, res = self.run_it([a, b])
        self.assertTrue(res.ok)
        self.assertEqual(res.cand.kind, "flatpak")
        self.assertEqual(a.installed, ["obs-studio"])

    def test_both_fail_reports_plainly(self):
        a = StubBackend("pacman", [cand("pacman", "obs-studio")], verify_ok=False)
        b = StubBackend("flatpak", [cand("flatpak", "obs-flat", "obs")], verify_ok=False)
        _, res = self.run_it([a, b])
        self.assertFalse(res.ok)
        self.assertIn("could not confirm", res.summary)

    def test_needs_terminal_is_surfaced_not_retried(self):
        a = StubBackend("pacman", [cand("pacman", "obs-studio")], needs_terminal="sudo pacman -S obs-studio")
        b = StubBackend("flatpak", [cand("flatpak", "com.obsproject.Studio", "OBS Studio")])
        _, res = self.run_it([a, b])
        self.assertEqual(res.needs_terminal, "sudo pacman -S obs-studio")
        self.assertEqual(b.installed, [])

    def test_nothing_found(self):
        _, res = self.run_it([StubBackend("pacman")])
        self.assertFalse(res.ok)
        self.assertIn("could not find", res.summary)

    def test_install_exception_is_a_failure_not_a_crash(self):
        a = StubBackend("pacman", [cand("pacman", "obs-studio")])
        a.install = mock.Mock(side_effect=OSError("disk full"))
        _, res = self.run_it([a])
        self.assertFalse(res.ok)

    def test_remove_from_ledger_then_from_installed_system(self):
        pac = StubBackend("pacman", [cand("pacman", "obs-studio", "OBS Studio")])
        inst, res = self.run_it([pac])
        undo, rec = inst.find_installed(intent.parse_rules("uninstall obs studio"))
        self.assertEqual(undo.name, "obs-studio")
        self.assertTrue(inst.remove(undo, rec).ok)
        self.assertEqual(pac.removed, ["obs-studio"])
        self.assertIsNone(self.ledger.last())

    def test_remove_something_not_in_ledger_uses_backend_verify(self):
        pac = StubBackend("pacman", [cand("pacman", "vlc", "VLC")])
        pac.installed.append("vlc")  # verify says it is present
        inst = runner.Installer(self.ctx, [pac], self.ledger)
        undo, rec = inst.find_installed(intent.parse_rules("uninstall vlc"))
        self.assertIsNone(rec)
        self.assertEqual(undo.remove_argv, [["pacman", "-Rns", "--noconfirm", "vlc"]])
        self.assertTrue(undo.elevate)

    def test_remove_not_installed(self):
        pac = StubBackend("pacman", [cand("pacman", "vlc")])
        inst = runner.Installer(self.ctx, [pac], self.ledger)
        self.assertEqual(inst.find_installed(intent.parse_rules("uninstall vlc")), (None, None))


class LedgerTests(unittest.TestCase):
    def test_roundtrip_replace_find_remove(self):
        with tempfile.TemporaryDirectory() as d:
            lg = Ledger(os.path.join(d, "sub", "installed.json"))
            self.assertIsNone(lg.last())
            lg.add(make_undo("pip", "openpyxl", "linux", [["pip", "uninstall", "openpyxl"]], title="openpyxl"))
            lg.add(make_undo("pip", "openpyxl", "linux", [["pip", "uninstall", "-y", "openpyxl"]], title="openpyxl"))
            lg.add(make_undo("font", "roboto", "linux", [["rm", "x"]], title="Roboto"))
            self.assertEqual(len(lg.all()), 2)
            self.assertEqual(lg.find("remove the roboto font")["name"], "roboto")
            self.assertEqual(lg.last()["name"], "roboto")
            lg.remove({"kind": "font", "name": "roboto"})
            self.assertEqual(lg.last()["name"], "openpyxl")

    def test_corrupt_file_is_empty(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "installed.json")
            with open(p, "w") as f:
                f.write("{not json")
            self.assertEqual(Ledger(p).all(), [])

    def test_record_to_undorecord_ignores_extra_keys(self):
        r = runner.Installer.record(make_undo("pip", "x", "linux", [["a"]], title="X"))
        self.assertIsInstance(r, UndoRecord)
        self.assertEqual(r.name, "x")


class FakeTask:
    def __init__(self, gate=None, confirm=True, with_gate=True):
        self.stopped = False
        self.confirms = []
        self._confirm = confirm
        self.gated = []
        if with_gate:
            def g(action):
                self.gated.append(action)
                return gate(action) if gate else True
            self.risk_gate = g

    def confirm(self, summary):
        self.confirms.append(summary)
        return self._confirm


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.ledger = Ledger(os.path.join(self.tmp, "installed.json"))
        self.events = []
        self.daemon = mock.Mock(spec=[])  # no bridge, no brain: rules only
        self.p = [mock.patch.object(api, "make_ledger", lambda: self.ledger),
                  mock.patch.object(api, "make_ctx", lambda d, e, j, n, c: FakeCtx())]
        for p in self.p:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in self.p])

    def emit(self, ev, data):
        self.events.append((ev, data))

    def backends(self, *bs):
        p = mock.patch.object(api, "make_backends", lambda: list(bs))
        p.start()
        self.addCleanup(p.stop)

    def test_tier_a_goes_through_gate_once_and_never_confirms(self):
        pac = StubBackend("pacman", [cand("pacman", "obs-studio", "OBS Studio")])
        self.backends(pac)
        task = FakeTask()
        try:
            from safety.risk import Action  # noqa: F401
            has_risk = True
        except ImportError:
            has_risk = False
        out = api.run_install(self.daemon, task, "install obs", self.emit)
        self.assertIn("OBS Studio", out)
        self.assertEqual(task.confirms, [])
        if has_risk:
            self.assertEqual(len(task.gated), 1)
            a = task.gated[0]
            self.assertEqual((a.kind, a.source_trust, a.root), ("install", TIER_A, True))
        done = [d for e, d in self.events if e == "install_done"]
        self.assertEqual(len(done), 1)
        self.assertTrue(done[0]["ok"] and done[0]["undo"])

    def test_fallback_without_gate_asks_exactly_once_for_tier_c_and_never_for_a_or_b(self):
        for tier, expect in ((TIER_A, 0), (TIER_B, 0), (TIER_C, 1)):
            with self.subTest(tier):
                c = cand("flatpak", "org.x.Gizmo", "Gizmo", tier=tier)
                c.why_tier = "unsigned build"
                self.backends(StubBackend("flatpak", [c]))
                task = FakeTask(with_gate=False)
                api.run_install(self.daemon, task, "install gizmo", self.emit)
                self.assertEqual(len(task.confirms), expect)
                if expect:
                    self.assertIn("unsigned build", task.confirms[0])

    def test_tier_c_declined(self):
        c = cand("appimage", "x", "Thing", tier=TIER_C)
        c.why_tier = "no checksum"
        be = StubBackend("appimage", [c])
        self.backends(be)
        out = api.run_install(self.daemon, FakeTask(confirm=False, with_gate=False), "install thing", self.emit)
        self.assertIn("did not install", out)
        self.assertEqual(be.installed, [])

    def test_root_aur_tier_b_asks_in_fallback(self):
        c = cand("aur", "x", "Thing", tier=TIER_B)
        c.meta.update(votes=900, last_modified=2e9 + 0)
        be = StubBackend("aur", [c])
        self.backends(be)
        task = FakeTask(with_gate=False)
        with mock.patch("time.time", return_value=2e9):
            api.run_install(self.daemon, task, "install thing", self.emit)
        self.assertEqual(len(task.confirms), 1)  # B but root: only A skips the card without a policy gate

    def test_undo_last_and_uninstall(self):
        pac = StubBackend("pacman", [cand("pacman", "obs-studio", "OBS Studio")])
        self.backends(pac)
        task = FakeTask()
        api.run_install(self.daemon, task, "install obs", self.emit)
        self.assertTrue(api.can_undo())
        self.assertIn("Removed", api.undo_last(self.daemon, task, self.emit))
        self.assertEqual(pac.removed, ["obs-studio"])
        self.assertFalse(api.can_undo())
        self.assertIn("not installed anything", api.undo_last(self.daemon, task, self.emit))

    def test_uninstall_os_critical_goes_through_gate_as_critical(self):
        be = StubBackend("pacman", [cand("pacman", "glibc")])
        be.installed.append("glibc")
        self.backends(be)
        task = FakeTask(gate=lambda a: False)
        try:
            from safety.risk import Action  # noqa: F401
        except ImportError:
            self.skipTest("policy's safety.risk is not merged yet")
        out = api.run_uninstall(self.daemon, task, "uninstall glibc", self.emit)
        self.assertEqual(task.gated[0].scope, "os-critical")
        self.assertIn("left", out)
        self.assertEqual(be.removed, [])

    def test_empty_request_asks_what(self):
        self.backends()
        self.assertEqual(api.run_install(self.daemon, FakeTask(), "install", self.emit), "What should I install?")

    def test_remove_phrase_routes_to_uninstall(self):
        pac = StubBackend("pacman", [cand("pacman", "obs-studio", "OBS Studio")])
        self.backends(pac)
        task = FakeTask()
        api.run_install(self.daemon, task, "install obs", self.emit)
        api.run_install(self.daemon, task, "uninstall obs studio", self.emit)
        self.assertEqual(pac.removed, ["obs-studio"])

    def test_cancel_sets_event(self):
        seen = {}
        started = threading.Event()

        def job(cancel):
            started.set()
            cancel.wait(5)
            seen["cancelled"] = cancel.is_set()
            return "done"
        task = FakeTask()
        t = threading.Timer(0.2, lambda: setattr(task, "stopped", True))
        t.start()
        self.assertEqual(api._work(task, job), "done")
        self.assertTrue(seen["cancelled"])

    def test_current_repo_from_browser_tab(self):
        d = mock.Mock()
        d.bridge.up = True
        d.bridge.call.return_value = {"url": "https://github.com/foo/bar/issues"}
        self.assertEqual(api._current_repo(d), "foo/bar")


class RealCtxTests(unittest.TestCase):
    def test_run_streams_and_returns_output(self):
        events = []
        ctx = runner.RealCtx(lambda e, d: events.append((e, d)), "j1", "thing")
        rc, out = ctx.run([sys.executable, "-c", "print('hello'); import sys; sys.exit(3)"])
        self.assertEqual((rc, out.strip()), (3, "hello"))

    def test_missing_binary(self):
        rc, out = runner.RealCtx().run(["definitely-not-a-real-binary-xyz"])
        self.assertEqual(rc, 127)

    def test_timeout_kills(self):
        rc, _ = runner.RealCtx().run([sys.executable, "-c", "import time; time.sleep(30)"], timeout=0.5)
        self.assertNotEqual(rc, 0)

    def test_linux_elevation_goes_through_pkexec_never_sudo(self):
        with mock.patch.object(runner, "WIN", False), mock.patch("subprocess.Popen") as popen:
            popen.return_value.stdout = io.StringIO("")
            popen.return_value.returncode = 0
            ctx = runner.RealCtx()
            ctx.run(["pacman", "-S", "x"], elevate=True)
            self.assertEqual(popen.call_args[0][0][:2], ["pkexec", "pacman"])
            self.assertNotIn("sudo", popen.call_args[0][0])

    def test_download_rejects_http_and_bad_checksum(self):
        ctx = runner.RealCtx()
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(ValueError):
                ctx.download("http://x/y", os.path.join(d, "y"))

            class R(io.BytesIO):
                headers = {"Content-Length": "3"}

                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False
            with mock.patch("urllib.request.urlopen", return_value=R(b"abc")):
                with self.assertRaises(ValueError):
                    ctx.download("https://x/y", os.path.join(d, "y"), sha256="0" * 64)
                self.assertFalse(os.path.exists(os.path.join(d, "y")))
            import hashlib
            with mock.patch("urllib.request.urlopen", return_value=R(b"abc")):
                p = ctx.download("https://x/y", os.path.join(d, "y"), sha256=hashlib.sha256(b"abc").hexdigest())
                with open(p, "rb") as f:
                    self.assertEqual(f.read(), b"abc")

    def test_http_json_https_only(self):
        with self.assertRaises(ValueError):
            runner.RealCtx().http_json("http://example.com/x")


class DiscoverSeesMyBackends(unittest.TestCase):
    def test_registry_finds_resolver_backends(self):
        from installer.backends import discover
        kinds = {b.kind for b in discover("linux")}
        self.assertTrue({"pip", "pipx", "npm", "chrome-ext", "vscode-ext", "font", "github-repo"} <= kinds)
        self.assertNotIn("adobe-ext", kinds)
        self.assertIn("adobe-ext", {b.kind for b in discover("windows")})


class EndToEndPhrases(unittest.TestCase):
    """Each phrase from the brief reaches the right backend kind through search and ranking (canned index output)."""

    def kinds_for(self, text, backends):
        ctx = FakeCtx(bridge=object())
        it = intent.parse_rules(text)
        usable = search.eligible(backends, ctx, it.kind_hint)
        cands = search.search_all(ctx, usable, it.queries)
        top, _ = resolve.pick(cands, it.queries, it.goal, hint=it.kind_hint)
        return top.kind if top else None

    def test_phrases(self):
        bs = [StubBackend("pacman", [cand("pacman", "obs-studio", "OBS Studio"), cand("pacman", "ffmpeg", "ffmpeg")]),
              StubBackend("chrome-ext", [cand("chrome-ext", "eimadpbcbfnmbkopoojfekhnkhdbieeh", "Dark Reader")]),
              StubBackend("vscode-ext", [cand("vscode-ext", "esbenp.prettier-vscode", "Prettier")]),
              StubBackend("font", [cand("font", "roboto", "Roboto")]),
              StubBackend("pip", [cand("pip", "openpyxl", "openpyxl", description="read and write excel xlsx files")]),
              StubBackend("github-repo", [cand("github-repo", "foo/bar", "bar", TIER_B)])]
        for b in bs:
            b.cands = [c for c in b.cands]
        self.assertEqual(self.kinds_for("install obs", bs), "pacman")
        self.assertEqual(self.kinds_for("set up ffmpeg", bs), "pacman")
        self.assertEqual(self.kinds_for("get me the dark reader extension", bs), "chrome-ext")
        self.assertEqual(self.kinds_for("add the prettier extension to vs code", bs), "vscode-ext")
        self.assertEqual(self.kinds_for("install the roboto font", bs), "font")
        self.assertEqual(self.kinds_for("install the python package for excel files", bs), "pip")
        self.assertEqual(self.kinds_for("get https://github.com/foo/bar running", bs), "github-repo")


if __name__ == "__main__":
    unittest.main()
