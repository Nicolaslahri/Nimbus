"""DrawEngine: the one entry point nimbusd uses for drawings.

    eng = DrawEngine(emit, make_sources, monitors)
    eng.draw(action)        -> {"ok": True, "ids": ["d1"]} or {"ok": False, "why": "..."}
    eng.edit(action)        -> same, for {"do":"draw_edit","id":..,"patch":{..}}
    eng.clear(action)       -> {"ok": True, "cleared": [...]}
    eng.cmd(obj)            -> the overlay's callbacks: draw_cleared, draw_step, draw_expired, ink_done, draw_click
    eng.voice(text)         -> an action dict (or None) for "clear drawings", "next", "draw that again bigger" ...
    eng.tick()              -> expire / grace housekeeping (call ~2 Hz)
    eng.context()           -> one line per live drawing, for the model

Events go out through emit("draw2", {...}) (the shell and windows hosts both listen for it):
  {"op":"upsert","d":{...}}  {"op":"remove","id":..,"fade":true}  {"op":"clear"}  {"op":"monitors","list":[..]}
  {"op":"pen","on":true,"screen":..}
"""
from __future__ import annotations

import threading
import time
from dataclasses import replace
from typing import Callable

from . import commands, layout, pen, schema, tokens
from .anchors import Resolved, Sources, Unresolved, pieces, resolve
from .geometry import Box, Monitor, ShotMap, monitor_for
from .store import HIDDEN, VISIBLE, DrawStore, Drawing
from .tutorial import Tutorial

ANIMATE_DEFAULT = {"arrow": "draw", "line": "draw", "circle": "draw", "ellipse": "draw", "box": "draw", "rbox": "draw",
                   "underline": "draw", "ink": "draw", "measure": "draw", "highlight": "fade", "spotlight": "fade",
                   "blur": "fade", "text": "pop", "callout": "pop", "label": "pop", "badge": "pop"}
TUTORIAL_SECONDS = 0.0
CHIP_W, CHIP_H = 190, 38


