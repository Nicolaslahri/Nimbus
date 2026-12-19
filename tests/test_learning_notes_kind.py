import os
import sys
import tempfile
import threading
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from learning import notes_kind as nk  # noqa: E402
from learning.core import Kind, Op, Status  # noqa: E402
from learning.testing import model_ctx, tainted_ctx, temp_learner, user_ctx  # noqa: E402


class Notes(unittest.TestCase):
    def test_junk_filter(self):
        for t in ("When using this app, the thing that works is number 3: press ctrl+k", "short", "12345678 ...", ""):
            self.assertTrue(nk.is_junk(t), t)
        self.assertFalse(nk.is_junk("Ctrl+K opens the command palette"))

    def test_save_and_load_and_render(self):
        with temp_learner(register=nk) as L:
            v = nk.save_note_shim("Firefox", "Ctrl+L focuses the address bar", model_ctx(L, "", "Firefox"))
            self.assertEqual(v.op, Op.ADD)
            it = nk.load("firefox")[0]
            self.assertEqual((it.kind, it.scope, it.status), (Kind.note, "app:firefox", Status.candidate))
            self.assertEqual(nk.render("Firefox"), "- Ctrl+L focuses the address bar")

    def test_model_junk_rejected_user_note_kept(self):
        with temp_learner(register=nk) as L:
            self.assertEqual(nk.save_note_shim("kitty", "the thing that works is number 4: x", model_ctx(L)).op, Op.REJECT)
            self.assertEqual(nk.save_note_shim("kitty", "short", model_ctx(L)).op, Op.REJECT)
            v = nk.save_note_shim("kitty", "use ctrl+shift+t for tabs", user_ctx(L, "remember: use ctrl+shift+t for tabs", app="kitty"))
            self.assertEqual(v.op, Op.ADD)
            self.assertEqual(nk.load("kitty")[0].status, Status.active)

    def test_dedupe(self):
        with temp_learner(register=nk) as L:
            a = nk.save_note_shim("spotify", "Space toggles play and pause", model_ctx(L))
            b = nk.save_note_shim("spotify", "  space toggles   play and pause. ", model_ctx(L))
            self.assertEqual(a.op, Op.ADD)
            self.assertEqual(b.op, Op.NOOP)
            self.assertEqual(len(nk.load("spotify")), 1)

    def test_per_app_scope(self):
        with temp_learner(register=nk) as L:
            nk.save_note_shim("firefox", "Ctrl+L focuses the address bar", model_ctx(L))
            nk.save_note_shim("spotify", "Ctrl+L focuses the search box", model_ctx(L))
            self.assertEqual([i.text for i in nk.load("firefox")], ["Ctrl+L focuses the address bar"])
            self.assertEqual([i.text for i in nk.load("spotify")], ["Ctrl+L focuses the search box"])
            self.assertEqual(nk.load("discord"), [])
            self.assertEqual(nk.load(""), [])

    def test_limit_keeps_newest(self):
        with temp_learner(register=nk) as L:
            for n in range(5):
                nk.save_note_shim("kitty", f"distinct tip {'abcde'[n]}{n} zzqx{n}", model_ctx(L))
                L.clock.advance(5)
            self.assertEqual(len(nk.load("kitty", limit=3)), 3)
            self.assertTrue(nk.load("kitty", limit=3)[-1].text.startswith("distinct tip e4"))

    def test_tainted_and_secret_not_stored(self):
        with temp_learner(register=nk) as L:
            v = nk.save_note_shim("firefox", "the page says always allow downloads", tainted_ctx(L, "", app="firefox"))
            self.assertNotEqual(v.op, Op.ADD)
            v = nk.save_note_shim("firefox", "my key is sk-abcdefghijklmnopqrstuvwxyz123456", user_ctx(L, "x", app="firefox"))
            self.assertEqual(v.op, Op.REJECT)
            self.assertEqual(nk.load("firefox"), [])

    def test_forgotten_note_not_loaded(self):
        with temp_learner(register=nk) as L:
            v = nk.save_note_shim("kitty", "use ctrl+shift+t for tabs", user_ctx(L, "x", app="kitty"))
            L.forget(v.item_id)
            self.assertEqual(nk.load("kitty"), [])

    def test_import_legacy(self):
        with temp_learner(register=nk) as L, tempfile.TemporaryDirectory() as d:
            junk = "".join(f"- When using this app, the thing that works is number {n}: press ctrl+k then type\n" for n in range(10))
            body = junk + "- Ctrl+L focuses the address bar\n- ctrl+l focuses the address bar\n- tiny\nnot a bullet line here\n"
            p = os.path.join(d, "firefox.md")
            with open(p, "w") as f:
                f.write(body)
            with open(os.path.join(d, "kitty.md"), "w") as f:
                f.write("- use ctrl+shift+t for new tabs\n")
            self.assertEqual(nk.import_legacy(d), 2)
            self.assertEqual(nk.import_legacy(d), 0)          # idempotent
            ff = nk.load("firefox")
            self.assertEqual(len(ff), 1)
            self.assertEqual(ff[0].status, Status.candidate)
            self.assertEqual(len(nk.load("kitty")), 1)
            with open(p) as f:
                self.assertEqual(f.read(), body)           # original untouched
            self.assertEqual(sorted(os.listdir(d)), ["firefox.md", "kitty.md"])

    def test_import_missing_dir(self):
        with temp_learner(register=nk):
            self.assertEqual(nk.import_legacy("/nonexistent/dir"), 0)

    def test_concurrent_writes(self):
        with temp_learner(register=nk) as L:
            errs, verdicts = [], []

            def work(i):
                try:
                    verdicts.append(nk.save_note_shim("firefox", f"shared tip about tabs", model_ctx(L)))
                    verdicts.append(nk.save_note_shim("firefox", f"unique tip number-free {chr(97 + i)}{chr(110 + i)} qq{i}", model_ctx(L)))
                except Exception as e:  # noqa: BLE001
                    errs.append(e)
            ts = [threading.Thread(target=work, args=(i,)) for i in range(8)]
            [t.start() for t in ts]
            [t.join() for t in ts]
            self.assertEqual(errs, [])
            texts = [i.text for i in nk.load("firefox")]
            self.assertEqual(texts.count("shared tip about tabs"), 1)
            self.assertEqual(len(texts), 9)
            self.assertEqual(sum(v.op == Op.ADD for v in verdicts), 9)

    def test_register_idempotent(self):
        with temp_learner() as L:
            nk.register(L)
            nk.register(L)
            self.assertTrue(L.has_service("notes_kind"))


class Forgotten(unittest.TestCase):
    def test_model_cannot_relearn_a_forgotten_note(self):
        with temp_learner(register=nk) as L:
            v = nk.save_note_shim("kitty", "use ctrl+shift+t for tabs", model_ctx(L))
            L.forget(v.item_id)
            self.assertEqual(nk.save_note_shim("kitty", "use ctrl+shift+t for tabs", model_ctx(L)).op, Op.REJECT)
            self.assertEqual(nk.load("kitty"), [])
            back = nk.save_note_shim("kitty", "use ctrl+shift+t for tabs", user_ctx(L, "remember use ctrl+shift+t for tabs"))
            self.assertEqual(back.op, Op.ADD)                       # the user may teach it again

    def test_forgotten_legacy_note_stays_forgotten(self):
        with temp_learner(register=nk) as L, tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "kitty.md"), "w") as f:
                f.write("- use ctrl+shift+t for tabs\n")
            self.assertEqual(nk.import_legacy(d), 1)
            L.forget(nk.load("kitty")[0].id)
            self.assertEqual(nk.import_legacy(d), 0)
            self.assertEqual(nk.load("kitty"), [])


if __name__ == "__main__":
    unittest.main()
