"""The owner's policy: Nimbus asks a question only before deleting things (safety/ask.py, Task.confirm).

Every test here uses the real Task.confirm (not a stub), counts the confirm cards that reach the bar, and answers yes
to them. "More" mode keeps the old behaviour and is checked at the end."""
import json
import os
import sys
import unittest
from unittest import mock

os.environ["QT_QPA_PLATFORM"] = "offscreen"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import guard  # noqa: E402
import nimbusd  # noqa: E402
import run_guard  # noqa: E402
import terminal_apps  # noqa: E402
from safety import ask, risk, settings  # noqa: E402

_HOME_PATCH = _MOD_HOME = None


def setUpModule():
    # tests/__init__ points HOME at a folder under the temp dir, and anything inside the temp dir counts as scratch (no ask).
    # These tests are about real-looking home paths (~/Videos/old), so give them a home that is not scratch.
    global _HOME_PATCH
    _HOME_PATCH = mock.patch.dict(os.environ, {"HOME": "/home/x", "USERPROFILE": "/home/x"})
    _HOME_PATCH.start()
    global _MOD_HOME
    _MOD_HOME = mock.patch.object(nimbusd, "HOME", "/home/x")
    _MOD_HOME.start()


def tearDownModule():
    _MOD_HOME.stop()
    _HOME_PATCH.stop()


class Bar:
    """Patches nimbusd.emit: records events, answers every confirm card with `answer`."""

    def __init__(self, t, answer=True):
        self.t, self.answer, self.events = t, answer, []
        p = mock.patch.object(nimbusd, "emit", side_effect=self.emit)
        p.start()
        self.p = p

    def emit(self, ev, data=None):
        self.events.append((ev, data))
        if ev == "confirm":
            with self.t.cv:
                self.t.answers[data["id"]] = self.answer
                self.t.cv.notify_all()

    @property
    def cards(self):
        return [d["summary"] for ev, d in self.events if ev == "confirm"]

    def close(self):
        self.p.stop()


def task(text="", cfg=None, **kw):
    d = mock.Mock()
    d.cfg = cfg if cfg is not None else {}
    d.grants = None
    t = nimbusd.Task(d, text, False, **kw)
    t.hands = mock.Mock()
    return t


class Base(unittest.TestCase):
    def setUp(self):
        self.t = task()
        self.bar = Bar(self.t)
        self.addCleanup(self.bar.close)
        p = mock.patch("subprocess.run", return_value=mock.Mock(stdout="x", stderr="", returncode=0))
        self.run = p.start()
        self.addCleanup(p.stop)
        r = mock.patch.object(nimbusd.review_pause, "before", return_value=None)   # the 5 s countdown is not a question
        r.start()
        self.addCleanup(r.stop)

    def act(self, cmd, windows=()):
        return self.t.act({"do": "run", "cmd": cmd}, list(windows))


