"""DrawStore: every live drawing's id, spec, anchors, resolved box and state, so the model can edit it by id and
python and the overlay never drift (the overlay reports draw_cleared / draw_expired / draw_step back)."""
from __future__ import annotations

import time
from dataclasses import dataclass, field

from .anchors import Resolved
from .geometry import Box, ShotMap
from .layout import Rendered
from .schema import apply_patch, describe_anchor

GRACE_S = 10.0   # a window-anchored drawing hidden by a window change comes back if the window returns within this

VISIBLE, HIDDEN, PENDING = "visible", "hidden", "pending"


@dataclass
class Drawing:
    id: str
    spec: dict
    at: Resolved | None = None
    to: Resolved | None = None
    rendered: Rendered | None = None
    screen: str = ""
    state: str = VISIBLE
    created: float = field(default_factory=time.time)
    expires: float = 0.0          # 0 = until dismissed
    hidden_at: float = 0.0
    hidden_reason: str = ""
    blur_src: str = ""
    fading: bool = False

    @property
    def shape(self) -> str:
        return self.spec["shape"]

    @property
    def group(self) -> str:
        return self.spec.get("group", "")

    @property
    def step(self) -> int:
        return self.spec.get("step", 0)

    @property
    def window(self) -> str:
        r = self.at
        return (r.window if r else "") or ""

    @property
    def follows(self) -> bool:
        anchored = self.at is not None and self.at.kind != "px" or (self.at is not None and self.at.snapped)
        return self.spec.get("follow", True) and (anchored or bool(self.window))


class DrawStore:
    def __init__(self, max_live: int = 40):
        self.items: dict[str, Drawing] = {}
        self.current: dict[str, int] = {}     # group -> the step on show
        self._n = 0
        self.max_live = max_live

    # ---- ids
    def new_id(self) -> str:
        while True:
            self._n += 1
            i = f"d{self._n}"
            if i not in self.items:
                return i

    def add(self, d: Drawing) -> Drawing:
        if d.id in self.items:
            self.remove(d.id)
        self.items[d.id] = d
        if d.group and d.step:
            first = min((x.step for x in self.group(d.group) if x.step), default=d.step)
            self.current.setdefault(d.group, first)
        while len(self.items) > self.max_live:  # oldest non-tutorial first
            old = min((x for x in self.items.values() if not x.group), key=lambda x: x.created, default=None) \
                or min(self.items.values(), key=lambda x: x.created)
            self.remove(old.id)
        return d

    def edit(self, id_: str, patch: dict) -> Drawing:
        """draw_edit: patch the stored spec (bigger/scale, dx/dy move, recolour, any field). Raises SchemaError on a bad
        patch and KeyError for an unknown id; the caller re-resolves and re-lays-out the drawing."""
        d = self.items[id_]
        d.spec = apply_patch(d.spec, patch)
        d.expires = 0.0 if d.spec.get("seconds") == 0 else d.expires
        return d

    def get(self, id_: str) -> Drawing | None:
        return self.items.get(id_)

    def remove(self, id_: str) -> Drawing | None:
        d = self.items.pop(id_, None)
        if d and d.group and not self.group(d.group):
            self.current.pop(d.group, None)
        return d

    def group(self, g: str) -> list[Drawing]:
        return sorted((d for d in self.items.values() if d.group == g), key=lambda d: (d.step, d.created))

    def groups(self) -> list[str]:
        return sorted({d.group for d in self.items.values() if d.group})

    def remove_group(self, g: str) -> list[str]:
        ids = [d.id for d in self.group(g)]
        for i in ids:
            self.items.pop(i, None)
        self.current.pop(g, None)
        return ids

    def clear(self) -> list[str]:
        ids = list(self.items)
        self.items.clear()
        self.current.clear()
        return ids

    def all(self) -> list[Drawing]:
        return sorted(self.items.values(), key=lambda d: d.created)

    def last(self) -> Drawing | None:
        return max(self.items.values(), key=lambda d: d.created, default=None)

    # ---- visibility
    def on_show(self, d: Drawing) -> bool:
        """Is this drawing meant to be on screen now (tutorial step current, not hidden)?"""
        if d.state != VISIBLE:
            return False
        return not (d.group and d.step and self.current.get(d.group) != d.step)

    def visible(self) -> list[Drawing]:
        return [d for d in self.all() if self.on_show(d)]

    # ---- lifetimes
    def expired(self, now: float | None = None) -> list[Drawing]:
        now = now or time.time()
        return [d for d in self.items.values() if d.expires and now >= d.expires and not (d.group and d.step)]

    def hide_window(self, addr: str, reason: str = "window", now: float | None = None) -> list[Drawing]:
        """The window a drawing was made over lost focus / moved workspace: hide, do not delete."""
        out = []
        for d in self.items.values():
            if d.window and d.window == addr and d.state == VISIBLE:
                d.state, d.hidden_at, d.hidden_reason = HIDDEN, now or time.time(), reason
                out.append(d)
        return out

    def restore_window(self, addr: str, now: float | None = None) -> list[Drawing]:
        now = now or time.time()
        out = []
        for d in self.items.values():
            if d.window == addr and d.state == HIDDEN and now - d.hidden_at <= GRACE_S:
                d.state, d.hidden_reason = VISIBLE, ""
                out.append(d)
        return out

    def drop_stale_hidden(self, now: float | None = None) -> list[str]:
        """Hidden longer than the grace: the window is not coming back, forget them."""
        now = now or time.time()
        gone = [d.id for d in self.items.values() if d.state == HIDDEN and now - d.hidden_at > GRACE_S]
        for i in gone:
            self.remove(i)
        return gone

    # ---- what the model is told
    def context_lines(self, shot: ShotMap | None = None, limit: int = 12) -> list[str]:
        """One line per live drawing: `d3 circle on mark m7 "Save" @ (412,88) 120x36 px`."""
        out = []
        for d in self.all()[-limit:]:
            on = describe_anchor(d.spec["at"]) if "at" in d.spec else "screen"
            if d.at and d.at.label and d.at.kind in ("mark", "n"):
                on += f' "{d.at.label}"'
            geo = ""
            b: Box | None = d.rendered.anchor_rect if d.rendered else None
            if b is not None and shot is not None:
                x, y = shot.image_point(b.x, b.y)
                geo = f" @ ({x:.0f},{y:.0f}) {b.w * shot.k:.0f}x{b.h * shot.k:.0f} px"
            extra = ""
            if d.group:
                total = len({x.step for x in self.group(d.group)})
                extra = f" [{d.group} step {d.step}/{total}{' current' if self.current.get(d.group) == d.step else ''}]"
            if d.state != VISIBLE:
                extra += f" ({d.state})"
            if d.spec.get("text"):
                extra += f' text "{d.spec["text"][:40]}"'
            out.append(f"{d.id} {d.shape} on {on}{geo}{extra}")
        return out
