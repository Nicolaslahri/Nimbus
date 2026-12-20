import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import os
import shutil
import stat
import tempfile
import time
import unittest
from unittest import mock

import quick
import sentences
from tests.winpaths import assert_mode  # noqa: E402

YAML = '''
# my sentences
lists:
  room: [kitchen, bedroom, "lounge -> living room"]
sentences:
  - say: "[turn] (on|off) the {room} (light|lamp)"
    shell: "home-light {room} {state}"
    reply: "Okay, {room}"
  - say: ["start the {thing:number} minute workout", "workout for {thing:number} minutes"]
    shell: "echo {thing}"
  - say: "tell the printer to wake up"
    rest:
      url: "http://192.168.0.9/wake?who={who}"
      method: POST
      headers: {Authorization: "Bearer {env:PRINTER_TOKEN}"}
      body: {"note": "hi {who}"}
  - say: "ping {host}"
    shell: "ping -c1 {host}"
    wait: yes
  - say: "summarise my day"
    prompt: "Look at my calendar and mail, then summarise today in three lines"
  - say: "cut {clip}"
    skill: smart_cut
quicklinks:
  router: "http://192.168.0.1"
  docs: {url: "https://docs.example.com/?q={query}", alias: ["the docs"]}
'''


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        p = mock.patch.object(sentences, "CONFIG_DIR", self.dir)
        p.start()
        self.addCleanup(p.stop)
        sentences._cache.update(sig=None, book=None)
        sentences._PENDING.update(a=None, until=0.0)
        self.write(YAML)

    def write(self, text, name="sentences.yaml"):
        with open(os.path.join(self.dir, name), "w") as f:
            f.write(text)
        sentences._cache["sig"] = None


class Templates(Base):
    def test_optional_choice_and_list_slot(self):
        for phrase in ("turn on the kitchen light", "on the kitchen lamp", "Nimbus, please turn off the bedroom lamp"):
            hit = sentences.find_sentence(phrase)
            self.assertIsNotNone(hit, phrase)
        self.assertIsNone(sentences.find_sentence("turn on the garage light"))

    def test_list_synonym_resolves_to_value(self):
        label, a = quick.match("turn on the lounge light")
        self.assertEqual(a["slots"]["room"], "living room")
        self.assertIn(sentences.shell_quote("living room"), a["cmd"])

    def test_number_slot_and_second_phrase(self):
        _, a = quick.match("workout for 25 minutes")
        self.assertEqual(a["cmd"], "echo " + sentences.shell_quote("25"))
        _, a = quick.match("start the 10 minute workout")
        self.assertEqual(a["cmd"], "echo " + sentences.shell_quote("10"))
        self.assertIsNone(sentences.find_sentence("start the ten minute workout"))

    def test_bad_templates_report_not_crash(self):
        for bad in ("(a|b", "[x", "{a}{a} hi", "{room}"):
            with self.assertRaises(sentences.TemplateError, msg=bad):
                sentences.compile_template(bad, {})
        self.write("sentences:\n  - say: \"oops (a\"\n    shell: x\n  - say: fine one\n    shell: y\n")
        b = sentences.book()
        self.assertEqual(len(b.errors), 1)
        self.assertTrue(any(s["say"] == "fine one" for s in b.sentences))

    def test_more_specific_template_wins(self):
        self.write("sentences:\n  - say: \"play {x}\"\n    shell: generic\n  - say: \"play lo-fi\"\n    shell: exact\n")
        self.assertEqual(sentences.find_sentence("play lo-fi")[0]["bind"], "exact")
        self.assertEqual(sentences.find_sentence("play jazz")[0]["bind"], "generic")


