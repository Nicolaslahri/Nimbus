# Architecture

A map of Nimbus for people who want to change it. It names the files and functions that exist today, so you can
grep for any name below. For the user-facing story read the [README](../README.md); for the list of feature branches
read [BRANCHES.md](BRANCHES.md).

Nimbus is a voice and typed desktop assistant. The design rule that explains most of the code is **speed comes
first**: anything that needs no reasoning is answered without a model, and anything that does need a model starts
acting while the reply is still streaming in.

## The big picture

```mermaid
flowchart LR
    subgraph UI["Bar (UI process)"]
        SH["shell/shell.qml<br/>(Quickshell, Linux)"]
        WB["windows/bar.py + bar.qml<br/>(PySide6, Windows)"]
        ARC["shell/arc/*<br/>arc engine + scenes"]
        DRAW["shell/draw/*<br/>DrawOverlay"]
    end
    VOICE["voice/listen.py<br/>faster-whisper, always-on"]
    subgraph D["nimbusd.py (daemon)"]
        LOOP["Daemon.loop<br/>stdin JSON lines"]
        INT["Presence + Intent<br/>was it said to Nimbus?"]
        TASK["Task.go"]
        FP["fast_path<br/>instant_cmds + quick + more"]
        CL["Task.claude<br/>turn loop"]
        BR["Brain / ApiBrain /<br/>CliBrain / AcpBrain"]
        ACT["Task.act<br/>one handler per 'do'"]
        BRG["Bridge<br/>websocket 127.0.0.1"]
        RP["review_pause"]
        DH["drawing/host + engine"]
    end
    EXT["extension/<br/>Nimbus Hands"]
    HANDS["desktop.py<br/>Screen + Hands<br/>(winsys.py on Windows)"]
    PPRO["premiere.py + editing/*<br/>Premiere panel"]

    VOICE -- "heard / final / level" --> SH
    VOICE -- "heard / final / level" --> WB
    SH -- "cmd: run, stop, esc, heard..." --> LOOP
    WB -- "cmd lines" --> LOOP
    LOOP --> INT --> TASK
    LOOP --> TASK
    TASK --> FP
    FP -- "no match" --> CL
    FP -- "say + actions" --> ACT
    CL --> BR
    BR -- "each action as it streams" --> ACT
    ACT --> RP
    ACT --> BRG --> EXT
    ACT --> HANDS
    ACT --> DH
    ACT --> PPRO
    D -- "ev: status, say, step, card, draw2..." --> SH
    D -- "ev lines" --> WB
    SH --> ARC
    SH --> DRAW
```

Three processes talk over pipes, not sockets:

| Process | Started by | Talks to the daemon via |
|---|---|---|
| `nimbusd.py` | the bar (`Process` in `shell/shell.qml`, `Child("nimbusd", ...)` in `windows/bar.py`) | JSON lines on stdin and stdout |
| `voice/listen.py` | the bar | its own JSON lines to the bar; the bar forwards what it heard as `{"cmd":"heard"}` |
| browser extension | the user's browser | a websocket on `127.0.0.1` (the daemon's `Bridge`) |

Both bars restart the daemon when it dies. Quickshell reloads QML by itself when files change; the daemon is plain
Python and picks up code on restart.

## The daemon (`nimbusd.py`)

One large file. Read it in this order.

### Protocol

The module docstring is the contract.

- **stdin** (bar to daemon), one JSON object per line, dispatched in `Daemon.loop`: `run`, `stop`, `esc`, `confirm`,
  `review`, `review_settings`, `model`, `heard`, `card`, `job`, `bar` (the bar's own rectangles, stored in
  `desktop.OWN_RECTS` so screenshots can hide them), `draw_*` / `ink_done` / `pen_cancel` (forwarded to
  `drawing_host.cmd`), `setup`, `signin`, `apikey`, `connect`, `debug`, `quit`.
- **stdout** (daemon to bar), `{"ev": name, "data": ...}` lines written by `emit()`: `ready`, `bridge`, `status`,
  `think`, `say`, `step`, `result`, `card`, `confirm`, `review`, `draw2`, `models`, `setup`, `exit`, and more. The
  bar's switch on `o.ev` is in `shell/shell.qml` (`onClient`).
