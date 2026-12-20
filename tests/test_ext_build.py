"""ext_build: folder build id, version compare, reload rate limit; and the bridge asking a stale extension to reload."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import ext_build as eb  # noqa: E402
from tests.test_bridge import Base, wait_for  # noqa: E402


def make_ext(root, version="0.4.0"):
    os.makedirs(os.path.join(root, "src"))
    os.makedirs(os.path.join(root, "test"))
    with open(os.path.join(root, "manifest.json"), "w") as f:
        json.dump({"manifest_version": 3, "version": version}, f)
    with open(os.path.join(root, "src", "background.js"), "w") as f:
        f.write("// code\n")
    return root


class FolderBuild(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.root = make_ext(os.path.join(self.d, "ext"))

    def test_shape_and_stability(self):
        a = eb.folder_build(self.root)
        self.assertRegex(a, r"^0\.4\.0\+[0-9a-f]{12}$")
        self.assertEqual(a, eb.folder_build(self.root))

    def test_code_change_changes_build_but_tests_and_docs_do_not(self):
        a = eb.folder_build(self.root)
        open(os.path.join(self.root, "test", "x.test.mjs"), "w").write("t")
        open(os.path.join(self.root, "README.md"), "w").write("doc")
        self.assertEqual(a, eb.folder_build(self.root))
        open(os.path.join(self.root, "src", "background.js"), "w").write("// changed\n")
        self.assertNotEqual(a, eb.folder_build(self.root))

    def test_manifest_version_in_id(self):
        json.dump({"version": "0.5.1"}, open(os.path.join(self.root, "manifest.json"), "w"))
        self.assertTrue(eb.folder_build(self.root).startswith("0.5.1+"))

    def test_no_folder(self):
        self.assertEqual(eb.folder_build(os.path.join(self.d, "nope")), "")

    def test_shipped_file_list_matches_folder_and_hashes_like_the_extension(self):
        """src/build_files.js (what the extension hashes) equals the real folder's list; fixture for the node test."""
        real = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "extension")
        self.assertEqual(open(os.path.join(real, eb.LIST_REL), encoding="utf-8").read(), eb.list_text(real),
                         "run: python3 ext_build.py --write-list")

    def test_fixture_for_node_matches(self):
        fx = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "extension", "test", "bridge", "fixtures", "build_id.json")
        data = json.load(open(fx))
        with tempfile.TemporaryDirectory() as d:
            for rel, text in data["files"].items():
                p = os.path.join(d, *rel.split("/"))
                os.makedirs(os.path.dirname(p), exist_ok=True)
                open(p, "wb").write(text.encode("latin-1"))
            self.assertEqual(eb.build_list(d), data["list"])
            self.assertEqual(eb.folder_build(d), data["build"])


class Compare(unittest.TestCase):
    def test_differs(self):
        self.assertFalse(eb.differs("0.4.0+aa", "0.4.0+aa"))
        self.assertTrue(eb.differs("0.4.0+aa", "0.4.0+bb"))
        self.assertTrue(eb.differs("", "0.4.0+bb"))      # an extension that predates build ids
        self.assertTrue(eb.differs(None, "0.4.0+bb"))
        self.assertFalse(eb.differs("anything", ""))      # nothing on disk to compare with: never reload

    def test_parse_version(self):
        self.assertEqual(eb.parse_version("0.4.0+ab12"), (0, 4, 0))
        self.assertLess(eb.parse_version("0.4.0"), eb.parse_version("0.10.0"))
        self.assertEqual(eb.parse_version("x.y"), (0, 0))
        self.assertEqual(eb.parse_version(None), (0,))


class Gate(unittest.TestCase):
    def test_once_per_window_per_key(self):
        t = [1000.0]
        g = eb.ReloadGate(600, clock=lambda: t[0])
        self.assertTrue(g.allow(("b1", "i")))
        self.assertFalse(g.allow(("b1", "i")))
        self.assertTrue(g.allow(("b2", "i")))      # another build is its own key
        self.assertTrue(g.allow(("b1", "j")))      # another install too
        t[0] += 599
        self.assertFalse(g.allow(("b1", "i")))
        t[0] += 2
        self.assertTrue(g.allow(("b1", "i")))

    def test_note_counts_as_a_reload(self):
        g = eb.ReloadGate(600, clock=lambda: 5.0)
        g.note("k")
        self.assertFalse(g.allow("k"))


