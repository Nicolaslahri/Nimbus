import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ae import core, ecommerce as E
from ae.core import Context, NeedsApproval, SkillError, match, run_command, run_tool

ROOT = Path(__file__).resolve().parent.parent
FX = ROOT / "tests" / "fixtures" / "ae_ecommerce"


class Fake:
    """Recorded-response host: answers the way ecommerce.jsx documents."""

    def __init__(self, fail_at=None, row_errors=None, slots=None, comps=None, snapshot_error=None):
        self.calls, self.fail_at, self.row_errors = [], fail_at, row_errors or {}
        self.slots = slots if slots is not None else [
            {"slot": "title", "kind": "text", "comp": "Template", "layer": "{title}", "index": 1},
            {"slot": "price", "kind": "text", "comp": "Template", "layer": "{price}", "index": 2},
            {"slot": "image", "kind": "media", "comp": "Template", "layer": "{image}", "index": 3},
            {"slot": "discount", "kind": "text", "comp": "Badge", "layer": "{discount}", "index": 1}]
        self.comps, self.snapshot_error = comps or [], snapshot_error
        self.builds = 0

    def __call__(self, fn, args=None, timeout=30.0):
        self.calls.append((fn, args))
        if fn == "aeEcomSlots":
            return {"template": "Template", "slots": self.slots, "renderer": "ok", "warnings": []}
        if fn == "aeEcomSnapshot":
            if self.snapshot_error:
                raise SkillError(self.snapshot_error)
            return {"path": "D:/Work/Nimbus Backups/Promo_20261220-101500.aep", "label": args["label"], "bytes": 10}
        if fn == "aeEcomBuild":
            self.builds += 1
            row = json.loads(args["rowJson"])
            if row["handle"] in self.row_errors:
                raise SkillError(self.row_errors[row["handle"]])
            if self.fail_at == self.builds:
                return {"failed": True, "problems": ["expression error on 'Badge' (Position) in Template: gone"], "handle": row["handle"]}
            return {"comp": {"id": 100 + self.builds, "name": f"Template - {row['handle']}", "width": 1080, "height": 1920, "fps": 30, "duration": 8},
                    "handle": row["handle"], "nested": 1, "created": [], "filled": [], "hidden": [], "shrunk": [], "warnings": [],
                    "verified": True}
        if fn == "aeCompVariant":
            spec = json.loads(args["specJson"])
            return {"variants": [{"id": 500 + spec["compId"] * 10 + i, "name": f"v-{t['key']}", "width": t["width"], "height": t["height"]}
                                 for i, t in enumerate(spec["targets"])]}
        if fn == "aeEcomAdopt":
            return {"adopted": len(json.loads(args["idsJson"]))}
        if fn == "aeEcomList":
            return {"comps": self.comps}
        if fn == "aeEcomDelete":
            return {"removed": len(json.loads(args["optionsJson"])["ids"])}
        raise AssertionError(fn)

    def names(self):
        return [c[0] for c in self.calls]

    def rows(self):
        return [json.loads(a["rowJson"]) for f, a in self.calls if f == "aeEcomBuild"]


def sheet(n, folder, missing_price=(), missing_image=()):
    os.makedirs(os.path.join(folder, "img"), exist_ok=True)
    lines = ["Title,Price,Compare At Price,Image"]
    for i in range(1, n + 1):
        img = os.path.join("img", f"p{i}.jpg")
        Path(folder, img).write_bytes(b"x")
        lines.append(f"Product {i},{'' if i in missing_price else 100 + i},{200 + i},{'' if i in missing_image else img}")
    p = Path(folder, "feed.csv")
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(p)


class Renders:
    """Stands in for ae.render: records (comp, template, out_path) in call order."""

    def __init__(self, bad_template=False):
        self.calls, self.bad = [], bad_template

    def __enter__(self):
        R = E.R
        self.p = [mock.patch.object(R, "prepare", lambda ctx, comp=None: {"templates": ["Nimbus H264"] if not self.bad else []}),
                  mock.patch.object(R, "render", self.render)]
        for p in self.p:
            p.start()
        return self

    def __exit__(self, *a):
        for p in self.p:
            p.stop()

    def render(self, ctx, comp=None, template="prores422", out_path=None, **kw):
        self.calls.append((comp, template, out_path))
        return {"id": f"r{len(self.calls)}", "out": out_path, "comp": comp["name"], "state": "queued"}