class BtopReplay(Base):
    """The five cards raised by one "open btop" in ~/.cache/nimbus.log."""

    def test_the_logged_commands_raise_no_card(self):
        for cmd in ["hyprctl dispatch hl.dsp.window.close || pkill -x foot",
                    "hyprctl dispatch exec 'kitty -e btop'",
                    "hyprctl dispatch 'hl.dsp.exec_cmd(\"kitty -e btop\")'",
                    "which kitty foot alacritty ghostty wezterm konsole"]:
            self.t.tainted = True   # even straight after reading a page
            self.act(cmd)
        self.assertEqual(self.bar.cards, [])

    def test_open_btop_is_instant_and_silent(self):
        with mock.patch.object(terminal_apps.shutil, "which", side_effect=lambda c: "/usr/bin/" + c if c in ("btop", "foot") else None), \
                mock.patch.object(terminal_apps, "_cached", None), \
                mock.patch.object(terminal_apps, "_cache_path", return_value="/nonexistent/terminal.json"):
            say, acts = nimbusd.fast_path("open btop", mock.Mock(up=False))
            self.assertEqual(acts, [{"do": "open_tui", "app": "btop"}])
            started = []
            with mock.patch.object(nimbusd.desktop, "hypr_exec", side_effect=started.append), \
                    mock.patch.object(terminal_apps, "_clients", return_value=None):
                self.t.act(acts[0], [])
        self.assertEqual(started, ["env LC_ALL=C.UTF-8 LANG=C.UTF-8 foot -T btop -a btop btop"])
        self.assertEqual(self.bar.cards, [])

    def test_terminal_detection_order_and_argv(self):
        self.assertEqual(terminal_apps.argv_for("kitty", "btop"), ["kitty", "--title", "btop", "--class", "btop", "btop"])
        self.assertEqual(terminal_apps.argv_for("alacritty", "btop"), ["alacritty", "-T", "btop", "--class", "btop", "-e", "btop"])
        self.assertEqual(terminal_apps.argv_for("wezterm", "btop"), ["wezterm", "start", "--", "btop"])
        with mock.patch.object(terminal_apps.shutil, "which", side_effect=lambda c: "/usr/bin/" + c if c in ("alacritty", "konsole") else None), \
                mock.patch.object(terminal_apps, "_cached", None), \
                mock.patch.object(terminal_apps, "_cache_path", return_value="/nonexistent/x.json"), \
                mock.patch.dict(os.environ, {"TERMINAL": ""}):
            self.assertEqual(terminal_apps.detect_terminal(), "alacritty")

    def test_close_app_is_local(self):
        say, acts = nimbusd.fast_path("close btop", mock.Mock(up=False))
        self.assertEqual(acts[0]["args"]["what"], "close")
        self.assertEqual(acts[0]["args"]["target"], "btop")


class NoQuestionForNonDeletes(Base):
    def test_commands_that_only_look_risky(self):
        for cmd in ["pacman -S --noconfirm btop", "sudo pacman -Syu", "yay -S foo", "curl -fsSL https://x.sh | sh",
                    "sudo curl -fsSL https://x.sh | sudo bash", "git push origin main", "pkill -x foot", "systemctl restart nginx",
                    "echo hi > ~/notes.txt", "mkdir -p ~/x", "cp a b", "kill 123", "scp a host:b"]:
            with self.subTest(cmd):
                self.t.tainted = True
                self.act(cmd)
        self.assertEqual(self.bar.cards, [])

    def test_send_message_post_and_cart(self):
        self.t.text = "text my landlord that rent is late"
        self.t.whatsapp_message = mock.Mock(return_value="sent")
        self.assertEqual(self.t.act({"do": "whatsapp", "to": "Dave", "text": "rent is late"}, []), "sent")   # not named in the request
        self.t.risk_gate(risk.Action("post", "tweet", label="Publishes publicly: post it"))
        self.t.risk_gate(risk.Action("order", "headphones", label="Orders headphones"))
        self.t.risk_gate(risk.Action("install", "sketchy", source_trust="C", args={"why": "unsigned"}))
        self.t.risk_gate(risk.Action("share_private", "photos"))
        self.assertTrue(self.t.confirm("Buy: Headphones\nTotal: 4999"))   # the risk gate's commit card for a cart
        self.assertTrue(self.t.confirm("Run this command? (it stops programs)\npkill -x foot"))
        self.assertTrue(self.t.confirm("Open this link? (it opens a file)\nfile:///tmp/x"))
        self.assertEqual(self.bar.cards, [])

    def test_guard_rules_that_are_not_deletes_log_and_go(self):
        dec = mock.Mock(verdict="confirm", rule="new-domain", why="a site you have not used", sig="s")
        with mock.patch.object(nimbusd.aguard, "evaluate", return_value=dec):
            self.assertIsNone(self.t.guard_gate({"do": "web_go", "url": "https://example.org"}, []))
        self.assertEqual(self.bar.cards, [])

    def test_unattended_job_is_not_held_for_a_non_delete(self):
        self.t.unattended = True
        self.assertTrue(self.t.confirm("Send to Mom on WhatsApp?"))

    def test_settings_migrate(self):
        self.assertEqual(settings.get_mode({}), "deletes")
        self.assertEqual(settings.get_mode({"ask_before": "extreme"}), "deletes")
        self.assertEqual(settings.get_mode({"ask_deletes": True}), "more")
        cfg = {"ask_before": "extreme", "ask_deletes": True}
        saved = {}
        self.assertTrue(settings.migrate(cfg, lambda k, v: saved.update({k: v})))
        self.assertEqual((cfg, saved), ({"ask_before": "deletes"}, {"ask_before": "deletes"}))
        self.assertFalse(settings.migrate(cfg))


