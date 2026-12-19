# Nimbus UI foundation

- `Theme.qml`, `Motion.qml`, `Type.qml`, `Sfx.qml`: singletons (tokens). `Icon`, `FocusRing`, `Announcer`: shared types. All registered in `qmldir`.
- `c/`: components (`import "c"`; they import `".."` for tokens). Only QtQuick, QtQuick.Controls.Basic, QtQuick.Layouts, QtQuick.Shapes.
- `Gallery.qml`: every component. Render: `python tools/render_qml.py shell/ui/Gallery.qml --scheme dark --scheme light --scheme hc -o render`
  (`--fixture`, `--accent #hex`, `--scale 1.3`, `--width/--height`).
- Gotchas: do not name properties `onXxx`, `state`, `icon` (on Button-like), `currentValue`, or redeclare `signal moved()` on a Slider; Qt hangs or errors.
