"""Resolver-owned backends (pip, pipx, npm, chrome-ext, vscode-ext, font, adobe-ext, github-repo) with FakeCtx."""
import io
import os
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from installer.backends import (adobe_ext, chrome_ext, font, github_repo, npm, pip, pipx, vscode_ext)  # noqa: E402
from installer.testing import FakeBridge, FakeCtx  # noqa: E402
from installer.types import TIER_A, TIER_B, TIER_C, UndoRecord  # noqa: E402


def pypi(name, releases=8, console=False, summary="a package"):
    return {"info": {"name": name, "version": "1.0", "summary": summary,
                     "classifiers": ["Environment :: Console"] if console else []},
            "releases": {f"1.{i}": [] for i in range(releases)}}


def undo_of(out, os_name="linux"):
    return UndoRecord(**{k: v for k, v in out.undo.items() if k in UndoRecord.__dataclass_fields__})


class Pip(unittest.TestCase):
    def setUp(self):
        self.ctx = FakeCtx(have={"python3"})

    def test_search_exact_package_tiers(self):
        self.ctx.http["https://pypi.org/pypi/openpyxl/json"] = pypi("openpyxl", 30, summary="read excel")
        self.ctx.http["https://pypi.org/pypi/excel/json"] = pypi("excel", 1)
        out = pip.BACKEND.search(self.ctx, "excel openpyxl")
        by = {c.name: c for c in out}
        self.assertEqual(by["openpyxl"].tier, TIER_A)
        self.assertEqual(by["openpyxl"].meta["description"], "read excel")
        self.assertNotIn("excel openpyxl", by)

    def test_one_release_package_is_tier_c(self):
        self.ctx.http["https://pypi.org/pypi/sketchy/json"] = pypi("sketchy", 1)
        c = pip.BACKEND.search(self.ctx, "sketchy")[0]
        self.assertEqual(c.tier, TIER_C)
        self.assertIn("single release", c.why_tier)

    def test_missing_package_is_empty(self):
        self.assertEqual(pip.BACKEND.search(self.ctx, "nope"), [])

    def test_install_in_owned_venv_and_undo(self):
        self.ctx.http["https://pypi.org/pypi/openpyxl/json"] = pypi("openpyxl")
        c = pip.BACKEND.search(self.ctx, "openpyxl")[0]
        out = pip.BACKEND.install(self.ctx, c)
        self.assertTrue(out.ok)
        self.assertTrue(self.ctx.ran("python3", "-m", "venv"))
        venv_py = os.path.join(self.ctx.data_dir(), "venv", "bin", "python")
        self.assertTrue(any(a[:3] == [venv_py, "-m", "pip"] and "install" in a for a, _ in self.ctx.calls))
        self.assertFalse(any(e for _, e in self.ctx.calls), "pip must never elevate")
        self.assertEqual(out.undo["remove_argv"], [[venv_py, "-m", "pip", "uninstall", "-y", "openpyxl"]])
        self.ctx.script((venv_py, "-m", "pip", "show"), (0, "Name: openpyxl"))
        self.assertTrue(pip.BACKEND.verify(self.ctx, c)[0])
        self.assertTrue(pip.BACKEND.uninstall(self.ctx, undo_of(out)).ok)

    def test_no_python(self):
        self.assertFalse(pip.BACKEND.available(FakeCtx()))
        out = pip.BACKEND.install(FakeCtx(), pip.BACKEND.search(FakeCtx(), "x") or __import__("installer.types", fromlist=["x"]).Candidate("pip", "x"))
        self.assertFalse(out.ok)

    def test_pip_failure_reports_tail(self):
        self.ctx.http["https://pypi.org/pypi/x/json"] = pypi("x")
        self.ctx.script((os.path.join(self.ctx.data_dir(), "venv", "bin", "python"),), (1, "a\nERROR: no matching"))
        self.ctx.on_run = lambda argv, cwd: os.makedirs(os.path.join(self.ctx.data_dir(), "venv", "bin"), exist_ok=True) or open(
            os.path.join(self.ctx.data_dir(), "venv", "bin", "python"), "w").close()
        out = pip.BACKEND.install(self.ctx, pip.BACKEND.search(self.ctx, "x")[0])
        self.assertFalse(out.ok)
        self.assertIn("ERROR", out.detail)


