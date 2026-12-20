# Bloom: what is not done, ranked

Written at the final review of branch `agents/bloom`. Stills are in `/mnt/DriveD/Projects/Nimbus-wt/bloom-shots/final/` (linux, win, settings, proto). Everything below was checked offscreen only.

## 1. Never run for real
- No real Wayland session: the click-through mask, layer-shell placement, the keyboard focus hand-off to the typing pill, and the 20 s idle eyes were only driven by the offscreen harness with Quickshell stubbed.
- No real Windows: the bar, the work-area/taskbar maths, mixed-DPI drops, click-through, the always-on-top and capture-exclusion flags, and autostart were only run through a Linux Qt with a mock monitor.
- No real daemon: every state is fed by hand-made events. Real event order, timing and odd payloads (long text, missing fields) are untested.
- Nothing was tried with a real mic, real media player, real phone pairing or real review-pause countdown.

## 2. Likely wrong or unverified
- Windows orb looks wrong in the stills: a large, flat, washed-out disc with a hard coloured fringe (cyan, red, yellow, blue) instead of the Linux lattice globe. It may be an artefact of grabbing a transparent window offscreen, or the Windows path may draw the orb differently. Needs a look on a real Windows desktop before anything else on this list.
- Windows orb is also much bigger in the 1.5x stills than the Linux one in the 1.3333x stills.
- Drop position on mixed-DPI desktops: the old fix (orb lands under the pointer when dragged across monitors with different scaling) was lost when bloom replaced the window-moving code. Bloom's own QML drag has not been checked for it. The three Windows drop tests that covered it were removed.
- `orb.test_drag` has one failing test (`test_drag_landing_clamps_like_the_drop`). It fails the same way on `origin/integ/final`, so it is old, but it is still red.
- `tests/morph/test_shell_morph.py` was not run.
- A Windows ordering note: the single-instance forwarding and the new hotkey alternatives came in through the merge and are covered by tests, but not by a real second launch.

## 3. Not wired to real state
- Pairing QR in the stills is stub data (a checker). The real QR path was not drawn.
- Media cover: the record spins with a stub colour wheel; real cover art loading is untested.
- Review pause, permission and password pills render, but the answers (Deny, Allow once, Post now, Not now) were only checked as intents in tests, not against the real daemon.
- Orb menu: five beads render. Quick actions is the only one with a visible label in the still; the others are not named until hover. Hover labels were not captured.
- Settings pages show their empty or loading state (Voice is greyed with a spinner, Integrations has no servers, System has no health check) because no daemon fed them. Their real data is the old pages' wiring, unchanged and untested here.

## 4. Visually off against the prototype
- Linux idle still shows the globe, not the eyes: the eyes only appear after 20 s of rest. A separate still (`linux/18_idle-eyes.png`) forces them. They look right (two dotted pills with a highlight) but the prototype eyes blink and look around more; only a static frame was compared.
- Answer pill placement works both sides (`19`, `20`): it flips left of the orb when the orb is on the right edge and right when it is on the left. Not tested near top or bottom edges.
- Settings window: on Privacy and System the page repeats its own title ("Privacy" under the big "Privacy"). The prototype study did not.
- Settings window: the prototype has the orb rail follow the section; the real one does (scene per section) but only one frame per page was captured.
- Offline and muted notices, and the dimmed idle orb, were not rendered.
- High contrast: dropped on purpose, not checked.

## 5. Prototype states added after f849350 that are not ported (states 91 to 166)
This tree only holds the 81-beat prototype; the later states live outside it and none are ported:
- onboarding (first meeting, tour, set-up steps in the orb)
- care figures (breaks, water, posture, sleep and similar beads figures)
- modes (focus, meeting, game, quiet) and the mode switch
- notices (offline, muted, update ready, low battery, and the like)
- more cards (calendar, mail, list, steps, file results, diff, price)
- widgets that sit on the desktop, can be dragged freely, and can be hidden one at a time or all at once from a bead on the orb menu
The orb menu currently has five beads and no hide-widgets bead; the desktop widget layer is still the old one and does not know about bloom.

## 6. Not implemented
- No Classic look exists any more (by decision): bloom is the only bar on both hosts.
- Windows: no per-monitor orb memory (which screen the orb lives on after a restart or a monitor unplug).
- Tiling Wayland compositors: the stage is one full-work-area layer; behaviour under Hyprland or Sway with several outputs is untested.
- Reduced motion and text-scale are covered by a test on Windows only; Linux has no equivalent still.

## 7. Risks
- The stage draws a full-screen transparent layer on both hosts. Idle it drops to 12 fps (tested for cost with `test_bar_perf`), but GPU use on a real compositor is unmeasured.
- Merging `origin/integ/final` took bloom's side wherever the old window code was involved. Any integ/final fix that touched `WindowMover`, `place`, `fill_to_image` or `mean_luma` is gone.
- The stills harness now scales crop rectangles by the device pixel ratio (they used to be blank when `QT_SCALE_FACTOR` was set). Other callers of the harness `snap` with a rectangle behave the same when no scale factor is set.
