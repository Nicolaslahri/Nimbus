"""The data behind the installed-apps card, and the daemon side of its buttons."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import tempfile
import unittest
from pathlib import Path

from repo_setup import Service, Settings, Registry, uiview
from repo_setup.model import AppRecord, LaunchSpec, Tier


class FakeSupervisor:
    def __init__(self, running=()):
        self.running = set(running)

    def status(self, slug):
        return {"running": slug in self.running, "url": "http://127.0.0.1:9000" if slug in self.running else None}


def record(slug, name, **kw):
    base = dict(slug=slug, name=name, repo_url=f"https://github.com/o/{name}", commit="0123456789abcdef", status="verified",
                installed_at=1000.0, updated_at=2000.0, tier=Tier.LOCAL, stack=["Python"],
                paths={"clone": f"/home/x/Projects/{name}", "data": f"/home/x/.local/share/{name}",
                       "launcher_files": [f"/home/x/.local/share/applications/{name}.desktop"]},
                launch=LaunchSpec(argv=["python", "main.py"], kind="server", port=9000, url="http://127.0.0.1:9000"),
                env_keys=["OPENAI_API_KEY"], trust={"level": "high"})
    base.update(kw)
    return AppRecord(**base)


class TestRows(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.reg = Registry(Path(self.tmp.name))

    def test_row_has_what_the_card_needs_and_no_secrets(self):
        self.reg.add(record("o-app", "app"))
        (row,) = uiview.rows(self.reg, FakeSupervisor(["o-app"]), self.tmp.name)
        self.assertEqual((row["slug"], row["name"], row["commit"]), ("o-app", "app", "0123456"))
        self.assertTrue(row["running"] and row["can_start"])
        self.assertEqual(row["url"], "http://127.0.0.1:9000")
        self.assertTrue(row["log"].endswith("o-app/logs/setup.log"))
        self.assertNotIn("OPENAI_API_KEY", json.dumps(row))  # key names stay in the manifest; the card never needs them

    def test_removal_lists_only_what_the_record_owns(self):
        rec = record("o-app", "app", containers={"image": ["app:nimbus"]}, system_items=[{"name": "base-devel"}])
        r = uiview.removal(rec)
        self.assertIn("/home/x/Projects/app", r["remove"])
        self.assertIn("/home/x/.local/share/applications/app.desktop", r["remove"])
        self.assertIn("image: app:nimbus", r["remove"])
        self.assertEqual(r["data"], ["/home/x/.local/share/app"])
        self.assertEqual(r["system"], ["base-devel"])
        self.assertNotIn("/home/x/.local/share/app", r["remove"])  # data is kept unless the user ticks it

    def test_running_apps_sort_first_and_cli_apps_cannot_start(self):
        self.reg.add(record("o-a", "a", updated_at=3000.0))
        self.reg.add(record("o-b", "b", updated_at=1.0))
        self.reg.add(record("o-c", "c", launch=LaunchSpec(argv=[], kind="cli")))
        rows = uiview.rows(self.reg, FakeSupervisor(["o-b"]))
        self.assertEqual([r["slug"] for r in rows], ["o-b", "o-a", "o-c"])
        self.assertFalse(rows[2]["can_start"])
        self.assertEqual(rows[2]["url"], "")

    def test_broken_supervisor_does_not_hide_the_list(self):
        class Boom:
            def status(self, slug):
                raise OSError("bad pid file")
        self.reg.add(record("o-a", "a"))
        (row,) = uiview.rows(self.reg, Boom())
        self.assertFalse(row["running"])


class TestServiceEvents(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.events = []
        self.svc = Service(lambda ev, d: self.events.append((ev, d)),
                           {"repo_setup.data_dir": self.tmp.name, "repo_setup.projects_dir": self.tmp.name + "/p"})
        self.svc.registry().add(record("o-app", "app"))

    def apps_events(self):
        return [d for e, d in self.events if e == "repo_apps"]

    def test_list_command_opens_the_card(self):
        self.assertTrue(self.svc.handle_cmd({"cmd": "app", "what": "list", "show": True}))
        (ev,) = self.apps_events()
        self.assertTrue(ev["show"])
        self.assertEqual([a["slug"] for a in ev["apps"]], ["o-app"])

    def test_list_command_can_refresh_quietly(self):
        self.svc.handle_cmd({"cmd": "app", "what": "list", "show": False})
        self.assertFalse(self.apps_events()[-1]["show"])

    def test_voice_list_opens_the_card_and_still_answers(self):
        reply = self.svc.act({"what": "list"})
        self.assertIn("app", reply)
        self.assertTrue(self.apps_events()[-1]["show"])

    def test_stop_refreshes_the_card(self):
        self.svc.handle_cmd({"cmd": "app", "what": "stop", "slug": "o-app"})
        self.assertEqual(len(self.apps_events()), 1)
        self.assertFalse(self.apps_events()[0]["show"])

    def test_unknown_app_does_not_crash(self):
        self.assertTrue(self.svc.handle_cmd({"cmd": "app", "what": "run", "slug": "nope"}))


if __name__ == "__main__":
    unittest.main()
