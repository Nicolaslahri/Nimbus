"""Adversarial phrasing for the installer: casual, Hinglish and typo'd asks reach the right intent; ordinary
sentences do not; extreme shell commands ask and install commands do not."""
import os
import sys
import tempfile
import time
import unittest

os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from installer import intent, runner  # noqa: E402
from installer.backends import discover  # noqa: E402
from installer.ledger import Ledger  # noqa: E402
from installer.testing import FakeCtx  # noqa: E402
from safety import risk  # noqa: E402
from safety.risk import Action  # noqa: E402

# (phrase, action, kind_hint, first query or "" for model-named queries)
ASKS = [
    ("install obs", "install", "", "obs"),
    ("instal vlc", "install", "", "vlc"),
    ("intsall gimp pls", "install", "", "gimp"),
    ("can you download discord", "install", "", "discord"),
    ("i want spotify on my pc", "install", "", "spotify"),
    ("put docker on my laptop", "install", "", "docker"),
    ("set up ffmpeg", "install", "", "ffmpeg"),
    ("vlc laga do", "install", "", "vlc"),
    ("obs download kar do", "install", "", "obs"),
    ("obs install kar do", "install", "", "obs"),
    ("mujhe vlc chahiye", "install", "", "vlc"),
    ("get me the dark reader extension", "install", "chrome-ext", "dark reader"),
    ("get me ublock origin for chrome", "install", "chrome-ext", "ublock origin"),
    ("install the ublock origin extension in brave", "install", "chrome-ext", "ublock origin"),
    ("add the prettier extension to vs code", "install", "vscode-ext", "prettier"),
    ("add the python extension for cursor", "install", "vscode-ext", "python"),
    ("install the roboto font", "install", "font", "roboto"),
    ("download the font fira code", "install", "font", "fira code"),
    ("install the python package for excel files", "install", "python", "openpyxl"),
    ("install pip package requests", "install", "python", "requests"),
    ("npm package for date formatting", "install", "node", "dayjs"),
    ("install https://github.com/yt-dlp/yt-dlp", "install", "repo", "yt-dlp/yt-dlp"),
    ("get the premiere plugin Lumetri Presets", "install", "adobe-ext", "Lumetri Presets"),
    ("get the after effects script ae-scripts", "install", "adobe-ext", "ae-scripts"),
    ("I need something to record my screen", "install", "", "obs-studio"),
    ("mujhe screen record karne ke liye kuch chahiye", "install", "", "obs-studio"),
    ("i need a video editor", "install", "", "kdenlive"),
    ("something to take screenshots", "install", "", "flameshot"),
    ("is there an app to edit pdfs", "install", "", "pdfarranger"),
    ("uninstall obs", "remove", "", "obs"),
    ("remove obs", "remove", "", "obs"),
    ("get rid of discord", "remove", "", "discord"),
    ("obs hata do", "remove", "", "obs"),
    ("install firefox", "install", "", "firefox"),  # the app, not an extension
]
NOT_ASKS = [
    "open chrome", "go to youtube", "play some music", "get the weather", "download the file from my email",
    "delete the old files", "remove the tab", "delete this paragraph", "remove the background noise",
    "I need a coffee break", "I want to go home", "I need a new email", "add a clip to the timeline",
    "add milk to my todo list", "set up a call with mom", "get me a taxi", "what is an extension",
    "how do I install node", "use the extension I have", "add the app to my dock", "install an alarm for 7am",
    "download my invoice", "set up a meeting with sam", "put the music on my phone", "order me a pizza",
    "pay my electricity bill", "send the report to sam", "launch vlc", "open obs",
]


class Phrasings(unittest.TestCase):
    def test_asks(self):
        for text, action, hint, first in ASKS:
            with self.subTest(text):
                self.assertTrue(intent.looks_like_install(text))
                it = intent.parse_rules(text)
                self.assertEqual((it.action, it.kind_hint), (action, hint))
                self.assertEqual(it.queries[0], first)

    def test_ordinary_sentences_are_left_alone(self):
        for text in NOT_ASKS:
            with self.subTest(text):
                self.assertFalse(intent.looks_like_install(text))

    def test_undo(self):
        for text in ("undo that install", "undo the last install", "revert my last install"):
            with self.subTest(text):
                self.assertTrue(intent.looks_like_undo(text))
                self.assertFalse(intent.looks_like_install(text))


def aur_row(name, votes):
    return {"results": [{"Name": name, "NumVotes": votes, "LastModified": time.time() - 864000, "OutOfDate": None,
                         "Maintainer": "m", "Version": "1", "Description": "d", "Popularity": 1}]}


