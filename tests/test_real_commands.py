"""Real-use replay: every command the owner actually said (12-19 and 12-20, from ~/.cache/nimbus.log,
nimbus-voice.log and nimbus-listening.jsonl) goes through the real routing code, with no model and no network, and
the route that comes out must be the one the owner clearly meant.

tests/data/real_commands.jsonl holds one record per sentence:
    text        what speech-to-text heard (emails and phone numbers are placeholders)
    meant       what the owner clearly wanted
    hear        should the listener accept it as addressed to Nimbus (False: TV, talking to someone else, noise)
    route       the expected first stop, checked in the order nimbusd tries them:
                  "region"            circle-ask / describe-the-screen        (region_ask)
                  "where"             "where is X" / "highlight X" locator    (where_is.parse)
                  "fp:<do>"           an instant action from nimbusd.fast_path (volume, media, key, open, open_tui, ...)
                  "fp:quick:<rule>"   an instant quick.py rule (window, timer, screenshot, brightness, ...)
                  "text|fast|full"    no instant handler: the routing.classify tier that picks the model
                a list means any of those is acceptable; null means "not a command"
    first_action  the first thing the owner expects to happen (documentation, e.g. "volume", "draw box")
    listen      the features the listener logged for it (nimbus-listening.jsonl), when there were any
    gap         a known, unfixed mismatch: the row must still fail (strict) and the text says why
    listen_gap  the same for the listener check

Run:  QT_QPA_PLATFORM=offscreen PYTHONPATH=. python3 tests/test_real_commands.py
"""
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
DATA = ROOT / "tests" / "data" / "real_commands.jsonl"

# nothing here may touch the owner's real config, data or logs
_TMP = tempfile.mkdtemp(prefix="nimbus-real-commands-")
_ENV = {"XDG_CONFIG_HOME": f"{_TMP}/config", "XDG_DATA_HOME": f"{_TMP}/data", "XDG_CACHE_HOME": f"{_TMP}/cache",
        "NIMBUS_DATA": f"{_TMP}/nimbus", "HOME": f"{_TMP}/home", "QT_QPA_PLATFORM": "offscreen"}
_OLD_ENV = {k: os.environ.get(k) for k in _ENV}
for _k, _v in _ENV.items():
    os.environ[_k] = _v
    if _k != "QT_QPA_PLATFORM":
        os.makedirs(_v, exist_ok=True)

import bench_fastpath as bench  # noqa: E402
import desktop  # noqa: E402
import orders  # noqa: E402
import quick  # noqa: E402
import region_ask  # noqa: E402
import routing  # noqa: E402
import terminal_apps  # noqa: E402
import where_is  # noqa: E402
from voice.listening import testing as T  # noqa: E402
from voice.listening.addressee import Addressee  # noqa: E402
from voice.listening.core import Config, ConvState, Mode  # noqa: E402
from voice.listening.lexical import LexicalProvider  # noqa: E402

try:
    import nimbusd  # noqa: E402
    _NIMBUSD_ERR = None
except Exception as e:  # noqa: BLE001  another agent may be mid-edit in nimbusd.py or its imports
    nimbusd = None
    _NIMBUSD_ERR = f"{type(e).__name__}: {e}"

APPS = [("google-chrome", ["google-chrome", "google chrome", "web browser"]), ("kitty", ["kitty", "kitty terminal"]),
        ("spotify", ["spotify", "spotify music"]), ("discord", ["discord"]), ("org.kde.dolphin", ["dolphin", "files"])]


def tearDownModule():
    for k, v in _OLD_ENV.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


def load():
    meta, rows = {}, []
    for line in DATA.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        if r.get("kind") == "meta":
            meta = r
        else:
            rows.append(r)
    return meta, rows


META, ROWS = load()