- stderr is for humans; `log_line` and `log_error` write to the log file (`NIMBUS_LOG` overrides it, which is how
  tests avoid touching the live log).

Terminal test: `python3 nimbusd.py --once "open youtube"` runs one request without a bar.

### `Daemon`

Owns the long-lived state: config (`load_config`), the `Screen`, the `Bridge`, the current `Task`, a warm spare
`Brain`, `history` (the last 12 requests, so follow-ups like "the second one" make sense), the pending question of
an instant command, the drawing engine and the media `Jobs`. `Daemon.start` makes one `Task` per request and runs it
on a thread. Only one task runs at a time; a second `run` while busy is answered with "already busy", except that
text typed during a review pause goes to `Task.hear`.

`Daemon.loop` also starts the background helpers: the answerer warm-up, `_updates` (see `updater.py`),
`_overlay_watch`, weather prefetch, `PRESENCE`, the Spotify token keeper, a model-list watcher, the Premiere panel
installer (`premiere_setup`) and the media job maintenance loop.

### Always-on listening: `Presence`, `Intent`, `Daemon.heard`

With always-on voice, every utterance arrives as `{"cmd":"heard"}`. `Daemon.heard` decides whether it was meant for
Nimbus:

1. Handled first: "go / render it" for a grade preview, review-pause words (`Task.hear`), stop words.
2. Wake word ("Nimbus"), a recent bare "Nimbus" (`armed_until`), or an answer to a question an instant command asked.
3. Otherwise `Intent.check` (a cheap heuristic `looks_like_command`, then a small model call) judges it, using
   `Presence` (windows and whether music plays, refreshed every 1.5 s in the background so judging never waits).

`fix_names` repairs speech-recognition slips ("clawed" to Claude, "spotty fly" to Spotify).

### `Task`: one request

`Task.go` is the router. In order:

1. `answer_pending`: the last instant command asked a question ("Which city are you in?") and this is the answer.
2. `where_is.handle`: "show me where X is" is found locally (page elements, accessibility tree, window names, OCR)
   and drawn, with no model.
3. `fast_path` (below). A hit returns `(say, actions)` and goes straight to `run_actions`.
4. `text_only_question` then `Task.answer`: a general question is answered by a text-only model call, with no
   screenshot. The model can reply `needs_screen` to fall through.
5. `vision_answer.describe_only` then `Task.describe`: "what's on my screen" uses one small screenshot and a short
   prompt instead of the full action prompt.
6. `Task.claude`: the full loop.

If a fast-path action fails, the task continues in `Task.claude` and tells the model what was already tried.

Other `Task` duties: `stop` and `esc` (two Esc presses stop a task), `confirm` (the delete prompt, only when the
user turned `ask_deletes` on), `settle` and `probe` (did the screen react?), and window and monitor helpers.

## The fast path

`fast_path(text, bridge, ...)` returns `(say, [actions])` or `None`. It is pure matching plus a few cheap reads, and
it is what the README's "9 ms" claim measures. The layers, checked in this order:

- `deictic_media`: "play this", "the second one", using `ScreenCtx` (`screen_ctx(bridge)` reads the browser page and
  the front window) so "this" has a meaning.
- `instant_cmds.match`: volume set and read, "is X installed", clear drawings. No imports from `nimbusd`, so no cycle.
- Inline rules in `fast_path` itself: search and play on YouTube, site shortcuts, media control, chat apps, the
  video helpers (`video_command`, `video_quick`).
- `quick.match` / `quick.run`: the big table of everyday commands (weather, timers, reminders, system info, unit
  conversion, maths, battery, Bluetooth, brightness, screenshots, notes, calendar and mail through
  `integrations.py`). `quick.run(args, emit)` shows cards via `emit("card", ...)`. `Timers` survive restarts.
- `editing.match` and `premiere.py`: instant Premiere commands.

Every command checks which tools exist on this machine, so the same words work on other desktops. Each fast-path
module has a Windows branch where it is cheap to add one (see "Windows port").

