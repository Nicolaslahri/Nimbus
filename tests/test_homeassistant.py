"""Home Assistant integration: config privacy, discovery, fuzzy matching, commands, cards. No network: a fake Home
Assistant answers through homeassistant._urlopen."""
import json
import os
import stat
import sys
import tempfile
import unittest
import urllib.error
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import homeassistant as ha
import memory
import quick
from tests.winpaths import assert_mode, posix# noqa: E402

TOKEN = "eyJhbGciOiJIUzI1NiJ9.testtokentesttokentesttoken.sig123"


def st(eid, state, **attrs):
    return {"entity_id": eid, "state": state, "attributes": attrs}


def world():
    return [
        st("light.bedroom_light", "on", friendly_name="Bedroom Light", brightness=153),
        st("light.bedroom_lamp", "off", friendly_name="Bedroom Lamp"),
        st("light.bedroom_ceiling", "off", friendly_name="Bedroom Ceiling"),
        st("light.kitchen_ceiling", "off", friendly_name="Kitchen Ceiling"),
        st("light.desk_strip", "on", friendly_name="Desk Strip"),
        st("climate.living_ac", "cool", friendly_name="Living Room AC", temperature=22, current_temperature=25.5,
           min_temp=16, max_temp=30, hvac_modes=["off", "cool", "heat", "auto"]),
        st("lock.front_door", "locked", friendly_name="Front Door"),
        st("cover.garage_door", "closed", friendly_name="Garage Door", device_class="garage"),
        st("cover.living_blinds", "open", friendly_name="Living Room Blinds", current_position=60),
        st("scene.movie_night", "scening", friendly_name="Movie Night"),
        st("script.goodnight", "off", friendly_name="Goodnight"),
        st("sensor.bedroom_temp", "21.4", friendly_name="Bedroom Temperature", unit_of_measurement="°C",
           device_class="temperature"),
        st("sensor.hall_humidity", "48", friendly_name="Hall Humidity", unit_of_measurement="%", device_class="humidity"),
        st("binary_sensor.front_door_open", "off", friendly_name="Front Door Sensor", device_class="door"),
        st("automation.junk", "on", friendly_name="Junk"),
        st("zone.home", "0", friendly_name="Home"),          # not a kind Nimbus uses
    ]


AREAS = {"light.bedroom_light": "Bedroom", "light.bedroom_lamp": "Bedroom", "light.kitchen_ceiling": "Kitchen",
         "climate.living_ac": "Living Room", "sensor.bedroom_temp": "Bedroom", "sensor.hall_humidity": "Hall",
         "lock.front_door": "Hall", "cover.living_blinds": "Living Room"}


class FakeHA:
    def __init__(self, states=None, token=TOKEN):
        self.states = {s["entity_id"]: s for s in (states or world())}
        self.calls, self.token, self.down, self.areas = [], token, False, True

    def __call__(self, req, timeout=0):
        if self.down:
            raise urllib.error.URLError("refused")
        if req.headers.get("Authorization") != "Bearer " + self.token:
            raise urllib.error.HTTPError(req.full_url, 401, "no", {}, None)
        path = req.full_url.split("/api", 1)[1]
        body = json.loads(req.data) if req.data else None
        out = None
        if path == "/config":
            out = {"location_name": "Casa"}
        elif path == "/states":
            out = list(self.states.values())
        elif path.startswith("/states/"):
            out = self.states.get(path[8:])
            if out is None:
                raise urllib.error.HTTPError(req.full_url, 404, "x", {}, None)
        elif path == "/template":
            if not self.areas:
                raise urllib.error.HTTPError(req.full_url, 400, "x", {}, None)
            return _R(json.dumps(AREAS))
        elif path.startswith("/services/"):
            dom, svc = path.split("/")[2:4]
            self.calls.append((dom, svc, body))
            s = self.states[body["entity_id"]]
            new = {"turn_on": "on", "turn_off": "off", "lock": "locked", "unlock": "unlocked",
                   "open_cover": "open", "close_cover": "closed"}.get(svc)
            if new:
                s["state"] = new
            if svc == "toggle":
                s["state"] = "off" if s["state"] == "on" else "on"
            if svc == "set_temperature":
                s["attributes"]["temperature"] = body["temperature"]
            if svc == "turn_on" and "brightness_pct" in body:
                s["attributes"]["brightness"] = body["brightness_pct"] * 2.55
            out = []
        return _R(json.dumps(out))


