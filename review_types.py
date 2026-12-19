"""Frozen contract of the review pause (nobody edits this file after the design commit).

A "review pause" is the short hold between "Nimbus is about to do the final, hard-to-undo thing the user asked for"
and doing it: the pointer rests on the button, a countdown runs, the user may stop it or skip it.
"""
from __future__ import annotations

from dataclasses import dataclass, field

# Categories (config keys, detector output, UI labels). One place, so detect/core/ui/learn never disagree.
CATEGORIES = ("message", "email", "post", "submit", "calendar", "git", "bulk_delete", "command", "order_final")
DEFAULT_SECONDS = 5.0
MIN_SECONDS, MAX_SECONDS = 0.0, 10.0

# How a pause ended.
OUTCOMES = ("fired", "instant", "cancelled", "target_lost")
# Who or what ended it.
SOURCES = ("timeout", "request_phrase", "voice", "button", "key", "mouse", "esc", "stop", "setting_off", "target_changed")


@dataclass
class Target:
    """Where the pointer / highlight goes. Any of the three may be set; the hover module picks the best."""
    x: int | None = None               # layout (global) points, already converted with Screen.to_layout
    y: int | None = None
    w: int = 0
    h: int = 0
    element_n: int | None = None       # extension element number (web_click) when the final control is on a page
    selector: str = ""                 # extension CSS selector (web_click_selector)
    window: str = ""                   # window address, to know it is still the same window at fire time
    name: str = ""                     # accessible name of the control ("Send"), re-checked at fire time


@dataclass
class Candidate:
    """What detect returns for an action that deserves a pause."""
    category: str                      # one of CATEGORIES
    label: str                         # present-tense line for the pill: "Sending to Rahul…"
    short: str                         # noun for learning and settings: "send"
    target: Target = field(default_factory=Target)
    keyboard: bool = False             # final step is a key press (Enter), there is no button to rest on
    reason: str = ""                   # which rule matched, for logs and tests


@dataclass
class Ticket:
    """The state of one pause. core creates it; ui, hover, cancel, learn read it."""
    id: str
    cand: Candidate
    seconds: float
    t0: float = 0.0                    # time.monotonic() when counting started
    outcome: str = ""                  # one of OUTCOMES once resolved
    source: str = ""                   # one of SOURCES once resolved
    pointer: tuple[int, int] | None = None   # where the real cursor was parked (None: bridge highlight only)
