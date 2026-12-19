"""Phone quick actions: the editable list, validation, storage, running one, and the manifest shortcuts."""
import json
import os
import stat
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
from phone import quick_actions as qa  # noqa: E402
from phone import share  # noqa: E402


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = self._tmp.name
        self.clock = Clock()
        self.sent = []
        self.err = None
        self.q = qa.QuickActions(self.submit, folder=self.dir, clock=self.clock)

    def tearDown(self):
        self._tmp.cleanup()

    def submit(self, text, atts, meta):
        if self.err:
            raise self.err
        self.sent.append((text, atts, meta))
        return "t%d" % len(self.sent)

    def call(self, method, path, obj=None, dev="d1"):
        return self.q.handle(method, path, dev, json.dumps(obj).encode() if obj is not None else b"")


class Defaults(Base):
    def test_defaults_when_nothing_saved(self):
        st, r = self.call("GET", "/api/quick")
        self.assertEqual(st, 200)
        self.assertEqual([a["id"] for a in r["actions"]], ["weather", "timer", "reminder", "screenshot", "playing", "system"])
        self.assertEqual(r["max"], qa.MAX_ACTIONS)
        self.assertEqual(qa.validate(qa.DEFAULTS), qa.DEFAULTS)         # defaults pass their own validation

    def test_damaged_file_falls_back_to_defaults(self):
        with open(self.q.path, "w") as f:
            f.write("{not json")
        self.assertEqual(len(self.q.load()), 6)
        with open(self.q.path, "w") as f:
            json.dump({"actions": [{"label": "", "prompt": ""}]}, f)
        self.assertEqual(len(self.q.load()), 6)

    def test_hues_are_the_desktop_six(self):
        self.assertEqual(qa.HUES, ["#ffd293", "#89e5ff", "#c9b5ff", "#8fefcd", "#ffb4ca", "#a2bdff"])


class Editing(Base):
    def test_put_saves_and_persists_privately(self):
        acts = [{"id": "lock", "label": "Dim lights", "icon": "bolt", "hue": "#89e5ff", "prompt": "Turn the desk lamp off"}]
        st, r = self.call("PUT", "/api/quick", {"actions": acts})
        self.assertEqual(st, 200, r)
        self.assertEqual(r["actions"], acts)
        q2 = qa.QuickActions(self.submit, folder=self.dir)
        self.assertEqual(q2.load(), acts)
        self.assertEqual(stat.S_IMODE(os.stat(self.q.path).st_mode), 0o600)

    def test_new_actions_get_an_id_and_bad_values_are_replaced(self):
        st, r = self.call("PUT", "/api/quick", {"actions": [{"label": "A", "prompt": "do a", "icon": "<script>", "hue": "red"}]})
        a = r["actions"][0]
        self.assertRegex(a["id"], r"^q-[0-9a-f]{8}$")
        self.assertEqual(a["icon"], "bolt")
        self.assertIn(a["hue"], qa.HUES)

    def test_rejections(self):
        bad = [
            {"actions": "nope"},
            {"actions": [{"label": "", "prompt": "x"}]},
            {"actions": [{"label": "x", "prompt": ""}]},
            {"actions": [{"label": "x", "prompt": "y" * (qa.MAX_PROMPT + 1)}]},
            {"actions": [{"label": "a", "prompt": "b", "id": "same"}, {"label": "c", "prompt": "d", "id": "same"}]},
            {"actions": [{"label": "x", "prompt": "y"}] * (qa.MAX_ACTIONS + 1)},
            {"actions": ["str"]},
        ]
        for body in bad:
            st, r = self.call("PUT", "/api/quick", body)
            self.assertEqual(st, 400, body)
            self.assertFalse(r["ok"])
        self.assertFalse(os.path.exists(self.q.path))                     # a refused edit saves nothing

    def test_unreadable_body(self):
        self.assertEqual(self.q.handle("PUT", "/api/quick", "d1", b"{{")[0], 400)
        self.assertEqual(self.q.handle("PUT", "/api/quick", "d1", b"[1]")[0], 400)

    def test_control_characters_and_long_labels(self):
        st, r = self.call("PUT", "/api/quick", {"actions": [{"label": "Lamp‮\x00 off " + "x" * 50, "prompt": "p\x1b"}]})
        a = r["actions"][0]
        self.assertEqual(len(a["label"]), qa.MAX_LABEL)
        self.assertNotIn("‮", a["label"])
        self.assertEqual(a["prompt"], "p")

    def test_reset(self):
        self.call("PUT", "/api/quick", {"actions": [{"label": "A", "prompt": "b"}]})
        st, r = self.call("POST", "/api/quick/reset")
        self.assertEqual(len(r["actions"]), 6)
        self.assertFalse(os.path.exists(self.q.path))

    def test_empty_list_is_allowed(self):
        st, r = self.call("PUT", "/api/quick", {"actions": []})
        self.assertEqual((st, r["actions"]), (200, []))
        self.assertEqual(self.q.load(), [])


