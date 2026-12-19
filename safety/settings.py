"""The one user setting for how often Nimbus asks: `ask_before` in config.json.

"extreme" (default): ask only for the extreme list in safety/risk.py.
"more": additionally ask before any outgoing message, any delete (trash included), any install and any write
outside the folders the user has granted. Matches the old `ask_deletes: true` switch, which still maps here.
"""
from __future__ import annotations

EXTREME = "extreme"
MORE = "more"
MODES = (EXTREME, MORE)
KEY = "ask_before"
LABELS = {EXTREME: "Extreme only", MORE: "More"}
DESCRIPTIONS = {
    EXTREME: "Ask only for payments, permanent deletes, messages to people you did not name, public posts and system-wide danger",
    MORE: "Also ask before sending messages, deleting anything, installing apps and writing outside your granted folders",
}
LABEL_ASK_BEFORE = "Ask before"


def get_mode(cfg: dict | None) -> str:
    """The mode in force for a config dict. Unknown or missing values fall back to extreme (the quiet default)."""
    if not isinstance(cfg, dict):
        return EXTREME
    v = cfg.get(KEY)
    if isinstance(v, str) and v.strip().lower() in MODES:
        return v.strip().lower()
    if cfg.get("ask_deletes") is True:  # the old switch from the settings panel
        return MORE
    return EXTREME


def normalize(value) -> str | None:
    """A mode from user input or a UI payload; None when it is not one."""
    if isinstance(value, bool):  # the old checkbox
        return MORE if value else EXTREME
    if isinstance(value, str) and value.strip().lower() in MODES:
        return value.strip().lower()
    return None


def set_mode(cfg: dict, mode, save=None) -> str:
    """Change the mode in `cfg` (and persist through `save(key, value)` when given). Returns the mode now in force."""
    m = normalize(mode)
    if m is None:
        raise ValueError(f"ask_before must be one of {MODES}, not {mode!r}")
    cfg[KEY] = m
    cfg.pop("ask_deletes", None)
    if save is not None:
        save(KEY, m)
    return m
