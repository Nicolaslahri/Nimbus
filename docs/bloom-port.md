# Bloom port plan (Linux + Windows, side by side)

> **OVERRIDE (user decision, 2026-12-20, after this plan was written): there is NO Classic look.** The user said
> "we will completely change to this ui, fuck the old ui". Bloom is the only look on both Linux and Windows. Ignore every
> mention of Classic, `lookStyle`, a Look switch, or keeping old windows "for Classic" below. Instead: bloom replaces the
> old bar, capsule, CommandBar, card stack and island outright in both hosts; delete or stop instantiating the old-look
> windows/components once bloom covers their job (keep anything still needed by other features, e.g. the arc engine the
> orb core reuses, PermissionPrompt/RepairCard logic, settings pages); remove the old-look settings (Orb only / Always
> show the bar / bar size / bar position / compact) and their tests or rewrite those tests for bloom. Do not add a Look
> row to Appearance (the orb-size setting stays).


Source design: `design/orb-bloom/` (prototype, stand-in data). Hand-over: the UI/UX session notes of 2026-12-20.
Branch `agents/bloom`. Plan only: nothing in `shell/` or `windows/` changes in this commit.

## 1. Architecture

### 1.1 One component set, two thin hosts

```
shell/bloom/                      (host-agnostic; NO `import Quickshell`, NO bridge.* calls)
  BloomStage.qml     the whole scene: orb core, pill, panel, eyes, menu, forms; takes `ui` + `host`
  BloomHost.qml      the adapter contract (QtObject with defaults); each host instantiates a subclass
  BloomState.qml     ui.* + daemon events -> one "beat" object (section 2). Pure binding logic, no drawing
  BloomOrb.qml       orb core: wraps shell/arc/ArcView (same engine, same scenes) + BeadForm + cover art + QR slot
  StrandPill.qml     from prototype (pill, rows, input, actions, countdown, panel slot)
  PanelBody.qml      from prototype (order, video, table, palette, sticky, shot, camera, widget)
  BeadForm.qml       from prototype (numerals, glyphs)
  BeadEyes.qml       from prototype (idle eyes)
  OrbMenu.qml        from prototype (five beads)
  BloomFont.qml      FontLoader wrapper (section 1.5)
  BloomLogic.js      pure JS: side picking, mask rect list, beat priority; node-testable (tests/morph/bloom_logic.test.js)
shell/fonts/                      GoogleSansFlex-VariableFont_*.ttf + OFL.txt
shell/bloom/LinuxHost.qml         adapter for Quickshell (imports Quickshell only here; excluded from the Windows build by the existing
                                   "import Quickshell" filter in bar.py shared_components(), same as shell.qml)
windows/WinBloomHost.qml          adapter for bar.py (Windows builder owns it)
```

Reuse, not rewrite: the orb core keeps `HeroOrb`'s drag/hover/press logic and the `shell/arc/*` engine (`ArcController` picks
the scene exactly as today; the bloom `scene:` strings in the prototype beats ARE `ArcScenes.js` ids). What changes is that the
capsule, bar and card stack are replaced by the strand pill and panel. `HeroOrb.qml` itself stays untouched for Classic.

### 1.2 BloomStage and the host adapter

`BloomStage` is an `Item` that fills the host window (whole screen on Linux, work area on Windows). It never knows about layer
shell, HWNDs, DPI or Quickshell. Everything host-specific goes through one `host` object (`BloomHost`), everything daemon-side
through the existing `ui` object (same object name in both hosts: `shell.qml` root and `bar.qml` root). Full API in section 3.1/3.2.

Data flow: `ui` -> `BloomState` (computes `beat`) -> `BloomStage` draws. User input -> `BloomStage` signal `intent(kind, data)`
-> host routes to existing functions (`ui.answerConfirm`, `ui.sendText`, `ui.stopTask`, ... the same ones CommandBar/cards call today).
`BloomStage` never writes `ui.*` directly except `ui.orbCX/orbCY` equivalents through `host.orbMoved`.

### 1.3 Linux host (shell/shell.qml)

