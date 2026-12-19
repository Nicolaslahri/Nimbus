# Speed benchmarks

Two benchmarks guard the instant commands. Speed is the top priority: a command that needs no reasoning must finish in
under 50 ms, and a task that needs the model must show something within 1 s.

## Offline (CI, no bar, no network)

    python3 -m unittest tests.test_speed_live_bench     # pass/fail
    python3 tests/bench_speed_live.py                   # the per-phrase table
    python3 tests/bench_speed_live.py --only volume --runs 40 --json out.json

The same phrases go through `Task.go` with everything below the daemon mocked (subprocess, network, app list, screenshot,
the model). It checks what must not happen: a model call, a screenshot, a "Clear drawing" step, a second `wpctl`
command, a weather network call, an empty `Draw “”` label. The model tier uses a scripted brain with 300 ms latency to
check that feedback arrives before the model returns and that a streamed first sentence is said before the call ends.

- Budgets live in `tests/fixtures/speed_live_budgets.json`; a phrase fails above 2x its budget (default 25 ms, so 50 ms).
- Each case lists the fix it needs (`needs=("volume_get",)`). A case whose fix is not in the tree is reported as `SKIP`,
  not failed, and starts guarding as soon as the fix lands (a module counts only once `nimbusd.py` imports it).
- Add a phrase: append a `Case(...)` to `INSTANT` in `tests/bench_speed_live.py`.

## Live (your running bar)

    python3 tools/bench_live.py                          # safe phrases from tools/bench_phrases.tsv
    python3 tools/bench_live.py --all                    # also go back, close tab, mute, timers, open site
    python3 tools/bench_live.py --only volume --repeat 3
    python3 tools/bench_live.py --json before.json       # ... change code, restart ...
    python3 tools/bench_live.py --json after.json --compare before.json

Run it from the live checkout, or point `--shell` at the shell folder the bar was started with. It sends each phrase with
`qs -p <shell> ipc call nimbus ask`, tails `~/.cache/nimbus.log` and stamps lines as they arrive (the log's own clock
is 1 s). It never starts or stops the daemon, and it restores the volume and mute state afterwards. Exit code 1 when an
instant phrase is over budget or used the model; model-tier phrases are only marked `SLOW`. `tools/bench_phrases.tsv`
is `phrase<TAB>tier<TAB>budget_ms<TAB>flags` (`risky`, `volume`).

## Logs in tests

`NIMBUS_LOG` overrides the log path. Tests and benchmarks never write `~/.cache/nimbus.log`: `tests/conftest.py` (pytest)
and `tests/bench_speed_live.py` point it at a temp file, and `log_line` also writes nothing when the log is the real one
and `NIMBUS_TEST=1` is set or `unittest` / `pytest` is loaded.
