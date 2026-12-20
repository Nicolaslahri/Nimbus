import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402
from editing import ecommerce as E  # noqa: E402
from editing import export as X  # noqa: E402
from editing.core import HISTORY, SkillError, match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX = os.path.join(ROOT, "tests", "fixtures", "ecommerce")
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


def fx(name):
    return os.path.join(FIX, name)


def slots_info(**kw):
    slots = [{"field": f, "kind": "text", "track": 2, "index": 0, "start": 0, "end": 6, "clip": "Card", "prop": "{%s}" % f, "mgt": True}
             for f in ("title", "price", "compare", "discount", "cta")]
    slots += [{"field": "image", "kind": "media", "track": 0, "index": 0, "start": 0, "end": 6, "clip": "{image}", "prop": "", "mgt": False}]
    d = {"sequenceId": "tpl-1", "name": "Product Template", "width": 1080, "height": 1920, "fps": 30.0, "slots": slots}
    d.update(kw)
    return d


class Rig:
    """A FakePremiere that answers the ecommerce host calls the way ecommerce.jsx does."""

    def __init__(self, info=None, stubborn=(), fail=()):
        self.info = info or slots_info()
        self.stubborn, self.fail = set(stubborn), set(fail)
        self.fake = FakePremiere()
        self.n = 0
        f = self.fake
        f.on("nimbusEcomSlots", lambda a: self.info)
        f.on("nimbusEcomBuild", self.build)
        f.on("nimbusEcomOverlay", lambda a: {"trackIndex": a["track"], "start": a["start"], "end": a["start"] + a["seconds"], "undoSteps": 2, "verified": True})
        f.on("nimbusExportPrepare", {"ame": True, "direct": True, "presets": [
            {"name": "YouTube 1080p Full HD", "path": "/p/yt.epr", "dir": ""}, {"name": "Match Source - High bitrate", "path": "/p/ms.epr", "dir": ""}]})
        f.on("nimbusEcomExport", lambda a: {"queued": [dict(j, jobID=f"j{i}") for i, j in enumerate(json.loads(a["jobsJson"]))], "failed": [], "started": True})

    def build(self, a):
        import premiere
        row = json.loads(a["rowJson"])
        if row["handle"] in self.fail:
            raise premiere.PremiereError("Premiere could not clone the template")
        self.n += 1
        slots = []
        for s in self.info["slots"]:
            bad = s["kind"] == "text" and s["field"] in self.stubborn
            slots.append(dict(s, ok=not bad, verified=not bad, method="" if bad else ("json" if s["kind"] == "text" else "projectitem"),
                              note="the template field would not take the text" if bad else "", stubborn=bad))
        return {"sequenceId": f"seq-{self.n}", "name": f"Product Template - {row['handle']}", "handle": row["handle"], "template": "Product Template",
                "width": 1080, "height": 1920, "fps": 30.0, "slots": slots, "undoSteps": 8}

    def ctx(self, text=""):
        return self.fake.context(text=text)


class Money(unittest.TestCase):
    def test_parse(self):
        for raw, want in (("₹1,499.00", 1499.0), ("Rs. 499", 499.0), ("499/-", 499.0), ("1.499,50", 1499.5), ("1,00,000", 100000.0),
                          ("499,50", 499.5), (499, 499.0), ("", None), ("free", None), ("$12.99", 12.99), ("1 299", 1299.0)):
            self.assertEqual(E.parse_money(raw), want, raw)

    def test_format_and_currency(self):
        self.assertEqual(E.format_price(499), "₹499")
        self.assertEqual(E.format_price(499, "Rs."), "Rs. 499")
        self.assertEqual(E.format_price(1499.5, "₹"), "₹1,499.50")
        self.assertEqual(E.format_price(1234567, "₹"), "₹12,34,567")
        self.assertEqual(E.format_price(1234567, "$"), "$1,234,567")
        self.assertEqual(E.format_price(499, "₹", "Only {symbol}{amount}/-"), "Only ₹499/-")
        self.assertEqual(E.format_price(None), "")
        with self.assertRaises(SkillError):
            E.format_price(499, "₹", "{cost}")
        self.assertEqual((E.currency_of("Rs. 5"), E.currency_of("₹5"), E.currency_of("$5"), E.currency_of("5")), ("Rs.", "₹", "$", ""))

    def test_discount(self):
        self.assertEqual(E.discount_percent(1499, 1999), 25)
        self.assertIsNone(E.discount_percent(799, 799))
        self.assertIsNone(E.discount_percent(900, 800))
        self.assertEqual(E.parse_discount("20%", 499, None), (20, None))
        self.assertEqual(E.parse_discount("20", 499, None), (20, None))
        pct, cmp_ = E.parse_discount("₹100 off", 400, None)
        self.assertEqual((pct, cmp_), (20, 500.0))
        self.assertEqual(E.parse_discount("", 1, 2), (None, None))


