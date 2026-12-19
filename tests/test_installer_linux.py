"""Linux installer backends and the polkit helper. FakeCtx only: nothing real is installed, no sudo/pkexec runs."""
import os
import sys
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from installer import elevate_linux as el  # noqa: E402
from installer.backends import aur, appimage, cargo, discover, flatpak, pacman  # noqa: E402
from installer.types import TIER_A, TIER_B, TIER_C, Candidate, UndoRecord  # noqa: E402


class FakeCtx:
    os = "linux"

    def __init__(self, rules=None, have=(), http=None, agent=True, tmp=None):
        self.rules = list(rules or [])   # (argv prefix tuple, (rc, out)) first match wins
        self.have_set = set(have)
        self.http = http or {}
        self.agent = agent
        self.calls = []
        self.downloads = []
        self.events = []
        self.tmp = tmp or tempfile.mkdtemp()
        self.elf = b"\x7fELF" + b"\0" * 32

    def run(self, argv, *, elevate=False, timeout=600, env=None, cwd=None):
        self.calls.append({"argv": list(argv), "elevate": elevate, "cwd": cwd})
        if argv[0] == "pgrep":
            return (0, "123") if self.agent else (1, "")
        for prefix, res in self.rules:
            if tuple(argv[:len(prefix)]) == tuple(prefix):
                return res(argv) if callable(res) else res
        return 0, ""

    def have(self, exe):
        return exe in self.have_set

    def progress(self, text, frac=None):
        self.events.append((text, frac))

    def http_json(self, url, *, timeout=15):
        for k, v in self.http.items():
            if url.startswith(k):
                if isinstance(v, Exception):
                    raise v
                return v
        raise OSError("no fixture for " + url)

    def download(self, url, dest, *, sha256=""):
        self.downloads.append((url, dest, sha256))
        with open(dest, "wb") as f:
            f.write(self.elf if dest.endswith(".AppImage") else b"")
        return dest

    def data_dir(self):
        return self.tmp

    def bridge(self):
        return None

    def argvs(self):
        return [c["argv"] for c in self.calls if c["argv"][0] != "pgrep"]

    def elevated(self):
        return [c["argv"] for c in self.calls if c["elevate"]]


PACMAN_SS = """extra/obs-studio 31.0.1-1 [installed]
    Free, open source software for live streaming and recording
extra/obs-studio-browser 31.0.1-1
    Browser source plugin for OBS
chaotic-aur/obs-studio-git 31.1.r1-1
    OBS git build
"""


class Elevate(unittest.TestCase):
    def test_agent_detection(self):
        self.assertTrue(el.polkit_agent_running(FakeCtx(agent=True)))
        self.assertFalse(el.polkit_agent_running(FakeCtx(agent=False)))

    def test_no_agent_returns_terminal_command_and_runs_nothing(self):
        ctx = FakeCtx(agent=False, have={"pkexec"})
        r = el.run_root(ctx, ["pacman", "-S", "--needed", "foo bar"])
        self.assertEqual(r.rc, -1)
        self.assertEqual(r.needs_terminal, "sudo pacman -S --needed 'foo bar'")
        self.assertEqual(ctx.elevated(), [])

    def test_no_pkexec_binary_is_terminal_fallback(self):
        ctx = FakeCtx(agent=True, have=set())
        self.assertTrue(el.run_root(ctx, ["pacman", "-Syu"]).needs_terminal)

    def test_elevated_run_uses_flag_not_sudo_in_argv(self):
        ctx = FakeCtx(have={"pkexec"})
        r = el.run_root(ctx, ["pacman", "-Rs", "x"])
        self.assertTrue(r.ok)
        self.assertEqual(ctx.elevated(), [["pacman", "-Rs", "x"]])

    def test_refuses_pre_wrapped_commands(self):
        for w in ("sudo", "pkexec"):
            with self.assertRaises(ValueError):
                el.run_root(FakeCtx(have={"pkexec"}), [w, "ls"])

    def test_dismissed_dialog_is_cancel_not_error(self):
        ctx = FakeCtx([(("pacman",), (126, ""))], have={"pkexec"})
        r = el.run_root(ctx, ["pacman", "-S", "x"])
        self.assertTrue(r.cancelled)
        self.assertIn("cancelled", el.failure_outcome("Installing X", r).summary)

    def test_lock_message(self):
        r = el.RootResult(1, "error: failed to init transaction (unable to lock database)")
        self.assertIn("another package manager", el.failure_outcome("Installing X", r).summary)

    def test_never_reads_a_password(self):
        with open(el.__file__) as f:
            src = f.read()
        for bad in ("getpass", "input(", "stdin", "password="):
            self.assertNotIn(bad, src)


