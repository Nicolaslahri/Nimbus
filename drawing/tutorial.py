"""Step-by-step tutorials: shapes sharing a `group` with step 1..n. Only the current step is on screen."""
from __future__ import annotations

from .store import DrawStore, Drawing


class Tutorial:
    """Group/step state machine over a DrawStore. Only the current step of a group is on screen; stepping past the
    last step finishes the tutorial and clears its group. `on_step_start(drawing_id)` (optional) is called for each
    drawing that becomes current, so the engine can re-resolve its anchor against the page as it is now."""

    def __init__(self, store: DrawStore, on_step_start=None):
        self.store = store
        self.on_step_start = on_step_start

    def steps(self, group: str) -> list[int]:
        return sorted({d.step for d in self.store.group(group) if d.step})

    def current(self, group: str) -> int:
        return self.store.current.get(group, 0)

    def at_step(self, group: str, step: int) -> list[Drawing]:
        return [d for d in self.store.group(group) if d.step == step]

    def active_group(self) -> str:
        """The tutorial a bare 'next' means: the newest group that still has steps."""
        best, t = "", -1.0
        for g in self.store.groups():
            ds = [d for d in self.store.group(g) if d.step]
            if ds and max(d.created for d in ds) > t:
                best, t = g, max(d.created for d in ds)
        return best

    def goto(self, group: str, step: int) -> dict:
        """Move to a step. Returns {"changed": [ids newly current], "hidden": [ids no longer], "done": bool}."""
        steps = self.steps(group)
        if not steps:
            return {"changed": [], "hidden": [], "done": True}
        if step > steps[-1]:
            ids = self.store.remove_group(group)
            return {"changed": [], "hidden": ids, "done": True}
        step = max(step, steps[0])
        old = self.current(group)
        if step == old:
            return {"changed": [], "hidden": [], "done": False}
        self.store.current[group] = step
        if self.on_step_start:
            for d in self.at_step(group, step):
                self.on_step_start(d.id)
        return {"changed": [d.id for d in self.at_step(group, step)], "hidden": [d.id for d in self.at_step(group, old)],
                "done": False}

    def next(self, group: str = "") -> dict:
        group = group or self.active_group()
        if not group:
            return {"changed": [], "hidden": [], "done": True, "none": True}
        steps = self.steps(group)
        cur = self.current(group)
        later = [s for s in steps if s > cur]
        r = self.goto(group, later[0] if later else steps[-1] + 1)
        r["group"] = group
        return r

    def back(self, group: str = "") -> dict:
        group = group or self.active_group()
        if not group:
            return {"changed": [], "hidden": [], "done": False, "none": True}
        earlier = [s for s in self.steps(group) if s < self.current(group)]
        r = self.goto(group, earlier[-1]) if earlier else {"changed": [], "hidden": [], "done": False}
        r["group"] = group
        return r

    def chip(self, d: Drawing) -> dict | None:
        """The step chip for the current step's first drawing: `2 / 5  Back  Next`."""
        if not (d.group and d.step) or self.current(d.group) != d.step:
            return None
        steps = self.steps(d.group)
        first = self.at_step(d.group, d.step)[0]
        if first.id != d.id:
            return None
        wait = "click" if any(x.spec.get("await") == "click" for x in self.at_step(d.group, d.step)) else ""
        return {"n": steps.index(d.step) + 1, "total": len(steps), "group": d.group, "step": d.step,
                "prev": steps.index(d.step) > 0,
                "next_label": "Done" if d.step == steps[-1] else "Skip" if wait else "Next",
                "await": wait}

    # ---- more state-machine edges
    def settle(self, group: str) -> int:
        """After a batch is added (steps may arrive out of order): the current step is the first one, unless the
        user has already stepped on. Returns the current step."""
        steps = self.steps(group)
        if not steps:
            return 0
        cur = self.store.current.get(group)
        if cur not in steps:
            self.store.current[group] = next((s for s in steps if cur and s >= cur), steps[0])
        return self.store.current[group]

    def restart(self, group: str = "") -> dict:
        group = group or self.active_group()
        if not group or not self.steps(group):
            return {"changed": [], "hidden": [], "done": True, "none": True}
        r = self.goto(group, self.steps(group)[0])
        r["group"] = group
        return r

    def awaiting(self, d: Drawing) -> bool:
        """Does this step wait for a real click on its target (`await:"click"`)?"""
        return bool(d.group and d.step and self.current(d.group) == d.step
                    and any(x.spec.get("await") == "click" for x in self.at_step(d.group, d.step)))

    def click(self, d: Drawing, button: str = "left") -> dict:
        """A click inside a drawing's hit region. Left on the current step's target advances (the last step
        finishes). Right or middle cancels the tutorial. A click on a step that is not current does nothing.
        Returns {"act": "next"|"clear_group"|"clear"|"none", "group": g}."""
        if not (d.group and d.step):
            return {"act": "clear", "group": ""}
        if button != "left":
            return {"act": "clear_group", "group": d.group}
        if self.current(d.group) != d.step:
            return {"act": "none", "group": d.group}
        return {"act": "next", "group": d.group}

    def progress(self, group: str) -> tuple[int, int]:
        """(n, total) as the chip shows it: 2 / 5."""
        steps = self.steps(group)
        cur = self.current(group)
        return (steps.index(cur) + 1 if cur in steps else 0, len(steps))

    def is_last(self, group: str) -> bool:
        steps = self.steps(group)
        return bool(steps) and self.current(group) == steps[-1]
