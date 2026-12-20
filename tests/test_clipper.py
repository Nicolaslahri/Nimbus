import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import datetime as dt
import os
import tempfile
import unittest
from unittest import mock

import clipper
from tests.winpaths import assert_mode  # noqa: E402

ART = dict(title="Deep learning for coastal erosion", authors=["Maria Garcia-Lopez", "John Smith", "Wei Chen"],
           date="2021-03-15", journal="Nature Geoscience", volume="14", issue="3", pages="201-210",
           doi="10.1038/s41561-021-00001-x", url="https://nature.com/articles/x")
WEB = dict(title="How to reset a router", authors=["Jane Doe"], date="2023-07-04", site="TechHelp",
           url="https://techhelp.example/reset")


class Formatters(unittest.TestCase):
    def test_apa_journal(self):
        self.assertEqual(clipper.apa(ART), "Garcia-Lopez, M., Smith, J., & Chen, W. (2021). Deep learning for coastal "
                         "erosion. Nature Geoscience, 14(3), 201-210. https://doi.org/10.1038/s41561-021-00001-x")

    def test_apa_web_and_no_author(self):
        self.assertEqual(clipper.apa(WEB), "Doe, J. (2023, July 4). How to reset a router. TechHelp. https://techhelp.example/reset")
        out = clipper.apa(dict(title="Untitled page", url="https://x.example"))
        self.assertTrue(out.startswith("Untitled page. (n.d.)."))

    def test_mla(self):
        self.assertTrue(clipper.mla(ART).startswith("Garcia-Lopez, Maria, et al. “Deep learning for coastal erosion.” Nature Geoscience, vol. 14, no. 3, 15 March 2021, pp. 201-210"))
        out = clipper.mla(WEB, dt.date(2024, 1, 9))
        self.assertIn("Doe, Jane.", out)
        self.assertIn("4 July 2023", out)
        self.assertTrue(out.endswith("Accessed 9 Jan. 2024."))

    def test_chicago(self):
        out = clipper.chicago(ART)
        self.assertTrue(out.startswith("Garcia-Lopez, Maria, John Smith, and Wei Chen. “Deep learning for coastal erosion.” Nature Geoscience 14 (3): 201-210 (2021)."))
        self.assertIn("https://doi.org/10.1038/s41561-021-00001-x", out)

    def test_bibtex(self):
        b = clipper.bibtex(ART)
        self.assertTrue(b.startswith("@article{garcialopez2021deep,"))
        self.assertIn("author = {Garcia-Lopez, Maria and Smith, John and Chen, Wei}", b)
        self.assertIn("pages = {201--210}", b)
        self.assertTrue(clipper.bibtex(WEB).startswith("@misc{doe2023reset,"))
        self.assertIn("publisher = {TechHelp}", clipper.bibtex(WEB))

    def test_name_forms(self):
        self.assertEqual(clipper.split_name("Doe, Jane Q."), ("Doe", "Jane Q."))
        self.assertEqual(clipper.split_name("Jane Q. Doe"), ("Doe", "Jane Q."))
        self.assertEqual(clipper._initials("Jean-Paul Anne"), "J.-P. A.")

    def test_unknown_style(self):
        with self.assertRaises(ValueError):
            clipper.format_citation(WEB, "harvard")

    def test_clean_meta_doi_from_url_and_pdf(self):
        m = clipper.clean_meta({"authors": "A One; B Two"}, "https://doi.org/10.1000/xyz123.pdf", "T")
        self.assertEqual(m["doi"], "10.1000/xyz123.pdf")
        self.assertEqual(m["authors"], ["A One", "B Two"])
        self.assertTrue(m["pdf"])