- One `PanelWindow` per screen that is `homeScreen` (the existing `homeName` logic; a second screen gets a window only while
  the orb is there): `anchors { top left right bottom }`, `color: "transparent"`, `exclusionMode: ExclusionMode.Ignore`,
  `WlrLayershell.layer: Overlay`, `namespace: "nimbus-bloom"`. The existing windows (`nimbus`, `nimbus-arc`, ...) stay for Classic.
- Input: `mask: Region { ... }` with a fixed pool of 12 `Region { item: host.hitItems[i] || null }` slots bound to
  `stage.hitItems` (items, not rects: the existing code already learned an item-only Region lags a settling orb, so each slot is
  an explicit-geometry ellipse for the orb and `item:` for pill/panel/menu, same trick as `shell.qml:1689`). When nothing is
  shown only the orb ellipse is hit; the rest of the screen is click-through.
- Keyboard: `WlrLayershell.keyboardFocus` = `host.keyboardWanted ? OnDemand : None`. The pill input and panels set
  `keyboardWanted`; password / secret / confirm / review set `exclusive` (Exclusive, as `shell.qml:1683` does for confirm).
- Geometry: `host.screenW/H` = window size (logical px); `host.dpr` = `screen.devicePixelRatio` (1.3333 on the user's display).
- Pointer for the eyes: Linux layer-shell gives no pointer outside the mask; `LinuxHost` reads the Hyprland cursor (already polled for
  `ui.px/py` by CursorGuide) into `host.pointer`. Gap if absent: eyes wander (section 4).
- Settings window: unchanged host (`shell/SettingsApp.qml` -> `SettingsAppBody`); the orb menu asks `host.openSettings(section)`.
  The prototype's "settings grows out of the orb" is a later polish; first cut opens the existing window (decision recorded in gaps).

### 1.4 Windows host (windows/bar.qml + bar.py, PySide6)

- `bar.py` already owns one `QQuickView` with `setMask` (QRegion from `[x,y,w,h,"e"]` rects, `mask_region()`), `fitWindow`, work-area
  clamping (`win_bar_support.clamp_to_work_area`) and DPI helpers (`win_dpi.py`). Bloom keeps that machinery and changes the
  window size policy: in Bloom mode the view is sized to the monitor **work area** of the orb's monitor (frameless, transparent,
  `Qt.WindowStaysOnTopHint | Qt.Tool | FramelessWindowHint`, `WA_TranslucentBackground`), re-fitted on `system_event "display"`/`"dpi"`.
  Classic keeps today's small bar window.
- Hit-test: `host.setHitRects(json)` -> `bridge.setMask(json)` (already exists). The stage emits the rect list from
  `BloomLogic.hitRects()` at most once per frame (same event-driven pattern as `maskTimer` in bar.qml:1292, no polling).
- DPI 125% and 150%: Qt high-DPI scaling is on (`QT_ENABLE_HIGHDPI_SCALING=1`, dpiawareness=2), so QML works in logical px and
  `host.dpr` carries the factor for `BeadForm` self-calibration and 1-px strokes. Mask rects stay logical (bar.py converts).
  Crossing monitors: `OverlayScreen` / `win_dpi.screen_dpr` already update; `WinBloomHost` forwards to `host.dpr`/`screenW/H`.
- Keyboard: `host.keyboardWanted` -> bar.py `raiseWindow()` + removes `WS_EX_NOACTIVATE` while true, restores it on false so the
  orb never steals focus from the user's app.
- Capture exclusion (`exclude_from_capture`) keeps applying to the whole view.

### 1.5 Font