`memory.py` holds what Nimbus learned about the user (facts and named slots like `weather_place`) in
`~/.config/nimbus/memory.json`; `memory.for_model()` is added to model requests. Per-app notes are `load_notes` and
`save_note` in `nimbusd.py`.

## The task loop (`Task.claude`)

For requests the fast path cannot do. Each turn:

1. `screen_gate.needs_screen(text, turn, results)` decides whether a screenshot is needed at all (volume, battery and
   similar questions skip it). When yes, `Screen.shot()` runs on a thread while the window list and page state are
   read.
2. Build a JSON `note`: keyboard focus, `windows`, the pointer, app notes, the browser page from the extension
   (`Task.page_note`), Premiere and video guides (once per task), the model's own drawings, recent conversation,
   desktop notes, memory.
3. `brain.ask(content, on_action)`. The brain streams the reply; `ActionStream` pulls each complete object out of
   the reply's `"actions": [...]` array as it arrives, and `on_action` runs it immediately. That is the "hands move
   while the AI is still talking" behaviour.
4. After a reply: say the `say` text, `settle`, and if the model said `done` after clicks or typing, probe whether the
   screen actually changed; if not, ask it to look once more (`verified`).
5. Stop at `done`, at a failure, or after `cfg["max_turns"]`.

The system prompt is `SYSTEM` (with the drawing section from `drawing/prompt.py` spliced in); `ANSWER_PROMPT` and
`INTENT_PROMPT` cover the answerer and the intent gate.

### Brains

`make_brain(cfg, model, screen)` picks by model id:

| Id | Class | What it is |
|---|---|---|
| `claude-*` | `Brain` | a long-lived `claude` CLI process on the user's Claude plan, started ahead of time |
| `cli:mcode...` | `AcpBrain` over `AcpAgent` | MiniMax Code over the Agent Client Protocol |
| `cli:<tool>` | `CliBrain` | another installed CLI agent |
| a provider id | `ApiBrain` | any OpenAI-compatible server (local, OpenRouter, OpenAI, Groq) |

`Daemon.warm`, `take_brain`, `take_answerer` keep a primed spare so a new task does not pay start-up cost. Model
lists come from `model_list`, `providers`, `found_providers` and `connect`; keys are saved by `save_api_key` and kept
out of the config file.

## Actions

An action is a dict with a `"do"` key. `Task.act` is the single dispatcher, and `ICONS` maps each `do` to the icon
shown in the bar. Current verbs, grouped:

| Group | `do` values |
|---|---|
| Pointer and keys | `click`, `move`, `hover`, `drag`, `stroke`, `scroll`, `wheel`, `type`, `key` |
| Windows and apps | `open`, `focus`, `close_window`, `workspace`, `type_in`, `open_chat`, `discord`, `whatsapp`, `run`, `wait` |
| Browser (by element) | `web_click`, `web_click_selector`, `web_type`, `web_scroll`, `web_go`, `web_tab`, `web_back`, `web_media` |
| Media | `media`, `spotify`, `video`, `volume`, `quiet` |
| Drawing | `draw`, `draw_edit`, `draw_step`, `clear_drawing` |
| Premiere | `premiere`, `premiere_find`, `premiere_quick`, `premiere_cmd`, `edit_video` |
| Meta | `quick`, `note`, `remember`, `debug_report` |

Before dispatch, `act` applies two gates: the delete confirmation (`DESTRUCTIVE` regex, only if the user opted in)
and `review_pause.before` (below). `run_actions` wraps `_run_actions` and runs a list in order.

Adding a verb: handle it in `Task.act`, add its icon to `ICONS`, document it in `SYSTEM`, and add a bar label for it
in `shell/shell.qml` if it has a bespoke one.

### Review pause

A short hold before the last, hard-to-undo step (send, post, submit). The pointer rests on the button, a pill counts
down, and the user may stop it (say "wait", Esc, Cancel, move the mouse) or skip it ("just send it", "send now").
Files: `review_types.py` (frozen contract: categories and dataclasses), `review_pause.py` (settings, phrase lexicons,
the countdown state machine), `review_detect.py` (is this click a send/post/submit?), `review_hover.py` (the pointer),
`review_cancel.py` (extra watchers), `review_learn.py` (learns which categories the user always skips). Details:
[review-pause.md](review-pause.md). The core never imports `nimbusd`; the daemon injects `EMIT` and `ACTIVE_WINDOW`.