class Decide(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.root = make_ext(os.path.join(self.d, "ext"))
        self.t = [0.0]
        self.s = eb.ExtSync(self.root, eb.ReloadGate(600, clock=lambda: self.t[0]))

    def test_same_build_no_reload(self):
        go, _ = self.s.decide(self.s.current(), "i")
        self.assertFalse(go)

    def test_stale_reloads_once_then_rate_limited(self):
        go, _ = self.s.decide("0.4.0+old", "i")
        self.assertTrue(go)
        go, why = self.s.decide("0.4.0+old", "i")
        self.assertEqual((go, why), (False, "rate limited"))
        self.t[0] += 601
        self.assertTrue(self.s.decide("0.4.0+old", "i")[0])

    def test_extension_that_stays_stale_is_given_up_on(self):
        for _ in range(eb.MAX_AUTO):
            self.assertTrue(self.s.decide("0.4.0+old", "i")[0])
            self.t[0] += 601
        self.assertEqual(self.s.decide("0.4.0+old", "i"), (False, "still stale after reloads"))
        self.assertTrue(self.s.decide("0.4.0+old", "other")[0])   # another install is judged on its own

    def test_unstamped_extension_from_another_folder_is_bounded(self):
        """Chrome loading a different folder never matches: it gets MAX_AUTO reloads, no more, however long it runs."""
        n = 0
        for _ in range(20):
            n += self.s.decide("", "i")[0]
            self.t[0] += 601
        self.assertEqual(n, eb.MAX_AUTO)

    def test_manual_blocks_the_next_automatic_one(self):
        self.s.prepare_manual("i")
        self.assertEqual(self.s.decide("0.4.0+old", "i"), (False, "rate limited"))

    def test_nothing_is_written_under_the_repo(self):
        """decide / prepare_manual / folder_build only read: the tree is byte-identical afterwards."""
        def snap(root):
            out = {}
            for dp, _d, fns in os.walk(root):
                for fn in fns:
                    p = os.path.join(dp, fn)
                    out[p] = (os.path.getmtime(p), open(p, "rb").read())
            return out
        before = snap(self.d)
        self.s.decide("0.4.0+old", "i")
        self.s.prepare_manual("i")
        self.s.current()
        self.assertEqual(before, snap(self.d))

    def test_source_has_no_write_paths(self):
        src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "ext_build.py"), encoding="utf-8").read()
        body = src.split('if __name__ == "__main__"')[0]   # the developer list generator is the only writer
        for bad in ("write_stamp", 'open(path, "w"', "os.replace", "os.remove", ", \"w\""):
            self.assertNotIn(bad, body)


class BridgeAsksReload(Base):
    def setUp(self):
        super().setUp()
        self.d = tempfile.mkdtemp()
        self.root = make_ext(os.path.join(self.d, "ext"))
        self.b.ext_sync = eb.ExtSync(self.root)

    def reloads(self, w):
        out = []
        w.s.settimeout(0.5)
        try:
            while True:
                m = w.recv_json()
                if m.get("op") == "reload":
                    out.append(m)
        except Exception:  # noqa: BLE001
            pass
        return out

    def test_stale_extension_gets_one_reload_and_matching_one_none(self):
        w = self.connect()
        self.assertEqual(self.hello(w, build="0.4.0+old")["type"], "welcome")
        self.assertTrue(wait_for(lambda: any("bridge_ext_reload" in str(x) for x in self.logs) or self.b.ext_sync.gate._last))
        self.assertEqual(len(self.reloads(w)), 1)
        w2 = self.connect()
        self.hello(w2, id="install-2", build=self.b.ext_sync.current())
        self.assertEqual(self.reloads(w2), [])

    def test_reconnect_with_same_stale_build_is_not_asked_again(self):
        w = self.connect()
        self.hello(w, build="0.4.0+old")
        self.assertEqual(len(self.reloads(w)), 1)
        w.close()
        w2 = self.connect()
        self.hello(w2, build="0.4.0+old")
        self.assertEqual(self.reloads(w2), [])

    def test_poke_reload_sends_and_writes_nothing(self):
        w = self.connect()
        self.hello(w, build=self.b.ext_sync.current())
        before = sorted(os.listdir(os.path.join(self.root, "src")))
        self.assertEqual(self.b.poke_reload(), 1)
        self.assertEqual(len(self.reloads(w)), 1)
        self.assertEqual(before, sorted(os.listdir(os.path.join(self.root, "src"))))


if __name__ == "__main__":
    unittest.main()
