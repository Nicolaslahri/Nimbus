# Review pause

A short hold before Nimbus does the final, hard-to-undo thing you asked for: send an email or message, post, submit a
form, accept an invite, merge or push, delete many files, run a destructive-looking command, or place an order (after
the payment card was approved). The pointer rests on the button, a pill counts down (5 s by default), then Nimbus clicks.

## Stopping it, or skipping it

| You want | Do |
|---|---|
| Stop this one | say "wait", "stop", "cancel", "ruko", "nahi" (also Devanagari), press Esc, click Cancel, or move the mouse more than 24 px |
| Skip it for this request | put it in the request: "just send it", "send it now", "no need to check", "seedha bhej do", "bina ruke bhej do" |
| Skip it right now | say "send now", "haan", "yes", "bhej do", press Send now |
| Skip the rest of a batch | say "send them all now" during the first pause |

By voice a bare "yes" / "ok" / "haan" does not skip the pause (the always-on mic hears the room); "send now", "bhej do" or typing "haan" does. A cancel word always counts. Once the countdown ends and the control is checked, the click is committed: a late "wait" is not taken (and not claimed).

Cancel beats "now" ("no wait, send it" cancels). A single Esc cancels the pause; Esc twice within a second still stops
the whole task. A payment approval card is never skipped by these phrases; only the pause after it is.

## Settings (config.json `review_pause`)

`enabled`, `seconds` (0 to 10, 0 = off), `categories` (message, email, post, submit, calendar, git, bulk_delete,
command, order_final, each on/off), `category_seconds` (per-category length), `hover` (move the pointer to the
button), `learn`, `mouse_tol_px` (8 to 200, default 24). Bad values fall back to the defaults.

Learning: after 5 "send now" answers in a row for one category the bar offers a shorter pause; after 5 request-phrase
skips it offers to turn the category off. It only suggests; nothing changes without your yes.

## How it is wired (for developers)

`review_pause.py` is the core; `review_detect.py` decides what deserves a pause, `review_hover.py` parks the pointer and
draws the ring, `review_cancel.py` adds the mouse source, `review_learn.py` keeps the counters. All are loaded lazily:
a missing one degrades to "no pause" or "no learning", never to a crash.

nimbusd.py hooks:

1. `review_pause.EMIT` / `ACTIVE_WINDOW` set after `emit` and `active_window_address` exist.
2. `Task.act`: `review_pause.before(self, a, windows)` after the `ask_deletes` block. A dry run returns "would pause 5 s before ...".
3. `discord_message`, `whatsapp_message`, `type_in(send=True)`: `review_pause.keyboard_pause(...)` right before the final Enter (and `before` skips these actions so they are not paused twice).
4. `Task.__init__` (`instant`, `pause`, `url`), `Task.hear(text, typed)`, `Task.answer_review`, `Task.esc` (one Esc cancels).
5. `Daemon.heard` and `Daemon.start` pass words spoken or typed while a pause is up to `Task.hear`.
6. stdin commands `review`, `review_settings` (partial patch, `{"forget": true}` wipes the learning), `review_suggest_answer`.
7. `emit("review_settings", ...)` at start-up; `_run_actions` catches `ReviewCancelled` (a `PermissionError`), ends the batch and tells the model "cancelled in the review pause by ...: do not retry unless the user asks".

Events: `review` {id, category, label, short, now_label, seconds, t0_ms, kind, rect, pointer, can_mouse_cancel,
instant_hint}, `review_end` {id, outcome, source}, `review_settings`, `review_suggest`. `review` is sent once the pointer
is parked (up to 1.2 s after the action was decided), so `t0_ms` is exactly when counting starts. `short` is the
category noun ("send"); `now_label` is the button text ("Send now").

State machine: ARMED -> HOVERING (pointer parks, countdown has not started) -> COUNTING (50 ms ticks: stop, cancel
signals, mouse, target check every 0.5 s) -> FIRING (last `verify()`; a moved button ends as `target_lost`). Never
paused: trivial actions, anything the detector returns None for, dry runs (they only describe the pause).
