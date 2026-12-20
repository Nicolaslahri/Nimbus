import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import os
import sys
import types
import unittest
from unittest import mock

import numpy as np

from camera import consent, docscan_cv, kill, router
from camera import features as feat
from camera.fakes import FakeVision
from camera.features import FeatureContext, doc_scan
from camera.errors import CameraError
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # noqa: E702  (camera_testkit sits beside this file)
from camera_testkit import CamCase

CARD = "4111 1111 1111 1111"      # the standard Visa test number (passes Luhn)


def _poly_mask(h, w, q):
    yy, xx = np.mgrid[0:h, 0:w]
    m = np.ones((h, w), bool)
    for i in range(4):
        a, b = q[i], q[(i + 1) % 4]
        m &= ((b[0] - a[0]) * (yy - a[1]) - (b[1] - a[1]) * (xx - a[0])) >= 0
    return m


def skewed_page(h=480, w=640, quad=((120, 60), (540, 100), (500, 420), (90, 380))):
    """A white sheet with 'writing' stripes, seen at an angle on a dark table (BGR, numpy only)."""
    q = np.array(quad, np.float32)
    img = np.full((h, w, 3), 45, np.uint8)
    mask = _poly_mask(h, w, q)
    pw, ph = 420, 320
    flat = np.full((ph, pw), 235, np.uint8)            # the sheet seen face on, with level lines of 'writing'
    for r in range(40, 290, 28):
        flat[r:r + 5, 30:390] = 20
    rect = np.array([[0, 0], [pw - 1, 0], [pw - 1, ph - 1], [0, ph - 1]], np.float64)
    hom = docscan_cv._homography(docscan_cv.order_corners(q).astype(np.float64), rect)
    ys, xs = np.nonzero(mask)
    p = hom @ np.stack([xs, ys, np.ones(xs.size)])
    px = np.clip(np.round(p[0] / p[2]).astype(int), 0, pw - 1)
    py = np.clip(np.round(p[1] / p[2]).astype(int), 0, ph - 1)
    img[ys, xs] = flat[py, px][:, None]
    return img, q


class Frame:
    def __init__(self, data):
        self.data = data


class StubLease:
    def __init__(self, broker, frames):
        self.broker, self._frames = broker, frames

    def frames(self, n=4, timeout_s=2.0):
        self.broker.frame_calls.append((n, timeout_s))
        return [Frame(f) for f in self._frames]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.broker.closed += 1


class StubBroker:
    def __init__(self, frames):
        self.frames, self.leases, self.frame_calls, self.closed = frames, [], [], 0

    def lease(self, feature_id, purpose, fps=2, ttl_s=2.0, want="latest"):
        if kill.is_tripped():
            raise CameraError("killed")
        self.leases.append((feature_id, purpose, fps, ttl_s, want))
        return StubLease(self, self.frames)


class Geometry(unittest.TestCase):
    def test_skewed_page_is_found_with_small_corner_error(self):
        img, q = skewed_page()
        quad, found = docscan_cv.find_document_quad(img)
        self.assertTrue(found)
        self.assertLess(float(np.abs(quad - q).max()), 8.0)

    def test_other_skews_and_rotation(self):
        for quad in (((80, 90), (560, 50), (590, 400), (110, 440)), ((200, 40), (600, 160), (440, 450), (40, 330))):
            img, q = skewed_page(quad=quad)
            got, found = docscan_cv.find_document_quad(img)
            with self.subTest(quad=quad):
                self.assertTrue(found)
                self.assertLess(float(np.abs(got - docscan_cv.order_corners(q)).max()), 8.0)

    def test_warp_makes_an_upright_clean_page(self):
        img, _ = skewed_page()
        out, quad, found = docscan_cv.scan(img)
        self.assertTrue(found)
        self.assertGreater(out.mean(), 200)                 # paper went white
        self.assertLess(out.min(), 120)                     # ink survived
        rows = (out.min(axis=2) < 100).mean(axis=1) > 0.3
        self.assertGreater(int(rows.sum()), 4)              # ink forms horizontal bands: the text is level

    def test_no_quad_falls_back_to_the_full_frame(self):
        for img in (np.full((240, 320, 3), 100, np.uint8), np.random.default_rng(1).integers(0, 255, (240, 320, 3), dtype=np.uint8)):
            quad, found = docscan_cv.find_document_quad(img)
            self.assertFalse(found)
            np.testing.assert_allclose(quad, docscan_cv.full_frame_quad(img))
            out, _, f2 = docscan_cv.scan(img)
            self.assertFalse(f2)
            self.assertEqual(out.shape[:2], (240, 320))

    def test_tiny_bright_patch_is_not_the_page(self):
        img = np.full((240, 320, 3), 40, np.uint8)
        img[10:40, 10:50] = 250
        self.assertFalse(docscan_cv.find_document_quad(img)[1])

    def test_shadow_is_removed(self):
        page = np.full((120, 160, 3), 230, np.uint8)
        page[:, 80:] = (page[:, 80:] * 0.6).astype(np.uint8)        # half the page in shadow
        out = docscan_cv.remove_shadow(page)
        self.assertLess(abs(float(out[60, 20].mean()) - float(out[60, 140].mean())), 25)