class _R:
    def __init__(self, text):
        self.t = text

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return self.t.encode()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.tmp.name
        self.patches = [mock.patch.object(ha, "CONFIG_DIR", os.path.join(t, "cfg")),
                        mock.patch.object(ha, "STATE_DIR", os.path.join(t, "state")),
                        mock.patch.object(memory, "PATH", os.path.join(t, "cfg", "memory.json")),
                        mock.patch.object(quick, "CONFIG_DIR", os.path.join(t, "cfg"))]
        for p in self.patches:
            p.start()
        self.fake = FakeHA()
        self.p2 = mock.patch.object(ha, "_urlopen", self.fake)
        self.p2.start()
        ha._cache.update(at=0.0, entities=None)
        ha._ready.update(at=0.0, v=False)
        ha._pick["text"] = ""

    def tearDown(self):
        self.p2.stop()
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def connect(self):
        ha.save_config("homeassistant.local", TOKEN)
        ha.discover(force=True)

    def say(self, text):
        m = quick.match(text)
        self.assertIsNotNone(m, text)
        out = []
        quick.run(m[1], lambda k, v: out.append((k, v)))
        return dict(out)


class Config(Base):
    def test_url_forms(self):
        n = ha.normalize_url
        self.assertEqual(n("homeassistant.local"), "http://homeassistant.local:8123")
        self.assertEqual(n("192.168.0.5:8123/"), "http://192.168.0.5:8123")
        self.assertEqual(n("https://ha.example.com/api/"), "https://ha.example.com")
        self.assertEqual(n("<http://x.local:8123>"), "http://x.local:8123")
        for bad in ("", "javascript:alert(1)", "ftp://x", "http://a b"):
            with self.assertRaises(ValueError):
                n(bad)

    def test_token_check(self):
        self.assertEqual(ha.check_token("Bearer " + TOKEN), TOKEN)
        with self.assertRaises(ValueError):
            ha.check_token("hello there")

    @unittest.skipIf(sys.platform.startswith("win"), "POSIX modes")
    def test_config_private(self):
        ha.save_config("x.local", TOKEN)
        assert_mode(self, ha._cfg_path(), 0o600)
        self.assertEqual(ha.load_config()["token"], TOKEN)

    def test_windows_path_has_no_chmod(self):
        with mock.patch.object(ha, "WIN", True), mock.patch("os.chmod", side_effect=AssertionError("chmod on Windows")):
            ha.save_config("x.local", TOKEN)
        self.assertTrue(ha.configured())

    def test_token_never_in_memory_cache_or_errors(self):
        self.connect()
        for path in (ha._cache_path(), memory.PATH):
            if os.path.exists(path):
                self.assertNotIn(TOKEN, open(path).read())
        self.fake.token = "other-token-other-token-other"
        with self.assertRaises(ha.HAError) as c:
            ha.discover(force=True)
        self.assertNotIn(TOKEN, str(c.exception))
        self.assertIn("rejected", str(c.exception))

    def test_unreachable_message(self):
        ha.save_config("x.local", TOKEN)
        self.fake.down = True
        with self.assertRaises(ha.HAError) as c:
            ha.discover(force=True)
        self.assertIn("can't reach", str(c.exception))
        self.assertNotIn(TOKEN, str(c.exception))

    def test_disconnect_removes_everything(self):
        self.connect()
        self.assertTrue(ha.disconnect())
        self.assertFalse(ha.configured())
        self.assertEqual(ha.cached(), [])