class Registry(unittest.TestCase):
    def test_linux_backends_discovered(self):
        kinds = {b.kind for b in discover("linux")}
        self.assertTrue({"pacman", "aur", "flatpak", "appimage", "cargo"} <= kinds)
        linux_only = {"pacman", "aur", "flatpak", "appimage"}
        self.assertEqual({b.kind for b in discover("windows")} & linux_only, set())


class Pacman(unittest.TestCase):
    def test_parse_and_rank(self):
        ctx = FakeCtx([(("pacman", "-Ss"), (0, PACMAN_SS))])
        c = pacman.BACKEND.search(ctx, "obs studio")
        self.assertEqual(c[0].name, "obs-studio")
        self.assertEqual(c[0].tier, TIER_A)
        self.assertTrue(c[0].meta["installed"])
        third = [x for x in c if x.name == "obs-studio-git"][0]
        self.assertEqual(third.tier, TIER_B)
        self.assertLess(third.score, c[0].score)

    def test_search_no_match(self):
        self.assertEqual(pacman.BACKEND.search(FakeCtx([(("pacman", "-Ss"), (1, ""))]), "zzzz"), [])

    def test_install_goes_through_elevate_and_records_undo(self):
        ctx = FakeCtx([(("pacman", "-Qq"), (1, ""))], have={"pkexec"})
        cand = Candidate("pacman", "obs-studio", "OBS Studio", "extra")
        out = pacman.BACKEND.install(ctx, cand)
        self.assertTrue(out.ok)
        self.assertEqual(ctx.elevated(), [["pacman", "-S", "--needed", "--noconfirm", "--", "obs-studio"]])
        self.assertEqual(out.undo["remove_argv"], [["pacman", "-Rs", "--noconfirm", "--", "obs-studio"]])
        self.assertTrue(out.undo["elevate"])

    def test_already_installed_has_no_undo(self):
        ctx = FakeCtx([(("pacman", "-Qq"), (0, "obs-studio"))], have={"pkexec"})
        out = pacman.BACKEND.install(ctx, Candidate("pacman", "obs-studio", "OBS Studio", "extra"))
        self.assertTrue(out.ok)
        self.assertIsNone(out.undo)
        self.assertEqual(ctx.elevated(), [])

    def test_no_agent_gives_needs_terminal(self):
        ctx = FakeCtx([(("pacman", "-Qq"), (1, ""))], have={"pkexec"}, agent=False)
        out = pacman.BACKEND.install(ctx, Candidate("pacman", "ffmpeg", "FFmpeg", "extra"))
        self.assertFalse(out.ok)
        self.assertEqual(out.needs_terminal, "sudo pacman -S --needed --noconfirm -- ffmpeg")

    def test_rejects_option_like_names(self):
        ctx = FakeCtx(have={"pkexec"})
        out = pacman.BACKEND.install(ctx, Candidate("pacman", "--overwrite=*", "x", "extra"))
        self.assertFalse(out.ok)
        self.assertEqual(ctx.elevated(), [])

    def test_verify(self):
        ok = FakeCtx([(("pacman", "-Qq"), (0, ""))], have={"ffmpeg"})
        self.assertTrue(pacman.BACKEND.verify(ok, Candidate("pacman", "ffmpeg"))[0])
        bad = FakeCtx([(("pacman", "-Qq"), (1, ""))])
        self.assertFalse(pacman.BACKEND.verify(bad, Candidate("pacman", "ffmpeg"))[0])

    def test_critical_package_not_removed(self):
        ctx = FakeCtx(have={"pkexec"})
        u = UndoRecord("pacman", "glibc", "linux", [["pacman", "-Rs", "glibc"]], True)
        self.assertFalse(pacman.BACKEND.uninstall(ctx, u).ok)
        self.assertEqual(ctx.elevated(), [])

    def test_uninstall(self):
        ctx = FakeCtx(have={"pkexec"})
        u = UndoRecord("pacman", "obs-studio", "linux", [["pacman", "-Rs", "--noconfirm", "--", "obs-studio"]], True)
        self.assertTrue(pacman.BACKEND.uninstall(ctx, u).ok)
        self.assertEqual(len(ctx.elevated()), 1)


NOW = 1_800_000_000


