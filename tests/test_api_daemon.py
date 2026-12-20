"""The glue in nimbusd.py: the api_call action asks before writing, the prompt lists connected APIs, and the
settings commands never echo a secret back."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import os
import tempfile
import threading
import types
import unittest
from unittest import mock

import apiconnect
import nimbusd
from tests.test_apiconnect import Base, Handler


def make_task(dry=False, answer=True):
    t = object.__new__(nimbusd.Task)
    t.d = types.SimpleNamespace(bridge=types.SimpleNamespace(up=False))
    t.dry, t.ask_deletes, t.stopped, t.page = dry, False, False, None
    t.hands = None
    t.cv, t.answers = threading.Condition(), {}
    t.asked = []

    def confirm(summary):
        t.asked.append(summary)
        return answer
    t.confirm = confirm
    return t


class ApiAction(Base):
    def setUp(self):
        super().setUp()
        self.assertTrue(apiconnect.add_api(json.dumps(self.spec), "pets", secret={"key": "KEYVALUE12345"})["ok"])

    def act(self, task, **a):
        return task.act({"do": "api_call", "api": "pets", **a}, [])

    def test_read_runs_without_asking(self):
        t = make_task()
        out = self.act(t, op="listPets")
        self.assertTrue(out.startswith("ok: HTTP 200"), out)
        self.assertEqual(t.asked, [])

    def test_write_asks_first_and_no_means_no_call(self):
        t = make_task(answer=False)
        with self.assertRaises(PermissionError):
            self.act(t, op="addPet", args={"body": {"name": "Rex"}})
        self.assertEqual(len(t.asked), 1)
        self.assertIn("POST", t.asked[0])
        self.assertEqual(Handler.log, [])

    def test_write_after_yes_is_sent_even_when_ask_deletes_is_off(self):
        t = make_task(answer=True)
        out = self.act(t, op="deletePet", args={"petId": "7"})
        self.assertTrue(out.startswith("ok:"), out)
        self.assertEqual(Handler.log[-1]["method"], "DELETE")
        self.assertEqual(len(t.asked), 1)

    def test_dry_run_calls_nothing_and_asks_nothing(self):
        t = make_task(dry=True)
        self.assertIn("would ask you first", self.act(t, op="addPet", args={"body": {"name": "x"}}))
        self.assertTrue(self.act(t, op="listPets").startswith("would GET"))
        self.assertEqual((Handler.log, t.asked), ([], []))

    def test_errors_come_back_as_failed_text(self):
        t = make_task()
        self.assertTrue(self.act(t, op="nope").startswith("FAILED:"))
        self.assertTrue(t.act({"do": "api_call", "api": "ghost", "op": "x"}, []).startswith("FAILED:"))
        self.assertTrue(self.act(t, op="getPet").startswith("FAILED: Missing required"))

    def test_find_and_label(self):
        t = make_task()
        self.assertIn("pets.listpets: GET /pets", t.act({"do": "api_find", "api": "pets", "query": "list"}, []))
        self.assertEqual(t.label({"do": "api_call", "api": "pets", "op": "listPets"}), "Call pets: listPets")
        self.assertIn("api_call", nimbusd.ICONS)

    def test_system_prompt_lists_apis_and_formats(self):
        scr = types.SimpleNamespace(iw=1920, ih=1080, layout_desc=lambda: "one monitor")
        p = nimbusd.system_prompt(scr)
        self.assertIn("Connected APIs", p)
        self.assertIn("addpet: POST /pets", p)
        self.assertNotIn("KEYVALUE12345", p)
        self.assertIn('"do":"api_call"', p)  # the action doc survived .format()

    def test_settings_commands_never_echo_secrets(self):
        events = []
        with mock.patch.object(nimbusd, "emit", lambda ev, data: events.append((ev, data))):
            nimbusd.handle_api_command("api_add", {"source": json.dumps(self.spec), "name": "shop",
                                                   "auth": {"type": "bearer"}, "secret": {"token": "SHOPTOKEN9999"}})
            nimbusd.handle_api_command("api_test", {"name": "shop"})
            nimbusd.handle_api_command("api_remove", {"name": "shop"})
            nimbusd.handle_api_command("api_add", {"source": "not a thing"})
        self.assertNotIn("SHOPTOKEN9999", json.dumps(events))
        msgs = [d["message"] for ev, d in events if ev == "api"]
        self.assertTrue(msgs[0].startswith("Added shop"))
        self.assertIn("Reached it", msgs[1])
        self.assertEqual(msgs[2], "Removed shop.")
        self.assertFalse([d for ev, d in events if ev == "api"][3]["ok"])
        self.assertEqual([x["name"] for x in events[-1][1]], ["pets"])


if __name__ == "__main__":
    unittest.main()