class Platforms(unittest.TestCase):
    """Where the private files go on each OS (the module computes this at import)."""

    def reload_as(self, platform, env):
        import importlib
        with mock.patch.object(sys, "platform", platform), mock.patch.dict(os.environ, env):
            m = importlib.reload(ha)
            out = (m.WIN, m.CONFIG_DIR, m.STATE_DIR)
        importlib.reload(ha)
        return out

    def test_windows(self):
        win, cfg, state = self.reload_as("win32", {"APPDATA": "C:/Users/u/AppData/Roaming", "LOCALAPPDATA": "C:/Users/u/AppData/Local"})
        self.assertTrue(win)
        self.assertEqual(cfg, os.path.join("C:/Users/u/AppData/Roaming", "nimbus"))
        self.assertTrue(state.startswith("C:/Users/u/AppData/Local"))

    def test_mac_and_linux(self):
        win, cfg, state = self.reload_as("darwin", {"XDG_CONFIG_HOME": "/x/cfg"})
        self.assertFalse(win)
        self.assertEqual(posix(cfg), "/x/cfg/nimbus")
        self.assertIn("Library", state)
        win, cfg, state = self.reload_as("linux", {"XDG_CONFIG_HOME": "/x/cfg", "XDG_STATE_HOME": "/x/st"})
        self.assertEqual((posix(cfg), posix(state)), ("/x/cfg/nimbus", "/x/st/nimbus"))


class Discovery(Base):
    def test_discover_filters_and_areas(self):
        self.connect()
        ents = {e["id"]: e for e in ha.cached()}
        self.assertNotIn("zone.home", ents)
        self.assertEqual(ents["light.bedroom_light"]["area"], "Bedroom")
        self.assertEqual(ents["light.desk_strip"]["area"], "")

    def test_areas_optional(self):
        self.fake.areas = False
        self.connect()
        self.assertTrue(ha.cached())
        self.assertEqual({e["area"] for e in ha.cached()}, {""})

    def test_disk_cache_used_after_restart(self):
        self.connect()
        ha._cache.update(at=0.0, entities=None)
        self.assertTrue(ha.cached())


class Fuzzy(Base):
    def setUp(self):
        super().setUp()
        self.connect()

    def one(self, text, domains=None):
        return [e["id"] for e in ha.resolve(text, domains)]

    def test_exact_and_typo(self):
        self.assertEqual(self.one("desk strip"), ["light.desk_strip"])
        self.assertEqual(self.one("kitchen ceiling light"), ["light.kitchen_ceiling"])
        self.assertEqual(self.one("kithcen light"), ["light.kitchen_ceiling"])

    def test_area_names_the_device(self):
        self.assertEqual(self.one("the kitchen light"), ["light.kitchen_ceiling"])

    def test_aliases(self):
        self.assertEqual(self.one("AC"), ["climate.living_ac"])
        self.assertEqual(self.one("living room air conditioner"), ["climate.living_ac"])
        self.assertEqual(self.one("blinds"), ["cover.living_blinds"])

    def test_ambiguous_asks(self):
        with self.assertRaises(ha.Ambiguous) as c:
            ha.resolve("bedroom", {"light"})
        self.assertEqual(set(c.exception.names), {"Bedroom Light", "Bedroom Lamp", "Bedroom Ceiling"})
        self.assertEqual(self.one("bedroom lamp"), ["light.bedroom_lamp"])      # the name says "lamp"
        self.assertEqual(self.one("the bedroom light"), ["light.bedroom_light"])

    def test_plural_means_all_of_the_kind(self):
        self.assertEqual(set(self.one("bedroom lights")),
                         {"light.bedroom_light", "light.bedroom_lamp", "light.bedroom_ceiling"})
        self.assertEqual(len(self.one("lights")), 5)
        self.assertEqual(self.one("the blinds"), ["cover.living_blinds"])     # never the garage door

    def test_unknown_device(self):
        with self.assertRaises(ha.HAError):
            ha.resolve("jacuzzi")

    def test_domain_restriction(self):
        self.assertEqual(self.one("movie night", {"scene", "script"}), ["scene.movie_night"])
        with self.assertRaises(ha.HAError):
            ha.resolve("front door", {"cover"})


