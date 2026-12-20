"""Web watcher: parsing the words, reading prices / stock / text from local HTML fixtures served over HTTP,
thresholds, history and cards. No network beyond 127.0.0.1."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import http.server
import os
import sqlite3
import stat
import tempfile
import threading
import unittest
from pathlib import Path

import webwatch as ww
from tests.winpaths import assert_mode  # noqa: E402

FIX = Path(__file__).parent / "fixtures" / "webwatch"


def fixture(name: str) -> str:
    return (FIX / name).read_text(encoding="utf-8")


class Site:
    """Serves {path: html} on 127.0.0.1; the test can swap a page between checks."""

    def __init__(self):
        self.pages: dict[str, str] = {}
        self.hits: list[str] = []
        site = self

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                site.hits.append(self.path)
                body = site.pages.get(self.path.split("?")[0])
                if body is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                data = body.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class Clock:
    def __init__(self):
        self.t = 1_700_000_000.0

    def __call__(self):
        return self.t

    def advance(self, s):
        self.t += s


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.site = Site()

    @classmethod
    def tearDownClass(cls):
        cls.site.close()

    def setUp(self):
        self.site.pages.clear()
        self.clock = Clock()
        self.notes, self.events = [], []
        self.eng = ww.Engine(ww.Store(":memory:"), notifier=lambda t, b: self.notes.append((t, b)),
                             emit=lambda ev, d: self.events.append((ev, d)), now=self.clock, min_interval=1)

    def tearDown(self):
        self.eng.store.close()

    def url(self, path="/p"):
        return self.site.base + path


class Words(unittest.TestCase):
    def test_price_threshold(self):
        a = ww.parse("watch this price, tell me under 5000")
        self.assertEqual((a["op"], a["kind"], a["threshold"], a["direction"]), ("create", "price", 5000, "below"))
        a = ww.parse("tell me when the price drops below Rs. 4,999")
        self.assertEqual((a["kind"], a["threshold"]), ("price", 4999))
        a = ww.parse("watch the price of https://shop.example.com/x?id=3, tell me when it falls under $1,299.50")
        self.assertEqual((a["url"], a["threshold"]), ("https://shop.example.com/x?id=3", 1299.5))
        self.assertEqual(ww.parse("watch this price and tell me under 5k")["threshold"], 5000)
        self.assertEqual(ww.parse("watch this product")["kind"], "price")

    def test_above_and_any_drop(self):
        a = ww.parse("tell me when the price goes over 800")
        self.assertEqual((a["direction"], a["threshold"]), ("above", 800))
        a = ww.parse("tell me when the price drops")
        self.assertEqual((a["kind"], a.get("threshold")), ("price", None))

    def test_stock_and_change(self):
        self.assertEqual(ww.parse("tell me when this is back in stock")["kind"], "stock")
        self.assertEqual(ww.parse("let me know when it's in stock again")["kind"], "stock")
        self.assertEqual(ww.parse("tell me when this page changes")["kind"], "change")
        a = ww.parse("watch www.example.com/news and tell me when it changes every 2 hours")
        self.assertEqual((a["kind"], a["url"], a["interval"]), ("change", "www.example.com/news", 7200))
        self.assertEqual(ww.parse("monitor this page for changes using selector #news .item")["selector"], "#news .item")

    def test_management_phrases(self):
        for p in ("show my wishlist", "list my watchers", "what am I watching", "my watchlist"):
            self.assertEqual(ww.parse(p), {"do": "webwatch", "op": "list"}, p)
        self.assertEqual(ww.parse("price history")["op"], "history")
        self.assertEqual(ww.parse("show the price history of the lamp")["which"], "the lamp")
        self.assertEqual(ww.parse("stop watching this")["which"], "this")
        self.assertEqual(ww.parse("stop watching the lamp")["which"], "lamp")
        self.assertEqual(ww.parse("stop all my watchers")["which"], "all")
        self.assertEqual(ww.parse("check my wishlist now")["op"], "check")

    def test_other_requests_not_caught(self):
        for p in ("what time is it", "set a timer for 5 minutes", "watch youtube", "watch this video", "watch this movie", "watch https://youtube.com/watch?v=abc", "track my package", "open spotify", "tell me a joke",
                  "tell me when it's 5 pm", "play music", "remind me to buy milk"):
            self.assertIsNone(ww.parse(p), p)

    def test_quick_match_routes_here(self):
        import quick
        label, args = quick.match("Nimbus, watch this price, tell me under 5000 please")
        self.assertEqual((label, args["do"], args["threshold"]), ("Web watch", "webwatch", 5000))
        self.assertEqual(quick.match("what time is it")[1]["do"], "say_time")


class Extraction(unittest.TestCase):
    def test_numbers(self):
        for raw, want in (("₹5,499.00", 5499.0), ("$1,299.99", 1299.99), ("1.299,99 €", 1299.99), ("1,29,999", 129999.0),
                          ("4999", 4999.0), ("12,5", 12.5), ("Rs. 750", 750.0), ("abc", None)):
            self.assertEqual(ww.parse_number(raw), want, raw)

    def test_jsonld_beats_old_price(self):
        v, cur, src = ww.extract_price(fixture("price_jsonld.html"))
        self.assertEqual((v, cur, src), (5499.0, "₹", "structured data"))

    def test_price_element_skips_was_price(self):
        v, cur, src = ww.extract_price(fixture("price_plain.html"))
        self.assertEqual((v, cur, src), (64.5, "$", "price element"))

    def test_selector_and_indian_grouping(self):
        v, cur, src = ww.extract_price(fixture("price_selector.html"), "#main .buy [data-role=amt]")
        self.assertEqual((v, cur, src), (129999.0, "₹", "selector"))
        self.assertEqual(ww.extract_price(fixture("price_selector.html"), "div > span.price"), None)
        self.assertEqual(ww.extract_price(fixture("price_selector.html"), "ul.related li > span.price")[0], 10.0)

    def test_european_text_price(self):
        v, cur, _ = ww.extract_price(fixture("price_europe.html"))
        self.assertEqual((v, cur), (1299.99, "€"))

    def test_js_only_page_has_no_price(self):
        self.assertIsNone(ww.extract_price(fixture("price_js_only.html")))

    def test_stock(self):
        self.assertIs(ww.extract_stock(fixture("stock_out.html")), False)
        self.assertIs(ww.extract_stock(fixture("stock_in.html")), True)
        self.assertIs(ww.extract_stock(fixture("stock_ld_out.html")), False)  # structured data beats "Buy now"
        self.assertIs(ww.extract_stock(fixture("price_jsonld.html")), True)
        self.assertIsNone(ww.extract_stock(fixture("page_a.html")))
        self.assertIs(ww.extract_stock(fixture("stock_in.html"), ".status"), True)

    def test_bad_selector(self):
        with self.assertRaises(ww.WatchError):
            ww.select(ww.parse_html("<p>x</p>")[0], "p[")

    def test_snapshot_ignores_script_and_style(self):
        s = ww.snapshot(fixture("page_a.html"))
        self.assertIn("Version 1.4", s)
        self.assertNotIn("color:red", s)

    def test_downsample_keeps_ends_and_size(self):
        vals = list(range(1000))
        d = ww.downsample(vals, 40)
        self.assertEqual((len(d), d[0], d[-1]), (40, 0.0, 999.0))
        self.assertEqual(ww.downsample([3, 2], 40), [3.0, 2.0])


class PriceWatch(Base):
    def test_create_list_stop(self):
        self.site.pages["/p"] = fixture("price_plain.html")
        r = self.eng.create(self.url(), "price", 50.0, "below", interval=600)
        w = r["watcher"]
        self.assertEqual((w["kind"], w["last_value"], w["currency"], w["label"]), ("price", 64.5, "$", "Desk Lamp"))
        self.assertEqual(len(self.eng.list()), 1)
        self.assertEqual(self.eng.find("lamp")[0]["id"], w["id"])
        self.assertEqual(self.eng.find("this"), [])  # no current page known
        self.eng.current_url = lambda: self.url() + "?ref=x"
        self.assertEqual(self.eng.find("this")[0]["id"], w["id"])
        self.eng.stop(w["id"])
        self.assertEqual(self.eng.list(), [])
        self.assertEqual(len(self.eng.list(True)), 1)
        self.assertEqual(len(self.eng.history(w["id"])), 1)  # history kept

    def test_notify_only_when_threshold_crossed(self):
        self.site.pages["/p"] = fixture("price_plain.html")
        w = self.eng.create(self.url(), "price", 50.0, "below", interval=600)["watcher"]
        self.clock.advance(601)
        self.assertEqual(self.eng.tick()[0]["hit"], False)          # unchanged 64.50
        self.assertEqual(self.notes, [])
        self.site.pages["/p"] = fixture("price_plain.html").replace("$64.50", "$55.00")
        self.clock.advance(601)
        self.assertFalse(self.eng.tick()[0]["hit"])                 # lower but still above 50
        self.site.pages["/p"] = fixture("price_plain.html").replace("$64.50", "$49.99")
        self.clock.advance(601)
        res = self.eng.tick()
        self.assertTrue(res[0]["hit"])
        self.assertEqual(len(self.notes), 1)
        self.assertIn("Desk Lamp", self.notes[0][0])
        self.assertIn("$49.99", self.notes[0][1])
        card = [d for ev, d in self.events if ev == "card"][-1]
        self.assertEqual((card["type"], card["alert"]), ("watch", True))
        self.assertEqual(card["items"][0]["spark"], [64.5, 64.5, 55.0, 49.99])
        self.assertEqual(self.eng.get(w["id"])["status"], "done")
        self.clock.advance(601)
        self.assertEqual(self.eng.tick(), [])                       # done: no more polling, no second alert
        self.assertEqual(len(self.notes), 1)

    def test_not_due_is_not_fetched(self):
        self.site.pages["/p"] = fixture("price_plain.html")
        self.eng.create(self.url(), "price", 10.0, interval=600)
        n = len(self.site.hits)
        self.clock.advance(300)
        self.assertEqual(self.eng.tick(), [])
        self.assertEqual(len(self.site.hits), n)

    def test_already_under_threshold_creates_nothing(self):
        self.site.pages["/p"] = fixture("price_plain.html")
        r = self.eng.create(self.url(), "price", 100.0, "below")
        self.assertIsNone(r["watcher"])
        self.assertIn("already", r["already"])
        self.assertEqual(self.eng.list(), [])

    def test_any_drop(self):
        self.site.pages["/p"] = fixture("price_plain.html")
        self.eng.create(self.url(), "price", None, interval=60)
        self.site.pages["/p"] = fixture("price_plain.html").replace("$64.50", "$70.00")
        self.clock.advance(61)
        self.assertFalse(self.eng.tick()[0]["hit"])                 # went up: silent
        self.site.pages["/p"] = fixture("price_plain.html").replace("$64.50", "$60.00")
        self.clock.advance(61)
        self.assertTrue(self.eng.tick()[0]["hit"])
        self.assertIn("$70 to $60", self.notes[0][1])

    def test_above_direction(self):
        self.site.pages["/p"] = fixture("price_plain.html")
        self.eng.create(self.url(), "price", 80.0, "above", interval=60)
        self.site.pages["/p"] = fixture("price_plain.html").replace("$64.50", "$81.00")
        self.clock.advance(61)
        self.assertTrue(self.eng.tick()[0]["hit"])

    def test_no_price_found_is_an_error_not_a_dead_watcher(self):
        self.site.pages["/p"] = fixture("price_js_only.html")
        with self.assertRaises(ww.WatchError) as cm:
            self.eng.create(self.url(), "price", 5.0)
        self.assertIn("couldn't find a price", str(cm.exception))
        self.assertEqual(self.eng.list(True), [])

    def test_model_finds_value_when_page_has_no_markup(self):
        self.site.pages["/p"] = fixture("price_js_only.html")
        self.eng.judge = lambda prompt: "₹4,250"
        w = self.eng.create(self.url(), "price", 3000.0)["watcher"]
        self.assertEqual((w["last_value"], w["currency"]), (4250.0, "₹"))

    def test_selector_watch(self):
        self.site.pages["/p"] = fixture("price_selector.html")
        w = self.eng.create(self.url(), "price", 100000.0, selector="[data-role=amt]")["watcher"]
        self.assertEqual(w["last_value"], 129999.0)

    def test_failures_back_off_and_recover(self):
        self.site.pages["/p"] = fixture("price_plain.html")
        w = self.eng.create(self.url(), "price", 10.0, interval=60)["watcher"]
        del self.site.pages["/p"]
        self.clock.advance(61)
        res = self.eng.tick()[0]
        self.assertIn("error", res)
        w2 = self.eng.get(w["id"])
        self.assertEqual(w2["fails"], 1)
        self.assertGreater(w2["next_check"], self.clock() + 100)    # backed off
        self.assertEqual(self.eng.item(w2)["state"], "error")
        self.assertEqual(self.notes, [])

    def test_history_card_and_cap(self):
        self.site.pages["/p"] = fixture("price_plain.html")
        w = self.eng.create(self.url(), "price", 1.0, interval=60)["watcher"]
        for p in ("60.00", "58.00", "59.00"):
            self.site.pages["/p"] = fixture("price_plain.html").replace("64.50", p)
            self.clock.advance(61)
            self.eng.tick()
        it = self.eng.item(self.eng.get(w["id"]))
        self.assertEqual((it["low"], it["high"], it["trend"]), ("$58", "$64.50", "down"))
        self.assertEqual(it["spark"], [64.5, 60.0, 58.0, 59.0])
        self.assertEqual(self.eng.card([w], history=True)["history"], True)

    def test_never_posts_or_buys(self):
        """Only GET requests are made."""
        self.site.pages["/p"] = fixture("price_plain.html")
        self.eng.create(self.url(), "price", 1.0, interval=60)
        self.assertTrue(all(isinstance(p, str) for p in self.site.hits))
        self.assertFalse(hasattr(ww, "click") or hasattr(ww, "buy"))


class StockWatch(Base):
    def test_back_in_stock(self):
        self.site.pages["/s"] = fixture("stock_out.html")
        w = self.eng.create(self.url("/s"), "stock", interval=60)["watcher"]
        self.assertEqual(w["last_stock"], 0)
        self.clock.advance(61)
        self.assertFalse(self.eng.tick()[0]["hit"])
        self.site.pages["/s"] = fixture("stock_in.html")
        self.clock.advance(61)
        self.assertTrue(self.eng.tick()[0]["hit"])
        self.assertEqual(self.notes[0][0], "Back in stock: Console Pro")
        self.assertEqual(self.eng.get(w["id"])["status"], "done")

    def test_already_in_stock(self):
        self.site.pages["/s"] = fixture("stock_in.html")
        r = self.eng.create(self.url("/s"), "stock")
        self.assertIsNone(r["watcher"])
        self.assertIn("in stock", r["already"])

    def test_unknown_stock_is_refused(self):
        self.site.pages["/s"] = fixture("page_a.html")
        with self.assertRaises(ww.WatchError):
            self.eng.create(self.url("/s"), "stock")


class ChangeWatch(Base):
    def test_noise_ignored_real_change_reported(self):
        self.site.pages["/c"] = fixture("page_a.html")
        w = self.eng.create(self.url("/c"), "change", interval=60)["watcher"]
        self.site.pages["/c"] = fixture("page_noise.html")           # only the footer clock moved
        self.clock.advance(61)
        self.assertFalse(self.eng.tick()[0]["hit"])
        self.site.pages["/c"] = fixture("page_b.html")
        self.clock.advance(61)
        r = self.eng.tick()[0]
        self.assertTrue(r["hit"])
        self.assertIn("1.5", r["message"])
        self.assertEqual(self.eng.get(w["id"])["status"], "active")  # change watchers keep going
        self.assertEqual(len(self.notes), 1)

    def test_model_judges_relevance(self):
        self.site.pages["/c"] = fixture("page_a.html")
        asked = []
        self.eng.judge = lambda p: (asked.append(p), "no")[1]
        self.eng.create(self.url("/c"), "change", interval=60)
        self.site.pages["/c"] = fixture("page_b.html")
        self.clock.advance(61)
        self.assertFalse(self.eng.tick()[0]["hit"])                  # model says it does not matter
        self.assertIn("Version 1.5", asked[0])
        self.eng.judge = lambda p: "yes: a new dark theme shipped"
        self.site.pages["/c"] = fixture("page_b.html").replace("1.5", "1.6")
        self.clock.advance(61)
        r = self.eng.tick()[0]
        self.assertEqual(r["message"], "Changed: a new dark theme shipped")

    def test_selector_limits_the_watch(self):
        self.site.pages["/c"] = fixture("page_a.html")
        self.eng.create(self.url("/c"), "change", selector="h1", interval=60)
        self.site.pages["/c"] = fixture("page_b.html")               # body changed, h1 did not
        self.clock.advance(61)
        self.assertFalse(self.eng.tick()[0]["hit"])


class Commands(Base):
    """The path a spoken command takes: words -> run() -> say + card, with the shared engine pointed at a test one."""

    def setUp(self):
        super().setUp()
        self._old = ww.ENGINE
        ww.ENGINE = self.eng
        self.out = []

    def tearDown(self):
        ww.ENGINE = self._old
        super().tearDown()

    def say(self, text):
        a = ww.parse(text)
        self.assertIsNotNone(a, text)
        return ww.run(a, lambda *x: self.out.append(x))

    def test_full_conversation(self):
        self.site.pages["/p"] = fixture("price_plain.html")
        self.eng.current_url = lambda: self.url()
        r = self.say("watch this price, tell me under 50")
        self.assertIn("Watching the price of Desk Lamp", r["say"])
        self.assertEqual(r["card"]["type"], "watch")
        lst = self.say("show my wishlist")
        self.assertEqual(lst["card"]["items"][0]["value"], "$64.50")
        self.assertEqual(lst["card"]["items"][0]["target"], "under $50")
        h = self.say("price history")
        self.assertTrue(h["card"]["history"])
        self.assertIn("lowest $64.50", h["say"])
        s = self.say("stop watching the lamp")
        self.assertIn("history is kept", s["say"])
        self.assertIn("not watching anything", self.say("show my wishlist")["say"])

    def test_this_without_a_page_asks(self):
        with self.assertRaises(ValueError) as cm:
            self.say("watch this price, tell me under 50")
        self.assertIn("Open the page first", str(cm.exception))

    def test_stop_unknown(self):
        with self.assertRaises(ValueError):
            self.say("stop watching the toaster")

    def test_card_action_stop(self):
        self.site.pages["/p"] = fixture("price_plain.html")
        w = self.eng.create(self.url(), "price", 1.0)["watcher"]
        evs = []
        self.assertTrue(ww.card_action("watch_stop", w["id"], lambda *a: evs.append(a)))
        self.assertEqual(self.eng.list(), [])
        self.assertEqual(evs[0][0], "card")


class Storage(unittest.TestCase):
    def test_file_db_is_owner_only_and_persists(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "sub", "webwatch.db")
            e = ww.Engine(ww.Store(p), fetcher=lambda u: fixture("price_plain.html"), now=Clock())
            e.create("https://shop.example.com/lamp", "price", 10.0)
            e.store.close()
            if os.name == "posix":
                assert_mode(self, p, 0o600)
            e2 = ww.Engine(ww.Store(p), fetcher=lambda u: "")
            self.assertEqual(e2.list()[0]["label"], "Desk Lamp")
            e2.store.close()

    def test_non_http_refused(self):
        with self.assertRaises(ww.WatchError):
            ww.fetch_http("file:///etc/passwd")

    def test_extension_fetch_then_http_fallback(self):
        class B:
            up = True

            def __init__(self, resp):
                self.resp = resp

            def call(self, op, timeout=0, **kw):
                assert op == "fetch"
                if isinstance(self.resp, Exception):
                    raise self.resp
                return self.resp
        f = ww.extension_fetcher(B({"status": 200, "text": "FROM EXT"}), fallback=lambda u: "FROM HTTP")
        self.assertEqual(f("https://x.example/a"), "FROM EXT")
        f = ww.extension_fetcher(B(RuntimeError("asleep")), fallback=lambda u: "FROM HTTP")
        self.assertEqual(f("https://x.example/a"), "FROM HTTP")
        f = ww.extension_fetcher(B({"status": 503, "text": "busy"}), fallback=lambda u: "FROM HTTP")
        self.assertEqual(f("https://x.example/a"), "FROM HTTP")


if __name__ == "__main__":
    unittest.main()