class Pipx(unittest.TestCase):
    def test_only_console_apps_and_install(self):
        ctx = FakeCtx(have={"pipx"})
        ctx.http["https://pypi.org/pypi/yt-dlp/json"] = pypi("yt-dlp", 40, console=True)
        ctx.http["https://pypi.org/pypi/requests/json"] = pypi("requests", 40)
        self.assertEqual([c.name for c in pipx.BACKEND.search(ctx, "yt-dlp")], ["yt-dlp"])
        self.assertEqual(pipx.BACKEND.search(ctx, "requests"), [])
        c = pipx.BACKEND.search(ctx, "yt-dlp")[0]
        out = pipx.BACKEND.install(ctx, c)
        self.assertTrue(out.ok)
        ctx.script(("pipx", "list"), (0, "yt-dlp 2024\nother 1\n"))
        self.assertTrue(pipx.BACKEND.verify(ctx, c)[0])
        self.assertTrue(pipx.BACKEND.uninstall(ctx, undo_of(out)).ok)
        self.assertFalse(pipx.BACKEND.available(FakeCtx()))


class Npm(unittest.TestCase):
    def test_search_install_user_prefix(self):
        ctx = FakeCtx(have={"npm"})
        ctx.http["https://registry.npmjs.org/-/v1/search"] = {"objects": [
            {"package": {"name": "prettier", "version": "3", "description": "formatter"}, "score": {"detail": {"popularity": 0.9}}},
            {"package": {"name": "prettier-weird", "version": "0.0.1"}, "score": {"detail": {"popularity": 0.0}}}]}
        cs = npm.BACKEND.search(ctx, "prettier")
        self.assertEqual([c.tier for c in cs], [TIER_A, TIER_C])
        out = npm.BACKEND.install(ctx, cs[0])
        self.assertTrue(out.ok)
        argv = next(a for a, _ in ctx.calls if a[:2] == ["npm", "install"])
        self.assertIn("--prefix", argv)
        self.assertTrue(argv[argv.index("--prefix") + 1].startswith(ctx.data_dir()))
        self.assertFalse(any(e for _, e in ctx.calls), "npm must never elevate")
        ctx.script(("npm", "ls"), (0, "└── prettier@3"))
        self.assertTrue(npm.BACKEND.verify(ctx, cs[0])[0])
        self.assertTrue(npm.BACKEND.uninstall(ctx, undo_of(out)).ok)

    def test_registry_down(self):
        ctx = FakeCtx(have={"npm"})
        self.assertEqual(npm.BACKEND.search(ctx, "x"), [])


class Vscode(unittest.TestCase):
    OPENVSX = {"extensions": [
        {"namespace": "esbenp", "name": "prettier-vscode", "displayName": "Prettier", "downloadCount": 9_000_000, "verified": True},
        {"namespace": "rando", "name": "prettier-lite", "displayName": "Prettier Lite", "downloadCount": 12}]}

    def ctx(self, have=("code",)):
        c = FakeCtx(have=set(have))
        c.http["https://open-vsx.org/api/-/search"] = self.OPENVSX
        return c

    def test_search_tiers_and_editor_choice(self):
        c = self.ctx(("code", "cursor"))
        cs = vscode_ext.BACKEND.search(c, "prettier for cursor")
        self.assertEqual([x.tier for x in cs], [TIER_A, TIER_C])
        self.assertEqual(cs[0].meta["editor"], "cursor")
        self.assertEqual(vscode_ext.BACKEND.search(c, "prettier extension in vs code")[0].meta["editor"], "code")

    def test_publisher_dot_name_skips_search(self):
        cs = vscode_ext.BACKEND.search(FakeCtx(have={"code"}), "esbenp.prettier-vscode")
        self.assertEqual(cs[0].name, "esbenp.prettier-vscode")

    def test_install_verify_uninstall(self):
        c = self.ctx()
        cand = vscode_ext.BACKEND.search(c, "prettier")[0]
        out = vscode_ext.BACKEND.install(c, cand)
        self.assertTrue(out.ok)
        self.assertTrue(c.ran("code", "--install-extension", "esbenp.prettier-vscode"))
        c.script(("code", "--list-extensions"), (0, "ms-python.python\nEsbenp.Prettier-vscode\n"))
        self.assertTrue(vscode_ext.BACKEND.verify(c, cand)[0])
        self.assertTrue(vscode_ext.BACKEND.uninstall(c, undo_of(out)).ok)
        self.assertTrue(c.ran("code", "--uninstall-extension"))

    def test_failure_and_no_editor(self):
        c = self.ctx()
        cand = vscode_ext.BACKEND.search(c, "prettier")[0]
        c.script(("code", "--install-extension"), (1, "Failed Installing extensions"))
        self.assertFalse(vscode_ext.BACKEND.install(c, cand).ok)
        self.assertFalse(vscode_ext.BACKEND.available(FakeCtx()))