## The bridge and the extension

`Bridge` is a hand-written websocket server (standard library only) on `127.0.0.1:<cfg port>` (extension default
`ws://127.0.0.1:8777/hands`). It accepts only `GET /hands` with an `Origin` starting with `chrome-extension://` or
`moz-extension://`; a normal web page gets a 403. Several browser profiles can be connected at once; `Bridge.sock`
picks the one with open windows that had focus most recently.

`Bridge.call(op, timeout, **kw)` sends `{"id", "op", ...}` and blocks for the matching reply. The daemon never
touches a page itself: the extension (`extension/background.js`, `extension/draw_bridge.js`) lists interactive
elements by number, clicks and types by element, and pushes `draw_ev` messages (scroll, resize, layout) so drawings
follow the page. Test pages are under `tests/extension_*.cjs`.

## Desktop access (`desktop.py`)

- `Screen`: monitor geometry, `shot()` returns a base64 JPEG scaled to `IMG_W` (1568 px, Claude's long edge limit),
  `to_image` and the reverse map coordinates. Linux uses `grim`.
- `Hands`: pointer and keyboard. Linux moves the pointer with Hyprland's dispatcher and types with `ydotool`;
  `dry` makes it a no-op (used by tests).
- Window helpers: `list_windows`, `active_window`, `focus_window`, `switch_workspace`, `open_command`,
  `desktop_apps`, `hypr` and `hypr_exec` (Hyprland), and `target_window` which ignores Nimbus's own windows.
- The `_win_*` functions and `_WinHands` are the Windows implementations (`SendInput`, `EnumDisplayMonitors`,
  Pillow's `ImageGrab`). Windows-only imports live inside functions so Linux never loads them.

## The bar (UI)

The daemon has no window of its own. Two hosts draw the same look.

- **Linux**: `shell/shell.qml` is a Quickshell `ShellRoot` that starts `nimbusd.py` and `voice/listen.py` as
  `Process` items, shows the command bar and cards, and imports `shell/arc` and `shell/draw`. Components: `HeroOrb`
  (the idle orb, see [orb.md](orb.md); its logic is in `HeroLogic.js`), `CardStack` and `ResultCard`, `JobCard`,
  `TaskTray`, `PermissionPrompt`, `ReviewPill` and `ReviewBadge`, `SetupCard`, `Island`, `Annotation`.
- **Windows**: `windows/bar.py` is a PySide6 host (`Bridge` QObject, `Child` for the two subprocesses, click-through
  mask, tray icon, hotkeys, DPI handling) around `windows/bar.qml`, which reuses the shared QML. `build_qml` copies the
  shared files next to it at start-up.

Both hosts expose the same properties (`busy`, `listening`, `confirm`, `sayText`, `stepsModel`, ...) so that shared
components such as `ArcController` work with either.

## The arc engine (`shell/arc`)

The animated orb. Ported from jarvis-arc (MIT, see `LICENSE-jarvis-arc.md`). `shell/arc/README.md` has the file table;
in short:

- `ArcEngine.js`: a pure-JS simulation (spring-driven beads, arcs, rays, sparks) that returns a draw list. No Qt
  types, so it is tested with plain node.
- `ArcScenes.js` registers every scene; each lives in `scenes/<id>.js` (`id, title, subtitle, params, enter,
  prepare, node, mark`) and the extra ones in `scenes/more/`. Adding or changing a scene means editing only its file.
- `ArcView.qml` is the Canvas (presets orb, card, full); `ArcPalette.js` has the colour slots; `ArcHero.js` backs the
  hero orb.
- `ArcController.qml` turns daemon state into a scene: a priority list, hold times so a scene is not cut off, and a
  `seq` counter that restarts a scene on a new step.

**The orb's look is a product decision.** Do not change its visuals as a side effect of other work; the golden-image
tests under `tests/orb` exist to catch that.

## Drawing (`drawing/`, `shell/draw/`)

Drawing v2: Nimbus draws arrows, boxes, circles, callouts, highlights and freehand ink over the screen.
`drawing/host.py` is the only thing `nimbusd` talks to (`make`, `act`, `cmd`, `prompt`). `drawing/engine.py`
(`DrawEngine`) takes `draw`, `edit`, `clear` and the overlay's callbacks. Marks are anchored to something that can be
found again (`anchors.py`, `resolve_dom.py`, `resolve_a11y.py`, `resolve_ocr.py`, `resolve_win.py`), and
`follow.py` (`FollowTracker`) re-resolves them as windows move and pages scroll, using compositor events
(`win_events.py`), browser pushes, and a 300 ms poll as the fallback. The overlay is `shell/draw/DrawOverlay.qml`,
fed by `draw2` events. `drawing/harness/` renders scenes offscreen. See [drawing.md](drawing.md).

## Voice (`voice/listen.py`)

A standalone process that keeps faster-whisper loaded (on the GPU when there is one, in the venv the installer
makes). Commands on stdin: `start`, `stop`, `cancel`, `auto on`, `auto off`, `quit`. Output on stdout:
`{"ready":true}`, `{"level":0..1}`, `{"partial":...}`, `{"final":...}`, `{"error":...}`, and in always-on mode
`{"heard":..., "secs":...}` plus `{"speaking":true|false}`. Always-on cuts utterances by loudness (`auto_loop`),
and push to talk pauses it. Audio comes from `parec` (PipeWire) on Linux and `sounddevice` on Windows. The bar, not
the daemon, owns this process and relays `heard` into the daemon.

## Premiere and media

- `premiere.py` (plus `premiere_proxies.py`, `premiere_sync.py`): installs the Nimbus panel into Premiere Pro
  (`integrations/premiere/panel`, installed by `Daemon.premiere_setup`) and runs commands through it.
- `editing/`: one module per editing skill. Each registers instant commands and model tools through the decorators
  in `editing/core.py`; a module that fails to import is skipped and logged. `editing.GUIDE`, `find_tools`, `match`,
  `run_command` and `run_tool` are the entry points.
- `video.py`, `media_tools.py`, `media_jobs.py`, `color_grade.py`, `scene_grade.py`, `edit_recipes.py`: video helpers
  and background jobs. `Jobs` only lets the UI approve a grade or undo a finished file.

## The Windows port

Same daemon, same QML, different backends.

- `desktop.py`: `WIN` flag, `_win_*` helpers, `_WinHands`.
- `winsys.py`: what `quick.py` and `nimbusd.py` do on Linux with `wpctl`, `dbus-send`, `grim`, `wl-copy`,
  `notify-send` and `brightnessctl`, done with Windows APIs (media sessions, volume with pycaw, brightness, toasts,
  clipboard, capture, radios, window control). Importing it elsewhere is harmless.
- `windows/`: `bar.py` and `bar.qml` (the host), `draw_overlay.qml` and `ink_window.py` (drawing), `follow_win.py`,
  `draw_dpi.py` and `draw_hits.py`, the installer (`install.ps1`, `get.ps1`, `nimbus.iss`) and the requirements files.
  `voice/listen.py` has its own `WIN` branches.
- `.github/workflows/windows.yml`: on every push to main (docs-only pushes excluded) it installs Nimbus on a real
  Windows runner, smoke-tests it, builds `Nimbus-Setup.exe`, installs that silently, and publishes it as the latest
  release.
- `updater.py`: an installed copy follows the GitHub branch, restarting the daemon when idle. A git checkout is left
  alone unless `auto_update` is true.

Rule of thumb: keep platform branches at the edges (`desktop.py`, `winsys.py`, the bar host, `voice/listen.py`) and
keep fast-path rules and prompts shared.

## Tests

Everything runs without a compositor, a real display, the network or the user's live files.

- `tests/conftest.py` forces `QT_QPA_PLATFORM=offscreen`, sets `NIMBUS_TEST=1` and points `NIMBUS_LOG` at a temp
  directory before any test imports `nimbusd`. Plain `unittest` runs get the same protection from a guard in
  `nimbusd.log_line`, and `tests/bench_speed_live.py` sets the variables itself.
- Python: about 150 `tests/test_*.py` modules, plain `unittest` (pytest also runs them). Typical shape: import
  `nimbusd`, mock `subprocess`, the app list and `Screen`, drive `Task.go` or `fast_path`, assert on what was emitted.
- Node: `tests/*.cjs` (editing skills and Premiere host JSX, the extension), `tests/arc/sim.test.js` and
  `tests/arc/hero.test.js` (the arc engine, no Qt), `tests/morph/hero_logic.test.js`.
- QML offscreen: `tests/arc/test_arcview.py`, `test_controller.py`, `tests/orb/*` (golden orb images),
  `tests/qml/*` (card stack, drawing hits and shapes) and `tests/morph/` which loads the real `shell/shell.qml`
  against stand-ins for Quickshell (`tests/morph/stub`, `shell_harness.py`) with no compositor.
- Speed: `tests/bench_speed_live.py` and `tests/test_speed_live_bench.py` push the same phrases through `Task.go` with
  everything below the daemon mocked and check what must NOT happen (a model call, a screenshot, a second `wpctl`).
  Budgets are in `tests/fixtures/speed_live_budgets.json`; a phrase fails above 2x its budget. `tools/bench_live.py`
  is the live counterpart for your running bar and does touch it, so use it only on your own machine. See
  [../tools/README.md](../tools/README.md).
- Windows-only behaviour is tested on Linux by mocking and by offscreen Qt (`tests/test_windows_drawing.py`,
  `tests/test_windows_hero.py`, `tests/test_review_ui_windows.py`); the real check is the CI workflow.

Golden rules for new tests: never open a window, never write to the real log or `~/.config/nimbus`, and never send
anything to a real desktop. Use `tempfile` and `unittest.mock`.

### The parallel runner

The suite is large (thousands of tests in well over a hundred modules), so merges are checked with a parallel
runner that starts each `tests/test_*.py` module in its own process, about eight at a time, and runs the node tests
separately. The runner script is a maintainer tool that is not in the repository (the merge log calls it `ptest`).
Equivalent by hand, from the repo root:

```sh
for f in tests/test_*.py; do QT_QPA_PLATFORM=offscreen python3 -m unittest "tests.$(basename "${f%.py}")"; done
for f in tests/*.cjs; do node "$f"; done
node tests/arc/sim.test.js
```

Things that bite when running in parallel:

- Latency-bound tests (the listening tests with tight millisecond budgets, `loops_router.cjs`) can flip under heavy
  load. Rerun the one module alone before you call it a regression.
- Tests must import cleanly under both `python3 -m unittest tests.<mod>` and a direct `python3 tests/<file>.py`
  (insert the test directory into `sys.path` instead of assuming a runner).
- Run the suite on the system Python and on a venv that has the optional packages (for example `dateutil`); some
  integrations behave differently without them.
- Tests that need Windows or a real Quickshell are skipped or mocked; the real Windows check is the CI workflow.

## Where to put new things

| You want to add | Put it in |
|---|---|
| An everyday command that needs no model | `quick.py` (`match` and `run`) or `instant_cmds.py` when it is pure matching; add a phrase to the speed bench |
| A new action verb | `Task.act`, `ICONS`, `SYSTEM`, and the bar label |
| A Premiere skill | a new `editing/<name>.py` using the decorators in `editing/core.py`, plus `tests/test_editing_<name>.py` |
| A browser capability | an `op` in `extension/background.js`, called with `Bridge.call` |
| An arc scene | `shell/arc/scenes/<id>.js` and a line in `ArcScenes.js`, plus a render check (`tools/render_arc.py`) |
| A drawing shape | `drawing/` (`schema.py`, `engine.py`) and `shell/draw/<Shape>.qml` |
| A Windows backend | `winsys.py` (called from `quick.py` or `nimbusd.py` behind `WIN`) |

Houserules that apply to all of it: ask the user only for extreme actions; the review pause protects sends unless the
user said "just send it"; keep the camera off by default; never let wallet secrets reach a model; do not change the
orb's look.