class Parsers(unittest.TestCase):
    def test_modes(self):
        cases = {"scan this": "page", "scan this page": "page", "scan the whiteboard": "whiteboard",
                 "scan this receipt": "receipt", "take notes from this": "notes", "scan this bill": "receipt"}
        for text, mode in cases.items():
            with self.subTest(text=text):
                self.assertEqual(doc_scan.detect_mode(text), mode)

    def test_phrases_route_here_and_others_do_not(self):
        saved = dict(feat.registry)
        self.addCleanup(lambda: (feat.registry.clear(), feat.registry.update(saved)))
        feat.register_feature(doc_scan.SPEC)
        for t in ("scan this", "scan this page", "Scan the whiteboard", "scan this receipt", "take notes from this", "save this scan",
                  "please scan the document"):
            with self.subTest(t=t):
                hit = feat.match_phrase(t)
                self.assertIsNotNone(hit)
                self.assertEqual(hit[0].id, "doc-scan")
        for t in ("scan my network", "scan this folder for viruses", "save this file"):
            with self.subTest(t=t):
                self.assertIsNone(feat.match_phrase(t))

    def test_receipt_us(self):
        f = doc_scan.parse_receipt("""FRESH MART
123 Main Street
Date: 03/14/2024  10:32
Milk 2% 1gal          3.49
2 x Bread             5.00
Eggs                  4.29
SUBTOTAL             12.78
TAX 8%                1.02
TOTAL               $13.80
Thank you""")
        self.assertEqual(f["merchant"], "FRESH MART")
        self.assertEqual(f["date"], "2024-03-14")
        self.assertEqual(f["total"], 13.80)
        self.assertEqual(f["tax"], 1.02)
        self.assertEqual(f["currency"], "$")
        self.assertEqual([i["name"] for i in f["items"]], ["Milk 2% 1gal", "Bread", "Eggs"])
        self.assertEqual(f["items"][1]["qty"], "2")
        self.assertEqual(f["items"][1]["amount"], 5.00)
        table = doc_scan.format_receipt(f)
        self.assertIn("Merchant: FRESH MART", table)
        self.assertIn("Item", table)
        self.assertIn("$13.80", table)

    def test_receipt_european_decimal_commas(self):
        f = doc_scan.parse_receipt("""Cafe Roma
Rechnung 14.03.2024
2x Espresso        3,60
1x Croissant       2,40
Summe              6,00
MwSt 19%           0,96""")
        self.assertEqual(f["merchant"], "Cafe Roma")
        self.assertEqual(f["date"], "2024-03-14")
        self.assertEqual(f["total"], 6.0)
        self.assertEqual(f["tax"], 0.96)
        self.assertEqual(f["currency"], "€")
        self.assertEqual([(i["name"], i["qty"], i["amount"]) for i in f["items"]], [("Espresso", "2", 3.6), ("Croissant", "1", 2.4)])

    def test_receipt_indian_gst_with_cgst_sgst(self):
        f = doc_scan.parse_receipt("""SHARMA SWEETS
Shop 4, MG Road, Pune
GSTIN: 27AAPFU0939F1ZV
Invoice No: 1182   Date: 14-03-2024
Samosa  2 x 15.00      30.00
Jalebi 250g            75.00
Kaju Katli 500 g      450.00
Sub Total             555.00
CGST 2.5%              13.88
SGST 2.5%              13.88
Grand Total  ₹        582.76""")
        self.assertEqual(f["merchant"], "SHARMA SWEETS")
        self.assertEqual(f["date"], "2024-03-14")
        self.assertEqual(f["currency"], "₹")
        self.assertEqual(f["total"], 582.76)
        self.assertEqual(f["subtotal"], 555.0)
        self.assertEqual(f["tax"], 27.76)
        self.assertEqual([t["label"] for t in f["tax_lines"]], ["CGST", "SGST"])
        self.assertEqual([i["name"] for i in f["items"]], ["Samosa", "Jalebi 250g", "Kaju Katli 500 g"])
        self.assertEqual(f["items"][0]["amount"], 30.0)
        self.assertIn("CGST", doc_scan.format_receipt(f))

    def test_to_float(self):
        for s, v in (("1,234.50", 1234.5), ("3,60", 3.6), ("1.234,50", 1234.5), ("₹ 31", 31.0), ("1,234", 1234.0), ("12,50", 12.5)):
            self.assertEqual(doc_scan.to_float(s), v, s)

    def test_todos(self):
        t = "Sprint plan\n[ ] email Ravi\n- TODO: book room\nTo do:\n- ship docs\n- email ravi\n\nNotes here"
        self.assertEqual(doc_scan.extract_todos(t), ["email Ravi", "book room", "ship docs"])

    def test_sensitive(self):
        self.assertEqual(doc_scan.sensitive_kinds("pay " + CARD + " now"), ["card"])
        self.assertEqual(doc_scan.sensitive_kinds("ref 4111 1111 1111 1112"), [])      # fails Luhn
        self.assertIn("PAN", doc_scan.sensitive_kinds("ABCDE1234F"))
        self.assertIn("Aadhaar", doc_scan.sensitive_kinds("1234 5678 9012"))
        self.assertNotIn("1111 1111", doc_scan.mask_sensitive("x " + CARD))

    def test_clean_text_joins_wraps(self):
        self.assertEqual(doc_scan.clean_text("The quick brown\nfox jumped over\nan exam-\nple.\n\nNext para"),
                         "The quick brown fox jumped over an example.\n\nNext para")


