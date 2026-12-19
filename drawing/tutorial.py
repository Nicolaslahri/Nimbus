"""Step-by-step tutorials: shapes sharing a `group` with step 1..n. Only the current step is on screen."""
from __future__ import annotations

from .store import DrawStore, Drawing


class Tutorial:
    def __init__(self, store: DrawStore):
        self.store = store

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
        return {"n": steps.index(d.step) + 1, "total": len(steps), "group": d.group, "step": d.step,
                "prev": steps.index(d.step) > 0, "next_label": "Done" if d.step == steps[-1] else "Next",
                "await": d.spec.get("await", "")}
