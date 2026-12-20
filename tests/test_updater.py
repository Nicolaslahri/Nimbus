"""updater.py against a fake GitHub server: real git repos are archived to zips the way codeload does."""
import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import updater  # noqa: E402

REPO = "o/Nimbus"


def git(cwd, *a):
    # core.autocrlf=false: a Windows git with autocrlf rewrites the fixture blobs, so the tree sha the updater verifies differs
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "core.autocrlf=false", "-c", "core.safecrlf=false",
                           "-C", str(cwd), *a],
                          capture_output=True, text=True, check=True).stdout.strip()


class Fake:
    """A fake GitHub: commits of a local git repo served the way api.github.com and codeload do."""

    def __init__(self, tmp: Path):
        self.repo = tmp / "up"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        self.mode = {}        # sha -> tweak name
        self.rate_limited = False
        self.hits = []
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def send(self, code, body, ctype="application/json"):
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                fake.hits.append(self.path)
                if fake.rate_limited:
                    return self.send(403, b"{}")
                p = self.path
                if p == f"/repos/{REPO}/commits/main":
                    return self.send(200, git(fake.repo, "rev-parse", "HEAD").encode())
                if p.startswith(f"/repos/{REPO}/compare/"):  # winfix-r6: base...head
                    base, head = p.split("/compare/")[1].split("?")[0].split("...")
                    ok = lambda a, b: subprocess.run(["git", "-C", str(fake.repo), "merge-base", "--is-ancestor", a, b]).returncode == 0
                    if base == head:
                        st = "identical"
                    elif ok(base, head):
                        st = "ahead"
                    elif ok(head, base):
                        st = "behind"
                    else:
                        st = "diverged"
                    return self.send(200, json.dumps({"status": st}).encode())
                if p.startswith(f"/repos/{REPO}/git/commits/"):
                    sha = p.rsplit("/", 1)[1]
                    tree = git(fake.repo, "rev-parse", sha + "^{tree}")
                    if fake.mode.get(sha) == "badtree":
                        tree = "0" * 40
                    return self.send(200, json.dumps({"sha": sha, "tree": {"sha": tree}}).encode())
                if p.startswith(f"/{REPO}/zip/"):
                    sha = p.rsplit("/", 1)[1]
                    z = subprocess.run(["git", "-c", "core.autocrlf=false", "-C", str(fake.repo), "archive", "--format=zip",
                                        f"--prefix=Nimbus-{sha}/", sha], capture_output=True, check=True).stdout
                    m = fake.mode.get(sha)
                    if m == "corrupt":
                        z = z[: len(z) // 2]
                    elif m == "badtop":
                        z = fake.rename_top(z, "Nimbus-" + "1" * 40)
                    elif m == "slip":
                        buf = io.BytesIO(z)
                        with zipfile.ZipFile(buf, "a") as zz:
                            zz.writestr(f"Nimbus-{sha}/../evil.txt", "x")
                        z = buf.getvalue()
                    return self.send(200, z, "application/zip")
                self.send(404, b"{}")

        self.srv = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_port}"

    @staticmethod
    def rename_top(z, new):
        out = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(z)) as a, zipfile.ZipFile(out, "w") as b:
            for i in a.infolist():
                b.writestr(new + "/" + i.filename.split("/", 1)[1], a.read(i)) if "/" in i.filename else None
        return out.getvalue()

    def commit(self, files: dict, delete=()):
        for rel, data in files.items():
            f = self.repo / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(data, encoding="utf-8")
        for rel in delete:
            (self.repo / rel).unlink()
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "c")
        return git(self.repo, "rev-parse", "HEAD")


class UpdaterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.fake = Fake(self.tmp)
        self.addCleanup(self.fake.srv.shutdown)
        self.root = self.tmp / "app"
        self.root.mkdir()
        self.saved = {k: getattr(updater, k) for k in ("ROOT", "VERSION_FILE", "BRANCH_FILE", "MANIFEST", "STATE", "HASHES")}
        updater.ROOT = self.root
        updater.VERSION_FILE = self.root / ".version"
        updater.BRANCH_FILE = self.root / ".branch"
        updater.MANIFEST = self.root / ".files"
        updater.STATE = self.root / ".update"
        updater.HASHES = self.root / ".filehashes"
        self.env = {"NIMBUS_UPDATE_API": self.fake.url, "NIMBUS_UPDATE_CODELOAD": self.fake.url,
                    "NIMBUS_UPDATE_BACKOFF": "0",
                    "XDG_STATE_HOME": str(self.tmp / "state")}   # the pin file lives here: never the real one
        for k, v in self.env.items():
            os.environ[k] = v
        self.pip = []
        self.pip_fail = False
        updater._pip_command = lambda: ["fakepip"]
        updater.sync_packages = self.sync

        def cleanup():
            for k, v in self.saved.items():
                setattr(updater, k, v)
            for k in self.env:
                os.environ.pop(k, None)
        self.addCleanup(cleanup)
        self.real_sync = updater.sync_packages
        # install v1 the way get.ps1 would: files plus .version and .files (no hashes)
        self.v1 = self.fake.commit({"a.py": "A = 1\n", "b.txt": "b1\n", "windows/requirements.txt": "pillow\n",
                                    "docs/skip.md": "d\n"})
        self.install(self.v1)

    def install(self, sha):
        z = subprocess.run(["git", "-C", str(self.fake.repo), "archive", "--format=zip", f"--prefix=Nimbus-{sha}/", sha],
                           capture_output=True, check=True).stdout
        files, _ = updater.read_archive(z, sha)
        for rel, (data, _) in files.items():
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.root / rel).write_bytes(data)
        (self.root / ".version").write_text(sha, encoding="utf-8")
        (self.root / ".files").write_text("\n".join(sorted(files)), encoding="utf-8")

    def sync(self, reqs, d):
        if self.pip_fail:
            raise updater.UpdateError("installing the packages in x failed; update not applied")
        self.pip.append(sorted(reqs))
        return sorted(reqs)

    def run_update(self):
        return updater.check_and_apply({"update_repo": REPO})

    # round 20: pinning. Off / env / pin file = check and tell, never install (the laptop was swapped to newer commits mid-test)
    def assert_pinned(self, cfg, why):
        v2 = self.fake.commit({"a.py": "A = 2\n"})
        self.assertEqual(updater.check_and_apply(cfg), "")
        self.assertEqual(updater.LAST["status"], "available", updater.LAST)
        self.assertEqual(updater.LAST["version"], v2)
        self.assertIn(why, updater.LAST["message"])
        self.assertEqual(updater.version(), self.v1)
        self.assertEqual((self.root / "a.py").read_text(encoding="utf-8"), "A = 1\n")
        self.assertFalse(any("/zip/" in h for h in self.fake.hits))       # nothing was downloaded
        card = updater.card()
        self.assertEqual(card["title"], "Update available")
        self.assertFalse(updater.auto_install(cfg))
        self.assertTrue(updater.status(cfg)["pinned"])
        # the user's own "Update now" still installs
        self.assertEqual(updater.check_and_apply(cfg, manual=True), v2[:7], updater.LAST)
        self.assertEqual(updater.version(), v2)

    def test_setting_off_only_announces(self):
        self.assert_pinned({"update_repo": REPO, "auto_update": False}, "Install updates automatically is off")

    def test_env_pin(self):
        os.environ["NIMBUS_NO_AUTO_UPDATE"] = "1"
        self.addCleanup(os.environ.pop, "NIMBUS_NO_AUTO_UPDATE", None)
        self.assert_pinned({"update_repo": REPO}, "NIMBUS_NO_AUTO_UPDATE")

    def test_env_zero_does_not_pin(self):
        os.environ["NIMBUS_NO_AUTO_UPDATE"] = "0"
        self.addCleanup(os.environ.pop, "NIMBUS_NO_AUTO_UPDATE", None)
        v2 = self.fake.commit({"a.py": "A = 2\n"})
        self.assertEqual(self.run_update(), v2[:7])

    def test_pin_file(self):
        pin = self.tmp / "state" / "nimbus" / "update.pin"
        self.assertEqual(updater.pin_path(), pin)                         # Linux layout: $XDG_STATE_HOME/nimbus/update.pin
        pin.parent.mkdir(parents=True)
        pin.write_text("", encoding="utf-8")
        self.assert_pinned({"update_repo": REPO}, "update.pin")

    def test_windows_pin_path(self):
        real = sys.platform
        sys.platform = "win32"
        os.environ["LOCALAPPDATA"] = str(self.tmp / "lad")
        self.addCleanup(os.environ.pop, "LOCALAPPDATA", None)
        self.addCleanup(setattr, sys, "platform", real)
        self.assertEqual(updater.pin_path(), self.tmp / "lad" / "nimbus" / "update.pin")

    def test_default_installs_and_toggle_reads_it(self):
        self.assertTrue(updater.auto_install({}))
        self.assertTrue(updater.auto_install({"auto_update": True}))
        self.assertFalse(updater.auto_install({"auto_update": False}))
        self.assertEqual(updater.mode({"auto_update": False}), "copy")     # still checked
        v2 = self.fake.commit({"a.py": "A = 2\n"})
        self.assertEqual(updater.check({"update_repo": REPO, "auto_update": False})["available"], v2[:7])

    # winfix-r6: only a strict descendant of the installed commit, on the build's own branch
    def test_never_downgrades_or_sidegrades(self):
        base = self.fake.commit({"a.py": "A = 2\n"})
        self.install(base)
        side_branch = "side"
        git(self.fake.repo, "checkout", "-q", "-b", side_branch, self.v1)   # a line of work that forked before base
        side = self.fake.commit({"a.py": "A = 99\n"})
        git(self.fake.repo, "checkout", "-q", "main")
        git(self.fake.repo, "reset", "-q", "--hard", side)                   # "main" now points at the sidegrade
        self.assertEqual(self.run_update(), "")
        self.assertEqual(updater.version(), base)
        self.assertEqual((self.root / "a.py").read_text(encoding="utf-8"), "A = 2\n")
        self.assertFalse(any("/zip/" in h for h in self.fake.hits))          # nothing was even downloaded
        self.assertIsNone(updater.card())
        git(self.fake.repo, "reset", "-q", "--hard", self.v1)           # main behind the installed build: a downgrade
        self.assertEqual(self.run_update(), "")
        self.assertEqual(updater.version(), base)

    def test_descendant_still_updates_and_stamps_branch(self):
        v2 = self.fake.commit({"a.py": "A = 2\n"})
        self.assertEqual(self.run_update(), v2[:7], updater.LAST)
        self.assertEqual(updater.build_branch(), "main")                     # an unstamped install is stamped by its first update

    def test_build_follows_its_own_branch(self):
        git(self.fake.repo, "checkout", "-q", "-b", "integ")
        (self.root / ".branch").write_text("integ", encoding="utf-8")
        self.assertEqual(updater.build_branch(), "integ")
        asked = []
        real = updater.latest
        updater.latest = lambda repo=REPO, branch="main": (asked.append(branch), self.v1)[1]
        self.addCleanup(setattr, updater, "latest", real)
        self.run_update()
        self.assertEqual(asked, ["integ"])        # not main
        (self.root / ".branch").write_text("../x", encoding="utf-8")
        self.assertEqual(updater.build_branch(), "")

    def test_placeholder_version_only_replaced_by_own_branch(self):
        (self.root / ".version").write_text("branch-integ", encoding="utf-8")
        (self.root / ".branch").write_text("integ", encoding="utf-8")
        v2 = self.fake.commit({"a.py": "A = 2\n"})
        self.assertEqual(updater.check_and_apply({"update_repo": REPO, "update_branch": "main"}), "")   # main is not integ
        self.assertEqual(updater.version(), "branch-integ")
        (self.root / ".branch").write_text("main", encoding="utf-8")
        self.assertEqual(self.run_update(), v2[:7])

    def test_tree_hash_matches_git(self):
        sha = self.fake.commit({"x/y/z.sh": "echo\n"})
        (self.fake.repo / "x/y/z.sh").chmod(0o755)
        git(self.fake.repo, "update-index", "--chmod=+x", "x/y/z.sh")
        git(self.fake.repo, "commit", "-q", "-m", "x")
        sha = git(self.fake.repo, "rev-parse", "HEAD")
        z = subprocess.run(["git", "-C", str(self.fake.repo), "archive", "--format=zip", f"--prefix=n-{sha}/", sha],
                           capture_output=True, check=True).stdout
        files, tree = updater.read_archive(z, sha)
        self.assertEqual(tree, git(self.fake.repo, "rev-parse", sha + "^{tree}"))
        self.assertTrue(files["x/y/z.sh"][1])

    def test_update_applies_everything(self):
        (self.root / "docs").mkdir(exist_ok=True)
        v2 = self.fake.commit({"a.py": "A = 2\n", "new/c.txt": "c\n", "windows/requirements.txt": "pillow\nnumpy\n"},
                              delete=["b.txt"])
        out = self.run_update()
        self.assertEqual(out, v2[:7], updater.LAST)
        self.assertEqual((self.root / "a.py").read_text(encoding="utf-8"), "A = 2\n")
        self.assertTrue((self.root / "new/c.txt").exists())
        self.assertFalse((self.root / "b.txt").exists())
        self.assertTrue((self.root / "docs/skip.md").exists())  # docs/ is never touched
        self.assertEqual(updater.version(), v2)
        self.assertEqual(self.pip, [["windows/requirements.txt"]])
        self.assertEqual(updater.LAST["status"], "updated")
        self.assertIn("files updated", updater.card()["text"])
        self.assertEqual(self.run_update(), "")  # now current
        self.assertIsNone(updater.card())

    def test_no_pip_when_requirements_unchanged(self):
        self.fake.commit({"a.py": "A = 3\n"})
        self.assertTrue(self.run_update())
        self.assertEqual(self.pip, [])

    def test_local_edit_is_saved_not_lost(self):
        self.fake.commit({"a.py": "A = 2\n"})
        self.assertTrue(self.run_update())  # first update records hashes
        (self.root / "a.py").write_text("A = 99  # mine\n", encoding="utf-8")
        v3 = self.fake.commit({"a.py": "A = 3\n"})
        self.assertEqual(self.run_update(), v3[:7])
        self.assertEqual(updater.LAST["local"], ["a.py"])
        saved = self.root / ".update/local" / v3[:7] / "a.py"
        self.assertEqual(saved.read_text(encoding="utf-8"), "A = 99  # mine\n")
        self.assertIn("edited", updater.card()["text"])

    def test_pip_failure_leaves_everything_untouched(self):
        self.fake.commit({"a.py": "A = 2\n", "windows/requirements.txt": "pillow\nbad\n"})
        self.pip_fail = True
        self.assertEqual(self.run_update(), "")
        self.assertEqual(updater.LAST["status"], "failed")
        self.assertEqual((self.root / "a.py").read_text(encoding="utf-8"), "A = 1\n")
        self.assertEqual(updater.version(), self.v1)
        self.assertEqual(updater.card()["title"], "Update failed")

    def refuse(self, tweak, text):
        sha = self.fake.commit({"a.py": "A = 2\n"})
        if tweak:
            self.fake.mode[sha] = tweak
        self.assertEqual(self.run_update(), "")
        self.assertEqual(updater.LAST["status"], "failed", updater.LAST)
        self.assertIn(text, updater.LAST["message"])
        self.assertEqual((self.root / "a.py").read_text(encoding="utf-8"), "A = 1\n")
        self.assertEqual(updater.version(), self.v1)

    def test_corrupt_zip(self):
        self.refuse("corrupt", "zip")

    def test_checksum_mismatch(self):
        self.refuse("badtree", "checksum")

    def test_wrong_commit_archive(self):
        self.refuse("badtop", "not the commit")

    def test_zip_slip(self):
        self.refuse("slip", "unsafe path")
        self.assertFalse((self.tmp / "evil.txt").exists())

    def test_syntax_error_refused(self):
        sha = self.fake.commit({"a.py": "def (:\n"})
        self.assertEqual(self.run_update(), "")
        self.assertIn("compile", updater.LAST["message"])
        self.assertEqual((self.root / "a.py").read_text(encoding="utf-8"), "A = 1\n")

    def test_rate_limit_is_a_clear_failure(self):
        self.fake.commit({"a.py": "A = 2\n"})
        self.fake.rate_limited = True
        self.assertEqual(self.run_update(), "")
        self.assertIn("rate limiting", updater.LAST["message"])

    def test_failure_mid_apply_rolls_back(self):
        self.fake.commit({"a.py": "A = 2\n", "b.txt": "b2\n", "n.txt": "n\n"})
        real = updater._write_atomic
        calls = {"n": 0}

        def flaky(p, data, executable=False):
            if p.name in ("b.txt", "n.txt", "a.py") and "current" not in p.parts and "stage" not in p.parts:
                calls["n"] += 1
                if calls["n"] == 2:
                    raise OSError("disk full")
            return real(p, data, executable)
        updater._write_atomic = flaky
        self.addCleanup(setattr, updater, "_write_atomic", real)
        self.assertEqual(self.run_update(), "")
        updater._write_atomic = real
        self.assertEqual(updater.LAST["status"], "rolled_back")
        self.assertEqual((self.root / "a.py").read_text(encoding="utf-8"), "A = 1\n")
        self.assertEqual((self.root / "b.txt").read_text(encoding="utf-8"), "b1\n")
        self.assertFalse((self.root / "n.txt").exists())
        self.assertEqual(updater.version(), self.v1)
        self.assertFalse((self.root / ".update/journal.json").exists())

    def test_crash_is_recovered_on_next_start(self):
        self.fake.commit({"a.py": "A = 2\n", "n.txt": "n\n"})

        class Crash(BaseException):
            pass
        real = updater._write_atomic
        calls = {"n": 0}

        def die(p, data, executable=False):
            if ".update" not in p.parts and p.suffix != ".new":
                calls["n"] += 1
                if calls["n"] == 2:
                    raise KeyboardInterrupt  # not caught as an update error
            return real(p, data, executable)
        # simulate a hard kill: leave the journal as the process would, by bypassing the handler
        updater._write_atomic = die
        try:
            updater.check_and_apply({"update_repo": REPO})
        finally:
            updater._write_atomic = real
        # whichever way it ended, a journal-less clean state or recovered state must equal the old version
        updater.recover()
        self.assertEqual((self.root / "a.py").read_text(encoding="utf-8"), "A = 1\n")
        self.assertFalse((self.root / "n.txt").exists())
        self.assertEqual(updater.version(), self.v1)

    def test_journal_left_by_a_kill_is_undone(self):
        v2 = self.fake.commit({"a.py": "A = 2\n"})
        self.assertTrue(self.run_update())
        # fake a kill after a.py was replaced but before the version moved: rebuild the "current" backup by hand
        cur = self.root / ".update/current"
        shutil.copytree(self.root / ".update/last", cur)
        (self.root / ".update/journal.json").write_text(json.dumps({"to": "f" * 40}), encoding="utf-8")
        self.assertEqual(updater.recover(), "fffffff")
        self.assertEqual((self.root / "a.py").read_text(encoding="utf-8"), "A = 1\n")
        self.assertEqual(updater.version(), self.v1)

    def test_manual_rollback(self):
        self.fake.commit({"a.py": "A = 2\n", "n.txt": "n\n"}, delete=["b.txt"])
        self.assertTrue(self.run_update())
        self.assertEqual(updater.rollback(), self.v1[:7])
        self.assertEqual((self.root / "a.py").read_text(encoding="utf-8"), "A = 1\n")
        self.assertEqual((self.root / "b.txt").read_text(encoding="utf-8"), "b1\n")
        self.assertFalse((self.root / "n.txt").exists())
        self.assertEqual(updater.version(), self.v1)
        self.assertEqual(updater.rollback(), "")

    def test_requirements_diff(self):
        files = {"windows/requirements.txt": (b"pillow  # img\nnumpy\n", False)}
        self.assertEqual(updater.changed_requirements(files), {"windows/requirements.txt": ["numpy"]})
        files = {"windows/requirements.txt": (b"# c\nPillow\n", False)}
        self.assertEqual(updater.changed_requirements(files), {})

    def test_lock_blocks_second_update(self):
        with updater._Lock():
            with self.assertRaises(updater.UpdateError):
                with updater._Lock():
                    pass
        with updater._Lock():
            pass

    def test_executable_bit_kept(self):
        self.fake.commit({"run.sh": "echo\n"})
        (self.fake.repo / "run.sh").chmod(0o755)
        git(self.fake.repo, "update-index", "--chmod=+x", "run.sh")
        git(self.fake.repo, "commit", "-q", "-m", "x")
        self.assertTrue(self.run_update())
        if os.name != "nt":   # no execute bit on NTFS
            self.assertTrue((self.root / "run.sh").stat().st_mode & stat.S_IXUSR)


class RestoreStamp(unittest.TestCase):
    """A previous daemon left extension/src/build.js modified in the checkout; the git updater puts it back first."""

    def test_modified_stamp_is_restored_and_clean_tree_is_left_alone(self):
        import subprocess
        import tempfile
        d = tempfile.mkdtemp()
        g = lambda *a: subprocess.run(["git", "-C", d, "-c", "user.name=t", "-c", "user.email=t@t", *a], capture_output=True, text=True)  # noqa: E731
        g("init", "-q")
        os.makedirs(os.path.join(d, "extension", "src"))
        p = os.path.join(d, "extension", "src", "build.js")
        open(p, "w").write('export const BUILD = "";\n')
        g("add", "-A")
        g("commit", "-qm", "x")
        self.assertFalse(updater.restore_stamp(g))
        open(p, "w").write('export const BUILD = "0.4.0+abc";\n')
        self.assertTrue(g("status", "--porcelain").stdout.strip())
        self.assertTrue(updater.restore_stamp(g))
        self.assertEqual(g("status", "--porcelain").stdout.strip(), "")
        self.assertEqual(open(p).read(), 'export const BUILD = "";\n')


if __name__ == "__main__":
    unittest.main()