class Headers(unittest.TestCase):
    def test_generic_aliases(self):
        h = ["Product Name", "MRP", "Selling Price", "Discount", "Button", "Photo", "Video", "Code"]
        m = E.map_headers(h)
        self.assertEqual(m, {"title": "Product Name", "compare_at_price": "MRP", "price": "Selling Price", "discount": "Discount",
                             "cta": "Button", "image": "Photo", "video": "Video", "sku": "Code"})

    def test_hinglish(self):
        m = E.map_headers(["naam", "daam", "puranadaam", "tasveer", "handle"])
        self.assertEqual(m, {"title": "naam", "price": "daam", "compare_at_price": "puranadaam", "image": "tasveer", "handle": "handle"})
        m = E.map_headers(["Kimat", "Chhoot %", "Foto"])
        self.assertEqual((m["price"], m["image"]), ("Kimat", "Foto"))

    def test_shopify_names_and_override(self):
        m = E.map_headers(["Handle", "Title", "Variant Price", "Variant Compare At Price", "Image Src", "Image Alt Text", "Variant Image"])
        self.assertEqual((m["handle"], m["title"], m["price"], m["compare_at_price"], m["image"]),
                         ("Handle", "Title", "Variant Price", "Variant Compare At Price", "Image Src"))
        m = E.map_headers(["Thing", "Cost Today", "Pic Link"], {"title": "thing", "price": "Cost Today", "image": "pic link"})
        self.assertEqual(m, {"title": "Thing", "price": "Cost Today", "image": "Pic Link"})

    def test_slot_names(self):
        for name, key in (("{title}", "title"), ("Price", "price"), ("{Compare At Price}", "compare"), ("MRP", "compare"), ("{cta}", "cta"),
                          ("{image}", "image"), ("Opacity", None), ("{discount}", "discount")):
            self.assertEqual(E.slot_key(name), key, name)