class Aur(unittest.TestCase):
    def setUp(self):
        self._now = aur._now
        aur._now = lambda: NOW

    def tearDown(self):
        aur._now = self._now

    def test_tiers(self):
        self.assertEqual(aur.tier_for(300, NOW - 86400, 0, "bob")[0], TIER_B)
        self.assertEqual(aur.tier_for(10, NOW - 86400, 0, "bob")[0], TIER_C)
        self.assertEqual(aur.tier_for(300, NOW - 400 * 86400, 0, "bob")[0], TIER_C)
        self.assertEqual(aur.tier_for(300, NOW - 86400, 1700000000, "bob")[0], TIER_C)
        self.assertEqual(aur.tier_for(300, NOW - 86400, 0, None)[0], TIER_C)
        self.assertIn("10 votes", aur.tier_for(10, NOW, 0, "b")[1])

    def test_search_ranks_exact_and_sets_tier(self):
        rpc = {"results": [
            {"Name": "spotify-git", "NumVotes": 20, "Popularity": 0.1, "LastModified": NOW - 10, "Maintainer": "a"},
            {"Name": "spotify", "NumVotes": 1500, "Popularity": 9.5, "LastModified": NOW - 100, "Maintainer": "a", "Version": "1.2-1"},
            {"Name": "--bad", "NumVotes": 9999, "LastModified": NOW, "Maintainer": "a"},
        ]}
        ctx = FakeCtx(http={"https://aur.archlinux.org/rpc/v5/search/spotify": rpc})
        c = aur.BACKEND.search(ctx, "spotify")
        self.assertEqual([x.name for x in c], ["spotify", "spotify-git"])
        self.assertEqual(c[0].tier, TIER_B)
        self.assertEqual(c[1].tier, TIER_C)
        self.assertTrue(c[1].why_tier)

    def test_search_network_failure_is_empty(self):
        self.assertEqual(aur.BACKEND.search(FakeCtx(), "x"), [])

    def test_parse_deps(self):
        si = "pkgbase = foo\n\tdepends = glibc\n\tdepends = qt6-base>=6.5\n\tmakedepends = cmake\n\tdepends = glibc\n\tsource = x\n"
        self.assertEqual(aur.parse_deps(si), ["glibc", "qt6-base>=6.5", "cmake"])

    def _install_ctx(self, missing="", agent=True, makepkg_rc=0):
        rules = [
            (("pacman", "-Qq"), (1, "")),
            (("test", "-d"), (1, "")),
            (("makepkg", "--printsrcinfo"), (0, "pkgbase = foo\n\tdepends = qt6-base\n\tmakedepends = cmake\n")),
            (("pacman", "-T"), (127, missing) if missing else (0, "")),
            (("makepkg", "--noconfirm"), (makepkg_rc, "build log")),
            (("makepkg", "--packagelist"), (0, "/w/foo-1-1-x86_64.pkg.tar.zst\n/w/foo-debug-1-1-x86_64.pkg.tar.zst\n")),
        ]
        return FakeCtx(rules, have={"pkexec", "git", "makepkg", "pacman"}, agent=agent)

    def test_build_as_user_install_via_polkit(self):
        ctx = self._install_ctx(missing="cmake")
        out = aur.BACKEND.install(ctx, Candidate("aur", "foo", "Foo", "aur", TIER_B))
        self.assertTrue(out.ok, out.detail)
        elev = ctx.elevated()
        self.assertEqual(elev[0][:5], ["pacman", "-S", "--needed", "--noconfirm", "--asdeps"])
        self.assertIn("cmake", elev[0])
        self.assertEqual(elev[1], ["pacman", "-U", "--noconfirm", "--needed", "--", "/w/foo-1-1-x86_64.pkg.tar.zst"])
        build = [c for c in ctx.calls if c["argv"][:2] == ["makepkg", "--noconfirm"]][0]
        self.assertFalse(build["elevate"])
        self.assertTrue(build["cwd"].endswith("/aur/foo"))
        clone = [a for a in ctx.argvs() if a[:2] == ["git", "clone"]][0]
        self.assertIn("https://aur.archlinux.org/foo.git", clone)
        self.assertEqual(out.undo["remove_argv"], [["pacman", "-Rs", "--noconfirm", "--", "foo"]])

    def test_no_missing_deps_skips_dep_install(self):
        ctx = self._install_ctx()
        self.assertTrue(aur.BACKEND.install(ctx, Candidate("aur", "foo", "Foo", "aur")).ok)
        self.assertEqual(len(ctx.elevated()), 1)

    def test_build_failure_never_elevates_install(self):
        ctx = self._install_ctx(makepkg_rc=4)
        out = aur.BACKEND.install(ctx, Candidate("aur", "foo", "Foo", "aur"))
        self.assertFalse(out.ok)
        self.assertEqual(ctx.elevated(), [])

    def test_no_agent_after_build_gives_terminal_command(self):
        ctx = self._install_ctx(agent=False)
        out = aur.BACKEND.install(ctx, Candidate("aur", "foo", "Foo", "aur"))
        self.assertFalse(out.ok)
        self.assertTrue(out.needs_terminal.startswith("sudo pacman -U"))

    def test_aur_only_dependency_message(self):
        ctx = self._install_ctx(missing="somelib")
        ctx.rules.insert(0, (("pacman", "-S"), (1, "error: target not found: somelib")))
        out = aur.BACKEND.install(ctx, Candidate("aur", "foo", "Foo", "aur"))
        self.assertFalse(out.ok)
        self.assertIn("other AUR packages", out.summary)

    def test_bad_name_rejected(self):
        self.assertFalse(aur.BACKEND.install(FakeCtx(), Candidate("aur", "../x", "x", "aur")).ok)


