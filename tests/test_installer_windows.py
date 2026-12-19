"""Windows installer backends, run on any OS: a scripted FakeCtx replays recorded tool output.
Nothing here runs winget, scoop, choco, msiexec or PowerShell."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from installer import backends, elevate_win as w
from installer.backends import choco, msi, scoop, store, winget
from installer.types import TIER_A, TIER_B, TIER_C, Candidate, UndoRecord

FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "installer_win")


def fx(name):
    with open(os.path.join(FIX, name), encoding="utf-8") as f:
        return f.read()


class FakeCtx:
    """Scripted Ctx. rules: list of (predicate(argv)->bool, (rc, out) or callable(argv))."""
    os = "windows"

    def __init__(self, tools=("winget", "scoop", "choco", "powershell"), rules=()):
        self.tools, self.rules, self.calls, self.events = set(tools), list(rules), [], []
        self.downloads = []
        self.download_error = None

    def on(self, contains, result):
        self.rules.append((lambda argv, c=contains: c in " ".join(argv), result))

    def run(self, argv, *, elevate=False, timeout=600, env=None, cwd=None):
        self.calls.append((list(argv), elevate))
        for pred, res in self.rules:
            if pred(argv):
                return res(argv) if callable(res) else res
        return (1, "unscripted: " + " ".join(argv))

    def have(self, exe):
        return exe in self.tools

    def progress(self, text, frac=None):
        self.events.append((text, frac))

    def http_json(self, url, *, timeout=15):
        return {}

    def download(self, url, dest, *, sha256=""):
        if self.download_error:
            raise RuntimeError(self.download_error)
        self.downloads.append((url, dest, sha256))
        return dest

    def data_dir(self):
        return os.path.join("data", "nimbus")

    def bridge(self):
        return None

    def ran(self, contains):
        return [(a, e) for a, e in self.calls if contains in " ".join(a)]


class Helpers(unittest.TestCase):
    def test_parse_winget_table_by_header_columns(self):
        rows = w.parse_table(fx("winget_search_obs.txt"))
        self.assertEqual([r["id"] for r in rows],
                         ["OBSProject.OBSStudio", "OBSProject.OBSStudio.Beta", "Obsidian.Obsidian"])
        self.assertEqual(rows[0]["name"], "OBS Studio")
        self.assertEqual(rows[0]["match"], "Tag: recorder")
        self.assertEqual(rows[1]["match"], "")
        self.assertEqual(rows[2]["source"], "winget")

    def test_spinner_and_progress_noise_is_stripped(self):
        self.assertEqual(w.clean_output(fx("winget_search_none.txt")).strip(),
                         "No package found matching input criteria.")

    def test_quote_and_elevation_wrapper(self):
        self.assertEqual(w.ps_quote("it's"), "'it''s'")
        argv = w.wrap_elevated(["msiexec", "/i", r"C:\a b\x.msi", "/qn"])
        self.assertEqual(argv[0], "powershell")
        script = argv[-1]
        self.assertIn("-Verb RunAs", script)
        self.assertIn("exit $p.ExitCode", script)
        self.assertIn('"C:\\a b\\x.msi"', script)

    def test_never_mentions_a_password(self):
        script = w.wrap_elevated(["x.exe"])[-1].lower()
        for bad in ("password", "credential", "securestring", "-runasuser"):
            self.assertNotIn(bad, script)

    def test_split_cmdline(self):
        self.assertEqual(w.split_cmdline('"C:\\Program Files\\a\\un.exe" /S /x="y z"'),
                         ["C:\\Program Files\\a\\un.exe", "/S", "/x=y z"])

    def test_uninstall_argv_variants(self):
        entries = w.parse_uninstall_entries(fx("uninstall_entries.json"))
        self.assertEqual(w.uninstall_argv(entries[1]),
                         ["msiexec", "/x", "{8F7E5B3A-1C2D-4E5F-9A0B-1234567890AB}", "/qn", "/norestart"])
        self.assertEqual(w.uninstall_argv(entries[0]), ["C:\\Program Files\\obs-studio\\uninstall.exe", "/S"])
        self.assertEqual(w.uninstall_argv({"QuietUninstallString": '"a.exe" /silent'}), ["a.exe", "/silent"])
        self.assertIsNone(w.uninstall_argv({}))

    def test_single_registry_object_is_wrapped(self):
        one = json.dumps({"key": "k", "DisplayName": "Solo"})
        self.assertEqual(len(w.parse_uninstall_entries(one)), 1)

    def test_signed_and_unsigned_exit_codes(self):
        self.assertTrue(w.winget_ok(0))
        self.assertTrue(w.winget_ok(-1978335189))  # signed form of 0x8A15002B
        self.assertFalse(w.winget_ok(1))


class Registry(unittest.TestCase):
    def test_windows_backends_are_discovered_and_linux_none(self):
        kinds = {b.kind for b in backends.discover("windows")}
        for k in ("winget", "scoop", "choco", "msi", "store"):
            self.assertIn(k, kinds)
        self.assertFalse({"winget", "scoop", "choco", "msi", "store"} & {b.kind for b in backends.discover("linux")})


class WingetTests(unittest.TestCase):
    def setUp(self):
        self.b = winget.BACKEND

    def test_available_only_when_winget_present(self):
        self.assertTrue(self.b.available(FakeCtx()))
        self.assertFalse(self.b.available(FakeCtx(tools=())))

    def test_search_ranks_exact_first_and_is_tier_a(self):
        ctx = FakeCtx()
        ctx.on("winget search", (0, fx("winget_search_obs.txt")))
        c = self.b.search(ctx, "obs studio", limit=3)
        self.assertEqual(c[0].name, "OBSProject.OBSStudio")
        self.assertTrue(all(x.tier == TIER_A and x.kind == "winget" for x in c))
        self.assertEqual(c[0].title, "OBS Studio")
        self.assertIn("--accept-source-agreements", ctx.calls[0][0])
        self.assertFalse(any(e for _, e in ctx.calls))  # search never elevates

    def test_search_no_match(self):
        ctx = FakeCtx()
        ctx.on("winget search", (0x8A150014, fx("winget_search_none.txt")))
        self.assertEqual(self.b.search(ctx, "zzzzqq"), [])

    def test_install_verify_and_undo(self):
        ctx = FakeCtx()
        ctx.on("winget install", (0, "Successfully installed"))
        ctx.on("winget list", (0, fx("winget_list_obs.txt")))
        cand = Candidate("winget", "OBSProject.OBSStudio", "OBS Studio")
        out = self.b.install(ctx, cand)
        self.assertTrue(out.ok)
        self.assertEqual(out.summary, "Installed OBS Studio via winget")
        argv = ctx.ran("winget install")[0][0]
        for flag in ("--silent", "--exact", "--accept-package-agreements", "--accept-source-agreements"):
            self.assertIn(flag, argv)
        self.assertFalse(ctx.ran("winget install")[0][1])  # winget raises UAC by itself
        self.assertEqual(out.undo["remove_argv"][0][:2], ["winget", "uninstall"])
        self.assertEqual(self.b.verify(ctx, cand)[0], True)
        un = self.b.uninstall(ctx_with(("winget uninstall", (0, "ok"))), UndoRecord(**out.undo))
        self.assertTrue(un.ok)

    def test_already_installed_has_no_undo(self):
        ctx = FakeCtx()
        ctx.on("winget install", (-1978335135, "Found an existing package already installed"))  # 0x8A150061
        out = self.b.install(ctx, Candidate("winget", "A.B", "AB"))
        self.assertTrue(out.ok)
        self.assertIsNone(out.undo)
        self.assertTrue(out.summary.startswith("Already installed"))

    def test_failure_returns_log_tail(self):
        ctx = FakeCtx()
        ctx.on("winget install", (1, "line1\nInstaller hash does not match"))
        out = self.b.install(ctx, Candidate("winget", "A.B", "AB"))
        self.assertFalse(out.ok)
        self.assertIn("hash does not match", out.detail)
        self.assertIsNone(out.undo)

    def test_verify_false_when_not_listed(self):
        ctx = FakeCtx()
        ctx.on("winget list", (0x8A15002D, "No installed package found matching input criteria."))
        self.assertFalse(self.b.verify(ctx, Candidate("winget", "A.B"))[0])


def ctx_with(*pairs):
    c = FakeCtx()
    for k, v in pairs:
        c.on(k, v)
    return c


class StoreTests(unittest.TestCase):
    def test_store_uses_msstore_source_and_tier_a(self):
        b = store.BACKEND
        ctx = ctx_with(("winget search", (0, fx("msstore_search.txt"))),
                       ("winget install", (0, "ok")))
        c = b.search(ctx, "obs")
        self.assertEqual((c[0].kind, c[0].tier, c[0].name), ("store", TIER_A, "9NBLGGH4NNS1"))
        self.assertIn("msstore", ctx.calls[0][0])
        out = b.install(ctx, c[0])
        self.assertIn("msstore", ctx.ran("winget install")[0][0])
        self.assertEqual(out.undo["kind"], "store")
        self.assertIn("Microsoft Store", out.summary)


class ScoopTests(unittest.TestCase):
    def test_parse_both_output_shapes(self):
        new = scoop.parse_search(fx("scoop_search_new.txt"))
        old = scoop.parse_search(fx("scoop_search_old.txt"))
        self.assertEqual([(r["name"], r["bucket"]) for r in new], [("obs-studio", "extras"), ("obs-cli", "main")])
        self.assertEqual([(r["name"], r["bucket"]) for r in old], [("obs-studio", "extras"), ("obs-cli", "main")])

    def test_search_tier_b_and_calls_go_through_powershell(self):
        ctx = ctx_with(("'search'", (0, fx("scoop_search_new.txt"))))
        c = scoop.BACKEND.search(ctx, "obs-studio")
        self.assertEqual(c[0].name, "obs-studio")
        self.assertEqual(c[0].tier, TIER_B)
        self.assertEqual(ctx.calls[0][0][0], "powershell")

    def test_unofficial_bucket_is_tier_c(self):
        ctx = ctx_with(("'search'", (0, "Name Version Source Binary\n---- ------- ------ ------\nfoo 1.0 sketchy\n")))
        self.assertEqual(scoop.BACKEND.search(ctx, "foo")[0].tier, TIER_C)

    def test_install_adds_official_bucket_then_installs(self):
        ctx = ctx_with(("'bucket' 'list'", (0, "Name Source\n---- ------\nmain  x\n")),
                       ("'bucket' 'add'", (0, "ok")),
                       ("'install'", (0, "'obs-studio' (30.2.3) was installed successfully!")))
        cand = Candidate("scoop", "obs-studio", "OBS Studio", meta={"bucket": "extras"})
        out = scoop.BACKEND.install(ctx, cand)
        self.assertTrue(out.ok, out.detail)
        self.assertTrue(ctx.ran("'bucket' 'add'"))
        self.assertIn("extras/obs-studio", ctx.ran("'install'")[-1][0][-1])
        self.assertIsNotNone(out.undo)
        self.assertFalse(any(e for _, e in ctx.calls))  # scoop is never elevated

    def test_unknown_bucket_not_auto_added(self):
        ctx = ctx_with(("'bucket' 'list'", (0, "main\n")))
        out = scoop.BACKEND.install(ctx, Candidate("scoop", "foo", meta={"bucket": "sketchy"}))
        self.assertFalse(out.ok)
        self.assertFalse(ctx.ran("'bucket' 'add'"))

    def test_install_error_text_is_failure(self):
        ctx = ctx_with(("'install'", (0, "ERROR Couldn't find manifest for 'nope'.")))
        self.assertFalse(scoop.BACKEND.install(ctx, Candidate("scoop", "nope")).ok)

    def test_verify_lists_installed(self):
        ctx = ctx_with(("'list'", (0, "Installed apps:\n\nName       Version Source\n----       ------- ------\nobs-studio 30.2.3  extras\n")))
        self.assertTrue(scoop.BACKEND.verify(ctx, Candidate("scoop", "obs-studio"))[0])
        self.assertFalse(scoop.BACKEND.verify(ctx, Candidate("scoop", "other"))[0])


class ChocoTests(unittest.TestCase):
    def test_search_parses_limit_output(self):
        ctx = ctx_with(("choco search", (0, fx("choco_search.txt"))))
        c = choco.BACKEND.search(ctx, "obs-studio")
        self.assertEqual(c[0].name, "obs-studio")
        self.assertTrue(all(x.tier == TIER_B for x in c))

    def test_install_elevates_and_undo_elevates(self):
        ctx = ctx_with(("choco install", (0, "ok")), ("choco list", (0, "obs-studio|30.2.3\n")),
                       ("choco uninstall", (0, "ok")))
        cand = Candidate("choco", "obs-studio", "OBS Studio")
        out = choco.BACKEND.install(ctx, cand)
        self.assertTrue(out.ok)
        self.assertTrue(ctx.ran("choco install")[0][1])
        self.assertTrue(out.undo["elevate"])
        self.assertTrue(choco.BACKEND.verify(ctx, cand)[0])
        self.assertTrue(choco.BACKEND.uninstall(ctx, UndoRecord(**out.undo)).ok)
        self.assertTrue(ctx.ran("choco uninstall")[0][1])

    def test_reboot_code_is_success(self):
        ctx = ctx_with(("choco install", (1641, "restart")))
        out = choco.BACKEND.install(ctx, Candidate("choco", "x"))
        self.assertTrue(out.ok)
        self.assertIn("restart", out.summary)

    def test_failure(self):
        ctx = ctx_with(("choco install", (1, "boom")))
        self.assertFalse(choco.BACKEND.install(ctx, Candidate("choco", "x")).ok)


class MsiTests(unittest.TestCase):
    URL = "https://github.com/acme/widget/releases/download/v2/Widget-2.0-x64.msi"

    def cand(self, tier=TIER_B, **meta):
        m = {"url": self.URL, "sha256": "ab" * 32}
        m.update(meta)
        return Candidate("msi", "Widget-2.0-x64.msi", "Widget Pro", tier=tier, meta=m)

    def test_search_needs_a_link(self):
        ctx = FakeCtx()
        self.assertEqual(msi.BACKEND.search(ctx, "widget"), [])
        self.assertEqual(msi.BACKEND.search(ctx, "see https://x.example/readme.html"), [])

    def test_search_tiers(self):
        gh = msi.BACKEND.search(FakeCtx(), f"install {self.URL}")[0]
        self.assertEqual((gh.tier, gh.meta["url"]), (TIER_B, self.URL))
        unk = msi.BACKEND.search(FakeCtx(), "get http://random.example/setup.exe")[0]
        self.assertEqual(unk.tier, TIER_C)
        sha = "cd" * 32
        pinned = msi.BACKEND.search(FakeCtx(), f"https://vendor.example/a.exe sha256 {sha}")[0]
        self.assertEqual((pinned.tier, pinned.meta["sha256"]), (TIER_B, sha))

    def _ctx(self, sig="sig_valid.json", rc=0):
        entries = fx("uninstall_entries.json")
        state = {"n": 0}

        def reg(argv):
            state["n"] += 1
            if state["n"] == 1:   # before install: Widget Pro only
                return (0, json.dumps(json.loads(entries)[1:]))
            return (0, entries)   # after: OBS appears too -> but expect Widget match below
        ctx = FakeCtx()
        ctx.on("Get-AuthenticodeSignature", (0, fx(sig)))
        ctx.on("msiexec /i", (rc, ""))
        ctx.on("Uninstall", reg)
        return ctx

    def test_signed_msi_install_flow(self):
        ctx = self._ctx()
        out = msi.BACKEND.install(ctx, self.cand(display_name="OBS Studio"))
        self.assertTrue(out.ok, out.detail)
        url, dest, sha = ctx.downloads[0]
        self.assertEqual(sha, "ab" * 32)
        self.assertTrue(dest.endswith("Widget-2.0-x64.msi"))
        argv, elevated = ctx.ran("msiexec /i")[0]
        self.assertTrue(elevated)
        self.assertEqual(argv[-2:], ["/qn", "/norestart"])
        self.assertIn("OBS Project", out.summary)
        self.assertEqual(out.undo["remove_argv"][0][0], "C:\\Program Files\\obs-studio\\uninstall.exe")
        self.assertTrue(out.undo["elevate"])

    def test_unsigned_blocks_unless_tier_c(self):
        ctx = self._ctx(sig="sig_none.json")
        blocked = msi.BACKEND.install(ctx, self.cand(TIER_B))
        self.assertFalse(blocked.ok)
        self.assertIn("signature", blocked.summary)
        self.assertFalse(ctx.ran("msiexec /i"))
        ctx2 = self._ctx(sig="sig_none.json")
        self.assertTrue(msi.BACKEND.install(ctx2, self.cand(TIER_C, display_name="OBS Studio")).ok)

    def test_exe_uses_silent_switches(self):
        ctx = FakeCtx()
        ctx.on("Get-AuthenticodeSignature", (0, fx("sig_valid.json")))
        ctx.on("Uninstall", (0, "[]"))
        ctx.on("setup.exe", (0, ""))
        cand = Candidate("msi", "setup.exe", "Thing", tier=TIER_B,
                         meta={"url": "https://github.com/a/b/releases/download/1/setup.exe", "framework": "inno"})
        out = msi.BACKEND.install(ctx, cand)
        self.assertTrue(out.ok)
        argv, elevated = ctx.ran("setup.exe")[-1]
        self.assertIn("/VERYSILENT", argv)
        self.assertTrue(elevated)
        self.assertIsNone(out.undo)  # nothing new in the registry: no guessed undo

    def test_plain_http_refused_for_trusted_tiers(self):
        out = msi.BACKEND.install(FakeCtx(), Candidate("msi", "a.msi", tier=TIER_B, meta={"url": "http://x/a.msi"}))
        self.assertFalse(out.ok)

    def test_checksum_failure_is_reported(self):
        ctx = FakeCtx()
        ctx.download_error = "sha256 mismatch"
        out = msi.BACKEND.install(ctx, self.cand())
        self.assertFalse(out.ok)
        self.assertIn("mismatch", out.detail)
        self.assertFalse(ctx.ran("msiexec"))

    def test_failed_msiexec(self):
        ctx = self._ctx(rc=1603)
        self.assertFalse(msi.BACKEND.install(ctx, self.cand()).ok)

    def test_verify_by_display_name_and_uninstall(self):
        ctx = FakeCtx()
        ctx.on("Uninstall", (0, fx("uninstall_entries.json")))
        self.assertTrue(msi.BACKEND.verify(ctx, Candidate("msi", "x.msi", "Widget Pro"))[0])
        self.assertFalse(msi.BACKEND.verify(ctx, Candidate("msi", "x.msi", "Nope"))[0])
        ctx.on("msiexec /x", (0, ""))
        undo = UndoRecord("msi", "Widget Pro", "windows",
                          [["msiexec", "/x", "{8F7E5B3A-1C2D-4E5F-9A0B-1234567890AB}", "/qn", "/norestart"]], True)
        self.assertTrue(msi.BACKEND.uninstall(ctx, undo).ok)
        self.assertTrue(ctx.ran("msiexec /x")[0][1])

    def test_filename_sanitised(self):
        self.assertEqual(msi.filename_from_url("https://a/b/My%20App%20(x64).msi?dl=1"), "My_App__x64_.msi")
        self.assertTrue(msi.filename_from_url("https://a/download").endswith(".exe"))


if __name__ == "__main__":
    unittest.main()