class Store(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.db = os.path.join(self.d, "clips", "clips.db")

    def test_clip_recall_summary_tags(self):
        text = ("To reset the router hold the reset button for ten seconds. The router then restores factory settings. "
                "Afterwards open the admin page and set a new password for the router. Unrelated sentence about weather.")
        r = clipper.save_clip(text, "https://techhelp.example/reset", "Router reset guide", "firefox", path=self.db)
        self.assertIn("router", r["tags"])
        self.assertLessEqual(len(r["summary"]), 280)
        clipper.save_clip("Sourdough needs a long ferment.", "https://bread.example", "Bread", "firefox", path=self.db)
        hits = clipper.recall("what did I save about router settings", path=self.db)
        self.assertEqual([h["title"] for h in hits], ["Router reset guide"])
        self.assertEqual(clipper.recall("quantum chromodynamics", path=self.db), [])
        self.assertEqual(clipper.recall("the of", path=self.db), [])
        md = os.path.join(self.d, "clips", "md")
        self.assertEqual(len(os.listdir(md)), 2)
        assert_mode(self, self.db, 0o600)

    def test_like_fallback_without_fts(self):
        clipper.save_clip("The wifi password lives on the fridge.", title="Wifi", path=self.db)
        with mock.patch.object(clipper, "_has_fts", return_value=False):
            self.assertEqual(len(clipper.recall("wifi password", path=self.db)), 1)

    def test_empty_clip_rejected(self):
        with self.assertRaises(ValueError):
            clipper.save_clip("   ", path=self.db)

    def test_bibliography_per_project(self):
        k1 = clipper.add_reference(ART, "thesis", self.db)
        self.assertEqual(clipper.add_reference(ART, "thesis", self.db), k1)  # same source twice: once
        k2 = clipper.add_reference(dict(ART, title="Deep learning for coastal tides"), "thesis", self.db)
        self.assertNotEqual(k1, k2)
        clipper.add_reference(WEB, "blog", self.db)
        self.assertEqual(len(clipper.bibliography("thesis", "apa", self.db)), 2)
        self.assertEqual(len(clipper.bibliography("blog", "mla", self.db)), 1)
        dest = clipper.export_bibtex("thesis", self.db)
        with open(dest) as fh:
            text = fh.read()
        self.assertEqual(text.count("@article{"), 2)
        self.assertNotIn("TechHelp", text)


class Voice(unittest.TestCase):
    def test_match(self):
        self.assertEqual(clipper.match("Clip this")[1]["op"], "clip")
        self.assertEqual(clipper.match("remember this.")[1]["op"], "clip")
        self.assertEqual(clipper.match("clip this to project thesis")[1]["project"], "thesis")
        self.assertEqual(clipper.match("cite this in MLA")[1]["style"], "mla")
        self.assertEqual(clipper.match("What did I save about router settings?")[1]["query"], "router settings")
        self.assertEqual(clipper.match("export the bibtex")[1]["op"], "export")
        for no in ("remember that I like tea", "what time is it", "save that file", "cite"):
            self.assertIsNone(clipper.match(no), no)

    def test_run_clip_and_cite_with_fake_bridge(self):
        d = tempfile.mkdtemp()
        out = []
        emit = lambda k, v: out.append((k, v))
        bridge = mock.Mock(up=True)
        bridge.call.return_value = dict(url="https://techhelp.example/reset", title="Router reset", selection="Hold reset ten seconds.",
                                        meta=WEB)
        with mock.patch.object(clipper, "DB", os.path.join(d, "c.db")), mock.patch.dict(clipper.STATE, {"project": "home"}):
            msg = clipper.run({"op": "clip"}, emit, bridge, lambda: "firefox")
            self.assertIn("Clipped to home", msg)
            msg = clipper.run({"op": "cite", "style": "apa"}, emit, bridge)
            self.assertIn("APA", msg)
            self.assertIn("Doe, J.", [v for k, v in out if k == "card"][-1]["items"][0])
            self.assertIn("Hold reset", clipper.run({"op": "recall", "query": "reset"}, emit, bridge) + str(clipper.recall("reset")))
            self.assertIn("1 clip", clipper.run({"op": "recall", "query": "reset"}, emit, bridge))

    def test_clip_nothing_selected(self):
        bridge = mock.Mock(up=False)
        with mock.patch.object(clipper, "get_selection", return_value=""):
            self.assertIn("Nothing is selected", clipper.run({"op": "clip"}, lambda *a: None, bridge))


class Adapters(unittest.TestCase):
    def test_linux_wayland_then_x11(self):
        def fake(cmd, **kw):
            return mock.Mock(returncode=0 if cmd[0] == "xclip" else 1, stdout="picked ")
        with mock.patch.object(clipper.sys, "platform", "linux"), mock.patch.dict(clipper.os.environ, {"WAYLAND_DISPLAY": "w"}), \
             mock.patch.object(clipper.shutil, "which", lambda n: "/bin/" + n), mock.patch.object(clipper.subprocess, "run", fake):
            self.assertEqual(clipper.get_selection(), "picked")

    def test_windows_and_mac(self):
        for plat, tool in (("win32", "powershell"), ("darwin", "pbpaste")):
            seen = []
            def fake(cmd, **kw):
                seen.append(cmd[0])
                return mock.Mock(returncode=0, stdout="x")
            with mock.patch.object(clipper.sys, "platform", plat), mock.patch.object(clipper.subprocess, "run", fake):
                self.assertEqual(clipper.get_selection(), "x")
            self.assertEqual(seen, [tool])

    def test_no_tools(self):
        with mock.patch.object(clipper.sys, "platform", "linux"), mock.patch.object(clipper.shutil, "which", lambda n: None):
            self.assertEqual(clipper.get_selection(), "")


if __name__ == "__main__":
    unittest.main()
