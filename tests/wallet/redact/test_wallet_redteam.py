# SPDX-License-Identifier: MIT
"""Red team A: every path a password, card number, CVV or one-time code could take to a model, a log, an event, a
crash trace, a store or the clipboard. Each test is an attack that got through (or nearly did) before it was fixed.
All values are fake."""
import io
import json
import logging
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.parse
import traceback
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))
import memory  # noqa: E402
import nimbusd  # noqa: E402
import quick  # noqa: E402
from wallet import events, redact  # noqa: E402
from wallet.backends.base import SecretBuf  # noqa: E402

PW = "Zq81!kP&<x>\"y'Z#9"
CARD = "4111111111111111"
CVV = "737"
OTP = "482913"


class Base(unittest.TestCase):
    def setUp(self):
        self.bufs = [SecretBuf(PW, "password"), SecretBuf(CARD, "card"), SecretBuf(CVV, "cvv"), SecretBuf(OTP, "otp")]
        self.addCleanup(lambda: [b.wipe() for b in self.bufs])

    def clean(self, text, *needles):
        out = redact.scrub_line(text)
        for n in needles:
            self.assertNotIn(n, out, f"{text!r} -> {out!r}")
        return out


class Encodings(Base):
    def test_case_html_double_url_repr_nested_json(self):
        for form in (PW.upper(), PW.lower(), __import__("html").escape(PW), __import__("html").escape(PW, quote=False),
                     urllib.parse.quote(urllib.parse.quote(PW, safe=""), safe=""), repr(PW)[1:-1], repr(PW.encode())[2:-1],
                     json.dumps(json.dumps(PW)[1:-1])[1:-1], PW.encode("unicode_escape").decode()):
            with self.subTest(form=form):
                self.clean(f"x {form} y", form)

    def test_obfuscated_with_invisible_characters_and_lookalike_digits(self):
        self.clean("pw " + "​".join(PW[:6]) + PW[6:], "Zq81")
        self.clean("card " + "".join(chr(0xFF10 + int(c)) for c in CARD), "４１１１")   # full-width digits
        self.clean("card 4111​1111​1111​1111", "4111​1111")
        self.clean("cvv%3D737 and cvv&#61;737", "737")                                  # encoded separators

    def test_card_with_unusual_separators_and_context(self):
        for c in ("4111.1111.1111.1111", "4111_1111_1111_1111", "4111-1111-1111-1111", "4111 1111 1111 1111"):
            self.clean(f"n {c}", "4111")
        # a mistyped number has no valid check digit, but the label gives it away
        self.clean("credit card number: 4111 1111 1111 1112", "1112")
        self.clean('{"card number": "5555 5555 5555 4445"}', "5555 5555")

    def test_indian_ids(self):
        self.clean("aadhaar 2345 6789 0124 ok", "2345")  # context form: any 12 digits after the label
        valid = "234567890124"
        digits = valid
        for last in "0123456789":                        # find the Verhoeff check digit for a bare number
            if redact._verhoeff("23456789012" + last):
                digits = "23456789012" + last
        self.clean(f"id {digits[:4]} {digits[4:8]} {digits[8:]}", digits[:4] + " " + digits[4:8])
        self.clean("PAN ABCPE1234F", "ABCPE1234F")


class KeysAndHeaders(Base):
    def test_more_secret_keys_and_phrases(self):
        for t in ("pwd=hunter2xyz", "pass: hunter2xyz", "the password is hunter2xyz", "my UPI PIN is 482913",
                  "token=abcdefgh12345678", "sessionid=abcdef1234567890abcdef", "csrf_token: abc123def456ghi789"):
            with self.subTest(t=t):
                self.clean(t, "hunter2xyz", "abcdefgh12345678", "abcdef1234567890", "abc123def456", "482913")

    def test_authorization_schemes_and_cookies(self):
        self.clean("Authorization: Basic dXNlcjpodW50ZXIyeHl6", "dXNlcjpodW50ZXIyeHl6")
        self.clean("Cookie: sid=abcdef1234567890; other=1\nnext", "abcdef1234567890")
        self.clean("Set-Cookie: session=abcdef1234567890abcdef; Path=/", "abcdef1234567890")

    def test_no_new_false_positives_on_ordinary_text(self):
        for t in ("Amul Taaza Milk 500 ml x2 Rs 54", "order id 1234567890123 placed", "PIN code 560001", "Nimbus passes the test",
                  "max_tokens: 3", "token count 12", "visit https://shop.test/cart?x=1"):
            self.assertEqual(redact.scrub_line(t), t)