class Acting(Base):
    def setUp(self):
        super().setUp()
        self.connect()

    def test_turn_off_one(self):
        r = ha.act("off", "kitchen ceiling light")
        self.assertEqual(self.fake.calls[-1], ("light", "turn_off", {"entity_id": "light.kitchen_ceiling"}))
        self.assertEqual(r["card"]["type"], "home")
        self.assertEqual(r["card"]["entity"], "light.kitchen_ceiling")

    def test_set_ac(self):
        r = ha.act("set", "AC", 24)
        self.assertEqual(self.fake.calls[-1][1:], ("set_temperature", {"entity_id": "climate.living_ac", "temperature": 24}))
        self.assertIn("24", r["say"])

    def test_set_ac_out_of_range_refused(self):
        with self.assertRaises(ha.HAError):
            ha.act("set", "AC", 240)
        self.assertEqual(self.fake.calls, [])

    def test_hvac_mode(self):
        ha.act("set", "AC", "heat")
        self.assertEqual(self.fake.calls[-1][1], "set_hvac_mode")
        with self.assertRaises(ha.HAError):
            ha.act("set", "AC", "dry")

    def test_brightness_clamped(self):
        ha.act("set", "desk strip", 500)
        self.assertEqual(self.fake.calls[-1][2]["brightness_pct"], 100)

    def test_all_lights_in_room(self):
        r = ha.act("off", "bedroom lights")
        self.assertEqual(len({c[2]["entity_id"] for c in self.fake.calls}), 3)
        self.assertEqual(r["card"]["type"], "notes")

    def test_unlock_and_garage_need_a_yes(self):
        with self.assertRaises(ha.Confirm):
            ha.act("unlock", "front door lock")
        with self.assertRaises(ha.Confirm):
            ha.act("open", "garage door")
        self.assertEqual(self.fake.calls, [])
        ha.act("open", "garage door", confirmed=True)
        self.assertEqual(self.fake.calls[-1][1], "open_cover")

    def test_locking_and_blinds_need_no_yes(self):
        ha.act("lock", "front door lock")
        ha.act("close", "living room blinds")
        self.assertEqual([c[1] for c in self.fake.calls], ["lock", "close_cover"])

    def test_scene(self):
        r = ha.act("on", "movie night")
        self.assertEqual(self.fake.calls[-1][:2], ("scene", "turn_on"))
        self.assertIn("Activated", r["say"])

    def test_sensor_is_read_only(self):
        with self.assertRaises(ha.HAError):    # sensors are not even candidates for a command
            ha.act("off", "hall humidity")

    def test_card_button_toggles(self):
        c = ha.toggle_entity("light.bedroom_light")
        self.assertEqual(self.fake.calls[-1][1], "turn_off")
        self.assertFalse(c["on"])
        with self.assertRaises(ha.HAError):
            ha.toggle_entity("garage; rm -rf")
        with self.assertRaises(ha.HAError):
            ha.toggle_entity("cover.garage_door")      # opening a garage door from a button is not allowed
        self.assertEqual(len(self.fake.calls), 1)

    def test_card_button_locks_an_unlocked_lock(self):
        self.fake.states["lock.front_door"]["state"] = "unlocked"
        ha.discover(force=True)
        ha.toggle_entity("lock.front_door")
        self.assertEqual(self.fake.calls[-1][:2], ("lock", "lock"))

    def test_setting_a_garage_door_position_asks_first(self):
        with self.assertRaises(ha.Confirm):
            ha.act("set", "garage door", 100)
        ha.act("set", "living blinds", 30)       # ordinary covers need no question


class Questions(Base):
    def setUp(self):
        super().setUp()
        self.connect()

    def test_is_it_on(self):
        r = ha.ask("desk strip")
        self.assertEqual(r["say"], "Desk Strip is on")

    def test_describe(self):
        d = {e["id"]: ha.describe(e) for e in ha.cached()}
        self.assertEqual(d["light.bedroom_light"], "on, 60%")
        self.assertEqual(d["climate.living_ac"], "cool, set to 22°, now 25.5°")
        self.assertEqual(d["sensor.bedroom_temp"], "21.4°C")
        self.assertEqual(d["cover.living_blinds"], "open 60%")
        self.assertEqual(d["binary_sensor.front_door_open"], "closed")

    def test_temperature_by_room(self):
        self.assertIn("21.4", ha.ask("bedroom", "temperature")["say"])
        self.assertIn("48", ha.ask("hall", "humidity")["say"])
        with self.assertRaises(ha.HAError):
            ha.ask("garden", "humidity")

    def test_whats_on(self):
        r = ha.whats_on("lights")
        self.assertIn("2 lights on", r["say"])
        self.assertEqual(r["card"]["type"], "notes")