class RunCase(CamCase):
    def setUp(self):
        super().setUp()
        home = os.path.join(self.tmp, "home")
        os.makedirs(home)
        self.home = home
        p = mock.patch.dict(os.environ, {"HOME": home})
        p.start()
        self.addCleanup(p.stop)
        doc_scan.forget_last()
        self.addCleanup(doc_scan.forget_last)
        self.cards, self.said, self.confirms = [], [], []
        self.confirm_answer = True
        self.ocr_text = "Meeting notes\nWe decided to move the launch to May.\nBudget stays the same.\nNew hire starts in June."
        self.frames, _ = [skewed_page()[0], skewed_page()[0]], None
        self.broker = StubBroker(self.frames)
        self.vision = FakeVision(self.answer)
        sys.modules.pop("invoices", None)

    def answer(self, prompt):
        if prompt == "ocr":
            return self.ocr_text
        if "SUMMARY" in prompt:
            return "SUMMARY:\n- Launch moves to May\n- Budget unchanged\n- New hire in June"
        return "## Plan\n- Ship docs\n- Review budget\nTODO:\n- email Ravi\n- book room"

    def ctx(self):
        return FeatureContext(broker=self.broker, vision=self.vision, say=self.said.append, card=self.cards.append,
                              draw=lambda d: None, status=lambda t: None,
                              confirm=lambda q: (self.confirms.append(q), self.confirm_answer)[1], settings=lambda k, d=None: d)

    def files(self):
        return sorted(os.path.join(r, f) for r, _, fs in os.walk(self.home) for f in fs)

    def actions(self, card=None):
        return [a["label"] for a in (card or self.cards[-1])["actions"]]