class Feeds(unittest.TestCase):
    def test_generic_csv(self):
        feed = E.load_feed(fx("generic.csv"))
        self.assertEqual(feed.kind, "generic")
        self.assertEqual(len(feed.rows), 7)
        self.assertEqual([r["handle"] for r in feed.rows][:3] + [feed.rows[6]["handle"]],
                         ["red-running-shoe", "blue-denim-jacket", "green-tee", "red-running-shoe-2"])
        p = E.make_product(feed.rows[0])
        self.assertEqual(p["texts"], {"title": "Red Running Shoe", "price": "₹1,499", "compare": "₹1,999", "discount": "25% OFF", "cta": "Order Now"})
        self.assertEqual(p["image"], "photos/red.jpg")
        blue = E.make_product(feed.rows[1])
        self.assertEqual((blue["texts"]["price"], blue["texts"]["compare"], blue["texts"]["cta"]), ("Rs. 2,799", "Rs. 3,499", "Shop Now"))
        self.assertEqual(blue["video"], "clips/blue.mp4")
        green = E.make_product(feed.rows[2])
        self.assertEqual((green["texts"]["discount"], green["texts"]["compare"]), ("20% OFF", ""))
        yellow = E.make_product(feed.rows[3])
        self.assertEqual((yellow["compare"], yellow["texts"]["discount"]), (None, ""))     # compare == price is no discount
        self.assertIsNone(E.make_product(feed.rows[5])["price"])

    def test_options_override_formatting(self):
        feed = E.load_feed(fx("generic.csv"))
        p = E.make_product(feed.rows[0], {"currency": "Rs.", "price_format": "{symbol}{amount}/-", "discount_format": "SAVE {pct}%", "cta": "Buy"})
        self.assertEqual((p["texts"]["price"], p["texts"]["discount"], p["texts"]["cta"]), ("Rs. 1,499/-", "SAVE 25%", "Order Now"))
        p2 = E.make_product(feed.rows[2], {"currency": "$", "cta": "Buy"})
        self.assertEqual((p2["texts"]["price"], p2["texts"]["cta"]), ("$499", "Buy"))

    def test_hinglish_tsv(self):
        feed = E.load_feed(fx("hinglish.tsv"))
        self.assertEqual([r["handle"] for r in feed.rows], ["kurta-set", "dupatta"])
        p = E.make_product(feed.rows[0])
        self.assertEqual((p["texts"]["title"], p["texts"]["price"], p["texts"]["compare"], p["texts"]["discount"]),
                         ("Kurta Set", "₹1,299", "₹1,999", "35% OFF"))
        self.assertEqual(E.make_product(feed.rows[1])["texts"]["compare"], "")

    def test_shopify_csv_groups_variants(self):
        feed = E.load_feed(fx("shopify_export.csv"))
        self.assertEqual(feed.kind, "shopify_csv")
        self.assertEqual([r["handle"] for r in feed.rows], ["trail-shoe", "water-bottle", "no-photo-lamp"])
        shoe = feed.rows[0]
        self.assertEqual((shoe["title"], shoe["price"], shoe["compare_at_price"]), ("Trail Shoe", "2499.00", "3999.00"))
        self.assertTrue(shoe["image"].endswith("trail-1.jpg"), shoe["image"])            # Image Position 1, on the second row
        p = E.make_product(shoe)
        self.assertEqual((p["texts"]["price"], p["texts"]["compare"], p["texts"]["discount"]), ("₹2,499", "₹3,999", "38% OFF"))
        self.assertEqual(E.make_product(feed.rows[1])["texts"]["compare"], "")
        self.assertEqual(feed.rows[2]["image"], "")

    def test_products_json_file(self):
        feed = E.load_feed(fx("products.json"))
        self.assertEqual(feed.kind, "products_json")
        kurta, anklet, card = feed.rows
        self.assertEqual((kurta["price"], kurta["compare_at_price"], kurta["sku"]), ("1199.00", "1599.00", "CK-M"))   # first available variant
        self.assertTrue(kurta["image"].endswith("ck-1.jpg"))
        self.assertEqual(anklet["compare_at_price"], "")
        self.assertEqual(card["image"], "")
        self.assertEqual(E.make_product(kurta)["texts"]["discount"], "25% OFF")

    def test_storefront_url_rules(self):
        self.assertEqual(E.storefront_url("mystore.com"), "https://mystore.com/products.json?limit=250&page=1")
        self.assertEqual(E.storefront_url("https://shop.in/collections/new/", 2), "https://shop.in/collections/new/products.json?limit=250&page=2")
        self.assertEqual(E.storefront_url("https://shop.in/products.json?limit=5"), "https://shop.in/products.json?limit=250&page=1")
        for bad in ("http://localhost/products.json", "http://192.168.0.5/products.json", "https://127.0.0.1", "https://shop.in/admin/api/2024-01/products.json"):
            with self.assertRaises(SkillError, msg=bad):
                E.storefront_url(bad)

    def test_storefront_fetch_pages_and_no_credentials(self):
        seen = []

        def fake_get(url, timeout=20.0, limit=0):
            seen.append(url)
            n = 250 if "page=1" in url else 3
            return json.dumps({"products": [{"title": f"P{i}", "handle": f"p{i}-{url[-1]}", "variants": [{"price": "10.00"}], "images": []} for i in range(n)]}).encode()
        with mock.patch.object(E, "_http_get", fake_get):
            feed = E.load_feed("https://shop.example.com", want=1000)
        self.assertEqual(len(feed.rows), 253)
        self.assertEqual(len(seen), 2)
        self.assertTrue(all(u.startswith("https://shop.example.com/products.json?") for u in seen))
        self.assertEqual(len({r["handle"] for r in feed.rows}), 253)

    def test_errors(self):
        with self.assertRaises(SkillError):
            E.load_feed("/no/such/file.csv")
        with self.assertRaises(SkillError):
            E.load_feed("")
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.csv")
            Path(p).write_text("a,b\n1,2\n")
            with self.assertRaises(SkillError) as cm:
                E.load_feed(p)
            self.assertIn("name column", str(cm.exception))
            x = os.path.join(d, "x.xlsx")
            Path(x).write_bytes(b"PK")
            with self.assertRaises(SkillError) as cm:
                E.load_feed(x)
            self.assertIn("CSV", str(cm.exception))
            j = os.path.join(d, "bad.json")
            Path(j).write_text("{nope")
            with self.assertRaises(SkillError):
                E.load_feed(j)

    def test_select_rows(self):
        rows = [{"handle": f"p{i}"} for i in range(1, 9)]
        self.assertEqual([r["handle"] for r in E.select_rows(rows, "first 3")], ["p1", "p2", "p3"])
        self.assertEqual([r["handle"] for r in E.select_rows(rows, "3")], ["p3"])
        self.assertEqual([r["handle"] for r in E.select_rows(rows, "2-4")], ["p2", "p3", "p4"])
        self.assertEqual([r["handle"] for r in E.select_rows(rows, "1,5, 7")], ["p1", "p5", "p7"])
        self.assertEqual([r["handle"] for r in E.select_rows(rows, "p6")], ["p6"])
        self.assertEqual(len(E.select_rows(rows, None, 2)), 2)
        with self.assertRaises(SkillError):
            E.select_rows(rows, "99")
        with self.assertRaises(SkillError):
            E.select_rows(rows, "nope")


