# Recorded After Effects responses

Files here are written by `python tools\ae_smoke.py` on the Windows laptop with After Effects open. Each `<check>.json` holds the
bridge calls one smoke check made, with the real answers After Effects gave. `tests/test_ae_contract_replay.py` replays them through
the Python parsers (`ae/state.py`, `ae/setup.py` and the shared envelope shapes), so a change in what After Effects really returns
fails CI. The folder is empty until the first laptop run; the replay test skips while it is.

## Running it and sending results back

1. Open After Effects (a project, saved or not) and make sure the Nimbus panel is loaded (Window > Extensions > Nimbus for After Effects).
2. In the Nimbus folder: `python tools\ae_smoke.py` (add `--render` for the aerender checks, `--read-only` to touch nothing).
3. It prints a table and writes `ae-smoke-<date>.json` in the current folder, plus the files in this folder.
4. Send back `ae-smoke-<date>.json` and every file in `tests/fixtures/real/ae/` (zip the folder). Names and paths are scrubbed: the
   Windows user name, `C:\Users\<you>` folders, token-looking strings, your project's name and any comp that is not "Nimbus Smoke...".
5. If a row says SKIP with a menu path (scripting preference off), turn that on in After Effects and run again.

## File format

```json
{
  "app": "ae", "check": "core-batch stop-on-error", "recorded": "2026-12-21", "runner": 1,
  "host": {"version": 26.0, "build": "...", "os": "Windows ..."},
  "callsTotal": 3,
  "calls": [
    {"fn": "aeBatch", "args": {"steps": [], "stopOnError": true}, "tag": null, "ms": 41.3, "ok": true,
     "response": {"results": [{"ok": true, "data": {}}], "done": 1, "total": 1}},
    {"fn": "aeNoSuchCommand", "args": {}, "ms": 9.8, "ok": false, "error": "AEError: Unsupported After Effects command: aeNoSuchCommand"}
  ]
}
```

* `fn` / `args` are exactly what the check passed to `call(fn, args)`; `response` is the unwrapped data `aftereffects.call` returned.
* `ms` is the bridge call's own time (the scratch guard's extra question is not in it). `tag` groups latency samples (`light@100`).
* Only the first 24 calls of a check are stored (`callsTotal` says how many ran); a response over 60000 characters is replaced by
  `{"_truncated": true, "bytes": N, "head": "..."}`.
* `_runner.json` holds the runner's own calls (ping, aeSetupProbe, building the scratch comp).

## For check authors (tools/smoke_checks/ae_*.py)

`APP = "ae"`, `CHECKS = [(name, fn, meta)]`, `fn(call) -> detail | ("skip", reason) | raise`. `meta` keys: `mutates` (edits; only runs
while the scratch comp is active, calls are refused otherwise), `needs` (`open_project`, `scratch`, `scripting_write` = skip with the
menu path when the scripting preference is off, `saved_project`, `render` = only with `--render`). Comps a check creates itself must be
named starting with "Nimbus Smoke" or the guard refuses calls while they are active. `call.last_ms` and `call.tag(label)` exist for
timing checks. The runner loads the files by path; they import nothing from `tools/`.