class Fonts(unittest.TestCase):
    ENTRIES = [{"name": "Roboto[wdth,wght].ttf", "download_url": "https://raw.githubusercontent.com/google/fonts/main/ofl/roboto/Roboto%5Bwdth,wght%5D.ttf"},
               {"name": "OFL.txt", "download_url": "https://x/OFL.txt"}]

    def test_search_exact_family_and_slug(self):
        ctx = FakeCtx()
        ctx.http["https://api.github.com/repos/google/fonts/contents/ofl/robotoslab"] = self.ENTRIES
        cs = font.BACKEND.search(ctx, "the Roboto Slab font")
        self.assertEqual((cs[0].name, cs[0].tier), ("robotoslab", TIER_A))
        self.assertEqual([f[0] for f in cs[0].meta["files"]], ["Roboto[wdth,wght].ttf"])
        self.assertEqual(font.BACKEND.search(ctx, "nonexistent font"), [])

    def test_linux_install_to_user_dir_and_refresh_cache(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"XDG_DATA_HOME": home}):
            ctx = FakeCtx()
            ctx.http["https://api.github.com/repos/google/fonts/contents/ofl/roboto"] = self.ENTRIES
            c = font.BACKEND.search(ctx, "roboto")[0]
            out = font.BACKEND.install(ctx, c)
            self.assertTrue(out.ok, out)
            dest = os.path.join(home, "fonts", "nimbus", "roboto")
            self.assertTrue(os.path.exists(os.path.join(dest, "Roboto[wdth,wght].ttf")))
            self.assertTrue(ctx.ran("fc-cache"))
            self.assertFalse(any(e for _, e in ctx.calls))
            ctx.script(("fc-list",), (0, "Roboto\nNoto Sans\n"))
            self.assertTrue(font.BACKEND.verify(ctx, c)[0])
            self.assertEqual(out.undo["remove_argv"][0], ["rm", "-rf", dest])

    def test_windows_install_registers_per_user(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"LOCALAPPDATA": home}):
            ctx = FakeCtx(os="windows")
            ctx.http["https://api.github.com/repos/google/fonts/contents/ofl/inter"] = [
                {"name": "Inter.ttf", "download_url": "https://x/Inter.ttf"}]
            c = font.BACKEND.search(ctx, "inter")[0]
            out = font.BACKEND.install(ctx, c)
            self.assertTrue(out.ok)
            self.assertTrue(os.path.exists(os.path.join(home, "Microsoft", "Windows", "Fonts", "Inter.ttf")))
            ps = next(a for a, _ in ctx.calls if a[0] == "powershell")
            self.assertIn("HKCU:", ps[-1])
            self.assertTrue(font.BACKEND.verify(ctx, c)[0])

    def test_download_failure(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"XDG_DATA_HOME": home}):
            ctx = FakeCtx()
            ctx.http["https://api.github.com/repos/google/fonts/contents/ofl/roboto"] = self.ENTRIES
            ctx.download = mock.Mock(side_effect=OSError("net"))
            self.assertFalse(font.BACKEND.install(ctx, font.BACKEND.search(ctx, "roboto")[0]).ok)