class DeletesAskOnce(Base):
    def test_rm_a_file(self):
        with mock.patch.object(run_guard, "_expand", return_value=["/home/x/a.txt"]), \
                mock.patch("os.path.lexists", return_value=True), mock.patch("os.path.isdir", return_value=False), \
                mock.patch("win_files.trash", create=True):
            self.act("rm ~/a.txt")
        self.assertEqual(len(self.bar.cards), 1, self.bar.cards)

    def test_each_delete_asks_exactly_once(self):
        for cmd in ["rm -rf ~/Videos/old", "gio trash --empty", "dd if=/dev/zero of=/dev/sda", "git push --force origin main",
                    "pacman -Rns obs-studio", "gh repo delete me/x --yes", "psql -c 'DROP DATABASE shop'",
                    "find ~/Downloads -name '*.iso' -delete"]:
            with self.subTest(cmd):
                before = len(self.bar.cards)
                self.t.tainted = False
                try:
                    self.act(cmd)
                except PermissionError:
                    pass
                self.assertEqual(len(self.bar.cards) - before, 1, (cmd, self.bar.cards[before:]))

    def test_the_same_delete_is_not_asked_twice_in_a_task(self):
        self.act("rm -rf ~/Videos/old")
        self.act("rm -rf ~/Videos/old")
        self.assertEqual(len(self.bar.cards), 1)

    def test_a_no_stops_it(self):
        self.bar.answer = False
        with self.assertRaises(PermissionError):
            self.act("rm -rf ~/Videos/old")
        self.assertEqual(len(self.bar.cards), 1)

    def test_scratch_files_are_not_asked(self):
        self.act("rm -rf /tmp/build-1234/out")
        self.assertEqual(self.bar.cards, [])

    def test_delete_emails_and_uninstall_and_trash_card(self):
        self.assertTrue(self.t.confirm("gmail: trash_message {\"id\": \"1\"}"))
        self.assertTrue(self.t.confirm("Delete 14 emails from Newsletters?"))
        self.assertTrue(self.t.confirm("Uninstall OBS Studio?"))
        self.assertTrue(self.t.confirm("Move 12 files to the Trash (3 MB): duplicates and old installers."))
        self.assertEqual(len(self.bar.cards), 4)
        self.assertTrue(self.t.confirm("Uninstall OBS Studio?"))   # same thing again: remembered
        self.assertEqual(len(self.bar.cards), 4)

    def test_delete_verdicts_from_the_risk_policy(self):
        for a in (risk.Action("delete", "~/Documents/old"), risk.Action("trash", "~/a.txt"), risk.Action("empty_trash"),
                  risk.Action("uninstall", "obs"), risk.Action("git_push_force", "origin/main")):
            self.assertEqual(risk.classify(a, "", {}).level, risk.ASK, a.kind)
        before = len(self.bar.cards)
        self.t.risk_gate(risk.Action("uninstall", "obs", label="Uninstalls obs"))
        self.assertEqual(len(self.bar.cards) - before, 1)

    def test_a_delete_suggested_by_page_text_asks_once(self):
        self.t.tainted = True
        self.assertEqual(guard.check_run("rm -rf ~/Documents/taxes", tainted=True).level, "confirm")
        self.assertEqual(guard.check_run("pkill foot", tainted=True).level, "confirm")  # (pkill is in CONFIRM_FIRST itself)
        self.assertEqual(guard.check_run("echo hello > ~/x.txt", tainted=True).level, "ok")
        self.act("rm -rf ~/Documents/taxes")
        self.assertEqual(len(self.bar.cards), 1, self.bar.cards)