Bundle Google Sans Flex (SIL OFL 1.1) as `shell/fonts/GoogleSansFlex-VariableFont_GRAD,ROND,opsz,slnt,wdth,wght.ttf` plus
`shell/fonts/OFL.txt` (copy from `/etc/xdg/quickshell/caelestia/assets/google-sans-flex/`; check the licence file ships with it).
`BloomFont.qml`: `FontLoader { source: Qt.resolvedUrl("../fonts/...") }`, `readonly property string family` = loaded family
if `status === Ready` else `"Rubik"` (what shell.qml uses today) else `"Segoe UI"` on Windows else `"sans-serif"`. Both hosts bind
`host.fontFamily` to it. `bar.py build_qml()` must copy `shell/fonts/*` and `shell/bloom/*` next to the generated QML (the
current glob is `shell/*.qml` and `*.js` only: **Windows builder extends `shared_components()`** to include subdirs `bloom/`
and `fonts/`; installer `windows/nimbus.iss` + `install.ps1` must ship them, WINDOWS builder owns those edits).
Linux `sansFont` in shell.qml (line 1356) is switched to the bundled file for BOTH looks, so Classic also stops depending on
the caelestia path.

### 1.6 The "Look" setting

- Persisted key `lookStyle`: `"bloom"` (default) | `"classic"`. NOT `look`: `ui.look` already means the colour palette map.
- Linux: stored in the shell settings JSON beside `heroOrb/orbSize` (`shell.qml:343` writer, ~324 reader). Windows: `bridge.saveSettings`
  / `bridge.loadSettings` already round-trip the same JSON; the Windows builder adds `lookStyle` to `bar.qml` root + load/save.
- `ui.lookStyle` string, plus `readonly property bool bloomOn: lookStyle === "bloom"` in both hosts. Switching is live (a switch is
  consent, no confirm): Bloom windows `visible: bloomOn`, Classic windows `visible: !bloomOn` and Classic is untouched code-wise
  (`heroOrb`/`alwaysShowBar` keep their meaning inside Classic). Only one set owns the daemon-event side effects at a time:
  `BloomState` is read-only over `ui`, so no event handler is duplicated.
- UI: Appearance page, new row "Look" (segmented: Bloom | Classic) with a one-line description, emitting
  `signal lookStyleChanged(string v)`; `shell.qml` routes it into `ui.lookStyle` and saves. Windows reaches the page through the
  shared `AppearancePage` and the same signal via its wrapper (Windows builder wires it in bar.qml).
- Orb size (`ui.orbSize`, 80..160 today, prototype default 184 px): Bloom uses `orbD = host.orbPx(ui.orbSize)`; map 80..160 to
  120..240 logical px (default 112 -> 184). Range can stay the same slider.

### 1.7 Canvas repaint cost

Three Canvases are hot: ArcView (orb), BeadForm, StrandPill strands (+ BeadEyes). Rules, all inside `shell/bloom/`:
1. `BloomStage.active` = `host.visible && !host.screenLocked`; when false every `step()`/`requestPaint()` is skipped and the
   engine clock stops (Windows: `bar.py` sets `host.visible=false` while the session is locked / on `system_event "lock"`).
2. Idle: orb reuses ArcView's `idleFps` (Linux 30, Windows `calm ? 12 : 30` as bar.qml:1833); pill closed -> StrandPill Canvas
   `visible: false` (opacity 0 = not painted); eyes only paint while `eyes.active`; BeadForm only while `m > 0.01`.
3. One shared clock: `BloomStage.clock` from a single `FrameAnimation { running: active && anyMoving }` (not four timers);
   children receive it as a property (as the prototype does). `anyMoving` false -> the clock holds, nothing repaints.
4. `ui.reducedMotion`: no strands travelling, pill fades in (150 ms), eyes static, idle 8 fps.
5. Software renderer (offscreen / no GPU): `Canvas.renderTarget: Canvas.Image`, `renderStrategy: Canvas.Cooperative` (prototype `offline` flag).
6. Budget check for the builders: Linux idle < 3% of one core, Windows idle < 5% (measure with `top -b -n5 -p $(pgrep quickshell)`).

## 2. Beat -> real state map

`BloomState.beat` is computed from `ui` in this priority (first true wins; same order idea as `ArcController`, so the orb scene
and the pill always agree): fault/errorText > reconnecting > offline > confirm > review > secret/elevate > card > steps/busy >
converse/listening > lstate > idle. Rows in "Source" are `ui.*` properties (names as in `shell/shell.qml` / `windows/bar.qml`,
both hosts expose the same names) or daemon events (`o.ev`). "No source" = nothing real drives it yet.

