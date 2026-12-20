"""The one user setting for how often Nimbus asks: `ask_before` in config.json.

"deletes" (default, shown as "Deletes only"): Nimbus asks only before deleting things (see safety/ask.py). Everything
else just runs. Sending and posting keep their short review pause (a countdown with Cancel), which is not a question.
"more": the old behaviour, additionally asks before any outgoing message, any install, any write outside the folders
the user has granted, and the rest of the old "extreme" list.

Older values migrate: "extreme" (the old default) and a missing value both mean "deletes"; `ask_deletes: true` (the
oldest switch) means "more".
"""
from __future__ import annotations

DELETES = "deletes"
MORE = "more"
EXTREME = DELETES   # the old name of the default; kept so older imports keep working
MODES = (DELETES, MORE)
KEY = "ask_before"
LABELS = {DELETES: "Deletes only", MORE: "More"}
DESCRIPTIONS = {
    DELETES: "Ask only before deleting things: files, folders, the trash, disks, emails, accounts, repos, apps, databases",
    MORE: "Also ask before sending messages, installing apps, writing outside your granted folders and other risky steps",
}
LABEL_ASK_BEFORE = "Ask before"


def normalize(value) -> str | None:
    """A mode from user input or a UI payload; None when it is not one. The old "extreme" means "deletes"."""
    if isinstance(value, bool):  # the old checkbox
        return MORE if value else DELETES
    if isinstance(value, str):
        v = value.strip().lower()
        if v == "extreme":
            return DELETES
        if v in MODES:
            return v
    return None


def get_mode(cfg: dict | None) -> str:
    """The mode in force for a config dict. Unknown or missing values fall back to deletes (the quiet default)."""
    if not isinstance(cfg, dict):
        return DELETES
    m = normalize(cfg.get(KEY))
    if m:
        return m
    if cfg.get("ask_deletes") is True:  # the oldest switch from the settings panel
        return MORE
    return DELETES


def migrate(cfg: dict, save=None) -> bool:
    """Rewrite an old stored value ("extreme", or only `ask_deletes`) to the current one. True when something changed."""
    if not isinstance(cfg, dict):
        return False
    want = get_mode(cfg)
    if cfg.get(KEY) == want and "ask_deletes" not in cfg:
        return False
    cfg[KEY] = want
    cfg.pop("ask_deletes", None)
    if save is not None:
        save(KEY, want)
    return True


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
