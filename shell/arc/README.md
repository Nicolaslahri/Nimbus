# shell/arc: the Nimbus arc animation

Animated status visuals ported from [jarvis-arc](https://github.com/TKasperczyk/jarvis-arc) by Tomasz Kasperczyk
(MIT, see `/LICENSE-jarvis-arc.md`). 120 spring-driven beads, a heart, arcs, rays and sparks, drawn additively on one
Canvas, in Nimbus colours (cyan, violet, danger, ink, dim; amber only for the consent scenes).

| File | Role |
| --- | --- |
| `ArcEngine.js` | pure-JS simulation and draw-list builder (no Qt types, tested with node) |
| `ArcScenes.js` | registry of the 26 scenes (firmware enum order) |
| `ArcPalette.js` | colour slots `a`, `b`, `hot`, `deep`, `accent` by name |
| `scenes/<id>.js` | one module per scene: `id, title, subtitle, params, enter, prepare, node, mark` |
| `ArcView.qml` | the Canvas; presets orb (44), card (160), full (360 round) |
| `ArcController.qml` | daemon state to scene, with hold times |
| `ArcDemo.qml` | the animation demo: a proxy of the controller that shows every scene with its name as caption |
| `ArcFullView.qml` | the large round panel (middle-click the orb) |

```qml
ArcView { scene: "thinking"; seq: 0; micLevel: 0; speakLevel: 0; reducedMotion: false; preset: "auto" }
```

Tests: `node tests/arc/sim.test.js`, `python3 tests/arc/test_arcview.py`, `python3 tests/arc/test_controller.py`.
Render a scene offscreen: `python3 tools/render_arc.py --scene thinking --size 360 --seconds 3 --gif`.

## Which state shows which scene

`ArcController.qml` picks the scene; the first row that is true wins (top = highest priority). Tool scenes stay up 850 ms
after their step ends (screenshot 1.45 s, notebook 1.5 s), `complete` 5 s, `fault` 3.5 s. A new tool call or a new
completion restarts the scene without a morph.

| Scene | What the user sees it for | Real trigger |
| --- | --- | --- |
| `fault` | something went wrong | a step fails, the task exits with an error, `errorText` is set |
| `reconnecting` | the bridge to the daemon is lost | `ui.reconnecting` |
| `offline` | no network or no model | `orb` event `offline` (the daemon sends it when a model call fails on the network), `ui.offline` |
| `waiting` | a confirm card or the drive-mode consent is open | `ui.confirm`, `ui.askConsent` |
| `alarm` | a timer or reminder is ringing | a `ring` card, `orb` event `alarm` |
| `handoff` | you took over | the review pause is cancelled, `orb` event `handoff`, step icon `front_hand` |
| `countdown` | the review pause before the last send/post/submit; a timer in its last minute | `ui.review`, a `timer` card |
| `screenshot` | taking a screenshot | `screenshot` event, quick screenshot |
| `click`, `type`, `shortcut`, `scroll`, `applaunch` | one step of that kind | `step` event icon (`ads_click`, `keyboard`, `keyboard_command_key`, `swap_vert`, `open_in_new`) or label |
| `powershell` | running a command | `step` icon `terminal`, `ui.runningCommand` |
| `desktop` | a direct desktop action | `step` icon `bolt` |
| `notebook` | a note was saved | `step` icon `edit_note`, `orb` event `notebook` |
| `lens` | looking through the camera | `step` icon `photo_camera` / `videocam`, camera words in the label, `orb` event `lens` |
| `doc-scan` | scanning a document | `step` icon `document_scanner`, "scan the document" in the label, `orb` event `doc-scan` |
| `vault` | a password manager or secret field (nothing is read) | `step` icon `key` / `lock`, vault words in the label, `orb` event `vault` |
| `pay` | a checkout or payment step | `step` icon `payments`, checkout words in the label, `orb` event `pay` |
| `otp` | a one-time code is being entered | `step` icon `sms` / `pin`, "verification code" in the label, `orb` event `otp` |
| `clone` | setting up a repo or installing dependencies | `step` icon `download`, `terminal` with `git clone` / `npm install` / `pip install`, `orb` event `clone` |
| `loop-scroll` | a continuous task (four scroll steps in 6 s) | repeated `scroll` steps, step icon `repeat`, `orb` event `loop` |
| `switching` | changing the model | model switch, `orb` event `switching` |
| `ota` | updating Nimbus | `ui.updating` (an update was just downloaded) |
| `ignition` | loading the speech model | `ui.loadingModel` (first seconds of the voice process) |
| `userspeaking` | the mic hears you | `ui.listening` with level above 0.06, or `ui.hearing` |
| `listening` | the talk hotkey is on | `ui.listening` |
| `speaking` | Nimbus says something | a `say` event while not busy |
| `learn` | a memory step | a step labelled "Learned: ..." |
| `complete` | finished | status starting with "Done" |
| `thinking` | a model call is running | `ui.busy`, `ui.transcribing`, the `hourglass_top` step |
| `waking` | the wake word or hotkey just woke it | status "Listening..." |
| `muted` | the mic is off or Do not disturb | `ui.quiet` |
| `wifi` | the browser extension is being installed | `ui.extConnecting` |
| `tunnel` | the bridge just came up | `bridgeUp` turning true |
| `eq` | music is playing | a `media` card with `playing` set |
| `dormant` | long idle | `ui.idleHidden` for 8 s |
| `paired` | idle, browser bridge connected | `bridgeUp` |
| `ready` | idle | the default |

Per-scene inputs (`countdown`: `cdLeft`, `cdTotal`; `otp`: `filled`; `clone`: `fraction`, `speed`; `pay`: `stage`,
`fraction`; `lens`: `analysing`) come through `ArcView.extra`.

## The animation demo

Say "nimbus, show me your animations". The orb tours all 40 scenes in the table's registry order, about 3 s each, with
the scene's name and meaning as its caption (`thinking · Working on it`). The tour ends by itself; Esc, the talk
hotkey, a new request or a confirm card ends it early and the orb goes back to the real state.

```sh
qs ipc call nimbus demo all          # the same tour
qs ipc call nimbus demo thinking     # one scene, shown for 12 s (names: ids in the table above)
qs ipc call nimbus demo stop         # end it
qs ipc call nimbus demo sparkle      # prints "unknown scene 'sparkle'; known: ..." and changes nothing
```

`ArcDemo.qml` is a drop-in proxy for `ArcController`: `HeroOrb { arc: arcDemo }` with `ArcDemo { id: arcDemo; base: arc; ui: root }`.
While it is idle every property is the controller's own; while it runs it feeds the scenes synthetic inputs (mic and speech
level, aim point, countdown, code digits, progress) and sets `demoCaption`. The scenes themselves are the ones the daemon drives,
so the demo shows exactly what a real event would. Test: `python3 -m unittest tests.test_arc_demo`.