class Safety(Base):
    def test_spoken_slot_cannot_inject(self):
        _, a = quick.match("ping 1.1.1.1; rm -rf ~")
        self.assertEqual(a["cmd"], "ping -c1 " + sentences.shell_quote("1.1.1.1; rm -rf ~"))
        _, a = quick.match("ping $(reboot)")
        self.assertEqual(a["cmd"], "ping -c1 " + sentences.shell_quote("$(reboot)"))

    def test_windows_quoting_strips_metacharacters(self):
        with mock.patch.object(sentences, "WIN", True):
            self.assertEqual(sentences.shell_quote('a & b "c" | d'), '"a  b c  d"')

    def test_rest_post_asks_first_and_runs_on_yes(self):
        _, a = quick.match("tell the printer to wake up")
        self.assertTrue(a["confirm"])
        said = []
        with mock.patch.object(sentences, "http_call", return_value=(200, "")) as call:
            quick.run(a, lambda k, v: said.append((k, v)))
            call.assert_not_called()
            self.assertIn("Say yes", said[-1][1])
            _, b = quick.match("yes")
            quick.run(b, lambda k, v: None)
            call.assert_called_once()
            self.assertEqual(call.call_args[0][0], "POST")
            self.assertEqual(json.loads(call.call_args[0][3]), {"note": "hi "})
            self.assertEqual(call.call_args[0][2]["Authorization"], "Bearer {env:PRINTER_TOKEN}")  # secret not in the file/args

    def test_no_declines_and_yes_alone_is_not_ours(self):
        self.assertIsNone(sentences._pending_answer("yes"))
        _, a = quick.match("tell the printer to wake up")
        with mock.patch.object(sentences, "http_call") as call:
            quick.run(a, lambda *x: None)
            _, n = quick.match("no")
            quick.run(n, lambda *x: None)
            call.assert_not_called()
            self.assertIsNone(sentences._pending_answer("yes"))

    def test_confirmation_expires(self):
        _, a = quick.match("tell the printer to wake up")
        quick.run(a, lambda *x: None)
        sentences._PENDING["until"] = time.time() - 1
        self.assertIsNone(sentences._pending_answer("yes"))

    def test_env_token_expanded_only_at_call_time(self):
        with mock.patch.dict(os.environ, {"PRINTER_TOKEN": "s3cret"}), \
             mock.patch("urllib.request.urlopen") as op:
            op.return_value.__enter__.return_value.status = 200
            op.return_value.__enter__.return_value.read.return_value = b""
            sentences.http_call("POST", "http://x/y", {"Authorization": "Bearer {env:PRINTER_TOKEN}"}, "{}")
            self.assertEqual(op.call_args[0][0].get_header("Authorization"), "Bearer s3cret")

    def test_only_web_addresses_open(self):
        with self.assertRaises(ValueError):
            sentences.open_url("file:///etc/passwd")
        with self.assertRaises(ValueError):
            sentences.normalize_url("javascript:alert(1)")


class Bindings(Base):
    def test_shell_runs_without_waiting_and_replies(self):
        _, a = quick.match("turn on the kitchen light")
        with mock.patch.object(sentences, "spawn", return_value="") as sp:
            said = []
            quick.run(a, lambda k, v: said.append((k, v)))
            sp.assert_called_once_with("home-light %s %s" % (sentences.shell_quote("kitchen"), sentences.shell_quote("")), False)
        self.assertIn(("say", "Okay, kitchen"), said)

    def test_wait_returns_output(self):
        _, a = quick.match("ping localhost")
        with mock.patch.object(sentences, "spawn", return_value="64 bytes") as sp:
            self.assertEqual(quick.run(a, lambda *x: None), "64 bytes")
            sp.assert_called_once_with("ping -c1 " + sentences.shell_quote("localhost"), True)

    def test_prompt_and_skill_are_not_instant_but_rewrite(self):
        self.assertIsNone(quick.match("summarise my day"))
        self.assertIn("summarise today", sentences.rewrite("Nimbus, summarise my day"))
        self.assertIn("smart_cut skill", sentences.rewrite("cut intro"))
        self.assertEqual(sentences.rewrite("what time is it"), "what time is it")

    def test_failing_rest_reports(self):
        _, a = quick.match("tell the printer to wake up")
        a["_ok"] = True
        with mock.patch.object(sentences, "http_call", return_value=(500, "")):
            with self.assertRaises(RuntimeError):
                quick.run(a, lambda *x: None)