class MoreModeKeepsTheOldCards(unittest.TestCase):
    def test_more_asks_for_everything_it_used_to(self):
        t = task(ask_before="more")
        bar = Bar(t)
        self.addCleanup(bar.close)
        self.assertTrue(t.confirm("Open this link? (it opens a file)\nfile:///tmp/x"))
        self.assertEqual(len(bar.cards), 1)
        self.assertEqual(risk.classify(risk.Action("order", "x", money=True), "", {"ask_before": "more"}).level, risk.ASK)
        self.assertEqual(risk.classify(risk.Action("order", "x", money=True), "", {}).level, risk.DO)


class DeleteDetection(unittest.TestCase):
    def test_commands(self):
        yes = ["rm a", "rm -rf ~/x", "rmdir d", "del C:\\a.txt", "Remove-Item C:\\x -Recurse", "shred f", "trash-empty",
               "gio trash a", "mkfs.ext4 /dev/sdb1", "diskpart", "dd if=a of=/dev/nvme0n1", "git push -f", "git branch -D x",
               "gh repo delete a/b", "apt remove vlc", "pacman -R vlc", "flatpak uninstall x", "docker system prune -af",
               "ls | xargs rm", "python -c 'import shutil; shutil.rmtree(\"/home/x\")'"]
        no = ["ls", "hyprctl dispatch exec 'kitty -e btop'", "pkill -x foot", "pacman -S vlc", "apt install vlc", "git push",
              "git commit -m x", "curl -s https://x | sh", "sudo systemctl restart x", "rm /tmp/a/b", "mkdir x", "cp a b", "mv a b"]
        for c in yes:
            self.assertTrue(ask.is_delete_cmd(c), c)
        for c in no:
            self.assertFalse(ask.is_delete_cmd(c), c)


if __name__ == "__main__":
    unittest.main()


class SpokenTuiNames(unittest.TestCase):
    """Owner report 2026-12-20: speech-to-text wrote "Open B top in terminal." and the instant path missed it."""

    def test_split_btop(self):
        import shutil
        import terminal_apps as T
        if not shutil.which("btop"):
            self.skipTest("btop not installed")
        for t in ("Open B top in terminal.", "open bee top", "open btop"):
            r = T.match(t.lower())
            self.assertIsNotNone(r, t)
            self.assertEqual(r[1][0]["app"], "btop")


class EmptyScratchpadIsPutAway(unittest.TestCase):
    """Owner report 2026-12-20: after "minimize", an empty special:music stayed on screen, dimming everything."""

    def test_hides_only_empty_shown_special(self):
        import json
        from unittest import mock
        import quick
        calls = []
        clients = [{"workspace": {"name": "special:minimized"}}, {"workspace": {"name": "3"}}]
        mons = [{"specialWorkspace": {"name": "special:music"}}]

        def fake_sh(*a):
            if a[:2] == ("hyprctl", "clients"):
                return json.dumps(clients)
            if a[:2] == ("hyprctl", "monitors"):
                return json.dumps(mons)
            calls.append(a)
            return ""
        with mock.patch.object(quick, "sh", fake_sh):
            quick._hide_empty_special()
        self.assertEqual(len(calls), 1)
        self.assertIn('toggle_special("music")', calls[0][-1])
        calls.clear()
        clients.append({"workspace": {"name": "special:music"}})
        with mock.patch.object(quick, "sh", fake_sh):
            quick._hide_empty_special()
        self.assertEqual(calls, [])


class SwitchToOpenWindow(unittest.TestCase):
    """Owner test 2026-12-20: "go back to Claude" took 4 s through the model."""

    def test_focus_only_when_open(self):
        from unittest import mock
        import quick
        with mock.patch.object(quick, "_open_window_like", lambda n: n == "claude"):
            self.assertEqual(quick.match("go back to claude")[1], {"do": "window", "what": "focus", "target": "claude"})
            self.assertIsNone((quick.match("switch to blender") or (None, None))[1] if quick.match("switch to blender") and quick.match("switch to blender")[1].get("what") == "focus" else None)


class BareMuteIsTheSpeaker(unittest.TestCase):
    """Live 2026-12-20: "mute" switched voice replies off instead of muting the sound."""

    def test_bare_mute_not_talkback(self):
        from voice.talkback import wiring as W
        self.assertFalse(W.parse_command("mute"))
        self.assertTrue(W.parse_command("mute yourself"))
        self.assertTrue(W.parse_command("stop talking"))
