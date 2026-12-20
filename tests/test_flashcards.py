import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import os
import sqlite3
import tempfile
import threading
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

import flashcards as fc

PAGE = """The mitochondrion is the organelle that produces most of the cell's ATP through respiration.
Photosynthesis takes place in the chloroplasts of plant cells and some algae.
Ribosomes build proteins by reading messenger RNA in the cytoplasm of every cell.
Home | About | Contact"""


class StubAnki(BaseHTTPRequestHandler):
    """Just enough AnkiConnect: decks, duplicate check on the first field, addNotes."""
    store = {}

    def log_message(self, *a):
        pass

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        s, p, act = self.server.state, req["params"], req["action"]
        s["calls"].append(act)
        res, err = None, None
        if act == "version":
            res = 6
        elif act == "createDeck":
            s["decks"].add(p["deck"])
        elif act == "canAddNotes":
            res = [(n["deckName"], list(n["fields"].values())[0]) not in s["notes"] for n in p["notes"]]
        elif act == "addNotes":
            res = []
            for n in p["notes"]:
                k = (n["deckName"], list(n["fields"].values())[0])
                if k in s["notes"]:
                    res.append(None)
                else:
                    s["notes"][k] = n
                    res.append(len(s["notes"]))
        else:
            err = "unsupported"
        out = json.dumps({"result": res, "error": err}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ledger = fc.Ledger(os.path.join(self.tmp.name, "flashcards.json"))
        self.srv = HTTPServer(("127.0.0.1", 0), StubAnki)
        self.srv.state = {"decks": set(), "notes": {}, "calls": []}
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.anki = fc.AnkiConnect(f"http://127.0.0.1:{self.srv.server_port}")
        self.dead = fc.AnkiConnect("http://127.0.0.1:1")

    def llm(self, msg):
        return {"cards": [
            {"type": "basic", "front": "Which organelle makes most of the cell's ATP?", "back": "The mitochondrion"},
            {"type": "cloze", "text": "{{c1::Ribosomes}} build proteins from messenger RNA."},
            {"type": "cloze", "text": "no cloze markers here at all"},
            {"type": "basic", "front": "x", "back": "too short"}]}


class Parse(unittest.TestCase):
    def test_requests(self):
        for said, deck in [("make flashcards from this", ""),
                           ("Nimbus, make flashcards from this slide in deck biology", "Biology"),
                           ("create anki cards from this page into the organic chemistry deck", "Organic Chemistry"),
                           ("turn this into flashcards for my spanish deck", "Spanish"),
                           ("make ten flashcards from this page called History 101", "History 101")]:
            m = fc.match(said)
            self.assertTrue(m, said)
            self.assertEqual(m[1]["do"], "flashcards")
            self.assertEqual(m[1]["deck"], deck, said)
        self.assertEqual(fc.match("make 7 anki cards from this")[1]["max"], 7)
        self.assertEqual(fc.match("make cloze flashcards from this")[1]["kinds"], "cloze")

    def test_not_flashcards(self):
        for said in ["open spotify", "what is a flashcard", "make me a sandwich", "remind me to study"]:
            self.assertIsNone(fc.match(said), said)

    def test_daemon_routes_it(self):
        import nimbusd
        got = nimbusd.fast_path("make flashcards from this into deck biology", mock.Mock(up=False))
        self.assertEqual(got[1][0], {"do": "flashcards", "deck": "Biology", "kinds": "both"})


class Generate(Base):
    def test_validation_and_cleanup(self):
        cards, how = fc.generate(PAGE, self.llm)
        self.assertEqual(how, "ai")
        self.assertEqual([c["type"] for c in cards], ["basic", "cloze"])

    def test_model_failure_falls_back(self):
        def boom(_):
            raise RuntimeError("model down")
        cards, how = fc.generate(PAGE, boom)
        self.assertEqual(how, "plain")
        self.assertTrue(any(c["type"] == "basic" and c["front"] == "What is The mitochondrion?" or c["type"] == "cloze"
                            for c in cards))
        self.assertFalse(any("About" in json.dumps(c) for c in cards))

    def test_reply_in_prose(self):
        cards = fc.parse_cards('Sure!\n{"cards":[{"front":"What is DNA?","back":"The genetic code"}]}')
        self.assertEqual(len(cards), 1)

    def test_too_little_text(self):
        with self.assertRaises(fc.FlashcardError):
            fc.generate("hi", None)

    def test_kinds_filter(self):
        cards, _ = fc.generate(PAGE, self.llm, kinds="cloze")
        self.assertEqual({c["type"] for c in cards}, {"cloze"})


class Pipeline(Base):
    def test_push_then_dedupe(self):
        r = fc.make_cards(PAGE, "Biology", self.llm, anki=self.anki, ledger=self.ledger)
        self.assertEqual((r["where"], r["added"], r["duplicates"]), ("anki", 2, 0))
        self.assertIn("Biology", self.srv.state["decks"])
        self.assertEqual(len(self.srv.state["notes"]), 2)
        r = fc.make_cards(PAGE, "Biology", self.llm, anki=self.anki, ledger=self.ledger)
        self.assertEqual(r["added"], 0)
        self.assertEqual(len(self.srv.state["notes"]), 2)
        self.assertIn("already", r["say"])

    def test_ledger_survives_restart_and_is_per_deck(self):
        fc.make_cards(PAGE, "Biology", self.llm, anki=self.anki, ledger=self.ledger)
        again = fc.Ledger(self.ledger.path)
        r = fc.make_cards(PAGE, "Biology", self.llm, anki=self.anki, ledger=again)
        self.assertEqual(r["added"], 0)
        r = fc.make_cards(PAGE, "Chemistry", self.llm, anki=self.anki, ledger=again)
        self.assertEqual(r["added"], 2)
        self.assertEqual(oct(os.stat(self.ledger.path).st_mode & 0o777), oct(0o600) if os.name != "nt" else oct(os.stat(self.ledger.path).st_mode & 0o777))

    def test_anki_already_has_card_from_elsewhere(self):
        fc.make_cards(PAGE, "Biology", self.llm, anki=self.anki, ledger=self.ledger)
        fresh = fc.Ledger(os.path.join(self.tmp.name, "other.json"))  # a different PC's ledger: Anki still says no
        r = fc.make_cards(PAGE, "Biology", self.llm, anki=self.anki, ledger=fresh)
        self.assertEqual((r["added"], r["duplicates"]), (0, 2))

    def test_reworded_cloze_is_the_same_card(self):
        a = {"type": "cloze", "text": "{{c1::Ribosomes}} build proteins."}
        b = {"type": "cloze", "text": "Ribosomes {{c2::build proteins}}."}
        self.assertEqual(fc.card_key(a), fc.card_key(b))

    def test_anki_closed_writes_files(self):
        r = fc.make_cards(PAGE, "Bio/Logy", self.llm, anki=self.dead, ledger=self.ledger, folder=self.tmp.name)
        self.assertEqual((r["where"], r["added"]), ("files", 2))
        self.assertTrue(os.path.exists(r["files"]["csv"]) and os.path.exists(r["files"]["apkg"]))
        rows = open(r["files"]["csv"], encoding="utf-8").read().splitlines()
        self.assertEqual(rows[0], "#separator:Comma")
        self.assertTrue(any(x.startswith("Cloze,Bio/Logy,") for x in rows))
        r = fc.make_cards(PAGE, "Bio/Logy", self.llm, anki=self.dead, ledger=self.ledger, folder=self.tmp.name)
        self.assertEqual(r["added"], 0)

    def test_apkg_is_a_real_collection(self):
        path = os.path.join(self.tmp.name, "x.apkg")
        cards = [{"type": "basic", "front": "What is <b>DNA</b> & RNA?", "back": "Nucleic acids"},
                 {"type": "cloze", "text": "{{c1::Ribosomes}} read {{c2::mRNA}}."}]
        fc.write_apkg(path, "Bio", cards)
        with zipfile.ZipFile(path) as z:
            self.assertEqual(sorted(z.namelist()), ["collection.anki2", "media"])
            z.extract("collection.anki2", self.tmp.name)
        db = sqlite3.connect(os.path.join(self.tmp.name, "collection.anki2"))
        self.assertEqual(db.execute("select count(*) from notes").fetchone()[0], 2)
        self.assertEqual(db.execute("select count(*) from cards").fetchone()[0], 3)  # basic + two clozes
        decks = json.loads(db.execute("select decks from col").fetchone()[0])
        self.assertIn("Bio", [d["name"] for d in decks.values()])
        self.assertIn("&amp;", db.execute("select flds from notes order by id").fetchone()[0])

    def test_anki_error_falls_back_to_files(self):
        class Broken(fc.AnkiConnect):
            def up(self):
                return True

            def push(self, deck, cards):
                raise fc.FlashcardError("Anki said: model was not found: Basic")
        r = fc.make_cards(PAGE, "Bio", self.llm, anki=Broken(), ledger=self.ledger, folder=self.tmp.name)
        self.assertEqual(r["where"], "files")
        self.assertIn("did not take", r["say"])


class Screen(unittest.TestCase):
    def test_page_text_preferred_then_selection(self):
        text, title = fc.read_screen(lambda: {"text": PAGE, "selection": "", "title": "Cells"})
        self.assertEqual((text, title), (PAGE, "Cells"))
        sel = "Osmosis is the diffusion of water across a semipermeable membrane."
        self.assertEqual(fc.read_screen(lambda: {"text": PAGE, "selection": sel})[0], sel)

    def test_ocr_when_page_is_empty_or_missing(self):
        shots = []

        def cap(path):
            shots.append(path)
            open(path, "wb").write(b"png")
            return True
        for page in (None, lambda: {"text": "", "selection": ""}, mock.Mock(side_effect=RuntimeError("no browser"))):
            text, _ = fc.read_screen(page, capture=cap, ocr=lambda p: "Slide title\n\n" + PAGE + "\n.")
            self.assertIn("mitochondrion", text)
        self.assertEqual(len(shots), 3)
        self.assertFalse(os.path.exists(shots[0]))

    def test_no_ocr_tool_is_explained(self):
        with mock.patch.object(fc, "_tesseract", return_value=None), self.assertRaises(fc.FlashcardError) as e:
            fc.ocr_image("x.png")
        self.assertIn("Tesseract", str(e.exception))

    def test_run_reports_through_emit(self):
        out = []
        bridge = mock.Mock(up=True)
        bridge.call.return_value = {"text": PAGE, "selection": "", "title": "Cells"}
        with tempfile.TemporaryDirectory() as d, mock.patch.object(fc, "CONFIG_DIR", d), \
                mock.patch.object(fc.AnkiConnect, "up", return_value=False), \
                mock.patch.object(fc, "export_dir", return_value=d):
            said = fc.run({"deck": "Cells"}, bridge, None, lambda k, v: out.append((k, v)), browser_front=True)
        self.assertIn("Cells", said)
        self.assertTrue(any(k == "card" for k, _ in out))
        bridge.call.assert_called_with("text", timeout=8)


if __name__ == "__main__":
    unittest.main()