class ChromeExt(unittest.TestCase):
    def setUp(self):
        p = mock.patch("installer.backends.chrome_ext.time.sleep")
        p.start()
        self.addCleanup(p.stop)

    def test_known_extension_needs_no_store_search(self):
        b = FakeBridge()
        cs = chrome_ext.BACKEND.search(FakeCtx(bridge=b), "dark reader")
        self.assertEqual(cs[0].name, "eimadpbcbfnmbkopoojfekhnkhdbieeh")
        self.assertEqual(cs[0].tier, TIER_A)
        self.assertEqual(b.calls, [])

    def test_store_url_and_id_in_query(self):
        ctx = FakeCtx(bridge=FakeBridge())
        cs = chrome_ext.BACKEND.search(ctx, "https://chromewebstore.google.com/detail/some-tool/" + "a" * 32)
        self.assertEqual(cs[0].name, "a" * 32)
        self.assertEqual(cs[0].meta["slug"], "some-tool")

    def test_store_search_through_bridge(self):
        b = FakeBridge({"/search/": {"elements": [{"n": 1, "text": "Cool Tool", "href": "/detail/cool-tool/" + "b" * 32}]}})
        cs = chrome_ext.BACKEND.search(FakeCtx(bridge=b), "cool tool")
        self.assertEqual([c.name for c in cs], ["b" * 32])
        self.assertEqual(cs[0].title, "Cool Tool")

    def test_unavailable_without_bridge(self):
        self.assertFalse(chrome_ext.BACKEND.available(FakeCtx()))
        self.assertTrue(chrome_ext.BACKEND.available(FakeCtx(bridge=FakeBridge())))

    def test_install_clicks_add_and_never_the_native_bubble(self):
        eid = "eimadpbcbfnmbkopoojfekhnkhdbieeh"
        b = FakeBridge({eid: {"elements": [{"n": 7, "text": "Add to Chrome"}]}})
        b.after_click = {"elements": [{"n": 8, "text": "Remove from Chrome"}]}
        ctx = FakeCtx(bridge=b)
        cand = chrome_ext.BACKEND.search(ctx, "dark reader")[0]
        out = chrome_ext.BACKEND.install(ctx, cand)
        self.assertTrue(out.ok)
        clicks = [kw for op, kw in b.calls if op == "click"]
        self.assertEqual(clicks, [{"n": 7}])
        self.assertIn("Chrome's prompt", out.summary)
        self.assertTrue(chrome_ext.BACKEND.verify(ctx, cand, wait=0)[0])

    def test_verify_times_out_when_user_dismisses_prompt(self):
        b = FakeBridge({"x": {"elements": [{"n": 7, "text": "Add to Chrome"}]}})
        ctx = FakeCtx(bridge=b)
        cand = chrome_ext.BACKEND._cand("c" * 32, "x", "X")
        b.url = "https://chromewebstore.google.com/detail/x/" + "c" * 32
        ok, why = chrome_ext.BACKEND.verify(ctx, cand, wait=0)
        self.assertFalse(ok)
        self.assertIn("prompt", why)
        self.assertTrue(chrome_ext.BACKEND.no_retry)

    def test_already_installed(self):
        eid = "d" * 32
        b = FakeBridge({eid: {"elements": [{"n": 1, "text": "Remove from Chrome"}]}})
        out = chrome_ext.BACKEND.install(FakeCtx(bridge=b), chrome_ext.BACKEND._cand(eid, "t", "T"))
        self.assertIn("already", out.summary)
        self.assertFalse([1 for op, _ in b.calls if op == "click"])

    def test_no_add_button(self):
        b = FakeBridge({"e" * 32: {"elements": [{"n": 1, "text": "Something else"}]}})
        out = chrome_ext.BACKEND.install(FakeCtx(bridge=b), chrome_ext.BACKEND._cand("e" * 32, "t", "T"))
        self.assertFalse(out.ok)

    def test_uninstall_clicks_remove(self):
        eid = "f" * 32
        b = FakeBridge({eid: {"elements": [{"n": 3, "text": "Remove from Chrome"}]}})
        ctx = FakeCtx(bridge=b)
        out = chrome_ext.BACKEND.install(ctx, chrome_ext.BACKEND._cand(eid, "t", "T"))
        self.assertIsNone(out.undo)  # it was there before us, so there is nothing to undo
        rec = UndoRecord("chrome-ext", eid, "linux", [], note=f"https://chromewebstore.google.com/detail/t/{eid}")
        self.assertTrue(chrome_ext.BACKEND.uninstall(ctx, rec).ok)
        self.assertTrue([1 for op, kw in b.calls if op == "click" and kw == {"n": 3}])


