"""The instant-command path must answer exactly as before for every phrase of the corpus.

tests/fixtures/fastpath_golden.json holds the answers recorded from the code before the latency work
(regenerate on purpose with: NIMBUS_UPDATE_GOLDEN=1 python3 tests/test_fastpath_golden.py).
"""
import json
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
GOLDEN = ROOT / "tests" / "fixtures" / "fastpath_golden.json"

import bench_fastpath as bench  # noqa: E402
import desktop  # noqa: E402
import nimbusd  # noqa: E402
import quick  # noqa: E402

APPS = [("google-chrome", ["google-chrome", "google chrome", "web browser"]), ("kitty", ["kitty", "kitty terminal"]),
        ("org.kde.dolphin", ["dolphin", "files"]), ("steam", ["steam"]), ("org.gnome.Calculator", ["calculator"]),
        ("spotify", ["spotify", "spotify music"]), ("discord", ["discord"]), ("com.mattjakeman.ExtensionManager", ["extensions"])]


def _stable(o):
    """Reminders carry the clock (trigger.at): the golden file keeps their shape, not the time of the recording."""
    if isinstance(o, dict):
        return {k: (0 if k == "at" and isinstance(o.get("type"), str) and o.get("type") == "time" else _stable(v)) for k, v in o.items()}
    if isinstance(o, list):
        return [_stable(v) for v in o]
    return o


def record() -> dict:
    calls = bench.Calls()
    patches = [mock.patch.object(desktop, "list_windows", lambda: [dict(w) for w in bench.WINDOWS]),
               mock.patch.object(nimbusd, "mpris_players", lambda: []),
               mock.patch.object(nimbusd, "spotify_installed", lambda: True),
               mock.patch.object(desktop, "desktop_apps", lambda: APPS),
               mock.patch.object(quick, "mail_ready", lambda: True),  # the corpus assumes a mail account; none means the browser path
               mock.patch.object(quick, "sh", lambda *a, **k: ""),
               mock.patch.object(quick.journal, "has_recent", lambda *a, **k: False),  # "undo that" depends on the real change journal
               mock.patch.object(nimbusd.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout="", returncode=1))]
    for p in patches:
        p.start()
    try:
        out = {}
        for t in bench.corpus():
            row = {}
            for key, bridge in (("up", SimpleNamespace(up=True)), ("down", nimbusd._NoBridge())):
                try:
                    row["fast_" + key] = nimbusd.fast_path(t, bridge)
                except Exception as e:  # noqa: BLE001
                    row["fast_" + key] = "ERR " + type(e).__name__
            row["quick"] = quick.match(t)
            row["command"] = nimbusd.looks_like_command(t, SimpleNamespace(up=True))
            out[t] = _stable(json.loads(json.dumps(row, default=str)))
        return out
    finally:
        for p in reversed(patches):
            p.stop()


class Golden(unittest.TestCase):
    def test_same_answers_as_before(self):
        want = json.loads(GOLDEN.read_text(encoding="utf-8"))
        got = record()
        self.assertEqual(want.keys(), got.keys())
        bad = [t for t in want if want[t] != got[t]]
        self.assertEqual(bad, [], "\n".join(f"{t!r}\n  want {want[t]}\n  got  {got[t]}" for t in bad[:5]))

    def test_p95_under_5ms_of_our_own_work(self):
        res = bench.main()
        for name in ("fast_path(bridge up)", "fast_path(no bridge)", "looks_like_command"):
            self.assertLess(res[name]["p95"], 5.0, name)
        self.assertLess(res["fast_path COLD cache"]["p95"], 25.0)  # even with every regex uncompiled (a loaded CI box)

    def test_corpus_has_300_phrases(self):
        self.assertEqual(len(bench.corpus()), 300)


if __name__ == "__main__":
    if os.environ.get("NIMBUS_UPDATE_GOLDEN"):
        GOLDEN.write_text(json.dumps(record(), indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
        print("wrote", GOLDEN)
    else:
        unittest.main()