### Talking
| Prototype beat | scene | Real source |
| --- | --- | --- |
| Starting up | ignition | `ui.lstate === "loading"` or `ui.loadingModel` |
| Resting | ready | none of the below; `ui.lstate === "listening"` with no activity |
| Idle: the eyes | ready + eyes | derived: resting for > 20 s with `!ui.hearing && !ui.busy`, pointer optional (`host.pointer`) |
| The orb's menu | ready + menu | local UI: right-click / press-and-hold on the orb, Ctrl+, , or `host.menuRequested` |
| Asleep | dormant | `ui.lstate === "paused"` / `ui.idleDim`; no wake yet |
| Waking | waking | `ui.followUp` rising edge or wake-word hit (`lstate` -> `hearing` from `listening` with `converseState==="idle"`) |
| Listening | listening | `ui.listening`, `ui.lstate === "listening"`, `ui.followUp`, `ui.converseState === "listening"` |
| Hearing you | userspeaking | `ui.hearing`, `ui.lstate === "hearing"`; words from `ui.partial`; `ui.level` for the strands |
| Transcribing | loop-scroll | `ui.transcribing` (text = `ui.partial`) |
| Thinking | thinking | `ui.busy && steps empty`, `ui.lstate === "thinking"`; text = `ui.status` |
| Reply | speaking | `ui.speaking` (event `tts_state`), `ui.converseState === "speaking"`, text = `ui.sayText`, level `ui.speakLevel` |
| Typing a request | ready + input | local: `host.focusRequested` / hotkey / click on a resting orb; sends `ui.sendText(text)`; `ui.mentionItems` for @ |

### Working
| Beat | scene | Real source |
| --- | --- | --- |
| Steps of a task / More steps | click, type, ... | event `step` -> `ui.stepsModel` (`stepIcon/label` from the `case "click"...` table at shell.qml:797); scene from `ArcController` tool mapping; `ui.runningCommand` |
| Looking at the screen | lens | tool `screenshot`/vision step; `ArcController._shotUntil` |
| A choice | waiting | `ui.stepWait` ({id,label}) with Next/Skip/Stop; picker lists from card kind `answer`/`pick` (**check**: choice rows have no single event today) |
| Permission | vault | event `confirm` -> `ui.confirm` {id, summary, countdown_s, t0}; actions answer through `ui.answerConfirm(ok, always)` |
| Review pause | countdown | event `review` -> `ui.review` / `ui.reviewLive` {id, seconds, category, text}; `ui.reviewSettings`; Cancel = `cmd review do:"cancel"` |
| Password | otp | `stack.secret` (SecretPrompt.qml `ask`) |
| Admin rights | otp | `stack.elevate` (ElevatePrompt.qml `ask`); the copy-command row is the same data |
| A repeating task | loop-scroll | `ui.loopList` + `ui.loopNote` / `ui.loopEvent` (LoopPill/LoopPanel) |
| A standing goal | thinking | `ui.goalShown` / `goalPill` data (GoalPill.qml) |
| Scheduled job about to run | ready + timer | card kind `job_countdown` (+ `job_scheduled`, `job_missed`, `job_held`) |
| A reply to check | type | card kind `reply` (ReplyCard path) |
| Which repo / Install plan | waiting / powershell | `ui.repo` (RepoStack: RepoPickCard, RepoPlanCard, RepoJobCard) |
| Bank check / Paying | otp / pay | `ui.walletHost` (wallet_approval_card, wallet_secure_input, shop_confirm_card, shop_handoff_card) |
| Done | complete | event `exit` ok / `ui.rawExit`, `ui.rawChange` + `undoRes` for Undo |
| Could not finish | fault | `ui.errorText`, `ui.failData` (FailureCard), `ui.feedback.failure` |
| Paused | muted | `ui.paused` + `ui.pauseReason` |

