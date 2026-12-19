# Real-app recordings

`tests/fixtures/real/<app>/<check>.json` files are written by `python tools/editing_smoke.py` when it runs against a live Premiere
Pro (folder `premiere/`) or After Effects (`ae/`) on the Windows laptop. They are the real responses of the host functions, so
`tests/test_editing_contract_replay.py` can replay them through the Python skills' parsers as ordinary CI tests. The folders are
empty until the first laptop run comes back (`premiere/.gitkeep` keeps the folder in git).

## File format

One file per check, named after the check file and the check (`<feature>-<check name>`, lower case, dashes):

```json
{
  "app": "premiere",
  "check": "core-timeline read shape",
  "recorded": "2026-12-21",
  "runner": 1,
  "host": {"version": "26.0", "build": "..."},
  "callsTotal": 3,
  "calls": [
    {"fn": "nimbusTimeline", "args": {}, "tag": null, "ms": 41.2, "ok": true, "response": {"name": "Nimbus Smoke", "fps": 23.976}},
    {"fn": "deleteSequenceMarker", "args": {"markerIndex": 0}, "ms": 12.0, "ok": false, "error": "PremiereError: ..."}
  ]
}
```

- `fn` and `args` are exactly what was passed to `premiere.call(fn, args)`; `response` is what it returned (the host's `data`).
- A failed call has `error` instead of `response`. `tag` is the latency group (for example `clips=100`).
- Only the first 24 calls of a check are stored (`callsTotal` says how many ran); a response over 60000 characters is replaced by
  `{"_truncated": true, "bytes": N, "head": "..."}` and is ignored by the replay.
- `_runner.json` holds the runner's own calls (scratch sequence build and cleanup through `executeScriptWithArgs`).

## Scrubbing

Before writing, every string has Windows and Unix user folders rewritten to `USER` (`C:\Users\USER\...`, `/home/USER/...`),
any other occurrence of the account name replaced by `USER`, 40+ character hex strings (tokens) replaced by `<hex>`, and keys
named token, secret or password blanked. Look through a file before committing it anyway.

## Using them

- Send `editing-smoke-<date>.json` (the report) and the changed files in `tests/fixtures/real/` back from the laptop run.
- `PYTHONPATH=. python3 -m unittest tests.test_editing_contract_replay` replays them; it skips when no recordings exist.
- To make a skill's parser part of the replay, add `REPLAYERS["<hostFunction>"] = fn(row)` in that test file (see the existing
  `nimbusTimeline` and `nimbusBatch` entries); anything without a replayer still gets the generic shape checks.
