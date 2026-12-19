# The hero orb

Nimbus idles and works as a single orb. There is no pill, no ring and no background disc: the arc animation is
the object, with a soft glow that fades to nothing. Click the orb (or press the hotkey) and it opens into the
full command bar; the bar folds back into the orb a few seconds after the task ends, on Esc, or when you click away.

## What the orb shows

Every state is an arc scene: listening follows the microphone, thinking is the orbiting knot, steps such as
screenshot, click and type have their own motion, speaking follows the voice, then done, error and the review
countdown. A one-line caption can fade in under the orb (the current step, "Done", an error). It has no box.

Hover the orb while Nimbus is working or listening to get a small stop button. Esc stops, and so does holding the
orb for half a second. Right-click puts the orb back in its default place, middle-click opens the arc full view,
and dragging moves it (the position is remembered).

## Settings, Look

Open Settings and pick the Look tab. These are saved in `settings.json` next to `orbCX` and `orbCY`.

| Setting | Key | Default | What it does |
| --- | --- | --- | --- |
| Orb only | `heroOrb` | on | Idle and working show only the orb. Off brings back the old pill. |
| Always show the bar | `alwaysShowBar` | off | Keeps the full command bar on screen. The size and shade options dim while it is on. |
| Orb size | `orbSize` | 112 | 80 to 160 logical px in steps of 8. The orb on screen resizes as you drag the slider. |
| Adapt to the wallpaper | `orbAdaptiveShade` | on | A faint shade behind the orb keeps it readable on bright wallpapers. Off uses a fixed 0.40. |

Sizes are logical pixels, so they scale with the screen DPI. Out-of-range or odd values are snapped to the nearest
step and clamped to 80..160. Reduced motion follows the existing `reducedMotion` setting and `NIMBUS_REDUCED_MOTION`.

## Looking at it without a screen

`tools/render_orb.py` renders offscreen and never opens a window.

    python3 tools/render_orb.py --sheet --out /tmp/orb          # every state on dark, mid and bright
    python3 tools/render_orb.py --scene thinking --bg bright    # one scene, frames land in --out
    python3 tools/render_orb.py --scene speaking --level 0.7 --mp4
    python3 tools/render_orb.py --scene thinking --bg wallpaper.jpg --orb 128

`tools/render_session.py` drives the real `shell/shell.qml` (Quickshell stubbed) through a whole session and encodes an MP4
at real size on a wallpaper (frames are timestamped, so the video plays at the speed the shell actually ran):

    python3 tools/render_session.py --wall wallpaper.png --story full --out /tmp/sess    # idle, click, expand, type, run, speak, done, collapse
    python3 tools/render_session.py --wall dark --story voice      # hands-free: the bar never opens, the orb shows every step
    python3 tools/render_session.py --wall bright --story review   # the review-pause countdown on the orb
    python3 tools/render_session.py --wall mid --story error|cards [--reduced]

During a review pause the orb switches to the countdown scene (a drained rim plus a heart that ticks once a second).
The art spans 1.3 x the orb size (`FILL` in ArcHero.js) so the globe itself reads at about 0.74 of `orbSize`.
On a bright wallpaper the faint shade deepens a little (it stays a gaussian, never an edge) and the caption turns to dark ink.

Tests: `python3 tests/orb/test_look_panel.py` (settings logic and the Look page) and
`python3 tests/orb/test_render_orb.py` (the render tool, no hard edge on any backdrop, reduced-motion stillness).