### Answers
| Beat | Real source |
| --- | --- |
| Timer / Timer finished / Alarm / Reminder | card kinds `timer`, `reminder`, `ring` (`x.kind`), orb event `alarm` |
| Weather / Rain | card kind `info` with weather payload (`ui.card.d`, glyph chosen from condition). No dedicated `weather` kind: BloomState must classify |
| Now playing | card kind `media` (+ cover `d.art`, `ui.card` poll `media_poll`); transport via `cmd card what` |
| A sum / Converting | card kinds `calc`, `convert` (`d.result`, `d.to`) |
| The time | card kind `info` (clock). **No source for "8 hours ahead"** unless the daemon sends it in `d` |
| Files / Your day / This computer | card kinds `answer`/`info`/`notes`/`journal`/`table`; rows from `d.rows`. Mapping per kind to be written in BloomState |
| A long job | card kind `job` (JobCard/JobsPanel; `ui.bgJobs`, event `bg`) |
| Translation | card kind `translate` / `translation` (info with `d.original`) |
| A gesture | `ui.gesture` {state} (GestureHud) |
| Remembered | `learnedReview` / event `learn` (orb scene `learn`) |
| Sent to your phone | orb event `handoff` / phone send result |
| Screenshot | card kind `shot` (Enter opens), `screenshot` event |

### Panels
| Beat | Real source |
| --- | --- |
| An order to confirm | `ui.walletHost` / `shop_confirm_card` (`checkout/`), `orders.py` |
| A video job | card kind `job` with `d.kind` media (`mediaJobC`), `media_jobs.py` |
| A comparison | card kind `table` (`tabs_ask.py`) |
| Colours | card kind `palette` (`colorpick.py`) |
| Sticky notes | card kind `sticky` / `ui.stickyNotes` |
| Marking up a screenshot | `ShotAnnotator.qml` flow (card kind `sketch`/`shot`); needs a drawing surface in the pill: **no pill-side source of strokes yet** |
| Camera check | card kind `camcheck`, `ui.camera`, `CameraCard` |
| A new widget | `ui.widgetConfirm` / widget_ai result, `WidgetCard.qml` |

### System
| Beat | Real source |
| --- | --- |
| Offline | `ui.offline`, `ui.offlineQueued`, `ui.offlineHint`; orb event `offline` |
| No network | **no distinct source** (daemon only says offline); reuse `ui.offline` with a hint check |
| Remote link | orb event `tunnel` / `ui.bridgeUp` false + phone link starting (ArcController `_tunnelUntil`) |
| Copying a voice | scene `clone`; source: voice-clone progress in `ui.ttsInfo` / `ttsMsg`. Weak |
| Reconnecting | `ui.reconnecting` (Linux `restartClient.running`; Windows bridge child restart) |
| Microphone off | `ui.lstate === "muted"` / `privacy` |
| Updating | `ui.updating`, `ui.updateStatus` |
| Pairing: scan / approve / done | event `phone_pair_card` -> `ui.phonePair` (`qr`, `recv`, key hint, approve state); QR must come from `ui.phonePair.qr` (see PhonePairCard.qml), drawn by `BloomOrb`'s QR slot |
| Phone is watching | `ui.phoneIndicator` ({active}), PhoneIndicator.qml |
| Pay by UPI code | `ui.walletHost` UPI branch (QR from wallet host) |
| Camera on / Away | `ui.camera.active`; `ui.presence` {active,state,toast} |
| Microphone setup | `ui.showMic` + MicCard data (`micMessage`, `ui.obLive.mic_level`) |
| First setup | `ui.setup` / onboarding wizard (`ui.ob`): the wizard stays its own window in v1 (gap) |
| Wallet locked | `ui.walletHost` locked state + secure input |
| Usage | `ui.usage`, `ui.showUsage`, `ui.usageAlert` |
| Sound output | `ui.obLive` output devices (AudioPage data) |
| My apps | AppsPanel data (`ui.apps` if present; check) |
| Quick actions | `ui.quickPalette` (PaletteModel.qml): the pill input in search mode with rows |
| Choosing a model | `ui.models` + `ui.model`; switch = existing model command |
| Scheduled | `ui.schedJobs`, `ui.schedCount`, `ui.showJobs` |

Always-visible island strip (timers, music, background jobs): not in the prototype. v1 maps it to a small bead cluster on the
orb rim (count only) and keeps `Island.qml` for Classic. Listed in gaps.

