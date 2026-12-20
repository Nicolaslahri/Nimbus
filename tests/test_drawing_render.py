"""Renders scenes with the same QML the shell and Windows hosts use (offscreen, software renderer)."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from tests.winpaths import file_url
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DRAW_URL = file_url(ROOT / "shell" / "draw")

try:
    import PySide6  # noqa: F401
    from PIL import Image, ImageChops
    HAVE = True
except ImportError:
    HAVE = False


def render(scene: dict, grab_ms: int = 1500, extra=()) -> "Image.Image":
    d = tempfile.mkdtemp(prefix="nimbus-draw-test-")
    sp, out = Path(d) / "scene.json", Path(d) / "out.png"
    sp.write_text(json.dumps(scene), encoding="utf-8")
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
    r = subprocess.run([sys.executable, "-m", "drawing.harness.render", str(sp), str(out), "--grab-ms", str(grab_ms), *extra],
                       cwd=ROOT, env=env, capture_output=True, text=True, timeout=90)
    assert r.returncode == 0 and out.exists(), r.stderr[-800:] + r.stdout[-300:]
    return Image.open(out).convert("RGB")


def plain(w=1920, h=1080):
    return render({"actions": []})


def changed(a, b, box, thr=40):
    d = ImageChops.difference(a.crop(box), b.crop(box)).convert("L").point(lambda v: 255 if v > thr else 0)
    return d.histogram()[255]


@unittest.skipUnless(HAVE, "PySide6 / Pillow not installed")
class Render(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bg = plain()
        cls.s = cls.bg.width / 1920     # the harness scales big scenes to fit the offscreen screen

    def box(self, x, y, w, h):
        s = self.s
        return (round(x * s), round(y * s), round((x + w) * s), round((y + h) * s))

    def test_ring_lands_on_the_save_button_not_elsewhere(self):
        im = render({"actions": [{"do": "draw", "shape": "circle", "at": {"mark": "m1"}}]})
        self.assertGreater(changed(self.bg, im, self.box(1300, 870, 250, 110)), 200)      # around Save (1340,900,150,52)
        self.assertEqual(changed(self.bg, im, self.box(0, 0, 1000, 700)), 0)              # nothing far away

    def test_reduce_motion_draws_at_once(self):
        scene = {"actions": [{"do": "draw", "shape": "box", "at": {"mark": "m8"}}]}
        quick = render(scene, 60, ["--reduce-motion"])
        self.assertGreater(changed(self.bg, quick, self.box(500, 500, 450, 90)), 100)

    def test_draw_on_is_progressive(self):
        scene = {"actions": [{"do": "draw", "shape": "underline", "at": {"mark": "m5"}, "seconds": 0}]}
        early, late = render(scene, 60), render(scene, 1500)
        region = self.box(500, 330, 600, 30)
        self.assertLess(changed(self.bg, early, region), changed(self.bg, late, region))

    def test_spotlight_dims_the_rest_but_not_the_target(self):
        im = render({"actions": [{"do": "draw", "shape": "spotlight", "at": {"mark": "m1"}}]})
        far, near = self.box(100, 600, 200, 200), self.box(1340, 900, 150, 52)
        self.assertGreater(changed(self.bg, im, far), 5000)
        self.assertLess(changed(self.bg, im, near), 50)

    def test_blur_hides_the_secret(self):
        sharp = render({"actions": []})
        im = render({"actions": [{"do": "draw", "shape": "blur", "at": {"mark": "m6"}}]})
        b = self.box(534, 385, 300, 40)
        self.assertGreater(changed(sharp, im, b, thr=20), 300)      # the text pixels are gone

    def test_tutorial_shows_only_the_current_step(self):
        scene = {"actions": [{"do": "draw", "group": "t", "shapes": [
            {"shape": "badge", "num": 1, "at": {"mark": "m5"}, "step": 1}, {"shape": "badge", "num": 2, "at": {"mark": "m8"}, "step": 2}]}]}
        im = render(scene)
        self.assertGreater(changed(self.bg, im, self.box(500, 260, 60, 40)), 50)          # step 1 badge at m5's corner
        self.assertEqual(changed(self.bg, im, self.box(500, 500, 60, 40)), 0)             # step 2 not shown
        scene["actions"].append({"do": "next"})
        im2 = render(scene)
        self.assertGreater(changed(self.bg, im2, self.box(500, 500, 60, 40)), 50)
        self.assertEqual(changed(self.bg, im2, self.box(500, 260, 60, 40)), 0)

    def test_every_shape_renders_without_qml_errors(self):
        shapes = [{"shape": s, "at": {"mark": "m3"}, **({"to": {"mark": "m7"}} if s in ("arrow", "line", "measure") else {}),
                   **({"text": "Note"} if s in ("callout", "label", "text") else {}),
                   **({"points": [[100, 100], [200, 160], [260, 120]]} if s == "ink" else {})}
                  for s in ("text", "arrow", "line", "circle", "ellipse", "box", "rbox", "underline", "highlight", "badge",
                            "callout", "spotlight", "blur", "ink", "measure", "label")]
        d = tempfile.mkdtemp()
        p = Path(d, "s.json")
        p.write_text(json.dumps({"actions": [{"do": "draw", "shapes": shapes}]}), encoding="utf-8")
        r = subprocess.run([sys.executable, "-m", "drawing.harness.render", str(p), str(Path(d, "o.png"))], cwd=ROOT,
                           env={**os.environ, "QT_QPA_PLATFORM": "offscreen"}, capture_output=True, text=True, timeout=90)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("qml", r.stderr.lower().replace("scene.qml", ""), r.stderr)
        self.assertNotIn("TypeError", r.stderr)

    def test_ink_layer_and_chip_load(self):
        qml = (f'import QtQuick\nimport "{DRAW_URL}"\nItem {{ width: 400; height: 300\n'
               'InkLayer { anchors.fill: parent }\nStepChip { chip: ({n:1,total:3,prev:false,next_label:"Next",group:"g"}); pos: ({x:10,y:10}) }\n}\n')
        d = tempfile.mkdtemp()
        Path(d, "T.qml").write_text(qml, encoding="utf-8")
        code = ("import os,sys\nos.environ['QT_QPA_PLATFORM']='offscreen'\nfrom PySide6.QtCore import QUrl,QTimer\n"
                "from PySide6.QtGui import QGuiApplication\nfrom PySide6.QtQuick import QQuickView\napp=QGuiApplication([])\n"
                f"v=QQuickView(); v.setSource(QUrl.fromLocalFile({str(Path(d, 'T.qml'))!r}))\n"
                "print('READY' if v.status()==QQuickView.Ready else 'ERR '+str([e.toString() for e in v.errors()]))\n")
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
        self.assertIn("READY", r.stdout, r.stdout + r.stderr)


class WindowsHits(unittest.TestCase):
    def test_mask_rects(self):
        sys.path.insert(0, str(ROOT / "windows"))
        import draw_hits
        self.assertEqual(draw_hits.mask_rects([{"x": 1.2, "y": 2.7, "w": 10, "h": 5}]), [(1, 2, 11, 6)])
        self.assertFalse(draw_hits.input_wanted([]))
        self.assertLessEqual(len(draw_hits.mask_rects([{"x": i * 10, "y": 0, "w": 8, "h": 8} for i in range(300)])), 64)


if __name__ == "__main__":
    unittest.main()
