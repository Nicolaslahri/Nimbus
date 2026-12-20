"""Part 10: contextual tips. Every cap and rule from plan section 8, on a temp onboarding.json."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import os
import re
import tempfile
import threading
import unittest
from pathlib import Path

from nimbus_onboarding import cmd_tips as T

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "onboarding" / "tips.json"
T0 = 1_800_000_000.0  # welcome shown
DAY = 86400.0
MIN = 60.0
ALL = {"pair_code", "premiere_status", "schedule_list", "wallet_status", "camera", "tts_set", "wake_word", "prompts"}


class FakeDaemon:
    def __init__(self, known=ALL):
        self.events = []
        self.known_commands = set(known)
        self.task = None
        self.listening = False

    def emit(self, ev, data):
        self.events.append((ev, data))

    def tips(self):
        return [d for e, d in self.events if e == "tip"]


class Running:
    stopped = False
    _running = True


def done_doc(finish_ago=3600.0, now=T0 + 3600.0, welcome=T0):
    fin = now - finish_ago
    return {
        "version": 1, "phase": "done", "welcomeShownAt": welcome,
        "steps": {"brain": {"status": "ok", "doneAt": welcome + 30}, "try": {"status": "ok", "doneAt": fin}},
        "winsCount": 3, "keepme": {"x": 1},
    }


class Base(unittest.TestCase):
    now = T0 + 3600.0

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "onboarding.json")
        self._cfg, self._cache = T.CFG_DIR, T._known_cache
        T.CFG_DIR = self.tmp.name
        T._known_cache = set()  # only what the fake daemon declares exists
        self._now, self._sess = T._now, T.SESSION_ID
        T._now = lambda: self.now
        self.d = FakeDaemon()
        self.write(done_doc(now=self.now))

    def tearDown(self):
        T._now, T.SESSION_ID = self._now, self._sess
        T.CFG_DIR, T._known_cache = self._cfg, self._cache
        self.tmp.cleanup()

    def write(self, doc):
        Path(self.path).write_text(json.dumps(doc), encoding="utf-8")

    def read(self):
        return json.loads(Path(self.path).read_text(encoding="utf-8"))

    def next(self, key="browser_words", **extra):
        n = len(self.d.tips())
        T.tips_next(self.d, {"context": {"key": key, **extra}})
        return self.d.tips()[n] if len(self.d.tips()) > n else None

    def new_session(self):
        T.SESSION_ID = "session-" + os.urandom(4).hex()


class Catalog(unittest.TestCase):
    def doc(self):
        return json.loads(Path(T.CATALOG_PATH).read_text(encoding="utf-8"))

    def test_shipped_catalog_is_valid(self):
        self.assertEqual(T.validate_catalog(self.doc()), [])

    def test_shipped_catalog_covers_the_planned_features(self):
        ids = {e["id"] for e in self.doc()["tips"]}
        self.assertTrue({"browser_extension", "premiere_panel", "scheduler", "wallet", "camera", "talkback",
                         "wake_word", "saved_prompts"} <= ids)

    def test_copy_rules(self):
        for e in self.doc()["tips"]:
            self.assertNotIn("!", e["body"] + e["title"])
            self.assertLessEqual(len(e["title"]), 48)
            self.assertEqual(len(re.findall(r"[.?]", e["body"])), 1, e["id"])
            self.assertFalse(re.search(r"[\U0001F300-\U0001FAFF]", e["title"] + e["body"]))

    def test_schema_rejects_bad_entries(self):
        good = self.doc()["tips"][0]
        for mut, frag in [
            (lambda e: e.pop("requires"), "requires"),
            (lambda e: e.pop("id"), "id"),
            (lambda e: e.update(minDay=0), "minDay"),
            (lambda e: e.update(minDay="2"), "minDay"),
            (lambda e: e.update(id="Bad Id"), "snake_case"),
            (lambda e: e.update(action={"label": "x"}), "action.cmd"),
            (lambda e: e.update(action={"cmd": "x"}), "action.label"),
            (lambda e: e.update(action="x"), "action"),
            (lambda e: e.update(title=""), "title"),
            (lambda e: e.update(body="Wow! Great."), "exclamation"),
            (lambda e: e.update(strip="yes"), "strip"),
        ]:
            e = json.loads(json.dumps(good))
            mut(e)
            errs = T.validate_catalog({"tips": [e]})
            self.assertTrue(any(frag in x for x in errs), (frag, errs))
        dup = {"tips": [good, good]}
        self.assertTrue(any("duplicate" in x for x in T.validate_catalog(dup)))
        self.assertTrue(T.validate_catalog([]))
        self.assertTrue(T.validate_catalog({"tips": "no"}))

    def test_invalid_catalog_file_loads_as_empty(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            f.write('{"tips":[{"id":"x"}]}')
        try:
            self.assertEqual(T.load_catalog(f.name), [])
        finally:
            os.unlink(f.name)
        self.assertEqual(T.load_catalog("/nonexistent/tips.json"), [])


class Requires(Base):
    def test_missing_requires_is_never_returned(self):
        self.d.known_commands = ALL - {"pair_code"}
        self.assertIsNone(self.next("browser_words"))
        T.tips_list(self.d, {})
        items = [d for e, d in self.d.events if e == "tips"][-1]["items"]
        ids = {i["id"] for i in items}
        self.assertNotIn("browser_extension", ids)
        self.assertIn("camera", ids)

    def test_nothing_exists_gives_empty_list(self):
        T.known_names(None, refresh=True)
        d = FakeDaemon(known=())
        T._known_cache = set()
        try:
            T.tips_list(d, {})
        finally:
            T._known_cache = None
        self.assertEqual([x for e, x in d.events if e == "tips"][-1]["items"], [])

    def test_any_of_requires(self):
        e = {"requires": "nope|camera"}
        self.assertTrue(T.available(e, {"camera"}))
        self.assertFalse(T.available(e, {"other"}))
        self.assertFalse(T.available({"requires": ""}, {""}))

    def test_known_names_include_daemon_commands_of_this_build(self):
        names = T.known_names(None, refresh=True)
        self.assertIn("run", names)
        self.assertIn("setup", names)
        self.assertIn("tips_next", names)  # package COMMANDS are found too
        self.assertNotIn("wallet_status", names)

    def test_check_names_count(self):
        self.assertTrue(T.available({"requires": "wake_word"}, {"wake_word"}))


class Offers(Base):
    def test_offer_on_matching_context(self):
        t = self.next("browser_words")
        self.assertEqual(t["id"], "browser_extension")
        self.assertEqual(t["kind"], "offer")
        self.assertEqual(t["action"]["cmd"], "pair_code")
        self.assertIn("title", t)
        self.assertIn("body", t)

    def test_no_match_no_offer(self):
        self.assertIsNone(self.next("something_else"))
        self.assertIsNone(self.next(""))
        self.assertEqual(self.d.events, [])

    def test_one_offer_per_session(self):
        self.assertIsNotNone(self.next("browser_words"))
        self.assertIsNone(self.next("camera_ask"))
        self.assertIsNone(self.next("browser_words"))

    def test_next_session_may_offer_again(self):
        self.now += DAY
        self.assertIsNotNone(self.next("camera_ask"))
        self.new_session()
        self.assertIsNotNone(self.next("repeat_prompt"))
        self.assertEqual(self.read()["tips"]["sessionOffered"], T.SESSION_ID)

    def test_min_day(self):
        self.assertIsNone(self.next("camera_ask"))  # camera needs day 2, it is day 1
        self.now = T0 + DAY + 3600
        self.assertEqual(self.next("camera_ask")["id"], "camera")

    def test_no_offers_before_setup_is_done(self):
        for phase in ("first_run", "incomplete"):
            doc = self.read()
            doc["phase"] = phase
            self.write(doc)
            self.assertIsNone(self.next("browser_words"), phase)

    def test_no_state_file_no_offers(self):
        os.unlink(self.path)
        self.assertIsNone(self.next("browser_words"))
        self.assertFalse(os.path.exists(self.path))  # reading must not create it

    def test_first_ten_minutes_after_finish(self):
        self.write(done_doc(finish_ago=9 * MIN + 59, now=self.now))
        self.assertIsNone(self.next("browser_words"))
        self.write(done_doc(finish_ago=10 * MIN, now=self.now))
        self.assertIsNotNone(self.next("browser_words"))

    def test_finishedAt_overrides_step_stamps(self):
        doc = done_doc(finish_ago=3600, now=self.now)
        doc["finishedAt"] = self.now - 60
        self.write(doc)
        self.assertIsNone(self.next("browser_words"))

    def test_iso_and_ms_timestamps(self):
        self.assertEqual(T._ts("2026-12-19T10:00:00Z"), T._ts("2026-12-19T10:00:00+00:00"))
        self.assertEqual(T._ts(1_800_000_000_000), 1_800_000_000.0)
        self.assertIsNone(T._ts("junk"))
        self.assertIsNone(T._ts(None))
        doc = done_doc(now=self.now)
        doc["finishedAt"] = "1970-01-01T00:00:00Z"
        self.write(doc)
        self.assertIsNotNone(self.next("browser_words"))

    def test_none_while_a_task_runs(self):
        self.d.task = Running()
        self.assertIsNone(self.next("browser_words"))
        self.d.task = None
        self.assertIsNotNone(self.next("browser_words"))

    def test_stopped_task_does_not_block(self):
        t = Running()
        t.stopped = True
        self.d.task = t
        self.assertIsNotNone(self.next("browser_words"))

    def test_none_while_listening_or_busy_flag(self):
        self.assertIsNone(self.next("browser_words", listening=True))
        self.assertIsNone(self.next("browser_words", busy=True))
        self.d.listening = True
        self.assertIsNone(self.next("browser_words"))
        self.d.listening = False
        self.assertIsNotNone(self.next("browser_words"))

    def test_blocked_attempt_does_not_use_the_session_offer(self):
        self.next("browser_words", busy=True)
        self.assertIsNotNone(self.next("browser_words"))

    def test_string_context(self):
        T.tips_next(self.d, {"context": "browser_words"})
        self.assertEqual(len(self.d.tips()), 1)
        T.tips_next(self.d, "browser_words")
        self.assertEqual(len(self.d.tips()), 1)  # same session

    def test_other_state_fields_survive(self):
        self.next("browser_words")
        doc = self.read()
        self.assertEqual(doc["keepme"], {"x": 1})
        self.assertEqual(doc["winsCount"], 3)
        self.assertEqual(doc["tips"]["seen"], ["browser_extension"])
        self.assertIsNotNone(doc["tips"]["lastOfferAt"])

    def test_corrupt_state_is_left_alone(self):
        Path(self.path).write_text("{not json", encoding="utf-8")
        self.assertIsNone(self.next("browser_words"))
        T.tips_dismiss(self.d, {"id": "browser_extension"})
        self.assertEqual(Path(self.path).read_text(encoding="utf-8"), "{not json")


class Dismissals(Base):
    def test_one_dismissal_counts(self):
        self.next("browser_words")
        T.tips_dismiss(self.d, {"id": "browser_extension"})
        self.assertEqual(self.read()["tips"]["dismissed"], {"browser_extension": 1})

    def test_not_now_returns_in_a_later_session_after_a_day(self):
        self.next("browser_words")
        T.tips_dismiss(self.d, {"id": "browser_extension"})
        self.new_session()
        self.now += 3600
        self.assertIsNone(self.next("browser_words"))  # same day: the 24 h gap
        self.now += DAY
        self.assertEqual(self.next("browser_words")["id"], "browser_extension")

    def test_two_dismissals_mean_never_again(self):
        self.next("browser_words")
        T.tips_dismiss(self.d, {"id": "browser_extension"})
        self.new_session()
        self.now += 2 * DAY
        self.assertIsNotNone(self.next("browser_words"))
        T.tips_dismiss(self.d, {"id": "browser_extension"})
        for _ in range(3):
            self.new_session()
            self.now += 30 * DAY
            self.assertIsNone(self.next("browser_words"))
        self.assertEqual(self.read()["tips"]["dismissed"]["browser_extension"], 2)

    def test_never_show_this(self):
        T.tips_dismiss(self.d, {"id": "browser_extension", "never": True})
        self.assertGreaterEqual(self.read()["tips"]["dismissed"]["browser_extension"], 2)
        self.assertIsNone(self.next("browser_words"))

    def test_never_does_not_lower_a_higher_count(self):
        doc = self.read()
        doc["tips"] = {"dismissed": {"browser_extension": 5}}
        self.write(doc)
        T.tips_dismiss(self.d, {"id": "browser_extension", "never": True})
        self.assertEqual(self.read()["tips"]["dismissed"]["browser_extension"], 5)

    def test_accepting_the_action_ends_the_offer(self):
        self.next("browser_words")
        T.tips_dismiss(self.d, {"id": "browser_extension", "accepted": True})
        self.new_session()
        self.now += 5 * DAY
        self.assertIsNone(self.next("browser_words"))
        self.assertEqual(self.read()["tips"]["acted"], ["browser_extension"])
        self.assertNotIn("browser_extension", self.read()["tips"]["dismissed"])

    def test_dismissing_one_tip_does_not_touch_another(self):
        T.tips_dismiss(self.d, {"id": "browser_extension", "never": True})
        self.assertEqual(self.next("repeat_prompt") or {}, {})  # minDay 2 on day 1
        self.now += DAY
        self.assertEqual(self.next("repeat_prompt")["id"], "saved_prompts")

    def test_unknown_id_is_ignored(self):
        T.tips_dismiss(self.d, {"id": "../../etc"})
        T.tips_dismiss(self.d, {})
        T.tips_dismiss(self.d, None)
        self.assertNotIn("tips", self.read())

    def test_off_switch_and_back_on(self):
        T.tips_off(self.d, {"id": "browser_extension", "off": True})
        self.assertIsNone(self.next("browser_words"))
        item = [i for i in [d for e, d in self.d.events if e == "tips"][-1]["items"] if i["id"] == "browser_extension"][0]
        self.assertTrue(item["off"])
        T.tips_off(self.d, {"id": "browser_extension", "off": False})
        self.assertIsNotNone(self.next("browser_words"))

    def test_turning_back_on_forgives_two_dismissals(self):
        T.tips_dismiss(self.d, {"id": "browser_extension", "never": True})
        T.tips_off(self.d, {"id": "browser_extension", "off": False})
        self.assertIsNotNone(self.next("browser_words"))


class Persistence(Base):
    def test_state_survives_a_restart(self):
        self.next("browser_words")
        T.tips_dismiss(self.d, {"id": "browser_extension"})
        T.tips_off(self.d, {"id": "camera", "off": True})
        before = self.read()["tips"]
        T._known_cache = None  # a new process knows nothing
        self.new_session()
        d2 = FakeDaemon()
        T.tips_list(d2, {})
        items = {i["id"]: i for i in d2.events[-1][1]["items"]}
        self.assertEqual(items["browser_extension"]["dismissed"], 1)
        self.assertTrue(items["camera"]["off"])
        self.assertEqual(self.read()["tips"]["dismissed"], before["dismissed"])

    def test_session_flag_is_per_process(self):
        self.next("browser_words")
        self.assertEqual(self.read()["tips"]["sessionOffered"], T.SESSION_ID)
        self.new_session()
        self.assertNotEqual(self.read()["tips"]["sessionOffered"], T.SESSION_ID)

    def test_plan_section_7_fields_exist(self):
        self.next("browser_words")
        tips = self.read()["tips"]
        for k in ("seen", "dismissed", "lastOfferAt", "sessionOffered"):
            self.assertIn(k, tips)

    def test_concurrent_dismissals_do_not_lose_updates(self):
        ids = ["browser_extension", "camera", "talkback", "wake_word", "saved_prompts", "wallet", "scheduler", "premiere_panel"]
        ts = [threading.Thread(target=T.tips_dismiss, args=(self.d, {"id": i})) for i in ids]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(sorted(self.read()["tips"]["dismissed"]), sorted(ids))


class Strip(Base):
    def at_day(self, n):
        self.now = T0 + (n - 1) * DAY + 3600
        self.write(done_doc(now=self.now - DAY * (n - 1) if n == 1 else self.now - 3600 * 2, welcome=T0))

    def test_strip_only_on_days_2_7_21(self):
        for day, want in [(1, False), (2, True), (3, False), (6, False), (7, True), (8, False), (21, True), (22, False)]:
            self.new_session()
            self.write(done_doc(now=T0 + (day - 1) * DAY + 3600, welcome=T0))
            self.now = T0 + (day - 1) * DAY + 3600
            got = self.next("idle")
            self.assertEqual(got is not None, want, day)
            if got:
                self.assertEqual(got["kind"], "strip")

    def test_strip_once_per_day_milestone(self):
        self.now = T0 + DAY + 3600
        self.assertIsNotNone(self.next("idle"))
        self.new_session()
        self.assertIsNone(self.next("idle"))
        self.assertEqual(self.read()["tips"]["stripDays"], [2])

    def test_strip_once_per_session(self):
        self.now = T0 + DAY + 3600
        self.assertIsNotNone(self.next("idle"))
        self.assertIsNone(self.next("idle"))

    def test_strip_does_not_use_the_offer_cap(self):
        self.now = T0 + DAY + 3600
        self.assertIsNotNone(self.next("idle"))
        self.assertIsNotNone(self.next("camera_ask"))

    def test_strip_respects_quiet_period_and_tasks(self):
        self.now = T0 + DAY + 3600
        self.write(done_doc(finish_ago=5 * MIN, now=self.now))
        self.write({**self.read(), "welcomeShownAt": T0})
        self.assertIsNone(self.next("idle"))
        self.write({**self.read(), "steps": done_doc(now=self.now)["steps"]})
        self.d.task = Running()
        self.assertIsNone(self.next("idle"))
        self.d.task = None
        self.assertIsNone(self.next("idle", listening=True))
        self.assertIsNotNone(self.next("idle"))

    def test_strip_skips_unavailable_never_and_non_strip_entries(self):
        self.now = T0 + DAY + 3600
        self.d.known_commands = {"scheduler", "schedule_list", "camera"}  # scheduler entry has strip=false
        T.tips_dismiss(self.d, {"id": "camera", "never": True})
        self.assertIsNone(self.next("idle"))
        self.assertEqual(self.read()["tips"].get("stripDays", []), [])

    def test_strip_moves_to_next_entry_after_a_dismissal(self):
        self.now = T0 + 6 * DAY + 3600
        first = self.next("idle")
        self.assertIsNotNone(first)
        T.tips_dismiss(self.d, {"id": first["id"], "never": True})
        self.new_session()
        self.now = T0 + 20 * DAY + 3600
        second = self.next("idle")
        self.assertNotEqual(first["id"], second["id"])

    def test_day_number(self):
        doc = {"welcomeShownAt": T0}
        self.assertEqual(T.day_number(doc, T0), 1)
        self.assertEqual(T.day_number(doc, T0 + DAY - 1), 1)
        self.assertEqual(T.day_number(doc, T0 + DAY), 2)
        self.assertEqual(T.day_number({}, T0), 1)
        self.assertEqual(T.day_number({"firstWinAt": T0}, T0 + 6 * DAY), 7)


class Listing(Base):
    def test_list_has_every_available_feature_with_state(self):
        T.tips_list(self.d, {})
        ev, data = self.d.events[-1]
        self.assertEqual(ev, "tips")
        self.assertEqual({i["id"] for i in data["items"]}, {e["id"] for e in T.load_catalog()})
        for i in data["items"]:
            for k in ("id", "title", "body", "icon", "action", "off", "dismissed", "tried"):
                self.assertIn(k, i)

    def test_list_works_before_setup_is_done_and_without_a_file(self):
        os.unlink(self.path)
        T.tips_list(self.d, {})
        self.assertTrue(self.d.events[-1][1]["items"])

    def test_discover_phrase(self):
        for s in ("what can you do?", "What can you do", "hey nimbus, what can you do?", "what are your features", "What can Nimbus do?"):
            self.assertTrue(T.is_discover_phrase(s), s)
        for s in ("what can you do about the noise in this clip", "open chrome", ""):
            self.assertFalse(T.is_discover_phrase(s), s)

    def test_discover_command_opens_the_page(self):
        T.COMMANDS["tips_discover"](self.d, {})
        self.assertEqual(self.d.events[0][0], "open_discover")
        self.assertEqual(self.d.events[1][0], "tips")

    def test_commands_exported(self):
        self.assertEqual(set(T.COMMANDS), {"tips_next", "tips_dismiss", "tips_off", "tips_list", "tips_discover"})
        self.assertIsInstance(T.CHECKS, dict)


class FixtureFile(unittest.TestCase):
    def test_fixture_matches_catalog_shape(self):
        fx = json.loads(FIXTURE.read_text(encoding="utf-8"))
        self.assertIn("offer", fx)
        self.assertIn("items", fx)
        for it in fx["items"]:
            for k in ("id", "title", "body", "icon", "action", "off"):
                self.assertIn(k, it)


if __name__ == "__main__":
    unittest.main()
