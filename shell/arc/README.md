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
| `ArcFullView.qml` | the large round panel (middle-click the orb) |

```qml
ArcView { scene: "thinking"; seq: 0; micLevel: 0; speakLevel: 0; reducedMotion: false; preset: "auto" }
```

Tests: `node tests/arc/sim.test.js`, `python3 tests/arc/test_arcview.py`, `python3 tests/arc/test_controller.py`.
Render a scene offscreen: `python3 tools/render_arc.py --scene thinking --size 360 --seconds 3 --gif`.