class Feeds(unittest.TestCase):
    def test_generic_csv(self):
        f = E.read_feed(FX / "generic.csv")
        self.assertEqual((f.kind, len(f)), ("csv", 6))
        shirt = f.rows[0]
        self.assertEqual((shirt["handle"], shirt["price"], shirt["compare"], shirt["discount"], shirt["cta"], shirt["image"], shirt["sku"]),
                         ("blue-cotton-shirt", 1299.0, 1999.0, 35, "Shop now", "img/shirt.jpg", "SH-1"))
        self.assertIsNone(f.rows[1]["compare"], "compare equal to price shows nothing")
        self.assertEqual(f.rows[2]["discount"], 15, "a discount column wins")
        self.assertIsNone(f.rows[3]["price"])

    def test_hinglish_tsv(self):
        f = E.read_feed(str(FX / "hinglish.tsv"))
        a = f.rows[0]
        self.assertEqual((a["title"], a["price"], a["compare"], a["discount"], a["image"], a["video"]),
                         ("Hand Bag", 899.0, 1499.0, 40, "img/shirt.jpg", "img/clip.mp4"))

    def test_shopify_export_groups_by_handle_first_variant(self):
        f = E.read_feed(FX / "shopify_export.csv")
        self.assertEqual((f.kind, [r["handle"] for r in f.rows]), ("shopify-export", ["linen-shirt", "leather-belt", "no-image-socks"]))
        linen = f.rows[0]
        self.assertEqual((linen["title"], linen["price"], linen["compare"], linen["discount"]), ("Linen Shirt", 799.0, 1299.0, 38))
        self.assertEqual(linen["image"], "https://cdn.example.com/s/files/linen.jpg?v=12", "first image of the group")
        self.assertEqual(f.rows[2]["image"], "")

    def test_products_json_file(self):
        f = E.read_feed(FX / "products.json")
        self.assertEqual((f.kind, [r["handle"] for r in f.rows]), ("products.json", ["steel-bottle", "yoga-mat", "gift-card"]))
        b = f.rows[0]
        self.assertEqual((b["price"], b["compare"], b["discount"], b["sku"]), (599.0, 999.0, 40, "SB-1"))
        self.assertTrue(f.rows[1]["image"].endswith("mat.webp"), "falls back to the product's single image")

    def test_products_json_url_and_paging(self):
        asked = []
        body = (FX / "products.json").read_bytes()
        f = E.read_feed("https://shop.example.com", fetch=lambda u: asked.append(u) or body)
        self.assertEqual(asked, ["https://shop.example.com/products.json?limit=250"])
        self.assertEqual(len(f), 3)
        asked.clear()
        E.read_feed("https://shop.example.com/collections/shirts", fetch=lambda u: asked.append(u) or body)
        self.assertEqual(asked, ["https://shop.example.com/collections/shirts/products.json?limit=250"])
        asked.clear()
        one = json.dumps({"product": json.loads(body)["products"][0]}).encode()
        f = E.read_feed("https://shop.example.com/products/steel-bottle", fetch=lambda u: asked.append(u) or one)
        self.assertEqual((asked, len(f)), (["https://shop.example.com/products/steel-bottle.json"], 1))
        with self.assertRaises(SkillError):
            E.read_feed("https://user:pw@shop.example.com/products.json", fetch=lambda u: body)
        with self.assertRaises(SkillError):
            E.read_feed("https://shop.example.com", fetch=lambda u: b"<html>nope</html>")

    def test_second_page_only_when_first_is_full(self):
        page = json.dumps({"products": [{"title": f"P{i}", "handle": f"p{i}", "variants": [{"price": "10"}], "images": [{"src": "https://x/i.jpg"}]} for i in range(250)]}).encode()
        asked = []
        f = E.read_feed("https://s.example.com", fetch=lambda u: asked.append(u) or (page if len(asked) == 1 else b'{"products": []}'))
        self.assertEqual(len(f), 250)
        self.assertEqual(len(asked), 2)
        self.assertIn("page=2", asked[1])

    def test_header_mapping(self):
        m = E.map_headers(["Name", "Variant Price", "Variant Compare At Price", "Image Src", "Handle", "Discount %", "Button", "Clip"])
        self.assertEqual(m, {"handle": 4, "title": 0, "price": 1, "compare": 2, "discount": 5, "cta": 6, "image": 3, "video": 7})
        self.assertEqual(E.map_headers(["naam", "daam", "purana daam", "tasveer"]), {"title": 0, "price": 1, "compare": 2, "image": 3})
        self.assertEqual(E.map_headers(["\ufeffTitle", "PRICE", "mrp", "Image URL"]), {"title": 0, "price": 1, "compare": 2, "image": 3})

    def test_unknown_headers_say_what_was_seen(self):
        with self.assertRaises(SkillError) as c:
            E.read_table_text("foo,bar\n1,2\n")
        self.assertIn("foo", str(c.exception))

    def test_price_and_discount_math(self):
        self.assertEqual([E.parse_price(x) for x in ("₹1,299.00", "Rs. 499/-", 499, "499.5", "", None, "free")], [1299.0, 499.0, 499.0, 499.5, None, None, None])
        self.assertEqual([E.fmt_price(x) for x in (499, 1299, 129999, 499.5, 0)], ["₹499", "₹1,299", "₹1,29,999", "₹499.50", "₹0"])
        self.assertEqual(E.fmt_price(1299, "$"), "$1,299")
        self.assertEqual(E.fmt_price(499.995), "₹500", "rounds before splitting whole and fraction")
        self.assertEqual(E.currency_of("$19"), "$")
        self.assertEqual(E.currency_of("Rs. 5"), "₹")
        self.assertEqual(E.discount_percent(499, 999), 50)
        self.assertEqual(E.discount_percent(799, 1299), 38)
        self.assertIsNone(E.discount_percent(999, 999))
        self.assertIsNone(E.discount_percent(1200, 999))
        self.assertEqual(E.discount_percent(499, 999, "20%"), 20)
        self.assertEqual(E.discount_percent(None, 999), None)

    def test_payload(self):
        r = E.read_feed(FX / "generic.csv").rows[0]
        p = E.payload(r)
        self.assertEqual(p["text"], {"title": "Blue Cotton Shirt", "price": "₹1,299", "compare": "₹1,999", "discount": "35% OFF", "cta": "Shop now"})
        none = E.payload(E.read_feed(FX / "generic.csv").rows[1])
        self.assertEqual((none["text"]["compare"], none["text"]["discount"], none["text"]["cta"]), (None, None, None))
        self.assertEqual(E.payload(r, discount_format="Save {n}%")["text"]["discount"], "Save 35%")
        usd = dict(r, price_raw="$19")
        self.assertTrue(E.payload(usd)["text"]["price"].startswith("$"))

    def test_select(self):
        rows = E.read_feed(FX / "generic.csv").rows
        self.assertEqual([r["n"] for r in E.select(rows, "2-3")], [2, 3])
        self.assertEqual([r["n"] for r in E.select(rows, [1, 4])], [1, 4])
        self.assertEqual([r["n"] for r in E.select(rows, None, 2)], [1, 2])
        self.assertEqual([r["n"] for r in E.select(rows, 3)], [3])
        with self.assertRaises(SkillError):
            E.select(rows, 99)

    def test_download_to_cache_only_for_urls(self):
        with tempfile.TemporaryDirectory() as d:
            got = []
            fetch = lambda u: got.append(u) or b"img"
            p = E.download("https://cdn.example.com/a/b.png?v=1", Path(d), fetch)
            self.assertTrue(p.endswith(".png") and Path(p).read_bytes() == b"img" and p.startswith(d))
            self.assertEqual(E.download("https://cdn.example.com/a/b.png?v=1", Path(d), fetch), p)
            self.assertEqual(len(got), 1, "second run reuses the cache")
            self.assertTrue(E.download("https://cdn.example.com/noext", Path(d), fetch).endswith(".jpg"))
            self.assertEqual(E.resolve_media("", d), "")
            # a CDN that answers a .jpg address with PNG bytes: the cached file gets the real extension (AE picks its importer by it)
            png = b"\x89PNG\r\n\x1a\n" + b"0" * 8
            q = E.download("https://cdn.example.com/x/pic.jpg", Path(d), lambda u: png)
            self.assertTrue(q.endswith(".png"), q)
            Path(d, "local.jpg").write_bytes(b"x")
            self.assertEqual(E.resolve_media("local.jpg", d), str(Path(d, "local.jpg")))
            with self.assertRaises(SkillError):
                E.resolve_media("nope.jpg", d)
            self.assertEqual(len(got), 2)
            with self.assertRaises(SkillError):
                E.http_get("file:///etc/passwd")