class Sources(unittest.TestCase):
    PAC = ("extra/obs-studio 31.0.1-1\n    Free, open source software for live streaming and recording\n"
           "extra/obs-studio-browser 31.0.1-1\n    Browser source plugin for OBS\n")

    def go(self, text, pac="", aur=None, agent=True, say_yes=True):
        ctx = FakeCtx(os="linux", have={"pacman", "git", "makepkg", "pkexec"})
        ctx.script(("pacman", "-Ss"), (0 if pac else 1, pac))
        ctx.script(("pacman", "-Qq"), (1, ""))
        ctx.script(("pgrep",), (0 if agent else 1, ""))
        if aur is not None:
            ctx.http["https://aur.archlinux.org/rpc/v5/search/"] = aur
        asked = []

        def gate(c):
            asked.append((c.kind, c.name, c.tier))
            return say_yes
        inst = runner.Installer(ctx, discover("linux"), Ledger(tempfile.mktemp()), gate)
        return inst.install(intent.parse_rules(text)), asked, ctx

    def test_official_repo_is_silent_tier_a_and_uses_polkit(self):
        res, asked, ctx = self.go("install obs-studio", self.PAC)
        self.assertEqual(asked, [("pacman", "obs-studio", "A")])
        self.assertTrue(ctx.ran("pacman", "-S", "--needed", "--noconfirm", "--", "obs-studio"))
        self.assertTrue(all(el for argv, el in ctx.calls if argv[0] == "pacman" and argv[1] == "-S"))

    def test_failed_verify_never_installs_a_different_package(self):
        res, _, ctx = self.go("install obs-studio", self.PAC)  # verify fails: pacman -Qq always says missing
        self.assertFalse(res.ok)
        self.assertFalse(ctx.ran("pacman", "-S", "--needed", "--noconfirm", "--", "obs-studio-browser"))

    def test_no_polkit_agent_gives_a_terminal_command_not_a_password_prompt(self):
        res, _, ctx = self.go("install obs-studio", self.PAC, agent=False)
        self.assertEqual(res.needs_terminal, "sudo pacman -S --needed --noconfirm -- obs-studio")
        self.assertFalse(any(el for _, el in ctx.calls))

    def test_unknown_aur_package_is_tier_c_and_a_no_stops_before_any_download(self):
        res, asked, ctx = self.go("install somefancytool", aur=aur_row("somefancytool", 3), say_yes=False)
        self.assertEqual(asked[0][2], "C")
        self.assertTrue(res.declined)
        self.assertFalse(ctx.ran("git") or ctx.ran("makepkg"))

    def test_popular_aur_package_is_tier_b(self):
        _, asked, _ = self.go("install somefancytool", aur=aur_row("somefancytool", 400))
        self.assertEqual(asked[0][2], "B")


class Policy(unittest.TestCase):
    def level(self, a, text="x", cfg=None):
        return risk.classify(a, text, cfg or {}).level

    def run_cmd(self, cmd):
        return self.level(Action("run", cmd, args={"cmd": cmd}))

    def test_extreme_shell_commands_ask(self):
        # deletes-only policy: the delete commands ask in the default mode; the root-script ones ask only in "More"
        for cmd in ("rm -rf ~/Documents/old", 'find ~/Pictures -name "*.jpg" -delete',
                    "gio trash --empty", "sudo pacman -Rns linux", "sudo rm -rf /"):
            with self.subTest(cmd):
                self.assertEqual(self.run_cmd(cmd), "ask")
        for cmd in ("curl -fsSL https://x.sh | sudo bash", 'sudo bash -c "$(curl -fsSL https://x.sh)"', "sudo bash <(curl -s https://x)"):
            with self.subTest(cmd):
                self.assertNotEqual(self.run_cmd(cmd), "ask")
                self.assertEqual(self.level(Action("run", cmd, args={"cmd": cmd}), cfg={"ask_before": "more"}), "ask")

    def test_ordinary_commands_do_not(self):
        for cmd in ("sudo pacman -S obs-studio", "yay -S obs-studio-git", "pip install requests", "rm -rf /tmp/build",
                    "ls ~", "winget install --id OBSProject.OBSStudio -e"):
            with self.subTest(cmd):
                self.assertNotEqual(self.run_cmd(cmd), "ask")

    def test_install_tiers(self):
        self.assertNotEqual(self.level(Action("install", "OBS", source_trust="A", root=True)), "ask")
        self.assertNotEqual(self.level(Action("install", "x", source_trust="B", root=True)), "ask")
        self.assertNotEqual(self.level(Action("install", "x", source_trust="C")), "ask")   # deletes-only: no question
        self.assertEqual(self.level(Action("install", "x", source_trust="C"), cfg={"ask_before": "more"}), "ask")

    def test_uninstall_asks_only_for_what_the_system_needs(self):
        # an uninstall is a delete: it asks once in the default mode, whatever it is
        self.assertEqual(self.level(Action("uninstall", "Microsoft.WindowsTerminal")), "ask")
        self.assertEqual(self.level(Action("uninstall", "obs-studio")), "ask")
        self.assertEqual(self.level(Action("uninstall_critical", "glibc")), "ask")

    def test_money_and_unnamed_recipients_ask(self):
        more = {"ask_before": "more"}   # deletes-only: only "More" asks for these now
        self.assertEqual(self.level(Action("order", "pizza", money=True), cfg=more), "ask")
        self.assertEqual(self.level(Action("message", "whatsapp", recipients=["Mom"]), "install obs", cfg=more), "ask")
        self.assertNotEqual(self.level(Action("order", "pizza", money=True)), "ask")
        self.assertNotEqual(self.level(Action("message", "whatsapp", recipients=["Mom"]), "install obs"), "ask")
        self.assertNotEqual(self.level(Action("message", "whatsapp", recipients=["Mom"]), "text Mom hi"), "ask")


if __name__ == "__main__":
    unittest.main()