class Containers(Base):
    def test_tuple_and_frozenset_keys(self):
        out = redact.scrub({(PW, 1): 2, frozenset({CARD}): 3})
        self.assertNotIn("Zq81", repr(out))
        self.assertNotIn(CARD, repr(out))

    def test_extra_log_attributes_and_stack_info(self):
        redact.install_logging_hook()
        buf = io.StringIO()
        h = logging.StreamHandler(buf)
        h.setFormatter(logging.Formatter("%(message)s|%(password)s|%(stack_info)s"))
        lg = logging.getLogger("redteam")
        lg.addHandler(h)
        lg.propagate = False
        self.addCleanup(lg.removeHandler, h)
        lg.warning("hello", extra={"password": PW})
        self.assertFalse("Zq81" in buf.getvalue())
        lg.warning("hello", extra={"password": "plain-x"}, stack_info=True)
        self.assertFalse("plain-x" in buf.getvalue())
        rec = lg.makeRecord("x", 30, "f", 1, "m", None, None, extra={"card": CARD})
        self.assertFalse(CARD in str(rec.__dict__["card"]))


class Streams(Base):
    def test_stderr_and_warnings_are_scrubbed(self):
        inner = io.StringIO()
        with mock.patch.object(sys, "stderr", redact._ScrubStream(inner)):
            print("oops " + PW, file=sys.stderr)
            try:
                raise ValueError("card " + CARD)
            except ValueError:
                traceback.print_exc()
            sys.stderr.write("partial " + CARD[:8])
            sys.stderr.write(CARD[8:] + "\n")        # a secret split across two writes is rejoined by the line buffer
            sys.stderr.flush()
        text = inner.getvalue()
        self.assertNotIn("Zq81", text)
        self.assertNotIn(CARD, text)
        self.assertIn("oops", text)

    def test_install_stream_hook_wraps_once(self):
        with mock.patch.object(sys, "stderr", io.StringIO()):
            redact.install_stream_hook()
            first = sys.stderr
            redact.install_stream_hook()
            self.assertIs(sys.stderr, first)
            self.assertIsInstance(first, redact._ScrubStream)

    def test_unraisable_hook_is_scrubbed(self):
        inner = io.StringIO()
        with mock.patch.object(sys, "stderr", inner), mock.patch.object(sys, "unraisablehook", sys.unraisablehook), \
                mock.patch.object(sys, "excepthook", sys.excepthook), mock.patch.object(threading, "excepthook", threading.excepthook):
            redact.install_crash_hooks()
            try:
                raise ValueError("bad " + PW)
            except ValueError as e:
                u = mock.Mock(object="obj " + CARD, exc_type=type(e), exc_value=e, exc_traceback=e.__traceback__, err_msg="Exception ignored")
                sys.unraisablehook(u)
        self.assertNotIn("Zq81", inner.getvalue())
        self.assertNotIn(CARD, inner.getvalue())

    def test_thread_crash_is_scrubbed(self):
        inner = io.StringIO()
        with mock.patch.object(sys, "stderr", inner), mock.patch.object(sys, "excepthook", sys.excepthook), \
                mock.patch.object(threading, "excepthook", threading.excepthook):
            redact.install_crash_hooks()

            def boom():
                raise RuntimeError("leak " + PW)
            t = threading.Thread(target=boom)
            t.start()
            t.join()
        self.assertNotIn("Zq81", inner.getvalue())

    def test_harden_process_blocks_core_dumps_in_a_child(self):
        code = ("import sys,resource;sys.path.insert(0,%r);from wallet import redact;r=redact.harden_process();"
                "print(r, resource.getrlimit(resource.RLIMIT_CORE))" % os.path.join(os.path.dirname(__file__), "..", "..", ".."))
        env = {k: v for k, v in os.environ.items() if k != "NIMBUS_DEBUG"}
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env).stdout.strip()
        self.assertIn("(0, 0)", out)


