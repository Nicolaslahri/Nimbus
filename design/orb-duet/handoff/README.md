# Nimbus UI handoff

Start with Orb-results.mp4 and Orb-results.png for the current widget designs rendered from Results.qml with illustrative data. The music spectrum follows playback state. Use the five settings and bar PNGs at 50% for logical sizing. QuietVoice.mp4 is a 60 fps software capture of the Arc engine with simulated speech. It has no audio track.

## Source mapping

The mockups follow the separate final worktree's settings and widget inventory. Look for shell/ui/Theme.qml, shell/SettingsApp.qml, shell/ui/*Page.qml, shell/WidgetView.qml and shell/ui/WidgetsPage. Keep the current model bindings, user actions, accessible names, translations and platform window behavior. The supplied patch targets the main checkout at 7fb4087. Review it as a reference before porting to another checkout. It covers the shared QML orb, result widgets and flat surfaces. It does not implement the settings mockups or the full gallery of pinned desktop widgets.

## Visual rules

Use #060b14 for the presentation canvas only. Floating widgets sit on transparent desktop windows. Surface #0b1321, dividers #243147, primary text #f0f5ff, secondary text #a1afc8, cyan #7ee6fb, violet #bca7ff, mint #89eacb. No background gradients. Keep readable flat surfaces for settings, permissions and comparisons. Keep focus indicators visible on light and dark desktops.

Use the installed UI sans font with tabular numbers and the bundled Material Symbols Rounded icons. Use 14–16 px body text, 11–12 px tracked state labels and at least 36 px pointer targets. At small orb sizes put secondary labels and controls immediately outside the circle. Keep drag, keyboard and click-through regions intact.

## Motion and data

Use the existing event priority in ArcController. The two input states share one formation and preserve their phase. Drive bar height from the level with quick attack and a slower release. Keep light steady. Let reply loops deform without brightening. Respect reduced motion. Suspend hidden renderers. The main checkout simulates reply levels. Only connect measured speech levels when the host exposes them.

For timers use the actual time left and duration. For music show elapsed time, duration and existing controls. Use separate rings for CPU, RAM and storage. For agenda mark scheduled events, for weather show the local daylight span, for notes mark real checklist progress if available. Hide a progress track when there is no meaningful measurement. Preserve existing pause, cancel, next, previous, review and dismissal behavior where supported.