class Build(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        E._LAST["source"] = None

    def test_ten_rows_ten_host_calls_ten_renders_in_order(self):
        f = Fake()
        with Renders() as rn:
            r = E.build(Context(call=f), sheet(10, self.tmp), render_template="h264", out_dir=self.tmp)
        self.assertEqual(f.names()[:3], ["aeEcomSlots", "aeEcomSnapshot", "aeEcomBuild"], "slots, one project copy, then the loop")
        self.assertEqual(f.names().count("aeEcomBuild"), 10)
        self.assertEqual(f.names().count("aeEcomSnapshot"), 1)
        self.assertEqual([x["handle"] for x in f.rows()], [f"product-{i}" for i in range(1, 11)])
        self.assertEqual(len(rn.calls), 10)
        self.assertEqual([c[0]["name"] for c in rn.calls], [f"Template - product-{i}" for i in range(1, 11)])
        self.assertEqual([c[0]["id"] for c in rn.calls], [101 + i for i in range(10)])
        self.assertEqual(os.path.basename(rn.calls[0][2]), "product-1_9x16.mp4")
        self.assertEqual(os.path.dirname(rn.calls[0][2]), self.tmp)
        self.assertTrue(all(c[1] == "h264" for c in rn.calls))
        self.assertEqual((len(r["built"]), len(r["jobs"]), r["skipped"], r["failed"]), (10, 10, [], None))
        self.assertIn("Built 10 of 10", r["summary"])
        self.assertIn("Queued 10 renders", r["summary"])
        # the host got what the sheet said, formatted
        self.assertEqual(f.rows()[0]["text"], {"title": "Product 1", "price": "₹101", "compare": "₹201", "discount": "50% OFF", "cta": None})
        self.assertTrue(f.rows()[0]["media"]["image"].endswith("p1.jpg"))
        opts = json.loads(f.calls[2][1]["optionsJson"])
        self.assertEqual((opts["template"], opts["folder"]), ("Template", "Products"))

    def test_rows_missing_price_or_image_are_skipped_and_listed(self):
        f = Fake()
        with Renders() as rn:
            r = E.build(Context(call=f), sheet(5, self.tmp, missing_price=(2,), missing_image=(4,)))
        self.assertEqual([x["handle"] for x in f.rows()], ["product-1", "product-3", "product-5"])
        self.assertEqual([(s["handle"], s["reason"]) for s in r["skipped"]], [("product-2", "no price"), ("product-4", "no image")])
        self.assertIn("Skipped: product-2 (no price); product-4 (no image)", r["summary"])
        self.assertEqual(len(rn.calls), 3)

    def test_missing_local_image_file_is_skipped(self):
        f = Fake()
        with Renders():
            r = E.build(Context(call=f), str(FX / "generic.csv"))
        built = [x["handle"] for x in f.rows()]
        self.assertEqual(built, ["blue-cotton-shirt", "red-sneakers", "green-cap"])
        why = {s["handle"]: s["reason"] for s in r["skipped"]}
        self.assertEqual(why["ghost-item"], "no price")
        self.assertEqual(why["no-photo-tee"], "no image")
        self.assertIn("file not found", why["missing-file-tee"])

    def test_everything_skipped_is_an_error_before_touching_after_effects(self):
        f = Fake()
        with self.assertRaises(SkillError) as c:
            E.build(Context(call=f), sheet(2, self.tmp, missing_price=(1, 2)))
        self.assertIn("missing an image or a price", str(c.exception))
        self.assertEqual(f.calls, [])

    def test_fail_fast_stops_and_renders_nothing(self):
        f = Fake(fail_at=3)
        with Renders() as rn:
            r = E.build(Context(call=f), sheet(6, self.tmp))
        self.assertEqual(f.names().count("aeEcomBuild"), 3, "no fourth call after the template problem")
        self.assertEqual(rn.calls, [])
        self.assertEqual((len(r["built"]), r["failed"]["handle"], r["failed"]["template"]), (2, "product-3", True))
        self.assertIn("Stopped at product 3 (product-3): expression error", r["summary"])
        self.assertIn("Nothing was rendered", r["summary"])

    def test_template_error_from_host_is_fatal_other_errors_skip_the_row(self):
        f = Fake(row_errors={"product-2": "file not found: x", "product-3": "template: font 'Poppins' is missing"})
        with Renders() as rn:
            r = E.build(Context(call=f), sheet(5, self.tmp))
        self.assertEqual(f.names().count("aeEcomBuild"), 3)
        self.assertEqual([s["handle"] for s in r["skipped"]], ["product-2"])
        self.assertEqual(r["failed"]["problems"], ["font 'Poppins' is missing"])
        self.assertEqual(rn.calls, [])

    def test_cinema4d_refused_before_the_snapshot(self):
        class C4D(Fake):
            def __call__(self, fn, args=None, timeout=30.0):
                if fn == "aeEcomSlots":
                    self.calls.append((fn, args))
                    assert json.loads(args["optionsJson"])["check"] is True
                    raise SkillError("aeEcomSlots failed: template: 'Template' uses the Cinema 4D renderer, switch it to Classic 3D")
                return super().__call__(fn, args, timeout)
        f = C4D()
        with self.assertRaises(SkillError) as c:
            E.build(Context(call=f), sheet(2, self.tmp))
        self.assertIn("Cinema 4D renderer", str(c.exception))
        self.assertNotIn("template:", str(c.exception))
        self.assertEqual(f.names(), ["aeEcomSlots"])

    def test_no_slots_is_explained(self):
        with self.assertRaises(SkillError) as c:
            E.build(Context(call=Fake(slots=[])), sheet(2, self.tmp))
        self.assertIn("{title}", str(c.exception))

    def test_snapshot_failure_stops_before_any_product(self):
        f = Fake(snapshot_error="save the project once first, so Nimbus has a place to keep a copy")
        with Renders(), self.assertRaises(SkillError):
            E.build(Context(call=f), sheet(2, self.tmp))
        self.assertEqual(f.names().count("aeEcomBuild"), 0)

    def test_render_template_checked_before_building(self):
        f = Fake()
        with Renders(bad_template=True), self.assertRaises(SkillError) as c:
            E.build(Context(call=f), sheet(2, self.tmp))
        self.assertIn("Output Module", str(c.exception))
        self.assertNotIn("aeEcomBuild", f.names())

    def test_preview_builds_one_and_does_not_render(self):
        f = Fake()
        with Renders() as rn:
            r = E.build(Context(call=f), sheet(5, self.tmp), rows=3, render=False, preview=True)
        self.assertEqual([x["handle"] for x in f.rows()], ["product-3"])
        self.assertEqual(rn.calls, [])
        self.assertIn("Built Template - product-3 and opened it", r["summary"])

    def test_limit_and_render_off(self):
        f = Fake()
        with Renders() as rn:
            E.build(Context(call=f), sheet(8, self.tmp), limit=5, render=False)
        self.assertEqual(f.names().count("aeEcomBuild"), 5)
        self.assertEqual(rn.calls, [])

    def test_social_variants_are_made_filed_and_rendered(self):
        f = Fake()
        with Renders() as rn:
            r = E.build(Context(call=f), sheet(2, self.tmp), variants="square and youtube", out_dir=self.tmp)
        self.assertEqual(f.names().count("aeCompVariant"), 2)
        self.assertEqual(f.names().count("aeEcomAdopt"), 2)
        spec = json.loads([a for fn, a in f.calls if fn == "aeCompVariant"][0]["specJson"])
        self.assertEqual((spec["compId"], spec["open"], [t["key"] for t in spec["targets"]]), (101, False, ["square", "youtube"]))
        names = [os.path.basename(c[2]) for c in rn.calls]
        self.assertEqual(names, ["product-1_9x16.mp4", "product-1_1x1.mp4", "product-1_16x9.mp4",
                                 "product-2_9x16.mp4", "product-2_1x1.mp4", "product-2_16x9.mp4"])
        self.assertEqual(len(r["jobs"]), 6)

    def test_bad_variant_name_is_an_error(self):
        with Renders(), self.assertRaises(SkillError):
            E.build(Context(call=Fake()), sheet(1, self.tmp), variants="banana")

    def test_remote_images_are_downloaded_for_the_feed_only(self):
        got = []
        f = Fake()
        cache = Path(self.tmp, "cache")
        with Renders(), mock.patch.object(E, "cache_dir", lambda: cache):
            E.build(Context(call=f), str(FX / "shopify_export.csv"), render=False, fetch=lambda u: got.append(u) or b"img")
        self.assertEqual(got, ["https://cdn.example.com/s/files/linen.jpg?v=12", "https://cdn.example.com/s/files/belt.png"])
        paths = [x["media"]["image"] for x in f.rows()]
        self.assertTrue(all(p.startswith(str(cache)) and os.path.isfile(p) for p in paths))

    def test_one_undo_entry_per_product(self):
        core.HISTORY.items.clear()
        with Renders():
            E.build(Context(call=Fake()), sheet(4, self.tmp), render=False)
        e = core.HISTORY.items[-1]
        self.assertEqual((e.label, e.steps), ("product videos", 4))

    def test_last_sheet_is_remembered(self):
        p = sheet(2, self.tmp)
        with Renders():
            E.build(Context(call=Fake()), p, render=False)
            f = Fake()
            E.build(Context(call=f), None, render=False)
        self.assertEqual(f.names().count("aeEcomBuild"), 2)
        E._LAST["source"] = None
        with mock.patch.object(E, "default_feed", lambda: None), self.assertRaises(SkillError):
            E.build(Context(call=Fake()), None)


class Phrases(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.src = sheet(8, self.tmp)
        E._LAST["source"] = self.src

    def ask(self, text, fake=None, **kw):
        f = fake or Fake()
        m = match(text)
        self.assertIsNotNone(m, text)
        with Renders() as rn:
            out = run_command(m[0], m[1], Context(call=f, text=text, **kw))
        return out, f, rn, m[0].name

    def test_every_example_routes_here(self):
        for c in core.COMMANDS:
            if c.module == "ae.ecommerce":
                for ex in c.examples:
                    self.assertEqual(match(ex)[0].name, c.name, ex)

    def test_make_n_videos_from_this_sheet(self):
        out, f, rn, name = self.ask("make 5 videos from this product sheet")
        self.assertEqual((name, f.names().count("aeEcomBuild"), len(rn.calls)), ("ae_ecom_from_sheet", 5, 5))
        self.assertIn("Built 5 of 5", out)

    def test_each_product_in_file_keeps_path_case(self):
        out, f, rn, name = self.ask(f"make a video for each product in {self.src}")
        self.assertEqual(f.names().count("aeEcomBuild"), 8)

    def test_missing_path_is_reported_with_its_case(self):
        with self.assertRaises(SkillError) as c:
            self.ask(f"make a video for each product in {self.tmp}/Missing Sheet.CSV")
        self.assertIn("Missing Sheet.CSV", str(c.exception))

    def test_first_rows_and_hinglish(self):
        out, f, rn, name = self.ask("product videos for the first 3 rows")
        self.assertEqual(f.names().count("aeEcomBuild"), 3)
        out, f, rn, name = self.ask("har product ka video banao")
        self.assertEqual((name, f.names().count("aeEcomBuild")), ("ae_ecom_from_sheet", 8))

    def test_preview_product(self):
        out, f, rn, name = self.ask("preview product 3")
        self.assertEqual(([x["handle"] for x in f.rows()], rn.calls), (["product-3"], []))
        self.assertIn("opened", out)

    def test_slots_phrase(self):
        out, f, rn, name = self.ask("which slots does this template have")
        self.assertEqual((name, f.names()), ("ae_template_slots", ["aeEcomSlots"]))
        self.assertIn("{title} (text)", out)
        self.assertIn("{discount} (text in Badge)", out)
        self.assertNotIn("Not found", out)
        out, f, rn, name = self.ask("which slots does the template have", Fake(slots=[{"slot": "title", "kind": "text", "comp": "Template", "layer": "{title}", "index": 1}]))
        self.assertIn("Not found: {price}, {image}", out)
        out, f, rn, name = self.ask("which slots does the template have", Fake(slots=[]))
        self.assertIn("has no slots", out)

    def test_render_all(self):
        comps = [{"id": 1, "name": "Template - a", "handle": "a", "width": 1080, "height": 1920, "nested": False},
                 {"id": 2, "name": "Badge - a", "handle": "a", "width": 400, "height": 200, "nested": True},
                 {"id": 3, "name": "Template - b", "handle": "b", "width": 1080, "height": 1920, "nested": False}]
        out, f, rn, name = self.ask("render all product videos", Fake(comps=comps))
        self.assertEqual([c[0]["name"] for c in rn.calls], ["Template - a", "Template - b"])
        self.assertEqual([os.path.basename(c[2]) for c in rn.calls], ["a_9x16.mp4", "b_9x16.mp4"])
        self.assertIn("Queued 2 renders", out)
        with self.assertRaises(SkillError):
            self.ask("render all product videos", Fake(comps=[]))

    def test_delete_is_one_undo_step_and_only_listed_comps(self):
        comps = [{"id": 1, "name": "Template - a", "handle": "a"}, {"id": 3, "name": "Template - b", "handle": "b"}]
        out, f, rn, name = self.ask("delete the product comps", Fake(comps=comps))
        self.assertEqual(out, "Deleted 2 product comps.")
        self.assertEqual(json.loads([a for fn, a in f.calls if fn == "aeEcomDelete"][0]["optionsJson"]), {"folder": "Products", "ids": [1, 3]})
        out, f, rn, name = self.ask("delete the product comps", Fake(comps=[]))
        self.assertIn("no product comps", out.lower())


class Tools(unittest.TestCase):
    def test_registered(self):
        self.assertEqual({t for t in core.TOOLS if core.TOOLS[t].module == "ae.ecommerce"}, {"ae_ecommerce_build", "ae_template_slots"})
        self.assertEqual(core.find_tools("make a video for each product in a shopify csv")[0]["name"], "ae_ecommerce_build")
        self.assertEqual(core.find_tools("which slots does the product template have")[0]["name"], "ae_template_slots")

    def test_slots_tool(self):
        r = run_tool("ae_template_slots", {"template": "Promo"}, Context(call=Fake()))
        self.assertIn("{price} (text)", r["summary"])
        self.assertEqual(len(r["slots"]), 4)

    def test_build_tool(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        f = Fake()
        with Renders() as rn:
            r = run_tool("ae_ecommerce_build", {"source": sheet(3, tmp), "template": "Promo", "rows": "2-3", "render_template": "h264"}, Context(call=f))
        self.assertEqual([x["handle"] for x in f.rows()], ["product-2", "product-3"])
        self.assertEqual(len(rn.calls), 2)
        self.assertEqual(json.loads(f.calls[2][1]["optionsJson"])["template"], "Promo")
        self.assertIn("Built 2 of 2", r["summary"])


class Smoke(unittest.TestCase):
    def load(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("ae_ecommerce_smoke", ROOT / "tools" / "smoke_checks" / "ae_ecommerce.py")
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        return m

    def test_checks_have_the_runner_shape(self):
        m = self.load()
        self.assertEqual(m.APP, "ae")
        self.assertGreaterEqual(len(m.CHECKS), 8)
        for name, fn, meta in m.CHECKS:
            self.assertTrue(name.startswith("ecommerce: ") and callable(fn) and meta["mutates"] is True, name)
        hosts = set()
        for fn in ("aeEcomProbe", "aeEcomSmokeTemplate", "aeEcomSmokeClean", "aeEcomSlots", "aeEcomBuild", "aeEcomList", "aeEcomDelete", "aeEcomSnapshot"):
            hosts.add(fn)
        src = (ROOT / "integrations/aftereffects/panel/src/host/nimbus/ecommerce.jsx").read_text(encoding="utf-8")
        for fn in hosts:
            self.assertIn(f"function {fn}(", src)

    def test_png_is_valid(self):
        m = self.load()
        with tempfile.TemporaryDirectory() as d:
            data = Path(m._png(os.path.join(d, "x.png"))).read_bytes()
        self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
        import zlib as z
        i = data.index(b"IDAT")
        raw = z.decompress(data[i + 4:data.index(b"IEND") - 4])
        self.assertEqual(len(raw), 64 * (1 + 96 * 3))

    def test_probe_wrapper(self):
        seen = []
        r = E.probe(Context(call=lambda fn, a=None, timeout=30: seen.append((fn, a)) or {"duplicate": {"ok": True, "value": True}}), "C:/x.png")
        self.assertEqual(seen[0][0], "aeEcomProbe")
        self.assertEqual(json.loads(seen[0][1]["optionsJson"]), {"image": "C:/x.png"})
        self.assertTrue(r["duplicate"]["ok"])


class HostNode(unittest.TestCase):
    def test_cjs(self):
        if not shutil.which("node"):
            self.skipTest("node is not installed here")
        r = subprocess.run(["node", str(ROOT / "tests" / "ae_ecommerce.cjs")], capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("ae_ecommerce.cjs ok", r.stdout)


if __name__ == "__main__":
    unittest.main()
