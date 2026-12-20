# Nimbus Orb Duet

Run `python design/orb-duet/launch.py` with PySide6 6.6 or newer. The sample
runs in its own QML engine. It never reads the microphone, files or daemon.

The first sequence demonstrates listening, speech input, thinking, document
scanning, a spoken reply and completion. It continues with tool, media and
system examples. The text, levels, events and playback are simulated.

- Click the orb or use the arrow keys to skip between events.
- 3 replays the conversation. 4 starts at scanning and 5 starts at the reply.
- 1 opens the focus timer and 2 opens the player. Space pauses or resumes.
  Drag the inner ring to seek. Esc returns to the globe.

Events.qml uses isolated UI snapshots with ArcController to resolve the 40
events. Cue lengths are for the preview. One ArcView keeps particle continuity.
The shared shell/arc/ArcVoice.js supplies the voice formations. For testing,
set micInput or replyInput to 0–1 during the corresponding cue. A negative
value selects the synthetic envelope.

Run `python design/orb-duet/check.py` for the offscreen smoke test.
The handoff directory contains the separate Qt design boards.
