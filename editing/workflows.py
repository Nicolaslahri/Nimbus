"""Level-4 workflows: whole jobs made of other editing skills, run in order, each step reported.

    workflows_podcast_episode       podcast -> polished episode, captions, balanced audio, shorts, export queue
    workflows_talking_head_cleanup  one speaker: fillers, pauses, clean audio, loudness
    workflows_prepare_youtube       final checks, loudness report, export queue (changes nothing in the edit)

How they behave
- One yes up front (NeedsApproval lists every step); then each step runs through editing.run_tool with the same
  Context, so the sub-skills do not ask again.
- Anything that cuts or rewrites runs on a working COPY of the sequence made first, so the original is untouched.
- Stoppable: ctx.stopped() is checked between steps; the steps that did not run are listed as such.
- A failing optional step is reported as skipped and the rest goes on; a failing critical step (making the copy)
  stops the workflow. Nothing is reported as done unless the sub-skill said it was.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from .core import Context, NeedsApproval, SkillError, command, num, run_tool, tool

LUFS_PODCAST = -16.0
LUFS_YOUTUBE = -14.0


def _flag(v, default: bool) -> bool:
    if v is None or v == "":
        return default
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("1", "true", "yes", "y", "on")


def _text(r) -> str:
    """What a sub-skill said, as one line."""
    if isinstance(r, dict):
        r = r.get("message") or r.get("say") or r.get("summary") or "done"
    return " ".join(str(r).split())


@dataclass
class Step:
    key: str
    label: str
    run: Callable[[Context, dict], object]       # (ctx, state) -> sub-skill result
    critical: bool = False                       # failure stops the workflow
    changes: bool = True                         # False: read-only, listed without "changes the sequence"
    skip_if: Callable[[dict], str | None] = lambda state: None   # returns a reason to skip


@dataclass
class Report:
    title: str
    rows: list[dict] = field(default_factory=list)
    stopped: bool = False
    failed: bool = False

    def counts(self) -> dict:
        c = {"done": 0, "skipped": 0, "failed": 0, "not_run": 0}
        for r in self.rows:
            c[{"done": "done", "skipped": "skipped", "failed": "failed", "not run": "not_run"}[r["status"]]] += 1
        return c

    def message(self) -> str:
        c = self.counts()
        head = f"{self.title}: {c['done']} of {len(self.rows)} steps done"
        if c["skipped"]:
            head += f", {c['skipped']} skipped"
        if c["failed"]:
            head += f", {c['failed']} failed"
        if self.stopped:
            head += ", stopped on request"
        lines = [head + "."]
        for i, r in enumerate(self.rows, 1):
            lines.append(f"{i}. {r['label']}: {r['status']}" + (f" - {r['message']}" if r["message"] else ""))
        return "\n".join(lines)

    def result(self, **extra) -> dict:
        msg = self.message()
        c = self.counts()
        ok = not self.failed and not self.stopped
        card = {"type": "info", "icon": "movie", "title": self.title,
                "text": "\n".join(msg.split("\n")[1:]) or msg}
        say = msg.split("\n")[0]
        return {"ok": ok, "message": msg, "say": say, "card": card, "steps": self.rows, "counts": c,
                "stopped": self.stopped, **extra}


def run_steps(ctx: Context, title: str, steps: list[Step], state: dict) -> Report:
    rep = Report(title, [{"key": s.key, "label": s.label, "status": "not run", "message": ""} for s in steps])
    for i, s in enumerate(steps):
        row = rep.rows[i]
        if ctx.stopped():
            rep.stopped = True
            break
        why = s.skip_if(state)
        if why:
            row.update(status="skipped", message=why)
            continue
        ctx.progress(f"{title}: step {i + 1} of {len(steps)}, {s.label}")
        try:
            r = s.run(ctx, state)
            row.update(status="done", message=_text(r))
            state[s.key] = r
        except NeedsApproval as q:
            # approval is given once up front; a sub-skill asking again means it found something new
            row.update(status="skipped", message="needs your yes first: " + q.summary)
        except SkillError as e:
            if str(e) == "stopped" or ctx.stopped():
                rep.stopped = True
                row.update(status="not run", message="stopped")
                break
            row.update(status="failed" if s.critical else "skipped", message=str(e))
            if s.critical:
                rep.failed = True
                break
        except Exception as e:  # noqa: BLE001 - one broken step must not lose the report of the others
            row.update(status="failed" if s.critical else "skipped", message=f"{type(e).__name__}: {e}")
            if s.critical:
                rep.failed = True
                break
    return rep


def _need_yes(ctx: Context, summary: str, steps: list[Step], extra: list[str] | None = None) -> None:
    if ctx.approved:
        return
    lines = [f"{i}. {s.label}" for i, s in enumerate(steps, 1)]
    raise NeedsApproval(summary, lines + (extra or []))


def _tool(_name: str, /, **args) -> Callable[[Context, dict], object]:
    """A step body that calls one editing tool. args may hold callables(state) for values known only later."""
    def go(ctx: Context, state: dict):
        a = {k: (v(state) if callable(v) else v) for k, v in args.items()}
        return run_tool(_name, {k: v for k, v in a.items() if v is not None}, ctx)
    return go


def _copy_step(label_suffix: str) -> Step:
    def go(ctx: Context, state: dict):
        tl = ctx.timeline()
        r = run_tool("sequences_duplicate", {"name": f"{tl.get('name', 'Sequence')} ({label_suffix})", "open": True}, ctx)
        state["original"] = tl.get("name")
        state["working"] = r.get("name") if isinstance(r, dict) else None
        if not state["working"]:
            raise SkillError("the copy has no name, so I cannot tell it is the one open")
        return f"Working on '{state['working']}'. '{state['original']}' stays untouched."
    return Step("copy", "Make a working copy of the sequence", go, critical=True)


def _retakes_step(ctx: Context, state: dict):
    """takes_keep_best makes its own copy and opens it, so the sequence being worked on changes name (or stays, when there
    were no retakes). Every later step, and the return before export, must follow the one that is actually open."""
    r = run_tool("takes_keep_best", {"name": f"{state['working']} (best takes)"}, ctx)
    now = ctx.timeline(fresh=True).get("name")
    if now:
        state["working"] = now
    return r


def _back_to_working(ctx: Context, state: dict):
    """Shorts may leave another sequence open; return to the edit before exporting it."""
    name = state.get("working")
    if name and ctx.timeline(fresh=True).get("name") != name:
        run_tool("sequences_switch", {"name": name}, ctx)
    return f"'{name}' is open"


# ================================================================ podcast episode

def podcast_steps(shorts: int = 5, target_lufs: float = LUFS_PODCAST, captions: bool = True, export: bool = True,
                  retakes: bool = True, ducking: bool = True, polish_audio: bool = True, preset: str = "youtube_1080") -> list[Step]:
    steps = [_copy_step("episode")]
    if retakes:
        steps.append(Step("retakes", "Keep the best take of repeated lines", _retakes_step))
    steps += [
        Step("fillers", "Remove ums and filler words", _tool("fillers_remove", duplicate=False)),
        Step("silence", "Cut long pauses and dead air", _tool("silence_remove", in_place=True)),
    ]
    if polish_audio:
        steps.append(Step("cleanup", "Clean the dialogue audio (noise, hum, harsh S)", _tool("cleanup_audio", preset="voice", scope="all")))
    steps += [
        Step("balance", "Balance the microphones", _tool("loudness_balance", target_lufs=target_lufs)),
        Step("loudness", f"Set dialogue to {target_lufs:g} LUFS", _tool("loudness_match", target_lufs=target_lufs, mode="clip")),
    ]
    if ducking:
        steps.append(Step("ducking", "Lower the music under speech", _tool("ducking_apply")))
    if captions:
        steps.append(Step("captions", "Add captions", _tool("captions_add", kind="track")))
    steps.append(Step("qc", "Quality check (offline media, gaps, flash frames, audio)", _tool("qc_run", mark=True), changes=True))
    if shorts:
        steps.append(Step("shorts", f"Make {shorts} vertical shorts", _tool("shorts_make", count=shorts, source="transcript",
                                                                         export=bool(export), start_queue=False)))
    if export:
        steps.append(Step("back", "Return to the finished episode", _back_to_working, changes=False))
        steps.append(Step("export", "Queue the episode for export", _tool("export_sequence", preset=preset, mode="ame")))
    return steps


def op_podcast(ctx: Context, shorts=5, target_lufs=LUFS_PODCAST, captions=True, export=True, retakes=True,
               ducking=True, polish_audio=True, preset="youtube_1080") -> dict:
    n = int(num(shorts, 5) or 0)
    lufs = float(num(target_lufs, LUFS_PODCAST))
    steps = podcast_steps(n, lufs, _flag(captions, True), _flag(export, True), _flag(retakes, True),
                          _flag(ducking, True), _flag(polish_audio, True), preset or "youtube_1080")
    ctx.timeline()   # fails early, before asking, when no sequence is open
    _need_yes(ctx, f"Turn this sequence into a finished podcast episode ({len(steps)} steps). It all happens on a copy; "
                   "your original is not touched.", steps,
              ["Each step is reported; say stop at any time and it ends after the current step."])
    state: dict = {}
    rep = run_steps(ctx, "Podcast episode", steps, state)
    if rep.failed and not state.get("working"):
        raise SkillError(rep.rows[0]["message"] or "could not make the working copy")
    return rep.result(working=state.get("working"), original=state.get("original"))


# ================================================================ talking head

def talking_head_steps(target_lufs: float = LUFS_YOUTUBE, captions: bool = False, hinglish="auto") -> list[Step]:
    steps = [
        _copy_step("clean"),
        Step("fillers", "Remove ums and filler words", _tool("fillers_remove", duplicate=False, hinglish=hinglish)),
        Step("silence", "Cut pauses and dead air", _tool("silence_remove", in_place=True, sensitivity="tight")),
        Step("cleanup", "Clean the voice (noise, hum, harsh S)", _tool("cleanup_audio", preset="voice", scope="all")),
        Step("loudness", f"Set the voice to {target_lufs:g} LUFS", _tool("loudness_match", target_lufs=target_lufs, mode="clip")),
    ]
    if captions:
        steps.append(Step("captions", "Add captions", _tool("captions_add", kind="track")))
    steps.append(Step("qc", "Quality check", _tool("qc_run", mark=True)))
    return steps


def op_talking_head(ctx: Context, target_lufs=LUFS_YOUTUBE, captions=False, hinglish="auto") -> dict:
    steps = talking_head_steps(float(num(target_lufs, LUFS_YOUTUBE)), _flag(captions, False), hinglish or "auto")
    ctx.timeline()
    _need_yes(ctx, f"Clean up this talking-head video ({len(steps)} steps) on a copy of the sequence; the original stays as it is.", steps)
    state: dict = {}
    rep = run_steps(ctx, "Talking head cleanup", steps, state)
    if rep.failed and not state.get("working"):
        raise SkillError(rep.rows[0]["message"] or "could not make the working copy")
    return rep.result(working=state.get("working"), original=state.get("original"))


# ================================================================ prepare for YouTube

def _qc_gate(ctx: Context, state: dict):
    r = state.get("qc")
    if not isinstance(r, dict) and not state.get("force"):
        raise SkillError("the quality check did not run, so I cannot say the sequence is clean; fix that or ask me to export anyway")
    errs = int(((r or {}).get("counts") or {}).get("error", 0)) if isinstance(r, dict) else 0
    if errs and not state.get("force"):
        raise SkillError(f"QC found {errs} error{'s' if errs != 1 else ''}; fix them (they are marked) or ask me to export anyway")
    return "no errors" if not errs else f"exporting with {errs} QC errors as you asked"


def youtube_steps(preset: str = "youtube_1080", target_lufs: float = LUFS_YOUTUBE, export: bool = True) -> list[Step]:
    steps = [
        Step("qc", "Quality check", _tool("qc_run", mark=True)),
        Step("loudness", f"Measure overall loudness (target {target_lufs:g} LUFS)", _tool("loudness_sequence", target_lufs=target_lufs), changes=False),
        Step("clipping", "Look for clipped audio", _tool("loudness_find_clipping"), changes=False),
        Step("check", "Check the sequence is ready to export", _tool("export_check", preset=preset), changes=False),
    ]
    if export:
        steps.append(Step("gate", "Stop if QC found errors", _qc_gate, changes=False, critical=True))
        steps.append(Step("export", "Queue the export", _tool("export_sequence", preset=preset, mode="ame")))
    return steps


def op_prepare_youtube(ctx: Context, preset="youtube_1080", target_lufs=LUFS_YOUTUBE, export=True, force=False) -> dict:
    do_export = _flag(export, True)
    steps = youtube_steps(preset or "youtube_1080", float(num(target_lufs, LUFS_YOUTUBE)), do_export)
    ctx.timeline()
    if do_export:   # only the export (and the QC markers) leave anything behind; checks change nothing
        _need_yes(ctx, "Check this sequence and queue it for a YouTube export. QC markers are added to the timeline; the edit itself is not changed.", steps)
    state: dict = {"force": _flag(force, False)}
    rep = run_steps(ctx, "Prepare for YouTube", steps, state)
    return rep.result()


# ================================================================ the AI's tools

@tool("workflows_podcast_episode",
      "Turn a podcast or interview sequence into a polished episode in one go, on a copy: best takes, no ums, no dead air, "
      "clean and balanced audio at -16 LUFS, music ducked under speech, captions, a quality check, vertical shorts and a "
      "Media Encoder export queue. Asks once, reports every step, can be stopped.",
      {"shorts": "number of vertical shorts to make (default 5, 0 for none)", "target_lufs": "dialogue loudness (default -16)",
       "captions": "true (default) or false", "export": "true (default) queues the episode and shorts in Media Encoder",
       "retakes": "true (default): keep the best take of repeated lines", "ducking": "true (default): duck music under speech",
       "polish_audio": "true (default): noise, hum and de-ess clean-up", "preset": "export preset (default youtube_1080)"},
      keywords=["podcast", "episode", "interview", "polish", "publish", "shorts", "captions", "workflow", "everything", "end to end"])
def workflows_podcast_episode(ctx, shorts=5, target_lufs=LUFS_PODCAST, captions=True, export=True, retakes=True,
                              ducking=True, polish_audio=True, preset="youtube_1080"):
    return op_podcast(ctx, shorts, target_lufs, captions, export, retakes, ducking, polish_audio, preset)


@tool("workflows_talking_head_cleanup",
      "Clean up a one-person talking-head video on a copy: filler words, pauses, noisy or harsh voice, loudness, then a quality "
      "check. Optional captions. Asks once, reports every step.",
      {"target_lufs": "voice loudness (default -14, YouTube)", "captions": "true to add captions (default false)",
       "hinglish": "auto (default) | true | false: also remove Hindi/Hinglish fillers"},
      keywords=["talking head", "vlog", "youtuber", "single speaker", "cleanup", "tighten", "workflow", "monologue"])
def workflows_talking_head_cleanup(ctx, target_lufs=LUFS_YOUTUBE, captions=False, hinglish="auto"):
    return op_talking_head(ctx, target_lufs, captions, hinglish)


@tool("workflows_prepare_youtube",
      "Get the open sequence ready for YouTube: quality check with markers, loudness and clipping report, export pre-check, "
      "then queue the export in Media Encoder. Stops before exporting if QC found errors (unless force=true). Edits nothing.",
      {"preset": "export preset (default youtube_1080; youtube_4k also)", "target_lufs": "loudness to compare with (default -14)",
       "export": "true (default) queues the export; false only reports", "force": "true to export even with QC errors"},
      keywords=["youtube", "upload", "publish", "final", "deliver", "ready to export", "workflow", "checks"])
def workflows_prepare_youtube(ctx, preset="youtube_1080", target_lufs=LUFS_YOUTUBE, export=True, force=False):
    return op_prepare_youtube(ctx, preset, target_lufs, export, force)


# ================================================================ instant commands

_THIS = r"(?:this|the|my)(?: (?:whole|entire))?"


@command("workflows_podcast_episode",
         rf"(?:turn|make|edit|polish|finish|produce) {_THIS} (?:podcast|interview|recording|episode|sequence|timeline)"
         r" (?:in)?to (?:a |an |the )?(?:polished|finished|final|complete|full|finished) (?:podcast )?episode(?:[,;]? .*)?",
         rf"(?:polish|finish|produce) {_THIS} (?:podcast|podcast episode|episode)",
         rf"(?:do|run) (?:the )?(?:whole|full|entire) podcast (?:workflow|edit|polish|episode)(?: on {_THIS} (?:podcast|episode|sequence))?",
         examples=["turn this podcast into a polished episode, five vertical shorts, captions, balanced audio, ready for YouTube",
                   "polish my podcast episode", "run the full podcast workflow", "turn the interview into a finished episode"],
         priority=2)
def workflows_podcast_episode_cmd(ctx):
    t = ctx.text.lower()
    n = 5
    import re
    m = re.search(r"\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\s+(?:vertical\s+)?(?:shorts?|clips?|reels?)\b", t)
    if m:
        n = int(num(m.group(1), 5))
    elif re.search(r"\bno shorts\b|\bwithout shorts\b", t):
        n = 0
    return op_podcast(ctx, shorts=n, captions=not re.search(r"\bno captions\b|\bwithout captions\b", t),
                      export=not re.search(r"\bdon'?t export\b|\bwithout export", t))["say"]


@command("workflows_talking_head_cleanup",
         rf"(?:clean ?up|tidy up|polish|tighten) {_THIS} (?:talking head|talking-head|vlog|monologue|single[- ]speaker)(?: video| clip| sequence)?",
         r"(?:run )?(?:the )?talking[- ]head (?:clean ?up|workflow|polish)",
         examples=["clean up this talking head video", "tighten my vlog", "run the talking head cleanup"],
         priority=2)
def workflows_talking_head_cleanup_cmd(ctx):
    return op_talking_head(ctx)["say"]


@command("workflows_prepare_youtube",
         rf"(?:get|make|prepare|prep|ready|finali[sz]e) {_THIS} (?:sequence|timeline|video|edit)? ?(?:ready )?for (?:youtube|upload)",
         r"(?:prepare|prep|finali[sz]e) (?:for )?(?:youtube|upload)",
         r"(?:run )?(?:the )?(?:youtube|upload) (?:workflow|checklist|prep)",
         examples=["prepare this for youtube", "get this video ready for youtube", "prep for upload", "finalize for youtube"],
         priority=2)
def workflows_prepare_youtube_cmd(ctx):
    return op_prepare_youtube(ctx)["say"]