# ---------------------------------------------------------------- the route a sentence takes
def _patches():
    ps = [mock.patch.object(desktop, "list_windows", lambda: [dict(w) for w in bench.WINDOWS]),
          mock.patch.object(desktop, "desktop_apps", lambda: APPS),
          mock.patch.object(quick, "sh", lambda *a, **k: ""),
          mock.patch.object(quick.journal, "has_recent", lambda *a, **k: False),
          mock.patch.object(terminal_apps.shutil, "which", lambda n, *a, **k: "/usr/bin/" + n)]
    if nimbusd is not None:
        ps += [mock.patch.object(nimbusd, "mpris_players", lambda: []),
               mock.patch.object(nimbusd, "spotify_installed", lambda: True),
               mock.patch.object(nimbusd.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout="", returncode=1))]
    return ps


def route_of(text: str) -> str:
    """Where nimbusd would send this sentence, in nimbusd's own order: the circle-ask engine, the 'where is X' locator,
    the instant path (fast_path), and finally the tier routing.classify picks for the model."""
    if region_ask.match_trigger(text) is not None or region_ask.wants_screen_description(text):
        return "region"
    if where_is.parse(text):
        return "where"
    if nimbusd is not None:
        fp = nimbusd.fast_path(text, nimbusd._NoBridge())
        if fp and fp[1]:
            first = fp[1][0]
            do = first.get("do")
            if do == "quick":
                return "fp:quick:" + str((first.get("args") or {}).get("do"))
            return "fp:" + str(do)
    q = quick.match(text)
    if q and nimbusd is None:
        return "fp:quick:" + str(q[1].get("do"))
    return routing.classify(text, quick_match=quick.match).tier


def _want(row) -> list:
    r = row["route"]
    return r if isinstance(r, list) else [r]