class Running(Base):
    def test_run_submits_the_prompt_as_a_phone_task(self):
        st, r = self.call("POST", "/api/quick/timer/run")
        self.assertEqual((st, r), (200, {"ok": True, "task_id": "t1"}))
        text, atts, meta = self.sent[0]
        self.assertEqual(text, "Set a 25 minute timer")
        self.assertEqual(atts, [])
        self.assertEqual(meta, {"source": "phone", "device": "d1", "quick": "timer"})

    def test_unknown_and_malformed_ids(self):
        self.assertEqual(self.call("POST", "/api/quick/nope/run")[0], 404)
        self.assertEqual(self.call("POST", "/api/quick/../x/run")[0], 404)
        self.assertEqual(self.call("GET", "/api/quick/timer/run")[0], 404)
        self.assertEqual(self.sent, [])

    def test_busy_is_passed_on_plainly(self):
        self.err = share.ShareError("Nimbus is busy right now.", 409)
        st, r = self.call("POST", "/api/quick/timer/run")
        self.assertEqual((st, r["error"]), (409, "Nimbus is busy right now."))

    def test_unexpected_error_hides_details(self):
        self.err = RuntimeError("/home/nicolas/secret/path exploded")
        st, r = self.call("POST", "/api/quick/timer/run")
        self.assertEqual(st, 503)
        self.assertNotIn("secret", r["error"])

    def test_rate_limit(self):
        codes = [self.call("POST", "/api/quick/timer/run")[0] for _ in range(qa.RUN_PER_MIN + 1)]
        self.assertEqual(codes[-1], 429)
        self.assertEqual(self.call("POST", "/api/quick/timer/run", dev="d2")[0], 200)

    def test_edited_prompt_is_what_runs(self):
        self.call("PUT", "/api/quick", {"actions": [{"id": "timer", "label": "Tea", "prompt": "Set a 4 minute timer"}]})
        self.call("POST", "/api/quick/timer/run")
        self.assertEqual(self.sent[0][0], "Set a 4 minute timer")


class Manifest(Base):
    def test_shortcuts_first_four_with_run_urls(self):
        s = qa.manifest_shortcuts(qa.DEFAULTS)
        self.assertEqual(len(s), 4)
        self.assertEqual(s[0]["url"], "./#/quick?run=weather")
        self.assertLessEqual(len(s[1]["short_name"]), 12)
        json.dumps(s)

    def test_merge_adds_share_target_and_keeps_base(self):
        base = {"name": "Nimbus", "start_url": "/"}
        m = qa.merge_manifest(base, qa.DEFAULTS)
        self.assertEqual(m["name"], "Nimbus")
        self.assertEqual(m["share_target"]["action"], "/share-target")
        self.assertEqual(len(m["shortcuts"]), 4)
        self.assertNotIn("share_target", base)


if __name__ == "__main__":
    unittest.main()
