"""Settings > System > "Install missing parts": which optional Python packages (and the Tesseract program) are not
installed, and one Install button per option. The package knowledge lives in optional_parts.py.

Commands:
  parts_state                 -> event parts_state {groups[{id, title, detail, state: ok|missing|installing|failed, missing[], can_install, hint, error}],
                                                     missing_count, installing}
  parts_install {id}          -> starts that option's install in the background; every change (started, finished, failed) is a parts_state
                                 event. `id` is one of the group ids above; anything else is answered with the state and an `error` field.

Looking opens nothing and imports nothing. Installing runs pip (or winget for Tesseract on Windows) only for the option the
user pressed Install on, only from this command, which only the local Settings page sends. No secret passes through here.
"""
from __future__ import annotations

import optional_parts


def _state(daemon, error: str = "") -> None:
    st = optional_parts.status()
    if error:
        st["error"] = error
    daemon.emit("parts_state", st)


def cmd_parts_state(daemon, payload: dict) -> None:
    optional_parts.set_notifier(lambda: _state(daemon))      # installs finish later: the page is told when they do
    _state(daemon)


def cmd_parts_install(daemon, payload: dict) -> None:
    optional_parts.set_notifier(lambda: _state(daemon))
    err = optional_parts.install(str(payload.get("id", "")))
    if err:                                                   # nothing started: say why, with the current state
        _state(daemon, err)


COMMANDS = {"parts_state": cmd_parts_state, "parts_install": cmd_parts_install}
