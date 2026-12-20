"""The real wiring: every hook is filled, and the new static-site, old-Python and node-runtime routes behave."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import tempfile
import unittest
from pathlib import Path

from repo_setup import Settings, services, detect, planner, fixer
from repo_setup.host import Host
from repo_setup.model import RepoRef, Step, TrustReport
from repo_setup import pipeline


class TestWiring(unittest.TestCase):
    def test_every_hook_is_real(self):
        sv = services.real_services(Settings(), use_advisor=False)
        default = pipeline.Services()
        for name in ("resolve", "trust_meta", "clone", "scan_tree", "plan", "repair", "env", "elevate", "launcher", "start"):
            self.assertIsNot(getattr(sv, name), getattr(default, name), name)
        self.assertIsNotNone(sv.rescore)

    def test_plan_lists_env_keys(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / ".env.example").write_text("OPENAI_API_KEY=abc-123\nFLASK_APP=app\n", encoding="utf-8")
            (Path(d) / "requirements.txt").write_text("flask\n", encoding="utf-8")
            p = services._plan(RepoRef(owner="o", name="r", url="u"), d, TrustReport(score=70, level="high"), Settings())
            kinds = {k.name: k.kind for k in p.env_keys}
            self.assertEqual(kinds["OPENAI_API_KEY"], "secret")


class TestStatic(unittest.TestCase):
    def test_plain_site_is_served(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "index.html").write_text("<h1>hi</h1>", encoding="utf-8")
            p = planner.plan(RepoRef(owner="o", name="site", url="u"), d, TrustReport(score=70, level="high"), Settings())
            self.assertEqual(p.stack, ["static"])
            self.assertEqual(p.launch.kind, "server")
            self.assertIn("http.server", p.launch.argv)
            self.assertTrue(p.launch.port)

    def test_collection_without_root_index_is_not_static(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "a").mkdir()
            (Path(d) / "a" / "index.html").write_text("x", encoding="utf-8")
            self.assertFalse(detect.detect(d, "x").has("static"))


class TestOldPython(unittest.TestCase):
    def test_wheel_build_failure_rebuilds_venv_on_312(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / ".venv").mkdir()
            (Path(d) / ".venv" / "pyvenv.cfg").write_text("version = 3.14.1\n", encoding="utf-8")
            f = fixer.Fixer(Settings(), which=lambda n: "/usr/bin/" + n, manager="pacman", clone_dir=lambda plan: d)
            st = Step(id="py-deps", title="deps", argv=["uv", "pip", "install", "-r", "requirements.txt"])
            tail = ["  x Failed to build `pydantic-core==2.16.2`", "maturin failed"]
            fix = f(st, tail, 1, [], type("P", (), {"repo": RepoRef(owner="o", name="r"), "ports": [], "launch": None, "stack": []})())
            self.assertIsNotNone(fix)
            self.assertEqual(fix.argv[:4], ["uv", "venv", "--python", "3.12"])
            self.assertTrue(fix.id.startswith("fix:"))


class TestUninstall(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        t = Path(self.tmp.name)
        self.projects, self.data = t / "Projects", t / "data"
        (self.projects / "app" / ".venv").mkdir(parents=True)
        (self.projects / "app" / ".env").write_text("K=v\n", encoding="utf-8")
        (self.data / "o-app" / "home").mkdir(parents=True)
        (self.data / "o-app" / "logs").mkdir()
        from repo_setup import Service, Registry
        from repo_setup.model import AppRecord
        self.events = []
        self.svc = Service(lambda k, d=None: self.events.append(k), {"projects_dir": str(self.projects), "data_dir": str(self.data)})
        Registry(self.data).add(AppRecord(slug="o-app", name="app", repo_url="u", paths={"clone": str(self.projects / "app"), "data": str(self.data / "o-app"), "launcher_files": []}))

    def test_uninstall_removes_clone_and_record_keeps_logs(self):
        msg = self.svc._act({"what": "uninstall", "name": "app", "from_ui": True})
        self.assertIn("Removed app", msg)
        self.assertFalse((self.projects / "app").exists())
        self.assertTrue((self.projects).exists())
        self.assertIsNone(self.svc.registry().find("app"))
        self.assertFalse((self.data / "o-app" / "home").exists())
        self.assertTrue((self.data / "o-app" / "logs").exists())

    def test_purge_removes_app_data_too(self):
        self.svc._act({"what": "uninstall", "name": "app", "from_ui": True, "purge_data": True})
        self.assertFalse((self.data / "o-app").exists())

    def test_never_deletes_the_projects_folder_itself(self):
        rec = self.svc.registry().find("app")
        rec.paths["clone"] = str(self.projects)
        self.svc.registry().add(rec)
        msg = self.svc._act({"what": "uninstall", "name": "app", "from_ui": True})
        self.assertTrue(self.projects.exists())
        self.assertIn("Could not remove", msg)

    def test_spoken_uninstall_asks_first(self):
        msg = self.svc.act({"what": "uninstall", "name": "app"})
        self.assertIn("Asking", msg)
        self.assertTrue((self.projects / "app").exists())


if __name__ == "__main__":
    unittest.main()
