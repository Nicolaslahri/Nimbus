# Drawing v2

What the model can draw on the user's screen, how targets are found, and how the pieces fit.

## Model API

`{"do":"draw", ...}` takes one shape or `shapes:[...]`. `{"do":"draw_edit","id":"d3","patch":{...}}` changes one,
`{"do":"clear_drawing"[,"id"|"group"]}` removes. Results are JSON: `{"ok":true,"ids":["d1"]}` or
`{"ok":false,"why":"..."}` (target not found, off-image px, bad field). Nothing is ever drawn at 0,0.

Shapes: text arrow line circle ellipse box rbox underline highlight badge callout spotlight blur ink measure label.
Anchors (`at`, `to`): `{"n":12}` page element, `{"mark":"m7"}` a11y control, `{"win":"active"}`,
`{"text":"Save","near":[x,y],"nth":2}` OCR word box, `{"px":[x,y]}`. v1 `x,y,x2,y2,r,w,h` still work.
Tutorials: shapes sharing `group` with `step` 1..n; clicking the target, "next", or the chip advances.

## Python (`drawing/`)

| module | job |
| --- | --- |
| `schema.py` | validate and normalise (v1 upgrade, batch, `apply_patch`) |
| `anchors.py` | resolve an anchor to a `Box`; OCR fuzzy match; snap px to a real box within 40 px |
| `geometry.py` | `Box`, `Monitor`, `ShotMap` (screenshot px <-> layout points, ultrawide seam split), majority monitor |
| `layout.py` | spec + boxes -> primitives (paths with length, cards, text, discs, dim) and hit rects (cap 64) |
| `store.py`, `tutorial.py` | live drawings, steps, window hide with 10 s grace, context lines for the model |
| `engine.py` | `DrawEngine`: draw / edit / clear / step / voice / overlay callbacks / pen; emits `draw2` events |
| `follow.py` | window moves (Hyprland socket2), page scroll pushes, a11y re-resolve, 300 ms poll fallback |
| `pen.py`, `blur_capture.py`, `commands.py`, `prompt.py`, `providers.py`, `host.py` | pen mode, real pixel blur, voice, prompt text, source glue, nimbusd glue |

`draw2` events (daemon -> overlay): `upsert{d}`, `hide{id}`, `remove{id}`, `clear`, `pen{on,screen}`, `pen_finish`.
Overlay -> daemon: `draw_click{id,button}`, `draw_step{group,dir}`, `draw_expired{id}`, `ink_done{strokes}`, `pen_cancel`.
All geometry is absolute layout points; `shell/draw/DrawMap.js` maps to window-local (Windows also divides by dpr).

## QML (`shell/draw/`)

`DrawTokens.qml` is the only place colours and motion numbers live (python reads its `token:` lines).
`DrawShape.qml` draws one drawing (shared by Linux and Windows), `StepChip.qml`, `InkLayer.qml` (pen mode),
`DrawOverlay.qml` is the Linux host: one layer-shell window per monitor, mask built from the drawings' hit rects,
so clicks anywhere else reach the apps below. `windows/draw_overlay.qml` + `windows/draw_hits.py` are the Windows host.

## Render harness

`python -m drawing.harness.render drawing/harness/scenes/basic.json out.png [--grab-ms N] [--reduce-motion]`
renders a scene (the model's actions) over a synthetic app window with the real QML. Scenes live in
`drawing/harness/scenes/`.

## Not verified here

Needs a real session: Quickshell `Region`/`Variants` mask on Hyprland, tablet pressure, Windows `QWindow.setMask`
hit-testing (spike first; fallback in `windows/draw_hits.py` docstring), Windows monitor-name match between
nimbusd and Qt, the extension ops (`draw_anchor`, `draw_rects`; reload the extension: version 0.4.0).

## Windows parity (windows/)

- `draw_dpi.py`: `enable_pmv2()` must run before PySide6 windows and before UIA/comtypes (first lines of `bar.py` and
  `nimbusd.py`); `DprWatcher(app, overlay.draw_screens)` re-reads each screen's rect and DPR when scaling or monitors
  change (`DrawScreen.refresh()` re-maps paths and resends the click rects).
- `draw_hits.py`: `DrawScreen` per monitor. Click route is the spike flag `NIMBUS_DRAW_HITS=mask|windows` (default
  `mask`, QWindow.setMask; `windows` = pooled tiny alpha-1 hit windows, cap 64, the step chip is split into Back / Next
  by click position). Set `DrawScreen.pen_host = ink_window.PenHost(app, send, provider=draw_dpi.screen_rect)` once.
- `ink_window.py`: pen mode window (same `ink_done` / `pen_cancel` contract, strokes in physical px), created and
  destroyed per pen session. Uses the named screen (the engine's crop origin depends on it), else the monitor under the cursor.
- `follow_win.py`: `win_sources()` (DWM frame bounds, foreground window), `WinEventSource` (the win_events hook with
  30 Hz drag coalescing), `UiaResolver` stub (mark re-resolve is off until it is written).
- Wiring still to do in `bar.py` (not part of this part): call `enable_pmv2()` first, create `DprWatcher`, set `pen_host`,
  start `WinEventSource(tracker.on_window)`, pass `provider=draw_dpi.screen_rect` to `DrawScreen`.

Untested on a real Windows machine: hit testing on both routes (and which one works), alpha-1 windows being hit-tested,
PMv2 effect on `GetWindowRect` / UIA rects, DWM bounds, SetWinEventHook thread, Windows Ink pressure, monitor-name
match (`\\.\DISPLAYn` from Win32 vs Qt's `QScreen.name()`), pen window focus / Esc. Offscreen tests: `tests/test_windows_drawing.py`.
