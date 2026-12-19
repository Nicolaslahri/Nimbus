"""Test helpers for editing skills: a fake Premiere bridge and a timeline builder. No Premiere needed.

    fake = FakePremiere(timeline=make_timeline(video=[[("A", 0, 5), ("B", 5, 9)]], audio=[[("A", 0, 5)]]))
    fake.on("razorAllTracks", lambda args: {"cut": True})
    ctx = fake.context()
    run_command(*match("cut here"), ctx=ctx) ...
    assert fake.called("razorAllTracks")
"""
from __future__ import annotations

import copy

from .core import Context, SkillError


def make_timeline(video=None, audio=None, fps=30.0, playhead=0.0, selected=(), name="Sequence 01", width=1920, height=1080):
    """video/audio: a list of tracks, each a list of (name, start, end) or dicts. selected: clip names."""
    def tracks(spec, kind):
        out = []
        for ti, clips in enumerate(spec or []):
            rows = []
            for ci, c in enumerate(clips):
                if isinstance(c, dict):
                    row = dict(c)
                else:
                    n, s, e = c
                    row = {"name": n, "start": float(s), "end": float(e), "inPoint": 0.0, "outPoint": float(e) - float(s)}
                row.setdefault("index", ci)
                row.setdefault("selected", row.get("name") in selected)
                row.setdefault("enabled", True)
                row.setdefault("speed", 1.0)
                row.setdefault("mediaPath", f"/media/{row.get('name')}.mp4")
                row.setdefault("nodeId", f"node-{row.get('name')}")
                rows.append(row)
            out.append({"index": ti, "name": f"{kind[0].upper()}{ti + 1}", "locked": False, "muted": False,
                        "targeted": True, "clips": rows})
        return out
    end = max([c["end"] for t in tracks(video, "video") + tracks(audio, "audio") for c in t["clips"]] or [0])
    return {"name": name, "id": "seq-1", "fps": fps, "width": width, "height": height, "seconds": end,
            "playhead": playhead, "inPoint": 0.0, "outPoint": end,
            "tracks": {"video": tracks(video, "video"), "audio": tracks(audio, "audio")}}


class FakePremiere:
    """Answers bridge calls from handlers you register; records every call. Unregistered calls raise, so a test
    shows exactly which Premiere functions a skill uses. nimbusTimeline, getPlayheadPosition and nimbusBatch are
    built in (the batch runs its steps through the same handlers)."""

    def __init__(self, timeline: dict | None = None):
        self.timeline = timeline or make_timeline()
        self.calls: list[tuple[str, dict]] = []
        self.handlers = {
            "nimbusTimeline": lambda a: copy.deepcopy(self.timeline),
            "getPlayheadPosition": lambda a: {"seconds": self.timeline["playhead"]},
            "setPlayheadPosition": lambda a: self.timeline.__setitem__("playhead", float(a.get("seconds", 0))) or {"seconds": self.timeline["playhead"]},
            "nimbusBatch": self._batch,
        }

    def on(self, fn: str, handler):
        """handler: callable(args) -> result, or a plain value; raise SkillError/PremiereError to fail."""
        self.handlers[fn] = handler if callable(handler) else (lambda a, v=handler: copy.deepcopy(v))
        return self

    def __call__(self, fn: str, args: dict | None = None, timeout: float = 30.0):
        import json
        args = dict(args or {})
        self.calls.append((fn, args))
        if fn not in self.handlers:
            import premiere
            raise premiere.PremiereError(f"FakePremiere: no handler for {fn}({json.dumps(args)[:200]})")
        return self.handlers[fn](args)

    def _batch(self, args):
        import json
        import premiere
        results = []
        for step in json.loads(args["stepsJson"]):
            try:
                results.append({"ok": True, "data": self(step["fn"], step.get("args") or {})})
            except (premiere.PremiereError, SkillError) as e:
                results.append({"ok": False, "error": str(e)})
                if args.get("stopOnError", True):
                    break
        return {"results": results}

    def called(self, fn: str) -> list[dict]:
        return [a for f, a in self.calls if f == fn]

    safety = False      # True: ctx.group takes snapshots and fingerprints like the real thing (round-trip-counting tests leave it off)

    def context(self, **kw) -> Context:
        kw.setdefault("safety", self.safety)
        return Context(call=self, **kw)