class Quicklinks(Base):
    def test_defaults_count_and_query(self):
        self.assertGreaterEqual(len(sentences.DEFAULT_LINKS), 30)
        _, a = quick.match("yt lo-fi beats & chill")
        self.assertEqual(a["url"], "https://www.youtube.com/results?search_query=lo-fi+beats+%26+chill")
        for phrase, host in (("gh nimbus", "github.com"), ("maps pizza near me", "google.com/maps"),
                             ("imdb inception", "imdb.com"), ("search youtube for cats", "youtube.com"),
                             ("search dogs on wikipedia", "wikipedia.org"), ("search github for nimbus", "github.com")):
            _, a = quick.match(phrase)
            self.assertIn(host, a["url"], phrase)

    def test_open_plain_and_origin_of_query_link(self):
        _, a = quick.match("open router")
        self.assertEqual(a["url"], "http://192.168.0.1")
        _, a = quick.match("open yt")
        self.assertEqual(a["url"], "https://www.youtube.com/")
        _, a = quick.match("search the docs for oauth")
        self.assertEqual(a["url"], "https://docs.example.com/?q=oauth")

    def test_builtin_rules_win_over_links_and_user_sentences_win_over_both(self):
        self.assertEqual(quick.match("what time is it")[1]["do"], "say_time")
        self.write("sentences:\n  - say: \"yt {q}\"\n    shell: mine\n")
        self.assertEqual(quick.match("yt cats")[1]["kind"], "shell")

    def test_google_chrome_is_not_a_search(self):
        self.assertIsNone(quick.match("google chrome"))

    def test_add_by_chat_persists_privately_and_runs(self):
        label, a = quick.match("add a quicklink for my nas at 192.168.0.50:5000")
        out = []
        quick.run(a, lambda k, v: out.append(v))
        with open(os.path.join(self.dir, "quicklinks.json")) as f:
            saved = json.load(f)
        self.assertEqual(saved["links"]["nas"]["url"], "http://192.168.0.50:5000")
        if os.name == "posix":
            assert_mode(self, os.path.join(self.dir, "quicklinks.json"), 0o600)
        with mock.patch.object(sentences, "open_url") as op:
            _, b = quick.match("open nas")
            quick.run(b, lambda *x: None)
            op.assert_called_once_with("http://192.168.0.50:5000")

    def test_add_router_phrase_from_the_brief(self):
        _, a = quick.match("add a quicklink for my router at 192.168.0.1")
        self.assertEqual((a["name"], a["url"]), ("my router", "192.168.0.1"))
        quick.run(a, lambda *x: None)
        self.assertEqual(sentences.book().links["router"]["url"], "http://192.168.0.1")

    def test_url_normalising(self):
        self.assertEqual(sentences.normalize_url("example.com/a"), "https://example.com/a")
        self.assertEqual(sentences.normalize_url("localhost:8080"), "http://localhost:8080")
        self.assertEqual(sentences.normalize_url("192 dot 168 dot 0 dot 1"), "http://192.168.0.1")
        self.assertEqual(sentences.normalize_url("pi.local"), "http://pi.local")

    def test_remove_asks_first_then_hides_default(self):
        _, a = quick.match("remove the imdb quicklink")
        quick.run(a, lambda *x: None)
        self.assertIn("imdb", sentences.book().links)
        _, y = quick.match("yes")
        quick.run(y, lambda *x: None)
        self.assertNotIn("imdb", sentences.book().links)
        self.assertIsNone(quick.match("imdb dune"))

    def test_list(self):
        said = []
        _, a = quick.match("list my quicklinks")
        quick.run(a, lambda k, v: said.append(v))
        self.assertTrue(any("router" in str(x) for x in said))


class Loading(Base):
    def test_markdown_file_and_reload_on_change(self):
        os.remove(os.path.join(self.dir, "sentences.yaml"))
        self.write("# Mine\n\n```yaml\nsentences:\n  - say: \"hello there\"\n    shell: echo hi\n```\n", "sentences.md")
        self.assertIsNotNone(sentences.find_sentence("hello there"))
        self.write("# Mine\n```yaml\nsentences:\n  - say: \"bye now\"\n    shell: echo\n```\n", "sentences.md")
        self.assertIsNone(sentences.find_sentence("hello there"))
        self.assertIsNotNone(sentences.find_sentence("bye now"))

    def test_garbage_file_never_breaks_quick(self):
        self.write("::: not [valid\n  - - -\n")
        self.assertEqual(quick.match("what time is it")[1]["do"], "say_time")
        self.assertTrue(sentences.book().errors)

    def test_mini_yaml_reads_the_sample(self):
        d = sentences.mini_yaml(YAML)
        self.assertEqual(d["lists"]["room"], ["kitchen", "bedroom", "lounge -> living room"])
        self.assertEqual(d["sentences"][1]["say"][1], "workout for {thing:number} minutes")
        self.assertEqual(d["sentences"][2]["rest"]["headers"], {"Authorization": "Bearer {env:PRINTER_TOKEN}"})
        self.assertEqual(d["sentences"][2]["rest"]["body"], {"note": "hi {who}"})
        self.assertIs(d["sentences"][3]["wait"], True)
        self.assertEqual(d["quicklinks"]["docs"]["alias"], ["the docs"])

    def test_mini_yaml_agrees_with_pyyaml_when_present(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML not installed")
        self.assertEqual(sentences.mini_yaml(YAML), yaml.safe_load(YAML))

    def test_cli_test_shows_match(self):
        import contextlib
        import io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            sentences.main(["test", "turn", "on", "the", "kitchen", "light"])
        out = json.loads(buf.getvalue())
        self.assertEqual((out["match"], out["kind"], out["slots"]), ("sentence", "shell", {"room": "kitchen"}))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            sentences.main(["test", "yt", "dune"])
        self.assertEqual(json.loads(buf.getvalue())["match"], "quicklink")


class Speed(Base):
    def test_match_is_milliseconds_even_with_hundreds_of_sentences(self):
        many = "sentences:\n" + "".join(f"  - say: \"do thing number{i} {{x}}\"\n    shell: echo {i}\n" for i in range(300))
        self.write(many + "  - say: \"last one wins\"\n    shell: echo\n")
        sentences.book()
        t = time.perf_counter()
        for _ in range(20):
            quick.match("last one wins")
            quick.match("yt something")
        per = (time.perf_counter() - t) / 40
        self.assertLess(per, 0.02, f"{per * 1000:.1f} ms per match")


if __name__ == "__main__":
    unittest.main()