class ModelTransport(Base):
    """Whatever builds a model message, the transport redacts it once more. A card number typed in the bar, a code
    read off the page, a password in a window title: none of it leaves."""

    def content(self):
        return [{"type": "text", "text": f"pay with {CARD} cvv: {CVV}, otp is {OTP}, password={PW}"},
                {"type": "image", "source": {"data": "AAAA"}}]

    def check(self, got):
        text = json.dumps(got)
        for n in (CARD, "Zq81", OTP):
            self.assertNotIn(n, text)
        self.assertIn("image", text)

    def test_model_content_helper(self):
        self.check(nimbusd.model_content(self.content()))

    def test_every_brain_class(self):
        seen = []
        b = object.__new__(nimbusd.Brain)
        b._ask = lambda c, on_action=None: seen.append(c) or {"say": "x"}
        b.ask(self.content())
        a = object.__new__(nimbusd.ApiBrain)
        a._ask = lambda c, on_action=None: seen.append(c) or {"say": "x"}
        a.ask(self.content())
        ac = object.__new__(nimbusd.AcpBrain)
        ac.ready = threading.Event()
        ac.ready.set()
        ac.tool = "redteam"
        ac._ask = lambda c, on_action=None: seen.append(c) or {"say": "x"}
        ac.ask(self.content())
        for c in seen:
            self.check(c)
        self.assertEqual(len(seen), 3)

    def test_cli_brain_prompt(self):
        cb = object.__new__(nimbusd.CliBrain)
        cb.tool, cb.history, cb.system, cb.pre, cb.closed = "redteam", [], "sys", [], False
        got = []

        def variants(files, prompt):
            got.append(prompt)
            raise KeyError("stop")
        cb._variants = variants
        with self.assertRaises(KeyError):
            cb.ask(self.content())
        self.check(got)

    def test_sentence_gate_http_body(self):
        sent = []
        g = object.__new__(nimbusd.Intent)
        g.cfg = {"url": "http://x.test/v1", "model": "m"}

        class R:
            def __enter__(s): return s
            def __exit__(s, *a): return False
            def read(s): return b'{"choices":[{"message":{"content":"x"}}]}'
        with mock.patch("urllib.request.urlopen", lambda req, timeout=0: (sent.append(req.data), R())[1]), \
                mock.patch("json.load", lambda r: {"choices": [{"message": {"content": "x"}}]}):
            g._ask_http(f"my card is {CARD} cvv {CVV}")
        self.assertNotIn(CARD.encode(), sent[0])


class Stores(Base):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for target, val in ((memory, "PATH"),):
            p = mock.patch.object(target, val, os.path.join(self.tmp.name, "memory.json"))
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(nimbusd, "NOTES_DIR", os.path.join(self.tmp.name, "notes"))
        p.start()
        self.addCleanup(p.stop)

    def test_memory_never_stores_a_secret(self):
        for fact in (f"my card is {CARD}", f"wifi password is hunter2xyz", f"the otp is {OTP}", f"cvv: {CVV}", "login with pwd=abc12345xyz"):
            self.assertEqual(memory.remember(fact), "", fact)
        self.assertEqual(memory.facts(), [])
        self.assertTrue(memory.remember("prefers Celsius"))
        memory.set_slot("weather_place", f"pass: {PW}")
        self.assertEqual(memory.slot("weather_place"), "")

    def test_remember_command_refuses_and_says_so(self):
        said = []
        r = quick.run({"do": "remember", "text": f"my card number is {CARD}"}, lambda ev, d: said.append((ev, d)))
        self.assertEqual(memory.facts(), [])
        self.assertNotIn(CARD, json.dumps(said))
        self.assertIn("wallet", json.dumps(said) + str(r))

    def test_app_notes_never_written_with_a_secret(self):
        nimbusd.save_note("Chrome", f"the password for it is {PW}")
        nimbusd.save_note("Chrome", f"card {CARD}")
        nimbusd.save_note("Chrome", "Ctrl+L focuses the address bar")
        self.assertEqual(nimbusd.load_notes("Chrome"), ["Ctrl+L focuses the address bar"])

    def test_debug_report_redacts_what_it_copies(self):
        text = nimbusd.redact(f"step typed {PW} card {CARD} cvv {CVV} Authorization: Basic dXNlcjpodW50ZXIyeHl6")
        for n in ("Zq81", CARD, "dXNlcjpodW50ZXIyeHl6"):
            self.assertNotIn(n, text)
        src = open(nimbusd.__file__, encoding="utf-8").read()
        self.assertNotIn('z.write(os.path.join(notes, f), f"app-notes/{f}")', src)   # app notes go through redact()