## 3. File ownership for three parallel builders

No file appears twice. Cross-builder needs go through the API below, never through edits.

### SHARED + LINUX builder
- `shell/bloom/*` (all new: BloomStage, BloomHost, BloomState, BloomOrb, StrandPill, PanelBody, BeadForm, BeadEyes, OrbMenu,
  BloomFont, BloomLogic.js, LinuxHost.qml)
- `shell/fonts/*` (new, bundled font + OFL)
- `shell/shell.qml` (Bloom window per screen, `ui.lookStyle`, settings read/write, font switch)
- `shell/ui/AppearancePage.qml` (the Look row, signal `lookStyleChanged`)
- `tests/morph/bloom_logic.test.js`, `tests/test_bloom_*.py` (offscreen stills of every beat)
- `bloom-shots/` stills
- Must publish API v1 (section 3.1) as `shell/bloom/BloomHost.qml` + `BloomStage.qml` stubs **first** (commit 1), so the other
  builders can build against real files.

### WINDOWS builder
- `windows/bar.qml`, `windows/bar.py`, `windows/win_bar_support.py`, `windows/WinBloomHost.qml` (new), other `windows/*.py|qml` helpers,
  `windows/nimbus.iss`, `windows/install.ps1` (ship fonts + bloom dir)
- Consumes `shell/bloom/*` and `shell/fonts/*` **read-only**. Does not edit `shell/` anywhere.
- Adds: `lookStyle` to the bar root and its settings round trip; Bloom window sizing (work area); mask feed; keyboard grab;
  `shared_components()` extended to subdirs; build_qml copies `bloom/` and `fonts/`.
- Tests: `tests/test_win_ui_parity_host.py`-style checks that bar.qml instantiates `BloomStage` with a `WinBloomHost`
  (targeted, own process), plus offscreen stills at 1.0 / 1.25 / 1.5.

### SETTINGS builder
- `shell/ui/SettingsWindow.qml`, `shell/SettingsAppBody.qml` (six groups, one open at a time, per `SettingsStudy.qml`),
  `shell/ui/Theme.qml` (any bloom tokens: `Theme.bloom*` colours, hc variants)
- May add new files under `shell/ui/settings_groups/` (new dir, theirs). Does not touch pages (`shell/ui/*Page.qml`) or wiring.
- Consumes: `host.openSettings(section)` is called by the orb menu; SettingsWindow must accept `settingsSection` as today.

### 3.1 API v1: `BloomHost.qml` (the adapter) — frozen; additions only

