"""Test helpers for After Effects skills: a fake bridge and a snapshot builder. No After Effects needed.

    fake = FakeAE(make_comp(layers=[("Title", 0, 5), {"name": "BG", "type": "solid", "parent": 1}], fps=30, selected=["Title"]))
    fake.on("aeSetLabel", lambda a: {"ok": True})
    ctx = fake.context()
    run_command(*match("label this red"), ctx=ctx)
    assert fake.called("aeSetLabel")

Built in: aeSnapshot (from the comp dict, honouring {"light": true}) and aeBatch (runs its steps through the same
handlers). Every other call must be registered with .on(); an unregistered call raises AEError naming the function and
its arguments, so a test shows exactly which host functions a skill uses. Handlers may raise AEError / SkillError to fail.
The host's real behaviour is covered by the node tests against tests/ae_fake.cjs; this fake only answers the Python side.
"""
from __future__ import annotations

import copy
import json

from .core import Context, SkillError


def _layer(i: int, spec, selected_names: set, selected_idx: set, fps: float, dur: float) -> dict:
    if isinstance(spec, str):
        spec = {"name": spec}
    elif isinstance(spec, (tuple, list)):
        spec = {"name": spec[0], "inPoint": spec[1], "outPoint": spec[2]} if len(spec) >= 3 else {"name": spec[0]}
    spec = dict(spec)
    name = spec.get("name", f"Layer {i}")
    sel = spec.pop("selected", None)
    if sel is None:
        sel = name in selected_names or i in selected_idx
    row = {"index": i, "name": name, "type": spec.pop("type", "solid"), "selected": bool(sel),
           "inPoint": float(spec.pop("inPoint", spec.pop("in", 0.0))), "outPoint": float(spec.pop("outPoint", spec.pop("out", dur))),
           "enabled": True, "startTime": 0.0, "stretch": 100, "parent": None, "solo": False, "shy": False, "locked": False,
           "label": 0, "threeD": False, "hasVideo": True, "hasAudio": False, "source": name}
    row.update(spec)
    return row


def make_comp(layers=None, fps=30.0, size=(1920, 1080), time=0.0, selected=(), name="Comp 1", duration=10.0,
              selected_properties=(), project="Project.aep", comp_id=1, work=None, dirty=False) -> dict:
    """The aeSnapshot payload (host/nimbus/state.jsx shape). layers: names, (name, in, out) tuples or dicts (top layer
    first, index 1-based). selected: layer names or 1-based indices. selected_properties: dicts or
    (layer_index, [matchNames], name, numKeys) tuples."""
    names = {s for s in selected if isinstance(s, str)}
    idx = {s for s in selected if isinstance(s, int)}
    rows = [_layer(i + 1, s, names, idx, fps, duration) for i, s in enumerate(layers or [])]
    w0, w1 = work if work else (0.0, duration)
    props = []
    for p in selected_properties:
        if isinstance(p, dict):
            props.append(dict({"selectedKeys": [], "numKeys": 0, "propertyValueType": None, "canSetExpression": True, "isGroup": False}, **p))
        else:
            li, path, pname, nk = (list(p) + [0])[:4]
            props.append({"layer": li, "path": list(path), "name": pname, "numKeys": nk, "selectedKeys": [], "propertyValueType": None,
                          "canSetExpression": True, "isGroup": False})
    return {"project": {"name": project, "path": f"C:\\Work\\{project}" if project else None, "dirty": dirty}, "activeKind": "comp",
            "comp": {"id": comp_id, "name": name, "width": size[0], "height": size[1], "pixelAspect": 1, "fps": fps, "frameRate": fps,
                     "duration": duration, "time": float(time), "displayStartTime": 0, "workStart": w0, "workEnd": w1,
                     "workAreaStart": w0, "workAreaDuration": w1 - w0, "numLayers": len(rows)},
            "layers": rows, "more": False, "selection": [r["index"] for r in rows if r["selected"]],
            "selectedProperties": props, "renderQueue": 0}


def no_comp(active_kind: str = "none", project="Project.aep") -> dict:
    """The aeSnapshot payload when no composition is open."""
    return {"project": {"name": project, "path": None, "dirty": False}, "activeKind": active_kind, "comp": None, "layers": [],
            "more": False, "selection": [], "selectedProperties": [], "renderQueue": 0}


_LIGHT = ("index", "name", "type", "selected", "inPoint", "outPoint", "enabled")


class FakeAE:
    """Answers bridge calls from handlers you register; records every call as (fn, args)."""

    def __init__(self, comp: dict | None = None, **handlers):
        self.snapshot_data = comp if comp is not None else make_comp()
        self.calls: list[tuple[str, dict]] = []
        self.handlers = {"aeSnapshot": self._snapshot, "aeBatch": self._batch}
        for fn, h in handlers.items():
            self.on(fn, h)

    def on(self, fn: str, handler):
        """handler: callable(args) -> result, or a plain value (returned as a copy each time)."""
        self.handlers[fn] = handler if callable(handler) else (lambda a, v=handler: copy.deepcopy(v))
        return self

    def set_comp(self, comp: dict):
        self.snapshot_data = comp
        return self

    def __call__(self, fn: str, args: dict | None = None, timeout: float = 30.0):
        args = dict(args or {})
        self.calls.append((fn, args))
        if fn not in self.handlers:
            import aftereffects
            raise aftereffects.AEError(f"FakeAE: no handler for {fn}({json.dumps(args, default=str)[:200]})")
        return self.handlers[fn](args)

    def _snapshot(self, args: dict):
        o = args.get("optionsJson") or "{}"
        o = json.loads(o) if isinstance(o, str) else dict(o)
        snap = copy.deepcopy(self.snapshot_data)
        if o.get("light"):
            snap["layers"] = [{k: v for k, v in layer.items() if k in _LIGHT} for layer in snap.get("layers", [])]
        cap = o.get("maxLayers")
        if cap and len(snap.get("layers", [])) > cap:
            snap["layers"], snap["more"] = snap["layers"][:cap], True
        return snap

    def _batch(self, args: dict):
        import aftereffects
        steps = args.get("stepsJson")
        steps = json.loads(steps) if isinstance(steps, str) else steps
        stop = args.get("stopOnError", True) not in (False, "false")
        results = []
        for step in steps or []:
            if step.get("fn") in ("aeBatch", "aeDispatch"):
                results.append({"ok": False, "error": "no nested batches"})
            else:
                try:
                    results.append({"ok": True, "data": self(step["fn"], step.get("args") or {})})
                except (aftereffects.AEError, SkillError) as e:
                    results.append({"ok": False, "error": str(e)})
            if not results[-1]["ok"] and stop:
                break
        return {"results": results, "done": len(results), "total": len(steps or [])}

    def called(self, fn: str) -> list[dict]:
        """The argument dicts of every call to fn, in order."""
        return [a for f, a in self.calls if f == fn]

    def names(self) -> list[str]:
        """Every function called, in order (aeBatch steps appear as their own calls)."""
        return [f for f, _ in self.calls]

    def context(self, **kw) -> Context:
        return Context(call=self, **kw)