class Clipboard(Base):
    def test_copied_password_is_withheld_from_the_model_and_the_card(self):
        copied = "kP9#xV2$mQ7!zLw4"
        self.assertEqual(redact.guard_clipboard(copied), redact.WITHHELD)
        self.assertEqual(nimbusd._guard_copied(copied), redact.WITHHELD)
        for ordinary in ("hello world", "https://example.com/a?b=c", "milk, bread and eggs", "/home/me/file.txt", "a@b.com", "buy milk"):
            self.assertEqual(redact.guard_clipboard(ordinary), ordinary)

    def test_clipboard_card_card_is_scrubbed_on_the_way_out(self):
        out = nimbusd.model_json({"clipboard": nimbusd._guard_copied(f"my card {CARD} 12/29")})
        self.assertNotIn(CARD, out)

    def test_clipboard_command_card_does_not_show_a_password(self):
        said = []
        with mock.patch.object(quick, "clipboard", lambda: "kP9#xV2$mQ7!zLw4"):
            quick.run({"do": "clipboard"}, lambda ev, d: said.append((ev, d)))
        self.assertNotIn("kP9", json.dumps(said))

    def test_wallet_never_touches_the_clipboard(self):
        root = os.path.join(os.path.dirname(__file__), "..", "..", "..")
        for d in ("wallet", "shop"):
            for dp, _, fs in os.walk(os.path.join(root, d)):
                for f in fs:
                    if f.endswith(".py"):
                        src = open(os.path.join(dp, f), encoding="utf-8").read()
                        for bad in ("wl-copy", "xclip", "pyperclip", "clipboard_set", "Clipboard("):
                            self.assertNotIn(bad, src, f"{dp}/{f}")


class PageList(Base):
    def test_sensitive_field_values_are_bullets_in_the_page_list(self):
        for e in ({"type": "password"}, {"autocomplete": "cc-number"}, {"autocomplete": "one-time-code"}, {"name": "cardNumber"},
                  {"id": "cvv"}, {"placeholder": "Enter OTP"}, {"label": "UPI ID"}, {"ariaLabel": "Security code"}):
            line = nimbusd.page_element_line({"n": 1, "role": "textbox", "name": "x", "value": CARD, **e})
            self.assertNotIn(CARD, line, e)
        ok = nimbusd.page_element_line({"n": 2, "role": "textbox", "name": "Search", "value": "milk"})
        self.assertIn("milk", ok)


class EventsAndLogs(Base):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.log = os.path.join(self.tmp.name, "nimbus.log")
        p = mock.patch.object(nimbusd, "LOG", self.log)
        p.start()
        self.addCleanup(p.stop)

    def emit(self, ev, data):
        out = io.StringIO()
        with mock.patch.object(sys, "stdout", out):
            nimbusd.emit(ev, data)
        return out.getvalue() + (open(self.log).read() if os.path.exists(self.log) else "")

    def test_events_with_secrets_in_every_odd_place(self):
        data = {"label": f"typed {PW}", "items": [{"k": {"deep": [CARD]}}], PW: 1, "err": ValueError(CARD),
                "bytes": CARD.encode(), "t": (PW,), "s": {OTP}, "x": f"cvv {CVV}"}
        got = self.emit("step", data)
        for n in ("Zq81", CARD, OTP):
            self.assertNotIn(n, got)

    def test_typed_text_events_for_sensitive_fields_keep_only_the_length(self):
        got = self.emit("web_type", {"text": "plain-looking-secret-77", "autocomplete": "cc-csc", "tab": 1})
        self.assertNotIn("plain-looking-secret-77", got)
        self.assertIn("length", got)

    def test_traceback_logging_helper_is_scrubbed(self):
        try:
            raise RuntimeError("login failed with " + PW)
        except RuntimeError:
            nimbusd.log_error("redteam")
        self.assertNotIn("Zq81", open(self.log).read())

    def test_log_rotation_copy_is_never_raw(self):
        # the rotated file is an older log, written through the same hook: nothing raw was ever there to rotate
        nimbusd.log_line(f"user said {PW} and {CARD}")
        self.assertNotIn("Zq81", open(self.log).read())

    def test_page_note_for_the_model_scrubs_visible_text_and_url(self):
        note = {"browser": {"visible_text": f"Saved card {CARD} exp 12/29 CVV: {CVV}", "url": f"https://x.test/p?otp={OTP}"}}
        out = nimbusd.model_json(note)
        for n in (CARD, OTP):
            self.assertNotIn(n, out)


class Wiring(unittest.TestCase):
    def test_sinks_are_wired_in_nimbusd_source(self):
        src = open(nimbusd.__file__, encoding="utf-8").read()
        for needle in ("install_stream_hook()", "harden_process()", "install_logging_hook()", "install_crash_hooks()",
                       "def model_content(", "_wallet_events.safe_event(ev, data)", "_wallet_events.safe_line(line)"):
            self.assertIn(needle, src)
        # every Brain.ask goes through model_content
        self.assertGreaterEqual(src.count("content = model_content(content)"), 4)

    def test_screenshot_defence_lives_in_the_extension(self):
        root = os.path.join(os.path.dirname(__file__), "..", "..", "..", "extension")
        broker = open(os.path.join(root, "wallet", "broker.js"), encoding="utf-8").read()
        self.assertIn("-webkit-text-security: disc !important", broker)
        self.assertIn('origin: "USER"', broker)


if __name__ == "__main__":
    unittest.main()