```qml
// shell/bloom/BloomHost.qml. Subclass in each host (LinuxHost.qml, windows/WinBloomHost.qml). All defaults are safe.
import QtQuick
QtObject {
    // ---- geometry (logical px, stage coordinates: 0,0 = top-left of the stage item)
    property real screenW: 1920
    property real screenH: 1080
    property rect workArea: Qt.rect(0, 0, screenW, screenH)   // usable region (Windows: monitor work area; Linux: whole screen)
    property real dpr: 1.0                                    // 1.3333 on the Linux display; 1.25 / 1.5 on Windows
    property point orbHome: Qt.point(-1, -1)                  // saved orb centre; (-1,-1) = default spot (bottom centre, 96 px up)
    property point pointer: Qt.point(-1, -1)                  // global pointer in stage coords, (-1,-1) = unknown (eyes wander)
    // ---- environment
    property string fontFamily: "sans-serif"                  // BloomFont.family
    property bool visible: true                               // false when hidden/locked/other session: stage stops painting
    property bool screenLocked: false
    property bool iconFont: false                             // Material Symbols Rounded present
    // ---- input mask: stage fills these; host turns them into a click-through mask
    property var hitItems: []                                 // [Item]: Linux (Region { item: })
    property string hitRects: "[]"                            // JSON [[x,y,w,h]|[x,y,w,h,"e"],...] stage coords: Windows (bridge.setMask)
    // ---- keyboard
    property bool keyboardWanted: false                       // a text field / panel needs keys
    property bool keyboardExclusive: false                    // password / confirm: take keys even if it steals focus
    // ---- host -> stage requests (signals the host emits)
    signal focusRequested()                                   // hotkey or tray: open the typing pill
    signal menuRequested()                                    // Ctrl+, / tray "Settings": open the orb menu
    signal screenChanged()                                    // geometry/dpr/work area changed: re-pick pill side, clamp the orb
    // ---- stage -> host calls (override; defaults are no-ops)
    function orbMoved(cx, cy) {}                              // persist after a drag (logical px, stage coords)
    function openSettings(section) {}                         // section id as in SettingsWindow ("" = last)
    function intent(kind, data) {}                            // see intent kinds below
    function copyText(text) {}                                // clipboard
    function openPath(path) {}                                // "Show in folder", "Open"
    function openUrl(url) {}
    function orbPx(settingSize) { return Math.round(settingSize * 184 / 112) }   // ui.orbSize (80..160) -> orb diameter
}
// intent(kind, data) kinds (the host maps each to the existing ui function):
//   "submit"   {text}                typed request                      -> ui.sendText / client cmd
//   "confirm"  {id, ok, always}      permission pill                    -> ui.answerConfirm
//   "review"   {id, do}              "cancel" | "now" | "wait"          -> cmd review
//   "secret"   {id, value|cancel}    password / bank code               -> stack.secret answer
//   "elevate"  {id, do}              skip | copy | done                 -> stack.elevate answer
//   "card"     {kind, id, name, arg} any card action button            -> ui.cardAction(what, arg)
//   "stop"     {}  "pause" {}  "resume" {}  "step" {do: next|skip|stop}
//   "pick"     {id, index}           A choice / which repo / model      -> existing pick command
//   "menu"     {id}                  quick | model | jobs | cost | settings (settings also calls openSettings)
//   "dismiss"  {}                    Esc / click-away
//   "mute"     {on}                  mic switch
```

### 3.2 API v1: `BloomStage.qml`

```qml
// shell/bloom/BloomStage.qml
Item {
    id: stage
    // required inputs
    required property var ui                    // the host's root state object (shell.qml root / bar.qml root); read-only use
    required property BloomHost host            // adapter above
    // optional inputs
    property bool active: host.visible && !host.screenLocked     // painting on/off (section 1.7)
    property int  idleFps: 30                   // Windows passes root.calm ? 12 : 30
    property bool offscreen: false              // software canvas + fixed time step (stills/tests)
    property real fixedDt: 0                    // seconds; > 0 for deterministic stills
    property var  beatOverride: null            // a prototype-style beat object: renders it instead of BloomState (design tests, stills)
    // outputs (read-only)
    readonly property var  beat: beatOverride || state.beat       // {id, group, scene, label, text, sub, value, glyph, figure, rows, actions, panel, input, secret, countdown, progress, qr, cover, transport}
    readonly property string beatId: beat ? beat.id : "resting"   // prototype beat name, lower-cased with dashes ("pairing-scan")
    readonly property real orbD: host.orbPx(ui.orbSize)
    readonly property point orbCenter                              // stage coords, clamped inside host.workArea
    readonly property string pillSide                              // "right" | "left" | "top" | "bottom"
    readonly property bool menuOpen
    readonly property bool typing                                  // pill input is open
    readonly property var hitItems                                 // mirrors host.hitItems (same array)
    readonly property string hitRects                              // mirrors host.hitRects
    readonly property real clock                                   // seconds (shared animation clock)
    // methods
    function openTyping()                       // same as host.focusRequested
    function openMenu(on)                       // programmatic menu open/close
    function closeAll()                         // Esc: menu, input, pill (pill that needs an answer stays)
    function snapshotBeats()                    // returns the list of beat ids this build can draw (for the test sweep)
    // signals
    signal intent(string kind, var data)        // forwarded to host.intent(kind, data) too; connect either one
    signal beatChanged(string id)
    signal settingsRequested(string section)    // also calls host.openSettings
    signal orbDragged(real cx, real cy)         // live while dragging
    signal orbDropped(real cx, real cy)         // also calls host.orbMoved
}
// Accessibility contract (both hosts): orb Item has Accessible.role Button, name "Nimbus orb, <beat label>";
// pill has Accessible.role Pane + live name = label + text; each action button is Accessible.Button with its text;
// the input is Accessible.EditableText "Ask Nimbus anything". Tab order: input, actions left-to-right, orb.
// High contrast: when ui.hc, BloomStage uses solid black pill fill, 2 px white outline, no strand glow, tint from ui.cyan.
// Keyboard: Enter submits, Esc closeAll(), Ctrl+, opens menu, arrow keys move between menu beads, Enter/Space chooses.
```