class DrawEngine:
    def __init__(self, emit: Callable[[str, dict], None], make_sources: Callable[[], Sources],
                 monitors: Callable[[], list[Monitor]], now: Callable[[], float] = time.time,
                 frame: Callable[[], object] | None = None, reduced_motion: Callable[[], bool] | None = None,
                 on_step: Callable[[str, int], None] | None = None, confirm_s: float = 0.0):
        self.emit = emit
        self.confirm_s = confirm_s      # > 0: a draw is only "ok" once the overlay reports it put the drawing on a window
        self._shown: dict[str, threading.Event] = {}
        self._shown_lock = threading.Lock()
        self.make_sources = make_sources
        self.monitors = monitors
        self.now = now
        self.frame = frame
        self.reduced_motion = reduced_motion or (lambda: False)
        self.on_step = on_step
        self.store = DrawStore()
        self.tutorial = Tutorial(self.store)
        self.pen: pen.PenSession | None = None
        self.pen_results: list[dict] = []

    # ------------------------------------------------------------ public actions
    def draw(self, action: dict) -> dict:
        specs, errs = schema.normalize(action)
        if not specs:
            return {"ok": False, "why": "; ".join(errs) or "nothing to draw"}
        src = self.make_sources()
        mons = self.monitors()
        if action.get("replace"):
            self.clear({})
        ids, failures = [], list(errs)
        for spec in specs:
            sid = spec.get("id") or self.store.new_id()
            spec["id"] = sid
            try:
                d = self._make(spec, src, mons)
            except Unresolved as e:
                failures.append(f"{sid} {spec['shape']}: {e.why}")
                continue
            except ValueError as e:
                failures.append(f"{sid} {spec['shape']}: {e}")
                continue
            self.store.add(d)
            ids.append(sid)
        waits = self._expect_shown(ids)
        self._emit_group_changes(ids)
        for sid in self._unconfirmed(waits):    # the overlay never put it on a window: do not claim it is on screen
            d = self.store.get(sid)
            self.store.remove(sid)
            self.emit("draw2", {"op": "remove", "id": sid, "fade": False})
            ids.remove(sid)
            failures.append(f"{sid} {d.shape if d else ''}: the overlay did not show it"
                            f"{' on ' + d.screen if d and d.screen else ''} (no overlay window answered)".replace("  ", " "))
        if not ids:
            return {"ok": False, "why": "; ".join(failures)}
        out = {"ok": True, "ids": ids}
        if failures:
            out["errors"] = failures
        return out

    def edit(self, action: dict) -> dict:
        d = self.store.get(str(action.get("id") or "")) or (self.store.last() if not action.get("id") else None)
        if d is None:
            return {"ok": False, "why": f"no drawing {action.get('id') or ''} on screen (see your_drawings)".replace("  ", " ")}
        try:
            spec = schema.apply_patch(d.spec, action.get("patch") or {})
        except schema.SchemaError as e:
            return {"ok": False, "why": str(e)}
        spec["id"], spec["group"] = d.id, d.group
        if d.group:
            spec["group"], spec["step"] = d.group, d.step
        src = self.make_sources()
        try:
            nd = self._make(spec, src, self.monitors(), keep=d)
        except (Unresolved, ValueError) as e:
            return {"ok": False, "why": getattr(e, "why", str(e))}
        self.store.items[d.id] = nd
        self._emit_one(nd)
        return {"ok": True, "ids": [d.id]}

    def clear(self, action: dict) -> dict:
        if action.get("id"):
            gone = [action["id"]] if self.store.remove(str(action["id"])) else []
        elif action.get("group"):
            gone = self.store.remove_group(str(action["group"]))
        else:
            gone = self.store.clear()
        for i in gone:
            self.emit("draw2", {"op": "remove", "id": i, "fade": True})
        if not action.get("id") and not action.get("group"):
            self.emit("draw2", {"op": "clear"})
        return {"ok": True, "cleared": gone}

    def step(self, direction: int = 1, group: str = "") -> dict:
        r = self.tutorial.next(group) if direction > 0 else self.tutorial.back(group)
        if r.get("none"):
            return {"ok": False, "why": "no tutorial on screen"}
        g = r.get("group", group)
        for i in r["hidden"]:
            self.emit("draw2", {"op": "remove" if r["done"] else "hide", "id": i, "fade": True})
        src = self.make_sources() if r["changed"] else None
        for i in r["changed"]:
            d = self.store.get(i)
            if d is None:
                continue
            try:  # re-resolve when a step becomes current: the page may have moved on
                nd = self._make(d.spec, src, self.monitors(), keep=d)
                self.store.items[i] = nd
                d = nd
            except (Unresolved, ValueError):
                pass
            self._emit_one(self.store.items[i])
        if self.on_step and not r["done"]:
            self.on_step(g, self.tutorial.current(g))
        return {"ok": True, "group": g, "step": self.tutorial.current(g), "done": r["done"]}

    # ------------------------------------------------------------ overlay callbacks
    def _expect_shown(self, ids: list[str]) -> dict[str, threading.Event]:
        """Register the ids the overlay must confirm (before the upsert goes out, so a fast answer is not lost)."""
        if self.confirm_s <= 0:
            return {}
        out = {}
        with self._shown_lock:
            for i in ids:
                d = self.store.get(i)
                if d is not None and self.store.on_show(d):     # a hidden tutorial step is not drawn yet: nothing to confirm
                    out[i] = self._shown[i] = threading.Event()
        return out

    def _unconfirmed(self, waits: dict[str, threading.Event]) -> list[str]:
        if not waits:
            return []
        end = time.monotonic() + self.confirm_s
        for ev in waits.values():
            ev.wait(max(0.0, end - time.monotonic()))
        with self._shown_lock:
            for i in waits:
                self._shown.pop(i, None)
        return [i for i, ev in waits.items() if not ev.is_set()]

    def cmd(self, o: dict) -> dict | None:
        c = o.get("cmd")
        if c == "draw_shown":        # the overlay put drawing `id` on a window of monitor `screen`
            with self._shown_lock:
                ev = self._shown.get(str(o.get("id", "")))
            if ev is not None:
                ev.set()
            return {"ok": True}
        if c == "draw_cleared":      # the user clicked a drawing away (id) or all are gone
            i = o.get("id")
            if i:
                self.store.remove(str(i))
            else:
                self.store.clear()
            return {"ok": True}
        if c == "draw_expired":
            self.store.remove(str(o.get("id", "")))
            return {"ok": True}
        if c == "draw_step":
            g = str(o.get("group", ""))
            if "step" in o:
                r = self.tutorial.goto(g, int(o["step"]))
                for i in r["hidden"]:
                    self.emit("draw2", {"op": "remove" if r["done"] else "hide", "id": i, "fade": True})
                for i in r["changed"]:
                    if self.store.get(i):
                        self._emit_one(self.store.get(i))
                return {"ok": True, "done": r["done"]}
            return self.step(int(o.get("dir", 1)), g)
        if c == "draw_click":        # click inside a drawing's hit region: dismiss it, or advance its tutorial
            d = self.store.get(str(o.get("id", "")))
            if d is None:
                return {"ok": False}
            btn = o.get("button", "left")
            if btn != "left" and d.group:
                return self.clear({"group": d.group})
            if d.group and d.step:
                return self.step(1, d.group)
            return self.clear({"id": d.id})
        if c == "ink_done":
            return self.ink_done(o)
        if c == "pen_cancel":
            return self.pen_stop(cancel=True)
        return None

    def voice(self, text: str) -> dict | None:
        """Run a drawing voice command. Returns the result dict if the phrase was one, else None."""
        a = commands.parse(text, drawing_open=bool(self.store.items))
        if a is None:
            return None
        do = a["do"]
        if do == "clear_drawing":
            return {"do": do, **self.clear({})}
        if do == "draw_step":
            return {"do": do, **self.step(a["dir"])}
        if do == "draw_edit":
            return {"do": do, **self.edit({"patch": a["patch"]})}
        if do == "pen_start":
            return {"do": do, **self.pen_start()}
        return None

    # ------------------------------------------------------------ pen mode
    def pen_start(self, screen: str = "") -> dict:
        mons = self.monitors()
        name = screen or (mons[0].name if mons else "")
        self.pen = pen.PenSession(name)
        self.emit("draw2", {"op": "pen", "on": True, "screen": name})
        return {"ok": True, "screen": name}

    def pen_stop(self, cancel: bool = False) -> dict:
        s, self.pen = self.pen, None
        self.emit("draw2", {"op": "pen", "on": False})
        return {"ok": True, "cancelled": cancel or s is None}

    def ink_done(self, o: dict) -> dict:
        """The InkLayer finished: strokes = [[[x,y,pressure],...]] in layout points. Returns the model payload and
        keeps the strokes as ink shapes for 30 s."""
        if self.pen is None:
            self.pen = pen.PenSession(str(o.get("screen", "")))
        for s in o.get("strokes") or []:
            self.pen.add_stroke(s)
        if not self.pen.finish():
            self.pen_stop(cancel=True)
            return {"ok": False, "why": "nothing drawn"}
        sess = self.pen
        src = self.make_sources()
        frame = self.frame() if self.frame else None
        mon = next((m for m in self.monitors() if m.name == sess.screen), None)
        origin = (mon.x, mon.y) if mon else (0.0, 0.0)
        k = src.shot.k if src else 1.0
        out = pen.payload(sess, frame, origin, (frame.width / mon.w) if (frame is not None and mon) else k,
                          str(o.get("ask", "")))
        self.pen_stop()
        shot = src.shot
        for stroke in sess.strokes:
            pts = [shot.image_point(p[0], p[1]) for p in stroke]
            if len(pts) >= 2:
                try:
                    self.draw({"do": "draw", "shape": "ink", "points": [list(p) for p in pts], "seconds": 30,
                               "animate": "none", "color": "cyan", "pressure": [p[2] for p in stroke]})
                except Exception:  # noqa: BLE001
                    pass
        self.pen_results.append(out)
        return out

    # ------------------------------------------------------------ housekeeping
    def tick(self, now: float | None = None) -> list[str]:
        now = now or self.now()
        gone = []
        for d in self.store.expired(now):
            self.store.remove(d.id)
            self.emit("draw2", {"op": "remove", "id": d.id, "fade": True})
            gone.append(d.id)
        for i in self.store.drop_stale_hidden(now):
            self.emit("draw2", {"op": "remove", "id": i, "fade": True})
            gone.append(i)
        if self.pen and self.pen.idle_done(now):
            self.emit("draw2", {"op": "pen_finish"})
        return gone

    def context(self) -> list[str]:
        try:
            shot = self.make_sources().shot
        except Exception:  # noqa: BLE001
            shot = None
        return self.store.context_lines(shot)

    def open(self) -> bool:
        return bool(self.store.items)

    # ------------------------------------------------------------ building
    def _make(self, spec: dict, src: Sources, mons: list[Monitor], keep: Drawing | None = None) -> Drawing:
        shape = spec["shape"]
        at = to = None
        if shape == "ink":
            spec = dict(spec)
            spec["_layout_points"] = self._ink_points(spec, src)
        if "at" in spec:
            at = resolve(spec["at"], src, shape)
        elif shape == "text":
            at = None
        if "to" in spec:
            to = resolve(spec["to"], src, shape)
        if shape in ("arrow", "line", "measure") and at and to and at.box.w == 0 and to.box.w == 0 and \
                abs(at.box.x - to.box.x) < 1 and abs(at.box.y - to.box.y) < 1:
            raise ValueError("arrow start and end are the same point")
        rb = at.box if at else (Box(*spec["_layout_points"][0], 0, 0, src.shot.name) if shape == "ink" else None)
        if shape == "ink":
            xs = [p[0] for p in spec["_layout_points"]]
            ys = [p[1] for p in spec["_layout_points"]]
            rb = Box(min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys), src.shot.name)
        mon = (monitor_for(rb, mons) if rb is not None else None) or src.shot.monitor()
        if mons and mon.name not in {m.name for m in mons}:
            mon = mons[0]
        scale = 1.0 / src.shot.k if src.shot.k else 1.0
        blur_src = ""
        if shape == "blur" and at is not None and self.frame:
            blur_src = self._blur(at.box, mon)
        r = self._render(spec, at, to, mon, scale, blur_src, src)
        secs = spec.get("seconds")
        if secs is None:
            secs = 0.0 if spec.get("group") and spec.get("step") else schema.DEFAULT_SECONDS
        d = Drawing(id=spec["id"], spec={k: v for k, v in spec.items() if not k.startswith("_")}, at=at, to=to, rendered=r,
                    screen=mon.name, blur_src=blur_src,
                    created=keep.created if keep else self.now(), expires=(self.now() + secs) if secs else 0.0)
        if keep:
            d.state, d.hidden_at, d.hidden_reason = keep.state, keep.hidden_at, keep.hidden_reason
        return d

    def _avoid(self, spec, at, src) -> list[Box]:
        """Boxes a callout card should not cover: other UI elements and other drawings (never the target itself)."""
        if spec["shape"] not in ("callout", "label") or at is None:
            return []
        out = []
        try:
            els = src.elements() if src.elements else []
        except Exception:  # noqa: BLE001
            els = []
        t = at.box
        for b in els:
            if b.w * b.h <= 0 or b.overlap(t) > 0.3 * min(b.w * b.h, max(t.w * t.h, 1)) or (b.contains(t.cx, t.cy) and b.w * b.h > 4 * max(t.w * t.h, 1)):
                continue
            out.append(b)
        out += [d.rendered.box for d in self.store.all() if d.rendered and d.rendered.box and d.id != spec.get("id")]
        return out

    def _render(self, spec, at, to, mon, scale, blur_src, src) -> layout.Rendered:
        if spec["shape"] in ("callout", "label"):
            spec = {**spec, "_avoid": self._avoid(spec, at, src)}
        parts = pieces(spec["at"], src) if at is not None and at.kind == "px" and len(pieces(spec["at"], src)) > 1 else []
        if parts:  # an ultrawide image shows two halves stacked: one drawing across the divider is two shapes
            out = layout.Rendered()
            for p in parts:
                sub = layout.build(spec, replace(at, box=p), to, mon, scale, blur_src)
                out.prims += sub.prims
                out.hits += sub.hits
                out.box = sub.box if out.box is None else out.box
                out.anchor_rect = out.anchor_rect or sub.anchor_rect
            out.hits = layout.cap_hits(out.hits)
            return out
        return layout.build(spec, at, to, mon, scale, blur_src)

    @staticmethod
    def _ink_points(spec: dict, src: Sources) -> list[list[float]]:
        sx, sy = spec.get("shift") or (0.0, 0.0)
        return [[q[0] + sx, q[1] + sy] for q in (src.shot.point(*p) for p in spec["points"])]

    def _blur(self, box: Box, mon: Monitor) -> str:
        from . import blur_capture
        try:
            fr = self.frame()
            return blur_capture.capture(fr, box.rect(), (mon.x, mon.y), fr.width / mon.w, "blur")
        except Exception:  # noqa: BLE001
            return ""

    # ------------------------------------------------------------ events
    def reflow(self, d: Drawing) -> None:
        """Re-render a drawing from its (moved) anchors and tell the overlay (used by following)."""
        src = self.make_sources()
        mons = self.monitors()
        mon = (monitor_for(d.at.box, mons) if d.at else None) or src.shot.monitor()
        spec = dict(d.spec)
        if d.shape == "ink":
            spec["_layout_points"] = self._ink_points(spec, src)
        d.rendered = self._render(spec, d.at, d.to, mon, 1.0 / src.shot.k, d.blur_src, src)
        d.screen = mon.name
        self._emit_one(d)

    def payload(self, d: Drawing) -> dict:
        r = d.rendered
        spec = d.spec
        anim = spec.get("animate") or ANIMATE_DEFAULT.get(d.shape, "fade")
        if self.reduced_motion():
            anim = "none"
        chip = self.tutorial.chip(d)
        if chip and r.anchor_rect is not None:
            chip["x"], chip["y"] = self._chip_pos(d, r.anchor_rect)
        out = {"id": d.id, "shape": d.shape, "screen": d.screen, "prims": r.prims, "hits": r.hits,
               "animate": anim, "color": spec.get("color") or tokens.DEFAULT_COLOR.get(d.shape, "cyan"),
               "label": spec.get("label", ""), "group": d.group, "step": d.step,
               "pulse": bool(spec.get("pulse")), "box": r.box.rect() if r.box else None,
               "await": spec.get("await", ""), "seconds": 0 if not d.expires else round(max(0.0, d.expires - self.now()), 1)}
        if chip:
            out["chip"] = chip
            if "x" in chip:
                chip["rect"] = [chip["x"], chip["y"], CHIP_W, CHIP_H]   # clicked by the chip itself; the host adds it to the mask
        return out

    def _chip_pos(self, d: Drawing, target: Box) -> tuple[float, float]:
        """Where the step chip goes: beside the target on a side that is on screen and clear of this step's cards."""
        mon = next((m for m in self.monitors() if m.name == d.screen), None)
        busy = [Box(p["x"], p["y"], p["w"], p["h"]) for x in self.tutorial.at_step(d.group, d.step) if x.rendered
                for p in x.rendered.prims if p["k"] == "rect" and p.get("role") == "card"]
        cands = [(target.x, target.y2 + 10), (target.x, target.y - 10 - CHIP_H), (target.x2 + 12, target.y),
                 (target.x - 12 - CHIP_W, target.y)]
        best = None
        for x, y in cands:
            if mon:
                x = min(max(x, mon.x + 8), max(mon.x + 8, mon.x + mon.w - CHIP_W - 8))
                y = min(max(y, mon.y + 8), max(mon.y + 8, mon.y + mon.h - CHIP_H - 8))
            c = Box(x, y, CHIP_W, CHIP_H)
            clash = sum(c.overlap(b) for b in busy) + c.overlap(target.pad(4))
            if best is None or clash < best[0]:
                best = (clash, x, y)
            if clash == 0:
                break
        return round(best[1], 1), round(best[2], 1)

    def _emit_one(self, d: Drawing) -> None:
        if self.store.on_show(d):
            self.emit("draw2", {"op": "upsert", "d": self.payload(d)})
        else:
            self.emit("draw2", {"op": "hide", "id": d.id})

    def _emit_group_changes(self, ids: list[str]) -> None:
        for i in ids:
            d = self.store.get(i)
            if d:
                self._emit_one(d)