class Flow(RunCase):
    def test_page_scan(self):
        res = doc_scan.run(self.ctx(), "scan this page")
        self.assertTrue(res.ok)
        self.assertEqual(self.broker.leases[0][0], "doc-scan")
        self.assertEqual(self.broker.leases[0][2:], (3, 3.0, "burst"))              # 3 fps, up to 3 s
        self.assertEqual(self.broker.closed, 1)
        card = self.cards[-1]
        self.assertEqual((card["type"], card["icon"], card["tone"]), ("info", "document_scanner", "#ffd18c"))
        self.assertEqual(self.actions(), ["Copy", "Add to notes"])
        self.assertIn("Launch moves to May", card["text"])
        self.assertIn("We decided to move the launch to May.", card["text"])
        self.assertTrue(card["preview"].startswith("data:image/jpeg;base64,"))
        copy = card["actions"][0]
        self.assertEqual((copy["what"], copy["arg"]), ("copy", card["text"]))

    def test_whiteboard_scan_has_notes_and_todos(self):
        self.ocr_text = "Sprint plan\n[ ] email Ravi\nTO DO:\n- order pizza"
        res = doc_scan.run(self.ctx(), "scan the whiteboard")
        text = self.cards[-1]["text"]
        self.assertEqual(self.cards[-1]["title"], "Whiteboard notes")
        self.assertIn("## Plan", text)
        self.assertIn("To do", text)
        for t in ("email Ravi", "order pizza", "book room"):
            self.assertIn("- " + t, text)
        self.assertEqual(res.data["todos"], ["email Ravi", "order pizza", "book room"])

    def test_receipt_scan_makes_a_table_without_a_second_model_call(self):
        self.ocr_text = "SHARMA SWEETS\nDate: 14-03-2024\nJalebi 250g   75.00\nCGST 2.5%  1.88\nSGST 2.5%  1.88\nGrand Total  ₹ 78.76"
        res = doc_scan.run(self.ctx(), "scan this receipt")
        self.assertEqual([c[0] for c in self.vision.calls], ["ocr"])
        text = self.cards[-1]["text"]
        for want in ("Merchant: SHARMA SWEETS", "Date: 2024-03-14", "Total: ₹78.76", "Tax: ₹3.76", "Jalebi 250g"):
            self.assertIn(want, text)
        self.assertEqual(res.data["fields"]["total"], 78.76)

    def test_send_to_invoice_only_when_the_integration_exists(self):
        self.ocr_text = "Shop\nTea 10.00\nTotal 10.00"
        # f2-gst-invoice (invoices.py) is merged now, so "the integration is missing" has to be simulated
        with mock.patch.dict(sys.modules, {"invoices": None}):
            doc_scan.run(self.ctx(), "scan this receipt")
            self.assertNotIn("Send to invoice", self.actions())
        calls = []
        fake = types.SimpleNamespace(create_invoice=lambda req: (calls.append(req), {"number": "INV-1", "customer": "Shop", "path": "/x.pdf"})[1])
        with mock.patch.dict(sys.modules, {"invoices": fake}):
            doc_scan.run(self.ctx(), "scan this receipt")
            self.assertIn("Send to invoice", self.actions())
            btn = [a for a in self.cards[-1]["actions"] if a["label"] == "Send to invoice"][0]
            emitted = []
            doc_scan.handle_action(btn["what"], btn["arg"], lambda ev, d: emitted.append((ev, d)))
        self.assertEqual(calls[0]["customer"], "Shop")
        self.assertEqual(calls[0]["items"][0]["desc"], "Tea")
        self.assertEqual(emitted[0][0], "card")

    def test_default_flow_writes_no_files(self):
        for phrase in ("scan this page", "scan the whiteboard", "scan this receipt"):
            doc_scan.run(self.ctx(), phrase)
        self.assertEqual(self.files(), [])
        self.assertEqual(self.confirms, [])

    def test_save_needs_a_confirm_and_writes_exactly_one_file(self):
        doc_scan.run(self.ctx(), "scan this page")
        self.assertEqual(self.files(), [])
        self.confirm_answer = False
        res = doc_scan.run(self.ctx(), "save this scan")
        self.assertFalse(res.ok)
        self.assertEqual(len(self.confirms), 1)
        self.assertEqual(self.files(), [])                               # a no writes nothing
        self.confirm_answer = True
        res = doc_scan.run(self.ctx(), "save this scan")
        files = self.files()
        self.assertEqual(len(files), 1)
        self.assertTrue(files[0].startswith(os.path.join(self.home, "Pictures", "Nimbus scans", "scan_")))
        self.assertTrue(files[0].endswith(".png"))
        with open(files[0], "rb") as fh:
            self.assertEqual(fh.read(8), b"\x89PNG\r\n\x1a\n")
        self.assertEqual(res.data["path"], files[0])
        self.assertIn(files[0], self.cards[-1]["text"])
        self.assertEqual(len(self.broker.leases), 1)                     # saving never reopens the camera

    @unittest.skipIf(os.name != "posix", "file modes are a POSIX thing")
    def test_saved_scan_and_its_folder_are_owner_only(self):
        import stat
        doc_scan.run(self.ctx(), "scan this page")
        self.confirm_answer = True
        doc_scan.run(self.ctx(), "save this scan")
        path = self.files()[0]
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(path)).st_mode), 0o700)

    def test_save_with_nothing_scanned_or_after_kill_or_expiry(self):
        res = doc_scan.run(self.ctx(), "save this scan")
        self.assertFalse(res.ok)
        self.assertEqual(self.confirms, [])
        doc_scan.run(self.ctx(), "scan this page")
        kill.trip()
        kill.clear(confirmed=True)
        self.assertIsNone(doc_scan.last_scan())
        doc_scan.run(self.ctx(), "scan this page")
        with mock.patch.object(doc_scan, "_clock", lambda: doc_scan._last["t"] + doc_scan.KEEP_S + 1):
            self.assertIsNone(doc_scan.last_scan())
        self.assertEqual(self.files(), [])

    def test_card_number_stays_local_and_off_the_clipboard(self):
        self.ocr_text = f"Payment slip\nCard {CARD}\nAmount 40.00"
        for phrase in ("scan this page", "scan this receipt", "scan the whiteboard"):
            self.cards.clear()
            doc_scan.run(self.ctx(), phrase)
            card = self.cards[-1]
            with self.subTest(phrase=phrase):
                self.assertIn("This looks like a card number, keeping it local and not copying it", card["text"])
                self.assertEqual(card["actions"], [])                      # no Copy, no Add to notes, no invoice
                self.assertNotIn("4111", json.dumps(card))
                self.assertNotIn("1111 1111", json.dumps(card))
                if phrase != "scan this receipt":
                    self.assertIn("1111", card["text"])                    # masked, last four only
        self.assertEqual({c[0] for c in self.vision.calls}, {"ocr"})       # nothing else went to any model
        self.assertNotIn(CARD, " ".join(self.said))

    def test_card_number_is_not_copied_by_any_card_action_or_note(self):
        self.ocr_text = f"Card {CARD}"
        doc_scan.run(self.ctx(), "scan this page")
        with mock.patch("subprocess.run") as run:
            for a in self.cards[-1]["actions"]:
                doc_scan.handle_action(a["what"], a["arg"], lambda *x: None)
        run.assert_not_called()

    def test_no_text_is_a_calm_failure(self):
        self.ocr_text = "  "
        res = doc_scan.run(self.ctx(), "scan this page")
        self.assertFalse(res.ok)
        self.assertIn("Nothing to read", self.cards[-1]["title"])

    def test_no_frames(self):
        self.broker.frames = []
        res = doc_scan.run(self.ctx(), "scan this page")
        self.assertFalse(res.ok)
        self.assertEqual(self.cards, [])

    def test_model_failure_falls_back_to_plain_text(self):
        def boom(prompt):
            if prompt == "ocr":
                return self.ocr_text
            raise CameraError("no local vision model is running")
        self.vision = FakeVision(boom)
        res = doc_scan.run(self.ctx(), "scan this page")
        self.assertTrue(res.ok)
        self.assertIn("Summary", self.cards[-1]["text"])

    def test_add_to_notes_button_uses_the_notes_file(self):
        import quick
        with mock.patch.object(quick, "add_note", return_value={"say": "Noted", "card": {"type": "notes", "items": []}}) as add:
            out = []
            doc_scan.handle_action("doc_add_note", "line one\nline two", lambda ev, d: out.append(ev))
        add.assert_called_once_with("line one | line two")
        self.assertIn("say", out)


