"""Real-app smoke checks, one file per feature area. Loaded by tools/editing_smoke.py (never imported as a package by Nimbus).

A check file defines:
    APP = "premiere"            # or "ae"
    CHECKS = [(name, fn, meta), ...]       # meta optional: {"mutates": bool, "needs": ["open_sequence", "scratch"]}
fn(call) -> detail string = PASS, ("skip", reason) = SKIP, raise = FAIL. Check files import nothing from tools/.

`call` is callable: call(fn_name, args=None, timeout=30) -> the host's result (raises on a bridge error). It also has:
    call.script(op, **payload) -> dict   runs the runner's own scratch helper script (ops: state, probe, qe, activate, fill)
    call.scratch                         {"sequence": name, "bin": name, "files": [...], "fps": {...}} or {} when none was built
    call.tag(label)                      groups the following calls in the latency table (call.tag(None) clears it)
Use getattr(call, "script", None) when a check should also run under a plain fake call.
"""