### 3.3 Windows-side adapter (Windows builder's file, spec)
`windows/WinBloomHost.qml` is a `BloomHost` whose `screenW/H`, `workArea`, `dpr` come from `bridge.screenInfo()` (new bridge slot,
returns JSON; `win_dpi.screen_dpr`), `hitRects` change -> `bridge.setMask(hitRects)`, `keyboardWanted` -> `bridge.setKeys(on, exclusive)`,
`orbMoved` -> `bridge.saveOrb(cx, cy)` (reuses the existing position store), `openSettings` -> existing `fullSettingsOpen/settingsSection`,
`intent` -> the same `bridge.sendCommand(...)` calls bar.qml uses now. Until `shell/bloom` lands, the builder can develop against
the stub `BloomStage` (commit 1 of the shared builder renders only the orb and an empty pill).

## 4. First gap list

Design gaps (from the hand-over, still open):
1. Not designed: onboarding wizard (stays its own window in v1), desktop widgets themselves, subtitles (`Subtitles.qml`), pointer
   guide / target ring (`CursorGuide`, `TargetRing`), region select, voice-click badges, the always-visible island strip, the Windows bar.
2. High contrast, keyboard focus, Accessible names: specified in section 3.2, not yet drawn. HC pill/panel look needs a design pass.
3. Settings: provider/hotkey/integration lists in `SettingsData.js` are samples; wallet, appearance, learned, profiles were cut at 30
   rows; multi-select shown as text; "settings grows out of the orb" animation is not ported in v1.
4. Right-click / hold, wheel scroll, settings open/close and pointer-follow never exercised live in the prototype.

Source gaps (found while mapping, section 2):
5. No `weather` / clock card kind: weather and "8 hours ahead" must be parsed from `info` payloads or the daemon must add typed fields.
6. "No network" vs "Offline": the daemon only sends offline. Same for "Copying a voice" (weak), "A choice" (no single pick event), `Marking up a screenshot`
   (strokes need a pill-side drawing surface; today it is `ShotAnnotator.qml` over the screen).
7. Eyes following the pointer: Linux layer-shell gives no pointer outside the mask; needs the Hyprland cursor poll. Windows: `GetCursorPos` via bridge.
8. `ui.orbSize` range/default: prototype orb is 184 px, today 112. Mapping in 1.6 is a guess; the user wants it adjustable.
9. Multi-screen: today `homeScreen` only; the Bloom overlay must follow the orb across screens (Windows: `plan_orb_window`, `pick_area`).
10. Windows: a full work-area transparent window may defeat `exclude_from_capture` tuning and games' exclusive fullscreen; needs a live check. Also `WS_EX_NOACTIVATE` toggle for keyboard.
11. Windows build pipeline: `shared_components()` ignores subfolders; installer must ship fonts and `bloom/`.
12. Morph test harness (`tests/morph/shell_harness.py`) assumes the capsule; 4 baseline failures in `test_shell_morph.py`, 1 in `test_win_ui_parity_host`, 1 error in `test_quiet_wiring` (not compared with baseline). Builders must compare against baseline, not fix them.
13. Font file name has commas (`GoogleSansFlex-VariableFont_GRAD,ROND,...ttf`): rename on copy to `GoogleSansFlex.ttf` to keep Inno Setup and URLs simple; confirm OFL text accompanies the font.
14. Confirmations: any prototype row that says "Allow once / Always" must follow the consent rule (a switch is consent): only deletes, payments, messages to unnamed people, public posts, system-destructive commands ask. BloomState must not add extra confirms.
15. Canvas cost has not been measured in the real shells; section 1.7 budgets are targets.
