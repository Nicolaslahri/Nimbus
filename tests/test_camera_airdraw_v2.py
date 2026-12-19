"""Air draw strokes reach the drawing v2 overlay as ink upserts, and the gesture mute works on Windows."""
import sys
import unittest
from unittest import mock

sys.path.insert(0, ".")
from camera import airdraw_map as M  # noqa: E402
from camera import airdraw_v2  # noqa: E402
from drawing.geometry import Monitor  # noqa: E402


class AirDrawV2(unittest.TestCase):
    def test_stroke_becomes_an_ink_upsert_offset_by_the_monitor(self):
        ev = M.stroke_payload("s1", [(10, 10), (20, 30), (40, 40)], "#ff4d4d")
        out = airdraw_v2.convert("draw", ev, [Monitor("DP-1", 1920, 0, 1920, 1080)])
        self.assertEqual(len(out), 1)
        name, p = out[0]
        self.assertEqual(name, "draw2")
        self.assertEqual(p["op"], "upsert")
        d = p["d"]
        self.assertEqual((d["id"], d["shape"], d["screen"]), ("s1", "ink", "DP-1"))
        self.assertEqual(d["box"][0], 1930)
        self.assertTrue(d["prims"][0]["d"].startswith("M 1930"))

    def test_a_growing_stroke_keeps_its_id_and_a_tap_still_draws(self):
        mons = [Monitor("A", 0, 0, 800, 600)]
        a = airdraw_v2.convert("draw", M.stroke_payload("s", [(5, 5)]), mons)[0][1]["d"]
        b = airdraw_v2.convert("draw", M.stroke_payload("s", [(5, 5), (50, 50)]), mons)[0][1]["d"]
        self.assertEqual(a["id"], b["id"])

    def test_clear_and_other_events_pass_through(self):
        self.assertEqual(airdraw_v2.convert("draw", {"clear": True}), [("draw2", {"op": "clear"})])
        self.assertEqual(airdraw_v2.convert("airpointer", {"on": False}), [("airpointer", {"on": False})])
        self.assertEqual(airdraw_v2.convert("draw", {"shape": "circle"}), [("draw", {"shape": "circle"})])


class MuteOnWindows(unittest.TestCase):
    def test_mute_uses_volume_mute_not_a_missing_media_key(self):
        import nimbusd
        fake = mock.Mock()
        with mock.patch.object(nimbusd, "WIN", True), mock.patch.object(nimbusd, "winsys", fake, create=True):
            self.assertEqual(nimbusd.toggle_sink_mute(), "toggled mute")
        fake.volume_mute.assert_called_once_with(None)
        fake.media_key.assert_not_called()


if __name__ == "__main__":
    unittest.main()