class Safety(unittest.TestCase):
    def test_decode_cp1252_not_utf16(self):
        raw = "title,price\nCaf\xe9 mugs,499\n".encode("cp1252")
        self.assertEqual(len(raw) % 2, 0)
        self.assertIn("Caf\xe9 mugs", E._decode(raw))
        self.assertIn("mug", E._decode("title\nmug\n".encode("utf-16")))

    def test_private_dns_and_redirect_refused(self):
        with mock.patch.object(E.socket, "getaddrinfo", return_value=[(2, 1, 6, "", ("127.0.0.1", 0))]):
            self.assertFalse(E._resolves_public("127.0.0.1.nip.io"))
            with self.assertRaises(SkillError):
                E._http_get("https://127.0.0.1.nip.io/x.png")
        h = E._PublicRedirects()
        with self.assertRaises(SkillError):
            h.redirect_request(mock.Mock(), None, 302, "", {}, "http://localhost:8080/admin")


class Media(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        Path(self.tmp, "cache").mkdir()
        p = mock.patch.object(E, "media_cache_dir", lambda: Path(self.tmp, "cache"))
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_url_download_cached_once(self):
        calls = []
        with mock.patch.object(E, "_http_get", lambda url, timeout=20.0, limit=0: calls.append(url) or PNG):
            a, why = E.resolve_media("https://cdn.example.com/a.png?v=1")
            b, _ = E.resolve_media("https://cdn.example.com/a.png?v=1")
        self.assertEqual(why, "")
        self.assertEqual(a, b)
        self.assertTrue(a.endswith(".png") and os.path.getsize(a) == len(PNG))
        self.assertEqual(len(calls), 1)

    def test_bad_downloads(self):
        with mock.patch.object(E, "_http_get", lambda url, timeout=20.0, limit=0: b"<html>no</html>"):
            path, why = E.resolve_media("https://cdn.example.com/x.jpg")
        self.assertIsNone(path)
        self.assertIn("did not return", why)
        path, why = E.resolve_media("http://192.168.1.2/x.jpg")
        self.assertIsNone(path)
        self.assertIn("public", why)

        def boom(url, timeout=20.0, limit=0):
            raise OSError("timed out")
        with mock.patch.object(E, "_http_get", boom):
            path, why = E.resolve_media("https://cdn.example.com/y.jpg")
        self.assertIsNone(path)
        self.assertIn("download failed", why)

    def test_local_relative_to_sheet(self):
        Path(self.tmp, "photos").mkdir()
        Path(self.tmp, "photos", "red.jpg").write_bytes(b"\xff\xd8\xff")
        path, why = E.resolve_media("photos/red.jpg", self.tmp)
        self.assertEqual(os.path.basename(path), "red.jpg")
        self.assertEqual(E.resolve_media("photos/none.jpg", self.tmp)[0], None)
        self.assertEqual(E.resolve_media("", self.tmp)[1], "empty")


class Slots(unittest.TestCase):
    def test_describe(self):
        s = E.describe_slots(slots_info())
        self.assertIn("6 slots", s)
        self.assertIn("{image} on V1", s)
        self.assertIn("{title} on V3", s)
        self.assertNotIn("Not there", s)
        self.assertIn("Not there: {price}, {image}", E.describe_slots(slots_info(slots=[slots_info()["slots"][0]])))
        self.assertIn("has no slots", E.describe_slots(slots_info(slots=[])))

    def test_plan_rows_skips_and_lists(self):
        feed = E.load_feed(fx("generic.csv"))
        products = [E.make_product(r) for r in feed.rows]
        todo, skipped = E.plan_rows(products, slots_info())
        self.assertEqual({s["handle"]: s["why"] for s in skipped}, {"ghost-socks": "no image", "pink-scarf": "no price"})
        self.assertEqual(len(todo), 5)
        self.assertEqual([s["line"] for s in skipped], [6, 7])
        # a template with no {image} slot does not need images
        no_img = slots_info(slots=[s for s in slots_info()["slots"] if s["field"] != "image"])
        todo2, skipped2 = E.plan_rows(products, no_img)
        self.assertEqual([s["handle"] for s in skipped2], ["pink-scarf"])
        todo3, skipped3 = E.plan_rows(products, slots_info(), {"red-running-shoe": False})
        self.assertIn(("red-running-shoe", "image could not be read"), [(s["handle"], s["why"]) for s in skipped3])

    def test_ratio_label(self):
        for w, h, want in ((1920, 1080, "16x9"), (1080, 1920, "9x16"), (1080, 1080, "1x1"), (1080, 1350, "4x5"), (3840, 2160, "16x9"), (1366, 768, "16x9"), (1000, 1400, "5x7")):
            self.assertEqual(E.ratio_label(w, h), want)


class Run(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        for patch in (mock.patch.object(E, "_STATE", lambda: Path(self.tmp) / "state.json"),
                      mock.patch.object(E, "media_cache_dir", lambda: Path(self.tmp)),
                      mock.patch.object(X, "out_root", lambda: Path(self.tmp) / "Exports"),
                      mock.patch.object(E, "feed_dirs", lambda: [Path(self.tmp) / "dl"])):
            patch.start()
            self.addCleanup(patch.stop)
        # a sheet with 12 good rows and a stand-in image for each
        self.sheet = os.path.join(self.tmp, "ten.csv")
        lines = ["Name,Price,MRP,Image"]
        for i in range(1, 13):
            lines.append(f"Item {i},{100 + i},{200 + i},img/{i}.jpg")
        Path(self.sheet).write_text("\n".join(lines))
        os.makedirs(os.path.join(self.tmp, "img"))
        for i in range(1, 13):
            Path(self.tmp, "img", f"{i}.jpg").write_bytes(b"\xff\xd8\xff")

    def test_ten_rows_are_ten_builds_and_one_batch(self):
        rig = Rig()
        before = len(HISTORY.items)
        msg = E.run_batch(rig.ctx(), self.sheet, None, rows="first 10")
        f = rig.fake
        self.assertEqual(len(f.called("nimbusEcomBuild")), 10)
        self.assertEqual(len(f.called("nimbusEcomSlots")), 1)
        self.assertEqual(len(f.called("nimbusEcomExport")), 1, "one queue call = one startBatch")
        self.assertEqual(len(f.called("nimbusExportPrepare")), 1)
        self.assertEqual(len(HISTORY.items), before + 1)
        self.assertEqual(HISTORY.items[-1][0], "Product videos")
        self.assertEqual(HISTORY.items[-1][1], 80)
        first = json.loads(f.called("nimbusEcomBuild")[0]["rowJson"])
        self.assertEqual(first["handle"], "item-1")
        self.assertEqual(first["texts"]["price"], "₹101")
        self.assertEqual(first["texts"]["compare"], "₹201")
        self.assertTrue(first["media"]["image"].endswith("1.jpg"))
        opts = json.loads(f.called("nimbusEcomBuild")[0]["optionsJson"])
        self.assertEqual((opts["template"], opts["templateId"]), ("Product Template", "tpl-1"))
        jobs = json.loads(f.called("nimbusEcomExport")[0]["jobsJson"])
        self.assertEqual(len(jobs), 10)
        self.assertEqual(os.path.basename(jobs[0]["outputPath"]), "item-1_9x16.mp4")
        self.assertEqual(f.called("nimbusEcomExport")[0]["presetPath"], "/p/ms.epr")      # portrait template -> vertical preset
        self.assertIn("Built 10 of 10", msg)
        self.assertIn("Every slot filled and read back", msg)
        self.assertIn("Queued 10 exports", msg)
        self.assertEqual(json.loads(E._STATE().read_text())["feed"], self.sheet)

    def test_generic_skips(self):
        rig = Rig()
        sheet = os.path.join(self.tmp, "g.csv")
        shutil.copy(fx("generic.csv"), sheet)
        os.makedirs(os.path.join(self.tmp, "photos"))
        for n in ("red", "blue", "green", "yellow", "pink"):
            Path(self.tmp, "photos", f"{n}.jpg").write_bytes(b"\xff\xd8\xff")
        msg = E.run_batch(rig.ctx(), sheet, None, export=False)
        self.assertEqual(len(rig.fake.called("nimbusEcomBuild")), 5)
        self.assertEqual(len(rig.fake.called("nimbusEcomExport")), 0)
        self.assertIn("Skipped 2", msg)
        self.assertIn("ghost-socks (row 6, no image)", msg)
        self.assertIn("pink-scarf (row 7, no price)", msg)

    def test_stubborn_text_falls_back_to_overlay(self):
        rig = Rig(stubborn=["discount"])
        from editing import titles as T
        with mock.patch.object(T, "render_overlay", lambda spec, w, h, fps, frames, progress=None, stopped=None: "/tmp/ov.mov") as ro:
            msg = E.run_batch(rig.ctx(), self.sheet, None, rows="2", export=False)
        ov = rig.fake.called("nimbusEcomOverlay")
        self.assertEqual(len(ov), 1)
        self.assertEqual((ov[0]["track"], ov[0]["start"], ov[0]["seconds"], ov[0]["replaceClip"], ov[0]["sequenceId"]), (2, 0, 6.0, True, "seq-1"))
        self.assertIn("as an overlay", msg)
        self.assertNotIn("Every slot filled", msg)

    def test_stubborn_without_overlay_stack_is_reported(self):
        rig = Rig(stubborn=["price"])
        from editing import titles as T

        def nope(*a, **k):
            raise SkillError("ffmpeg is missing")
        with mock.patch.object(T, "render_overlay", nope):
            msg = E.run_batch(rig.ctx(), self.sheet, None, rows="1", export=False)
        self.assertEqual(len(rig.fake.called("nimbusEcomOverlay")), 0)
        self.assertIn("{price}", msg)
        self.assertIn("overlay failed: ffmpeg is missing", msg)

    def test_one_failed_build_does_not_stop_the_rest(self):
        rig = Rig(fail=["item-2"])
        msg = E.run_batch(rig.ctx(), self.sheet, None, rows="first 4", export=False)
        self.assertEqual(len(rig.fake.called("nimbusEcomBuild")), 4)
        self.assertIn("Built 3 of 4", msg)
        self.assertIn("Failed 1: item-2", msg)

    def test_empty_template_and_missing_rows(self):
        rig = Rig(info=slots_info(slots=[]))
        with self.assertRaises(SkillError) as cm:
            E.run_batch(rig.ctx(), self.sheet)
        self.assertIn("has no slots", str(cm.exception))
        self.assertEqual(rig.fake.called("nimbusEcomBuild"), [])
        rig = Rig()
        with self.assertRaises(SkillError):
            E.run_batch(rig.ctx(), self.sheet, rows="40")

    def test_preview_builds_one_without_export(self):
        rig = Rig()
        msg = E.run_preview(rig.ctx(), 3, self.sheet)
        self.assertEqual(len(rig.fake.called("nimbusEcomBuild")), 1)
        self.assertEqual(json.loads(rig.fake.called("nimbusEcomBuild")[0]["rowJson"])["handle"], "item-3")
        self.assertEqual(rig.fake.called("nimbusEcomExport"), [])
        self.assertIn("Built 1 of 1", msg)

    def test_no_ame_means_built_not_queued(self):
        rig = Rig()
        rig.fake.on("nimbusExportPrepare", {"ame": False, "direct": True, "presets": []})
        msg = E.run_batch(rig.ctx(), self.sheet, rows="first 2")
        self.assertEqual(rig.fake.called("nimbusEcomExport"), [])
        self.assertIn("nothing was queued", msg)
        self.assertIn("Built 2 of 2", msg)

    def test_unique_export_names_for_duplicate_handles(self):
        built = [{"handle": "a", "sequenceId": "1", "width": 1920, "height": 1080}, {"handle": "a", "sequenceId": "2", "width": 1920, "height": 1080}]
        jobs = E.export_jobs(built, self.tmp, "mp4")
        self.assertEqual([os.path.basename(j["outputPath"]) for j in jobs], ["a_16x9.mp4", "a_16x9 (2).mp4"])

    def test_find_feed(self):
        with self.assertRaises(SkillError):
            E.find_feed(None)
        dl = Path(self.tmp) / "dl"
        dl.mkdir()
        (dl / "old.csv").write_text("a")
        (dl / "shop.csv").write_text("a")
        os.utime(dl / "old.csv", (1, 1))
        self.assertEqual(E.find_feed(None), str(dl / "shop.csv"))
        E.remember_feed(self.sheet, None)
        self.assertEqual(E.find_feed(None), self.sheet)
        self.assertEqual(E.find_feed("x.csv"), "x.csv")

    def test_slots_command_text(self):
        rig = Rig()
        out = run_command(*match("which slots does this template have"), ctx=rig.ctx())
        self.assertIn("6 slots", out)
        self.assertEqual(rig.fake.called("nimbusEcomSlots")[0], {"template": "Product Template"})


class Phrases(unittest.TestCase):
    def test_examples_route(self):
        for ex, name in (("make a video for each product in this sheet", "ecommerce_each_in_sheet"),
                         ("make product videos from ~/Downloads/shoes.csv", "ecommerce_from_file"),
                         ("product videos for the first 5 rows", "ecommerce_first_rows_short"),
                         ("make product videos for the first 10 rows of ~/Downloads/shoes.csv", "ecommerce_first_rows"),
                         ("preview product 3", "ecommerce_preview"),
                         ("which slots does this template have", "ecommerce_slots"),
                         ("what slots does the product template have", "ecommerce_slots"),
                         ("har product ka video banao", "ecommerce_hinglish")):
            got = match(ex)
            self.assertTrue(got and got[0].name == name, f"{ex!r} -> {got[0].name if got else None}")

    def test_slots_captured(self):
        c, slots = match("make product videos from ~/Downloads/Shoes Sheet.csv")
        self.assertEqual(slots, {"src": "~/downloads/shoes sheet.csv"})
        c, slots = match("make product videos from mystore.com")
        self.assertEqual(slots["src"], "mystore.com")
        c, slots = match("product videos for the first 5 rows")
        self.assertEqual(slots, {"n": "5"})
        c, slots = match("preview product 3")
        self.assertEqual(slots, {"n": "3"})

    def test_commands_pass_original_case_path_and_limit(self):
        seen = {}

        def fake_run(ctx, source=None, template=None, rows=None, limit=None, export=True, **kw):
            seen.update(source=source, template=template, rows=rows, limit=limit, export=export)
            return "ok"
        text = "make product videos from C:\\Users\\Nick\\Downloads\\Shoes.csv"
        with mock.patch.object(E, "run_batch", fake_run):
            from editing.core import Context
            ctx = Context(call=FakePremiere(), text=text)
            self.assertEqual(run_command(*match(text), ctx=ctx), "ok")
            self.assertEqual(seen["source"], "C:\\Users\\Nick\\Downloads\\Shoes.csv")
            text2 = "make product videos for the first 5 rows of ~/Downloads/Shoes.csv"
            run_command(*match(text2), ctx=Context(call=FakePremiere(), text=text2))
            self.assertEqual((seen["source"], seen["limit"]), ("~/Downloads/Shoes.csv", 5))
            run_command(*match("har product ka video banao"), ctx=Context(call=FakePremiere(), text="har product ka video banao"))
            self.assertEqual((seen["source"], seen["limit"]), (None, None))
            seen2 = {}
            with mock.patch.object(E, "run_preview", lambda ctx, which, source=None, template=None, **k: seen2.update(which=which) or "ok"):
                run_command(*match("preview product 3"), ctx=Context(call=FakePremiere(), text="preview product 3"))
            self.assertEqual(seen2["which"], "3")

    def test_tools_registered(self):
        for n in ("ecommerce_build", "ecommerce_slots", "ecommerce_preview"):
            self.assertIn(n, editing.TOOLS)
        self.assertEqual(editing.LOAD_ERRORS.get("ecommerce"), None)
        hits = [h["name"] for h in editing.find_tools("make a video for each product from a shopify csv")]
        self.assertIn("ecommerce_build", hits)

    def test_tool_runs(self):
        with tempfile.TemporaryDirectory() as d:
            sheet = os.path.join(d, "s.csv")
            Path(sheet).write_text("Name,Price,Image\nA,5,a.png\n")
            Path(d, "a.png").write_bytes(PNG)
            rig = Rig()
            with mock.patch.object(E, "_STATE", lambda: Path(d) / "st.json"), mock.patch.object(X, "out_root", lambda: Path(d) / "out"):
                out = run_tool("ecommerce_build", {"source": sheet, "export": "false"}, rig.ctx())
            self.assertIn("Built 1 of 1", out)
            self.assertEqual(rig.fake.called("nimbusEcomExport"), [])


class HostFake(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_node_fake_premiere(self):
        p = subprocess.run(["node", os.path.join(ROOT, "tests", "editing_ecommerce.cjs")], capture_output=True, text=True, timeout=120)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)


if __name__ == "__main__":
    unittest.main()
