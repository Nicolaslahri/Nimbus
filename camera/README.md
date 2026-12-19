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

## Maker helper (`camera/features/maker_helper.py`, `camera/maker_session.py`)

Step-by-step cooking, workshop and hardware help that looks only when asked. A session (ordered steps and the current step)
lives in memory and ends on "end session", the kill switch, or turning the feature off. Each check phrase takes one 1 s lease,
asks the vision model with the current step, then lets go; nothing is ever read between checks. Session phrases such as
"next step" only match while a session is live, so they never swallow other commands. Doneness answers are suggestions, protein
dishes end with "Use a thermometer for meat.", and electrical or gas clearance is never given.
