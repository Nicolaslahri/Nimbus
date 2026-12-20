"""Live checks for the After Effects bridge (A01): run on the laptop that has After Effects open with the Nimbus panel.

Each check is fn(call) where call(fn_name, args=None, timeout=30) -> result. A detail string is a PASS, ("skip", reason)
is a SKIP, raising is a FAIL. The runner reports latency per check. Imports nothing from tools/ or the app.
"""
APP = "ae"

PREF_PATH = ("Edit > Settings > Scripting & Expressions > Allow Scripts to Write Files and Access Network "
             "(older versions: Edit > Preferences; Mac: After Effects > Settings)")


def check_ping(call):
    r = call("aePing", timeout=10)
    if not isinstance(r, dict) or not r.get("ae"):
        raise AssertionError(f"aePing answered {r!r}")
    return f"After Effects {r.get('version')}, project {r.get('project') or '(unsaved)'}"


def check_probe(call):
    r = call("aeSetupProbe", timeout=60)
    for key in ("version", "scriptingFileNetwork", "expressionEngine", "aerender", "language", "caps", "templates"):
        if key not in r:
            raise AssertionError(f"aeSetupProbe has no {key!r}")
    if not isinstance(r["version"], (int, float)) or r["version"] < 22:
        raise AssertionError(f"version {r['version']!r}: the panel needs After Effects 22 or newer")
    missing = r["templates"].get("missing") or []
    caps = ", ".join(k for k, v in sorted(r["caps"].items()) if v) or "none"
    return (f"v{r['version']} {r.get('build','').strip()}, engine {r['expressionEngine'] or '?'}, lang {r['language']}, "
            f"aerender {'found' if r['aerender'] else 'MISSING'}, templates missing: {', '.join(missing) or 'none'}; caps: {caps}")


def check_scripting_write(call):
    r = call("aeSetupProbe", timeout=60)
    if not r.get("scriptingFileNetworkKnown", True):
        return ("skip", "the preference could not be read (section/key differ on this version): VERIFY ON LAPTOP, then check "
                + PREF_PATH + " by hand")
    if not r.get("scriptingFileNetwork"):
        raise AssertionError("scripts may not write files: turn on " + PREF_PATH)
    return f"on (section {r.get('scriptingFileNetworkSection')})"


def check_unknown_command(call):
    try:
        call("aeNoSuchCommand", timeout=10)
    except Exception as e:  # noqa: BLE001
        if "Unsupported" in str(e):
            return "refused: " + str(e)[:80]
        raise AssertionError(f"wrong error: {e}")
    raise AssertionError("an unknown command was accepted")


def check_non_ae_name(call):
    try:
        call("alert", {"x": 1}, timeout=10)
    except Exception as e:  # noqa: BLE001
        if "Unsupported" in str(e):
            return "only ae*/nimbus* functions run"
        raise AssertionError(f"wrong error: {e}")
    raise AssertionError("a function outside ae*/nimbus* ran")


def check_batch(call):
    steps = [{"fn": "aePing", "args": {}}, {"fn": "aePing", "args": {}}, {"fn": "aeNoSuchCommand", "args": {}},
             {"fn": "aePing", "args": {}}]
    r = call("aeBatch", {"stepsJson": steps, "stopOnError": True}, timeout=30)
    if r["done"] != 3 or r["results"][2]["ok"] or not r["results"][0]["ok"]:
        raise AssertionError(f"batch did not stop at the error: {r!r}")
    r = call("aeBatch", {"stepsJson": steps, "stopOnError": False, "groupLabel": "Nimbus smoke batch"}, timeout=30)
    if r["done"] != 4 or not r["results"][3]["ok"]:
        raise AssertionError(f"batch with stopOnError false stopped early: {r!r}")
    return "stops at the first error, continues when asked, accepts a group label"


def check_project_copy(call):
    r = call("aeProjectCopy", {"label": "smoke"}, timeout=60)
    if not r.get("path") or not r["path"].lower().endswith(".aep") or "Nimbus Backups" not in r["path"]:
        raise AssertionError(f"unexpected copy path {r.get('path')!r}")
    return f"{r['path']} ({r.get('bytes')} bytes); delete it by hand when done"


CHECKS = [
    ("ping and version", check_ping, {"mutates": False, "needs": []}),
    ("setup probe: version, preference, engine, aerender, templates, capabilities", check_probe, {"mutates": False, "needs": []}),
    ("scripting-write preference is on", check_scripting_write, {"mutates": False, "needs": []}),
    ("an unknown command is refused", check_unknown_command, {"mutates": False, "needs": []}),
    ("a function outside ae*/nimbus* is refused", check_non_ae_name, {"mutates": False, "needs": []}),
    ("batch: stop on error, continue, grouped", check_batch, {"mutates": False, "needs": []}),
    ("project copy in Nimbus Backups", check_project_copy, {"mutates": True, "needs": ["open_project"]}),
]