def zxp(signed=False, evil=False):
    bio = io.BytesIO()
    with zipfile.ZipFile(bio, "w") as z:
        z.writestr("CSXS/manifest.xml", '<ExtensionManifest ExtensionBundleId="com.x.panel" Version="7.0"/>')
        z.writestr("index.html", "<html/>")
        if signed:
            z.writestr("META-INF/signatures.xml", "<x/>")
        if evil:
            z.writestr("../../escape.txt", "x")
    return bio.getvalue()


class Adobe(unittest.TestCase):
    def test_only_on_windows(self):
        self.assertEqual(adobe_ext.BACKEND.os, ("windows",))

    def test_search_direct_zxp_url_trust(self):
        ctx = FakeCtx(os="windows")
        gh = adobe_ext.BACKEND.search(ctx, "install https://github.com/a/b/releases/download/v1/panel.zxp")[0]
        other = adobe_ext.BACKEND.search(ctx, "install https://shady.example/panel.zxp")[0]
        self.assertEqual((gh.tier, other.tier), (TIER_B, TIER_C))
        self.assertIn("unknown website", other.why_tier)

    def test_search_github_releases(self):
        ctx = FakeCtx(os="windows")
        ctx.http["https://api.github.com/search/repositories"] = {"items": [
            {"full_name": "a/panel", "name": "panel", "stargazers_count": 400, "description": "Premiere panel"},
            {"full_name": "a/noasset", "name": "noasset", "stargazers_count": 400}]}
        ctx.http["https://api.github.com/repos/a/panel/releases/latest"] = {"assets": [
            {"name": "panel.zxp", "browser_download_url": "https://github.com/a/panel/releases/download/v1/panel.zxp"}]}
        ctx.http["https://api.github.com/repos/a/noasset/releases/latest"] = {"assets": []}
        cs = adobe_ext.BACKEND.search(ctx, "premiere plugin panel")
        self.assertEqual([c.name for c in cs], ["a/panel"])
        self.assertEqual(cs[0].tier, TIER_B)

    def install(self, data, tmp):
        ctx = FakeCtx(os="windows", data_dir=tmp)
        url = "https://github.com/a/b/releases/download/v1/panel.zxp"
        ctx.files[url] = data
        cand = adobe_ext.BACKEND.search(ctx, f"install {url}")[0]
        return ctx, cand, adobe_ext.BACKEND.install(ctx, cand)

    def test_unsigned_panel_unzips_and_sets_debug_flag(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"APPDATA": tmp}):
            ctx, cand, out = self.install(zxp(), tmp)
            self.assertTrue(out.ok, out)
            self.assertTrue(os.path.exists(os.path.join(tmp, "Adobe", "CEP", "extensions", "panel", "CSXS", "manifest.xml")))
            self.assertEqual(adobe_ext.bundle_id(os.path.join(tmp, "Adobe", "CEP", "extensions", "panel")), "com.x.panel")
            regs = [a for a, _ in ctx.calls if a[0] == "reg"]
            self.assertEqual(len(regs), 4)
            self.assertIn("PlayerDebugMode", regs[0])
            self.assertTrue(adobe_ext.BACKEND.verify(ctx, cand)[0])

    def test_signed_panel_needs_no_debug_flag(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"APPDATA": tmp}):
            ctx, _, out = self.install(zxp(signed=True), tmp)
            self.assertTrue(out.ok)
            self.assertFalse([a for a, _ in ctx.calls if a[0] == "reg"])

    def test_zip_slip_blocked(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"APPDATA": tmp}):
            _, _, out = self.install(zxp(evil=True), tmp)
            self.assertFalse(out.ok)
            self.assertFalse(os.path.exists(os.path.join(tmp, "escape.txt")))

    def test_not_a_zip(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"APPDATA": tmp}):
            self.assertFalse(self.install(b"nope", tmp)[2].ok)