class Rules(Base):
    def test_silent_when_not_connected(self):
        for t in ("turn off the bedroom light", "set AC to 24", "is the front door locked", "activate movie night"):
            self.assertIsNone(quick.match(t), t)

    def test_desktop_commands_unchanged(self):
        self.connect()
        self.assertEqual(quick.match("turn off wifi")[1]["do"], "radio")
        self.assertEqual(quick.match("close chrome")[1]["do"], "window")
        self.assertEqual(quick.match("close this window")[1]["do"], "window") if quick.match("close this window") else None
        self.assertIsNone(quick.match("turn off the jacuzzi"))
        self.assertEqual(quick.match("what's the weather")[1]["do"], "weather")

    def test_cold_cache_goes_to_the_ai_once(self):
        ha.save_config("x.local", TOKEN)
        with mock.patch.object(ha, "warm") as w:
            self.assertIsNone(quick.match("turn off the desk strip"))
        w.assert_called_once()

    def test_phrases(self):
        self.connect()
        cases = {
            "turn off the desk strip": ("off", "desk strip"),
            "Turn the desk strip on": ("on", "desk strip"),
            "switch off kitchen light": ("off", "kitchen light"),
            "toggle the desk strip": ("toggle", "desk strip"),
            "set AC to 24": ("set", "AC"),
            "set the AC to 24 degrees": ("set", "AC"),
            "set the temperature to 23": ("set", "Living Room AC"),
            "dim the desk strip to 30%": ("set", "desk strip"),
            "set the desk strip to 40 percent": ("set", "desk strip"),
            "close the blinds": ("close", "blinds"),
            "open the garage door": ("open", "garage door"),
            "unlock the front door": ("unlock", "front door"),
            "activate movie night": ("on", "movie night"),
            "run the goodnight routine": ("on", "goodnight"),
            "set the movie night scene": ("on", "movie night"),
            "is the front door locked?": ("ask", "front door"),
            "is the desk strip on": ("ask", "desk strip"),
            "what's the AC set to": ("ask", "AC"),
            "hey nimbus, please turn off the kitchen light": ("off", "kitchen light"),
        }
        for text, (op, target) in cases.items():
            m = quick.match(text)
            self.assertIsNotNone(m, text)
            self.assertEqual((m[1]["do"], m[1]["op"], m[1]["target"]), ("ha", op, target), text)
        self.assertEqual(quick.match("set AC to 24")[1]["value"], 24.0)
        self.assertEqual(quick.match("set the AC to cool mode")[1]["value"], "cool")
        m = quick.match("what's the temperature in the bedroom")
        self.assertEqual((m[1]["op"], m[1]["want"], m[1]["target"]), ("ask", "temperature", "bedroom"))
        self.assertEqual(quick.match("which lights are on")[1]["op"], "whats_on")
        self.assertEqual(quick.match("what's the temperature in London")[1]["do"], "weather")

    def test_setup_words(self):
        for t in ("connect home assistant", "set up Home Assistant", "link my smart home"):
            self.assertEqual(quick.match(t)[1]["op"], "setup", t)
        self.assertEqual(quick.match("disconnect home assistant")[1]["op"], "disconnect")