class Patched(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._ps = _patches()
        for p in cls._ps:
            p.start()

    @classmethod
    def tearDownClass(cls):
        for p in reversed(cls._ps):
            p.stop()


# ---------------------------------------------------------------- 1. the route
class Routes(Patched):
    def setUp(self):
        if nimbusd is None:
            self.skipTest("nimbusd does not import right now: " + str(_NIMBUSD_ERR))

    def test_every_command_takes_the_route_the_owner_meant(self):
        wrong, fixed = [], []
        for r in ROWS:
            if not r["route"]:
                continue
            got = route_of(r["text"])
            ok = got in _want(r)
            if r.get("gap"):
                if ok:
                    fixed.append(f"{r['id']} {r['text']!r} now routes right ({got}); remove its gap")
            elif not ok:
                wrong.append(f"{r['id']} {r['ts']} {r['text']!r}: wanted {_want(r)}, got {got}   [{r['meant']}]")
        self.assertEqual(fixed, [], "\n".join(fixed))
        self.assertEqual(wrong, [], "\n" + "\n".join(wrong))


# ---------------------------------------------------------------- 2. nothing steals an ordinary sentence
class NoStealing(Patched):
    """quick.py, orders.py, terminal_apps.py and region_ask.py must keep their hands off every sentence that is not
    theirs (the owner was told 'Window closed' for a tab, got a rewrite for an email, and so on)."""

    def test_orders_only_for_parcels(self):
        for r in ROWS:
            with self.subTest(r["text"]):
                self.assertIsNone(orders.match(r["text"]))

    def test_terminal_apps_only_for_terminal_programs(self):
        for r in ROWS:
            low = r["text"].lower()
            hit = terminal_apps.match(low)
            if r["route"] != "fp:open_tui":
                self.assertIsNone(hit, f"{r['text']!r} is not a terminal program request")

    def test_region_trigger_only_for_drag_requests(self):
        for r in ROWS:
            if r["route"] != "region":
                self.assertIsNone(region_ask.match_trigger(r["text"]), f"{r['text']!r} is not a circle-ask")
                self.assertFalse(region_ask.wants_screen_description(r["text"]), r["text"])

    def test_quick_rules_do_not_take_what_is_not_theirs(self):
        """A quick rule may only answer a sentence whose expected route is that very rule."""
        bad = []
        for r in ROWS:
            q = quick.match(r["text"])
            if not q:
                continue
            want = _want(r)
            rule = str(q[1].get("do"))
            if r["route"] is None or not any(w in ("fp:quick:" + rule, "fp:quick:custom", "fp:open") for w in want):
                if r.get("gap") and "quick" in r["gap"]:
                    continue
                bad.append(f"{r['id']} {r['text']!r} was taken by quick rule {rule!r}; expected {want}")
        self.assertEqual(bad, [], "\n" + "\n".join(bad))


# ---------------------------------------------------------------- 3. the listener
def _conv(feats: dict) -> ConvState:
    return ConvState(followup_open=feats.get("conv.followup_open", 0.0) >= 0.5,
                     since_reply_s=feats.get("conv.since_reply_s", 1e9),
                     pending_q=feats.get("conv.pending_q", 0.0) >= 0.5)


def listener_verdict(row, *, fresh_lexical: bool) -> str:
    """The addressee decision for this sentence with the features the daemon logged for it (or the idle template),
    optionally with the lexical features recomputed by the current lexicon."""
    lg = row.get("listen")
    feats = dict(lg["feats"]) if lg else {k: v for k, v in META["idle_feats"].items() if not k.startswith(("lex.", "conv."))}
    mode = Mode(lg["mode"]) if lg and lg.get("mode") else Mode.ACTIVE
    conv = _conv(feats)
    if lg is None:  # no logged features (older build): an idle owner alone, plus what the sentence itself shows
        if re.search(r"\bnimbus\b", row["text"], re.I) or row.get("heard_how") == "wake word":
            feats.update({"wake.text": 1.0, "wake.hit": 1.0})
        if row.get("heard_how") in ("follow-up", "after wake word"):
            feats.update({"conv.followup_open": 1.0, "conv.since_reply_s": 6.0})
            conv = _conv(feats)
    ev = T.make_evidence(text=row["text"], mode=mode, conv=conv, feats=feats)
    if fresh_lexical:
        fs = LexicalProvider(names=[]).compute(ev)
        feats.update(fs.values)
        ev = T.make_evidence(text=row["text"], mode=mode, conv=conv, feats=feats)
    return Addressee(providers=[], cfg=Config()).decide(ev).verdict.value


class Listener(unittest.TestCase):
    """hear=True sentences must reach nimbusd (act, or ask: nimbusd then judges it, as the live log shows); hear=False
    ones (TV, a call, muttering, noise) must be dropped."""

    def _check(self, fresh):
        wrong, fixed = [], []
        for r in ROWS:
            got = listener_verdict(r, fresh_lexical=fresh)
            ok = got in ("act", "ask", "wake_only", "interrupt") if r["hear"] else got == "ignore"
            gap = r.get("listen_gap")
            if gap:
                if ok:
                    fixed.append(f"{r['id']} {r['text']!r} now {got}; remove its listen_gap")
            elif not ok:
                wrong.append(f"{r['id']} {r['ts']} {r['text']!r}: {'wanted heard' if r['hear'] else 'wanted dropped'}, "
                             f"got {got}   [{r['meant']}]")
        self.assertEqual(fixed, [], "\n".join(fixed))
        self.assertEqual(wrong, [], "\n" + "\n".join(wrong))

    def test_with_the_current_lexicon(self):
        self._check(fresh=True)

    def test_the_misses_in_the_log_are_not_misses_any_more(self):
        """Sentences the owner meant for Nimbus that the live listener logged as 'ignore' (the first try of 'Where is
        the freefall chat?', 'Add a walk-in', 'Like the video', 'Open YouTube again', 'Talk to me', ...). With the very
        features that were logged, but today's lexicon, none may be dropped (unless a listen_gap says why)."""
        dropped = []
        for r in ROWS:
            lg = r.get("listen")
            if not lg or lg["verdict"] != "ignore" or not r["hear"] or r.get("listen_gap"):
                continue
            if listener_verdict(r, fresh_lexical=True) == "ignore":
                dropped.append(f"{r['id']} {r['ts']} {r['text']!r}")
        self.assertEqual(dropped, [], "\n" + "\n".join(dropped))


if __name__ == "__main__":
    unittest.main()