class GithubRepo(unittest.TestCase):
    REPO = {"full_name": "foo/bar", "name": "bar", "stargazers_count": 5, "clone_url": "https://github.com/foo/bar.git", "description": "d"}

    def test_exact_owner_name_is_tier_b_search_by_text_needs_stars(self):
        ctx = FakeCtx(have={"git"})
        ctx.http["https://api.github.com/repos/foo/bar"] = self.REPO
        self.assertEqual(github_repo.BACKEND.search(ctx, "foo/bar")[0].tier, TIER_B)
        ctx.http["https://api.github.com/search/repositories"] = {"items": [self.REPO, dict(self.REPO, full_name="big/one", stargazers_count=9000)]}
        cs = github_repo.BACKEND.search(ctx, "some tool")
        self.assertEqual([c.tier for c in cs], [TIER_C, TIER_B])

    def test_url_form(self):
        ctx = FakeCtx(have={"git"})
        ctx.http["https://api.github.com/repos/foo/bar"] = self.REPO
        self.assertEqual(github_repo.BACKEND.search(ctx, "foo/bar")[0].name, "foo/bar")

    def test_clone_detect_python_and_undo(self):
        ctx = FakeCtx(have={"git", "python3"})
        cand = github_repo.BACKEND._cand(self.REPO, exact=True)

        def on_run(argv, cwd):
            if argv[:2] == ["git", "clone"]:
                os.makedirs(os.path.join(argv[-1], ".git"))
                open(os.path.join(argv[-1], "requirements.txt"), "w").close()
        ctx.on_run = on_run
        out = github_repo.BACKEND.install(ctx, cand)
        self.assertTrue(out.ok, out)
        self.assertTrue(ctx.ran("python3", "-m", "venv"))
        self.assertTrue([a for a, _ in ctx.calls if "-r" in a and "requirements.txt" in a])
        self.assertTrue(github_repo.BACKEND.verify(ctx, cand)[0])
        self.assertEqual(out.undo["remove_argv"][0][:2], ["rm", "-rf"])
        self.assertFalse(any(e for _, e in ctx.calls))

    def test_node_repo_skips_install_scripts(self):
        ctx = FakeCtx(have={"git", "npm"})
        cand = github_repo.BACKEND._cand(self.REPO, exact=True)

        def on_run(argv, cwd):
            if argv[:2] == ["git", "clone"]:
                os.makedirs(os.path.join(argv[-1], ".git"))
                open(os.path.join(argv[-1], "package.json"), "w").close()
        ctx.on_run = on_run
        self.assertTrue(github_repo.BACKEND.install(ctx, cand).ok)
        self.assertTrue(ctx.ran("npm", "install", "--ignore-scripts"))

    def test_delegates_to_repo_setup_when_wired(self):
        calls = []

        class Svc:
            def act(self, a):
                calls.append(a)
                return "Setting up foo/bar"
        ctx = FakeCtx(have={"git"})
        ctx.extras["repo_setup"] = Svc()
        cand = github_repo.BACKEND._cand(self.REPO, exact=True)
        out = github_repo.BACKEND.install(ctx, cand)
        self.assertTrue(out.ok)
        self.assertEqual(calls[0]["what"], "setup")
        self.assertFalse(ctx.ran("git"))
        self.assertTrue(github_repo.BACKEND.verify(ctx, cand)[0])

    def test_clone_failure(self):
        ctx = FakeCtx(have={"git"})
        ctx.script(("git", "clone"), (128, "fatal: repository not found"))
        out = github_repo.BACKEND.install(ctx, github_repo.BACKEND._cand(self.REPO, exact=True))
        self.assertFalse(out.ok)
        self.assertIn("fatal", out.detail)


if __name__ == "__main__":
    unittest.main()