FLATHUB_ROWS = "com.obsproject.Studio\tOBS Studio\tLive streaming\t31.0\norg.example.ObsTool\tObs Tool\tmisc\t1.0\n"


class Flatpak(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(len(flatpak.parse_search(FLATHUB_ROWS + "garbage line\n")), 2)

    def test_search_marks_verified_as_tier_a(self):
        ctx = FakeCtx([(("flatpak", "remotes"), (0, "flathub\n")), (("flatpak", "search"), (0, FLATHUB_ROWS))],
                      http={"https://flathub.org/api/v2/appstream/com.obsproject.Studio":
                            {"metadata": {"flathub::verification::verified": "true"}},
                            "https://flathub.org/api/v2/appstream/org.example.ObsTool": {"metadata": {}}})
        c = flatpak.BACKEND.search(ctx, "obs studio")
        self.assertEqual(c[0].name, "com.obsproject.Studio")
        self.assertEqual(c[0].tier, TIER_A)
        self.assertEqual(c[1].tier, TIER_B)

    def test_search_falls_back_to_web_api_without_remote(self):
        ctx = FakeCtx([(("flatpak", "remotes"), (0, ""))],
                      http={"https://flathub.org/api/v1/apps/search/": [{"flatpakAppId": "org.gimp.GIMP", "name": "GIMP", "summary": "img"}]})
        c = flatpak.BACKEND.search(ctx, "gimp")
        self.assertEqual(c[0].name, "org.gimp.GIMP")

    def test_install_is_user_scope_no_root(self):
        ctx = FakeCtx([(("flatpak", "info"), (1, ""))])
        out = flatpak.BACKEND.install(ctx, Candidate("flatpak", "com.obsproject.Studio", "OBS Studio", "flathub"))
        self.assertTrue(out.ok)
        self.assertEqual(ctx.elevated(), [])
        inst = [a for a in ctx.argvs() if a[:2] == ["flatpak", "install"]][0]
        self.assertIn("--user", inst)
        self.assertIn("--noninteractive", inst)
        self.assertFalse(out.undo["elevate"])

    def test_remote_add_failure(self):
        ctx = FakeCtx([(("flatpak", "info"), (1, "")), (("flatpak", "remote-add"), (1, "network down"))])
        self.assertFalse(flatpak.BACKEND.install(ctx, Candidate("flatpak", "a.b.C", "C", "flathub")).ok)

    def test_bad_id(self):
        self.assertFalse(flatpak.BACKEND.install(FakeCtx(), Candidate("flatpak", "--system", "x", "flathub")).ok)

    def test_verify_and_uninstall(self):
        self.assertTrue(flatpak.BACKEND.verify(FakeCtx([(("flatpak", "info"), (0, ""))]), Candidate("flatpak", "a.b.C"))[0])
        self.assertFalse(flatpak.BACKEND.verify(FakeCtx([(("flatpak", "info"), (1, ""))]), Candidate("flatpak", "a.b.C"))[0])
        u = UndoRecord("flatpak", "a.b.C", "linux", [["flatpak", "uninstall", "--user", "-y", "a.b.C"]])
        self.assertTrue(flatpak.BACKEND.uninstall(FakeCtx(), u).ok)


SHA = "a" * 64
FEED = {"items": [
    {"name": "Kdenlive", "description": "Video editor", "links": [{"type": "GitHub", "url": "KDE/kdenlive"}]},
    {"name": "Nosource", "description": "Video thing", "links": [{"type": "Download", "url": "http://x"}]},
]}


def release(digest=None, sidecar=False):
    assets = [
        {"name": "kdenlive-24.AppImage.zsync", "browser_download_url": "https://github.com/z"},
        {"name": "kdenlive-24-aarch64.AppImage", "browser_download_url": "https://github.com/arm"},
        {"name": "kdenlive-24-x86_64.AppImage", "browser_download_url": "https://github.com/KDE/kdenlive/releases/download/v24/kdenlive-24-x86_64.AppImage",
         "size": 123, **({"digest": "sha256:" + SHA} if digest else {})},
    ]
    if sidecar:
        assets.append({"name": "kdenlive-24-x86_64.AppImage.sha256", "browser_download_url": "https://github.com/sum"})
    return {"assets": assets}


class AppImage(unittest.TestCase):
    def setUp(self):
        self.xdg = tempfile.mkdtemp()
        os.environ["XDG_DATA_HOME"] = self.xdg
        self._machine = appimage.platform.machine
        appimage.platform.machine = lambda: "x86_64"

    def tearDown(self):
        appimage.platform.machine = self._machine
        os.environ.pop("XDG_DATA_HOME", None)

    def _ctx(self, rel):
        return FakeCtx(http={appimage.FEED: FEED, "https://api.github.com/repos/KDE/kdenlive/releases/latest": rel})

    def test_pick_asset_skips_zsync_and_other_arch(self):
        a = appimage.pick_asset(release()["assets"], "x86_64")
        self.assertTrue(a["name"].endswith("x86_64.AppImage"))
        self.assertTrue(appimage.pick_asset(release()["assets"], "aarch64")["name"].endswith("aarch64.AppImage"))

    def test_checksum_makes_tier_b(self):
        c = appimage.BACKEND.search(self._ctx(release(digest=True)), "kdenlive")
        self.assertEqual(len(c), 1)
        self.assertEqual(c[0].tier, TIER_B)
        self.assertEqual(c[0].meta["sha256"], SHA)
        self.assertEqual(c[0].name, "KDE/kdenlive")

    def test_no_checksum_is_tier_c_with_reason(self):
        c = appimage.BACKEND.search(self._ctx(release()), "kdenlive")
        self.assertEqual(c[0].tier, TIER_C)
        self.assertIn("no published checksum", c[0].why_tier)

    def test_sidecar_checksum(self):
        ctx = self._ctx(release(sidecar=True))
        def dl(url, dest, sha256=""):
            with open(dest, "w") as f:
                f.write(f"{SHA}  kdenlive-24-x86_64.AppImage\n")
        ctx.download = dl
        c = appimage.BACKEND.search(ctx, "kdenlive")
        self.assertEqual(c[0].tier, TIER_B)

    def test_skips_entries_without_github(self):
        self.assertEqual(appimage.BACKEND.search(self._ctx(release(digest=True)), "nosource"), [])

    def test_install_downloads_with_hash_writes_desktop_entry(self):
        ctx = self._ctx(release(digest=True))
        cand = appimage.BACKEND.search(ctx, "kdenlive")[0]
        out = appimage.BACKEND.install(ctx, cand)
        self.assertTrue(out.ok, out.detail)
        self.assertEqual(ctx.downloads[0][2], SHA)
        dest = os.path.join(ctx.tmp, "apps", "kdenlive.AppImage")
        self.assertTrue(os.access(dest, os.X_OK))
        desk = os.path.join(self.xdg, "applications", "nimbus-kdenlive.desktop")
        with open(desk) as f:
            self.assertIn(f'Exec="{dest}"', f.read())
        self.assertTrue(appimage.BACKEND.verify(ctx, cand)[0])
        self.assertEqual(out.undo["remove_argv"], [["rm", "-f", dest], ["rm", "-f", desk]])
        self.assertEqual(ctx.elevated(), [])

    def test_hash_mismatch_fails_cleanly(self):
        ctx = self._ctx(release(digest=True))
        cand = appimage.BACKEND.search(ctx, "kdenlive")[0]
        def boom(url, dest, sha256=""):
            raise ValueError("sha256 mismatch")
        ctx.download = boom
        out = appimage.BACKEND.install(ctx, cand)
        self.assertFalse(out.ok)
        self.assertIn("mismatch", out.detail)

    def test_verify_rejects_non_elf(self):
        ctx = self._ctx(release(digest=True))
        cand = appimage.BACKEND.search(ctx, "kdenlive")[0]
        def dl(url, dest, sha256=""):
            with open(dest, "wb") as f:
                f.write(b"<html>")
        ctx.download = dl
        appimage.BACKEND.install(ctx, cand)
        ok, why = appimage.BACKEND.verify(ctx, cand)
        self.assertFalse(ok)
        self.assertIn("ELF", why)

    def test_refuses_plain_http(self):
        out = appimage.BACKEND.install(FakeCtx(), Candidate("appimage", "a/b", "B", meta={"url": "http://x/b.AppImage"}))
        self.assertFalse(out.ok)


CRATES = {"crates": [
    {"name": "ripgrep", "downloads": 90_000_000, "max_stable_version": "14.1.0", "description": "grep"},
    {"name": "ripgrep_all", "downloads": 300_000, "max_version": "0.10.6", "description": "rga"},
    {"name": "rg-tiny", "downloads": 40, "max_version": "0.1.0", "description": "x"},
]}


class Cargo(unittest.TestCase):
    def test_tiers_and_rank(self):
        ctx = FakeCtx(http={"https://crates.io/api/v1/crates": CRATES})
        c = cargo.BACKEND.search(ctx, "ripgrep")
        self.assertEqual(c[0].name, "ripgrep")
        self.assertEqual(c[0].tier, TIER_A)
        self.assertEqual({x.name: x.tier for x in c}["ripgrep_all"], TIER_B)
        self.assertEqual({x.name: x.tier for x in c}["rg-tiny"], TIER_C)

    def test_install_locked_then_unlocked_retry(self):
        calls = []
        def fake(argv):
            calls.append(argv)
            return (101, "lockfile out of date") if "--locked" in argv else (0, "Installed package `ripgrep`")
        ctx = FakeCtx([(("cargo", "install", "--list"), (0, "")), (("cargo", "install"), fake)])
        out = cargo.BACKEND.install(ctx, Candidate("cargo", "ripgrep"))
        self.assertTrue(out.ok)
        self.assertEqual(len(calls), 2)
        self.assertEqual(out.undo["remove_argv"], [["cargo", "uninstall", "ripgrep"]])
        self.assertEqual(ctx.elevated(), [])

    def test_library_crate_message(self):
        ctx = FakeCtx([(("cargo", "install", "--list"), (0, "")), (("cargo", "install"), (101, "error: there is nothing to install in `serde`"))])
        out = cargo.BACKEND.install(ctx, Candidate("cargo", "serde"))
        self.assertFalse(out.ok)
        self.assertIn("no program", out.summary)

    def test_already_installed(self):
        ctx = FakeCtx([(("cargo", "install", "--list"), (0, "ripgrep v14.1.0:\n    rg\n"))])
        out = cargo.BACKEND.install(ctx, Candidate("cargo", "ripgrep"))
        self.assertTrue(out.ok)
        self.assertIsNone(out.undo)

    def test_verify(self):
        ctx = FakeCtx([(("cargo", "install", "--list"), (0, "ripgrep v14.1.0:\n"))], have={"ripgrep"})
        self.assertTrue(cargo.BACKEND.verify(ctx, Candidate("cargo", "ripgrep"))[0])
        self.assertFalse(cargo.BACKEND.verify(FakeCtx([(("cargo", "install", "--list"), (0, ""))]), Candidate("cargo", "ripgrep"))[0])

    def test_bad_name(self):
        self.assertFalse(cargo.BACKEND.install(FakeCtx(), Candidate("cargo", "--git x")).ok)


class Contract(unittest.TestCase):
    def test_every_backend_has_the_protocol_surface(self):
        for b in (pacman.BACKEND, aur.BACKEND, flatpak.BACKEND, appimage.BACKEND, cargo.BACKEND):
            self.assertEqual(b.os, ("linux",))
            for m in ("available", "search", "install", "verify", "uninstall"):
                self.assertTrue(callable(getattr(b, m)), (b.kind, m))

    def test_available_follows_tools(self):
        self.assertFalse(pacman.BACKEND.available(FakeCtx()))
        self.assertTrue(pacman.BACKEND.available(FakeCtx(have={"pacman"})))
        self.assertFalse(aur.BACKEND.available(FakeCtx(have={"pacman", "git"})))
        self.assertTrue(cargo.BACKEND.available(FakeCtx(have={"cargo"})))


if __name__ == "__main__":
    unittest.main()