class Routing(RunCase):
    def setUp(self):
        super().setUp()
        saved, saved_env = dict(feat.registry), dict(router._env)
        self.addCleanup(lambda: (feat.registry.clear(), feat.registry.update(saved), router._env.update(saved_env)))
        feat.registry.clear()
        feat.register_feature(doc_scan.SPEC)
        router._env.update(emit=lambda ev, d: {"card": self.cards, "say": self.said}.get(ev, []).append(d),
                           confirm=lambda q: True, broker=self.broker, vision=self.vision)

    def test_ungranted_feature_never_touches_the_camera(self):
        router.route("scan this page", sync=True)
        self.assertEqual(self.broker.leases, [])
        self.assertIn("Settings", self.said[-1])

    def test_granted_feature_scans_through_the_router(self):
        consent.grant("doc-scan")
        done = []
        self.assertTrue(router.route("scan this receipt", sync=True, done=done.append))
        self.assertEqual(done, [True])
        self.assertEqual(len(self.broker.leases), 1)
        self.assertEqual(self.files(), [])

    def test_camera_off_wins(self):
        consent.grant("doc-scan")
        kill.trip()
        router.route("scan this page", sync=True)
        self.assertEqual(self.broker.leases, [])


if __name__ == "__main__":
    unittest.main()
