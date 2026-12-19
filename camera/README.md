# Nimbus camera core

One broker (`camera.get_broker()`) owns the camera. Features never open it: they take a lease, and the lease only
exists when the user has turned that feature on.

Privacy rules, all enforced in code and tests (`python3 -m unittest discover -s tests -k camera`):

- Nothing opens at import or boot. The device opens on the first lease and closes 1.0 s after the last.
- A lease needs: kill switch clear, the feature granted in `camera.consent`, a camera, and a working indicator. If the
  indicator cannot be emitted the camera does not open. The indicator goes out before the first frame can be read.
- Frames live in a 4-deep in-memory ring and expire by age. They are never written, logged or pickled.
- Frames stay local. A cloud model is used only if the user enabled it for that feature after a notice naming the model
  and host. Then the lease turns amber and every call emits "Sending this frame to <model> on <host>".
- "camera off" (and variants) is handled before any model call and survives restarts until the user turns it back on.
- No face recognition. `camera/enroll.py` is a stub that raises.

Writing a feature: copy `camera/features/_example.py` to `camera/features/<id>.py` (no leading underscore), fill in the
`FeatureSpec`, and keep `run(ctx, text)` to `with ctx.broker.lease(id, purpose) as lease:` plus `ctx.vision.ask(...)`.
`camera.features.discover()` imports every such file; one that fails to import is skipped.
Optional heavy libraries (opencv, mediapipe, onnxruntime, pytesseract) are imported lazily with an install hint.

Config: `~/.config/nimbus/camera.json` (device, width, height, max_fps, ttl_s, hotkey). It cannot enable a feature.

## Gestures (`camera/features/gesture_keys.py`, `camera/gesture_logic.py`)

Hold-to-fire hand signs. Off until the user enables it; the only continuous loop (10 fps, CPU MediaPipe). Open palm for 1 s
arms it for 8 s; then thumbs up (confirm, never a delete or money prompt), thumbs down (deny), open palm (stop speech),
fist (mute), pointing up (next), peace (previous), each held 0.8 s with a 1.5 s cooldown. Stops after 15 idle minutes, on
"gestures off" and on "camera off". Needs `pip install mediapipe` and `gesture_recognizer.task` in the config `models/`
folder (neither is downloaded for you). The daemon never writes `gesture` events to its log. `FeatureSpec.open_phrases`
lists phrases that may run without consent (turning off, explaining); they cannot open a camera.

Air draw (`camera/features/air_draw.py`, maths in `camera/airdraw_map.py`): index-finger drawing from hand landmarks only (needs
`pip install mediapipe`, never installed for you). Strokes are `draw` events with `shape: "path"`; the live fingertip is the
`airpointer` event; the Island pill is a quiet `airdraw` card. `FeatureSpec.live_phrases` + `is_live` let a running feature
claim follow-up phrases ("stop drawing", "blue pen") without hijacking them when it is off.

Features built on the core:

- `call-check` (`camera/features/call_check.py`, numbers in `camera/framing_metrics.py`): "check my camera" leases 3 s at
  5 fps, measures the median frame and gives up to 3 tips. "show me" adds a self-view for at most 15 s. Needs a face
  detector: OpenCV (`pip install opencv-python-headless`) unless a test or user sets `call_check.DETECTOR`.

## Maker helper (`camera/features/maker_helper.py`, `camera/maker_session.py`)

Step-by-step cooking, workshop and hardware help that looks only when asked. A session (ordered steps and the current step)
lives in memory and ends on "end session", the kill switch, or turning the feature off. Each check phrase takes one 1 s lease,
asks the vision model with the current step, then lets go; nothing is ever read between checks. Session phrases such as
"next step" only match while a session is live, so they never swallow other commands. Doneness answers are suggestions, protein
dishes end with "Use a thermometer for meat.", and electrical or gas clearance is never given.

Phone lens (`camera/phone_lens.py`, docs/phone-lens-integration.md): the paired phone can act as a one-photo camera. The PC
asks, the phone taps "Take photo" (its own camera app), and the photo arrives as a one-shot external source on the broker
(`register_external_source`, then `with broker.use_external(src):`). A feature uses it with the same `lease()` and `frame()`
calls; `frame()` works once. Nothing is saved, metadata is stripped, and the kill switch ends it.

## Presence (`camera/features/presence_pause.py`)

"pause when I leave" / "watch for me leaving" starts it, "lock when I leave" adds the lock option, "stop watching" ends it.
One look per second, faces counted (MediaPipe, else OpenCV Haar; neither installed gives an install hint and nothing is
installed for you). Away 20 s (setting `away_s`, 10 to 120) pauses media and mutes speech through `tts_mute` events; lock
after 120 s only if asked. Resumes only what it paused, after 3 s of you staying. It never unlocks, stores nothing and has
no network code. The Island pill and toast are `shell/PresencePill.qml` and `shell/PresenceCard.qml` (Linux Island only so far;
`windows/bar.py` copies the files but `windows/bar.qml` does not host them yet).
File-based features: `camera/features/reframe_track.py` (analysis in `camera/reframe_track.py`) works on a video file, not the
live camera, so it takes no lease and shows no camera pill, but it still needs its `reframe-track` toggle and respects "camera
off". Buttons on its card go through `register_card_action` (see `router.card_action`). A phrase that another skill also
understands can set `defer_when_off=True`, so users who have not enabled the feature keep the old behaviour.

Privacy ledger: `camera/ledger.py` keeps counters only (feature, day, leases, seconds, cloud seconds, last used) from the
broker's `add_observer` hook. In memory by default; `ledger_persist` in camera.json (or the Settings toggle) writes a daily
rollup to `~/.config/nimbus/camera_ledger.json`, mode 600. `camera/features/camera_ledger.py` answers "what used the camera",
"camera status", "run a camera self test" and "clear camera history" (it has `uses_camera=False`: no lease, no consent toggle).