class Flows(Base):
    """The conversation, end to end through quick.run / answer_slot, the way nimbusd drives it."""

    def run_cmd(self, a):
        out = []
        try:
            quick.run(a, lambda k, v: out.append((k, v)))
        except quick.NeedInfo as q:
            return q, out
        return None, out

    def test_setup_conversation(self):
        q, _ = self.run_cmd(quick.match("connect home assistant")[1])
        self.assertEqual(q.slot, "ha_url")
        self.assertEqual(quick.answer_slot("ha_url", "homeassistant.local", ""), "http://homeassistant.local:8123")
        q, _ = self.run_cmd(q.then)
        self.assertEqual(q.slot, "ha_token")
        with self.assertRaises(ValueError):
            quick.answer_slot("ha_token", "nope", "")
        self.assertEqual(quick.answer_slot("ha_token", TOKEN, ""), "saved")
        q2, out = self.run_cmd(q.then)
        self.assertIsNone(q2)
        d = dict(out)
        self.assertIn("Connected to Casa", d["say"])
        self.assertTrue(ha.cached())
        self.assertNotIn(TOKEN, json.dumps(out))
        self.assertNotIn("ha_token", memory._load()["slots"])

    def test_bad_token_reports_clearly(self):
        ha.save_config("x.local", "wrongwrongwrongwrongwrong1")
        with self.assertRaises(ValueError) as c:
            quick.run({"do": "ha", "op": "setup", "stage": "finish"}, lambda *a: None)
        self.assertIn("rejected", str(c.exception))

    def test_unlock_asks_then_does(self):
        self.connect()
        q, _ = self.run_cmd(quick.match("unlock the front door")[1])
        self.assertEqual(q.slot, "ha_confirm")
        self.assertIn("Unlock Front Door", q.question)
        self.assertEqual(self.fake.calls, [])
        with self.assertRaises(quick.Declined):
            quick.answer_slot("ha_confirm", "no thanks", "")
        self.assertEqual(self.fake.calls, [])
        quick.answer_slot("ha_confirm", "yes", "")
        q2, out = self.run_cmd(q.then)
        self.assertIsNone(q2)
        self.assertEqual(self.fake.calls[-1][1], "unlock")

    def test_ambiguity_asks_which(self):
        self.connect()
        q, _ = self.run_cmd(quick.match("turn off the bedroom")[1])
        self.assertEqual(q.slot, "ha_pick")
        self.assertEqual(self.fake.calls, [])
        quick.answer_slot("ha_pick", "the lamp", "")
        q2, out = self.run_cmd(q.then)
        self.assertIsNone(q2)
        self.assertEqual(self.fake.calls[-1][2]["entity_id"], "light.bedroom_lamp")
        self.assertEqual(dict(out)["card"]["entity"], "light.bedroom_lamp")

    def test_unrelated_phrase_is_not_a_no(self):
        with self.assertRaises(ValueError) as c:
            quick.answer_slot("ha_confirm", "what time is it", "")
        self.assertNotIsInstance(c.exception, quick.Declined)

    def test_ambiguity_both(self):
        self.connect()
        q, _ = self.run_cmd(quick.match("turn off the bedroom")[1])
        quick.answer_slot("ha_pick", "both", "")
        q2, out = self.run_cmd(q.then)
        self.assertIsNone(q2)
        self.assertEqual(len({c[2]["entity_id"] for c in self.fake.calls}), 3)

    def test_full_commands(self):
        self.connect()
        self.assertEqual(self.say("turn off the desk strip")["say"], "Desk Strip is off")
        self.assertIn("24", self.say("set AC to 24")["say"])
        self.assertEqual(self.say("is the front door locked")["say"], "Front Door is locked")
        self.assertIn("Activated", self.say("activate movie night")["say"])
        c = self.say("what's the temperature in the bedroom")["card"]
        self.assertEqual(c["entity"], "sensor.bedroom_temp")

    def test_error_is_a_sentence(self):
        self.connect()
        self.fake.down = True
        with self.assertRaises(ValueError) as c:
            quick.run(quick.match("turn off the desk strip")[1], lambda *a: None)
        self.assertIn("can't reach", str(c.exception))

    def test_disconnect_asks_first(self):
        self.connect()
        q, _ = self.run_cmd(quick.match("disconnect home assistant")[1])
        self.assertEqual(q.slot, "ha_confirm")
        self.assertTrue(ha.configured())
        quick.answer_slot("ha_confirm", "yes", "")
        self.run_cmd(q.then)
        self.assertFalse(ha.configured())

    def test_card_action(self):
        self.connect()
        out = []
        quick.card_action("ha_toggle", "light.desk_strip", lambda k, v: out.append((k, v)))
        self.assertEqual(out[0][0], "card")
        self.assertEqual(out[0][1]["on"], False)
        out.clear()
        quick.card_action("ha_toggle", "nonsense", lambda k, v: out.append((k, v)))
        self.assertEqual(out[0][0], "say")


if __name__ == "__main__":
    unittest.main()
