"""The setup pipeline: find, trust, clone, plan, approve, execute (bounded repair), env, verify, launcher, report.

Deterministic. The parts that need judgement (finder, trust, detect/plan, advisor/fixer, launcher) arrive as
`Services` callables; the core only enforces order, approvals, limits and honesty about the outcome."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import phrases, safety
from .model import (AppRecord, Check, EnvKey, Flag, Plan, RepoRef, Result, Stage, Step, Tier, TrustReport)
from .registry import Registry
from .runner import Blocked, Cancelled, Executor, LimitReached, NotApproved


class Stop(Exception):
    """Ends the run with a Result (cancel, decline, limit, no plan)."""
    def __init__(self, result: Result):
        self.result = result


# ---- default services: just enough that the core works on a URL; P1-P6 replace these
_SLUG_RX = re.compile(r"(?:https?://)?(?:www\.)?github\.com/([\w.-]+)/([\w.-]+?)(?:\.git)?(?:[/#?].*)?$|^([\w.-]+)/([\w.-]+)$")


def default_resolve(text: str, settings) -> list[RepoRef]:
    m = _SLUG_RX.search(text.strip())
    if not m:
        return []
    owner, name = (m[1], m[2]) if m[1] else (m[3], m[4])
    return [RepoRef(owner=owner, name=name, url=f"https://github.com/{owner}/{name}")]


def default_trust_meta(ref: RepoRef) -> TrustReport:
    return TrustReport(score=50, level="medium", signals=[{"id": "no_scanner", "weight": 0, "detail": "metadata not checked"}])


def default_scan_tree(path: Path) -> list[Flag]:
    return []


def default_clone(ref: RepoRef, dest: Path) -> str:
    cmd = ["git", "-c", "core.hooksPath=/dev/null", "-c", "protocol.file.allow=user", "clone", "--depth", "1",
           "--no-recurse-submodules", ref.url, str(dest)]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=900, stdin=subprocess.DEVNULL,
                       env=safety.scrubbed_env(str(dest.parent)))
    if p.returncode:
        raise RuntimeError(p.stderr.strip()[-300:] or "git clone failed")
    sha = subprocess.run(["git", "-C", str(dest), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    return sha


def default_plan(ref: RepoRef, path: Path, trust: TrustReport, settings) -> Plan:
    return Plan(repo=ref, trust=trust)  # no steps: the run ends "could not work out how"


def default_repair(step: Step, tail: list[str], attempt: int, lessons: list[str], plan: Plan) -> Step | None:
    return None


def default_env(ctx, plan: Plan, clone: Path) -> None:
    """Ask for every required secret/ask key through the masked field; write a 0600 .env; keep it out of git."""
    keys = [k for k in plan.env_keys if k.kind in ("secret", "ask")]
    if not keys:
        return
    env_path = clone / ".env"
    existing = {}
    if env_path.exists():
        for line in env_path.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                existing[k.strip()] = v
    for key in keys:
        if key.name in existing and existing[key.name]:
            continue
        ctx.step(substep=f"Needs {key.name}")
        val = ctx.interact.ask("ask_secret", {"label": phrases.NEED_SECRET.format(repo=plan.repo.name, key=key.name),
                                              "key": key.name, "hint": key.hint, "repo": plan.repo.name,
                                              "optional": not key.required}, cancel=ctx.cancel)
        if ctx.cancel.is_set():
            raise Stop(Result("cancelled", "Plan", phrases.CANCELLED))
        if val:
            ctx.redactor.add(str(val))
            existing[key.name] = str(val)
        elif key.required:
            raise Stop(Result("stuck", "Run", f"Missing {key.name}", tried=[f"{key.name} not provided"]))
    import os
    fd = os.open(env_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("".join(f"{k}={v}\n" for k, v in existing.items()))
    try:
        os.chmod(env_path, 0o600)
    except OSError:
        pass
    exclude = clone / ".git" / "info" / "exclude"
    try:
        exclude.parent.mkdir(parents=True, exist_ok=True)
        if ".env" not in exclude.read_text().split() if exclude.exists() else True:
            with open(exclude, "a") as f:
                f.write(".env\n")
    except OSError:
        pass


def default_elevate(ctx, step: Step) -> bool:
    """Show the exact command; the user runs it in their own terminal and says done. Nimbus never types a password."""
    ans = ctx.interact.ask("elevate", {"step": step.title, "command": step.command_text(), "mode": "terminal"},
                           cancel=ctx.cancel)
    return bool(ans)


def default_launcher(ctx, plan: Plan, rec: AppRecord) -> list[str]:
    return []


def default_start(ctx, plan: Plan, clone: Path, rec: AppRecord):
    return None


@dataclass
class Services:
    resolve: Callable = default_resolve
    trust_meta: Callable = default_trust_meta
    clone: Callable = default_clone
    scan_tree: Callable = default_scan_tree
    plan: Callable = default_plan
    repair: Callable = default_repair
    env: Callable = default_env
    elevate: Callable = default_elevate
    launcher: Callable = default_launcher
    start: Callable = default_start  # starts a server/GUI app before verify; returns an optional stop callable


@dataclass
class Ctx:
    req: dict
    settings: object
    services: Services
    interact: object
    registry: Registry
    cancel: object
    progress: Callable[..., None]  # progress(stage=..., substep=..., detail=..., log=line, attempt=n)
    redactor: safety.Redactor = field(default_factory=safety.Redactor)
    app_dir: Path | None = None
    started: float = field(default_factory=time.monotonic)

    def step(self, **kw) -> None:
        self.progress(**kw)

    def check_cancel(self) -> None:
        if self.cancel.is_set():
            raise Stop(Result("cancelled", "", phrases.CANCELLED))
        if time.monotonic() - self.started > self.settings.total_timeout_s:
            raise Stop(Result("stuck", "", phrases.LIMIT_TIME))


STAGE_OF = {s.value: i for i, s in enumerate(Stage)}


def run(ctx: Ctx) -> Result:
    try:
        return _run(ctx)
    except Stop as stop:
        return stop.result
    except Cancelled:
        return Result("cancelled", "", phrases.CANCELLED)
    except Exception as e:  # noqa: BLE001 - a crash is reported, never swallowed
        return Result("failed", "", f"Setup crashed: {type(e).__name__}: {str(e)[:200]}")


def _save_state(app_dir: Path, **state) -> None:
    app_dir.mkdir(parents=True, exist_ok=True)
    path = app_dir / "state.json"
    try:
        cur = json.loads(path.read_text())
    except (OSError, ValueError):
        cur = {}
    cur.update(state)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(cur))
    tmp.replace(path)


def _load_state(app_dir: Path) -> dict:
    try:
        return json.loads((app_dir / "state.json").read_text())
    except (OSError, ValueError):
        return {}


def _run(ctx: Ctx) -> Result:
    s, sv = ctx.settings, ctx.services
    text = str(ctx.req.get("url") or ctx.req.get("text") or "").strip()

    # FIND
    ctx.step(stage=Stage.FIND, detail=phrases.FINDING.format(what=text[:60]))
    cands = sv.resolve(text, s)
    ctx.check_cancel()
    if not cands:
        return Result("failed", "Find", f"I could not find a GitHub repo for \"{text[:60]}\".")
    ref = cands[0]
    if len(cands) > 1:
        pick = ctx.interact.ask("repo_pick", {"candidates": [c.to_json() for c in cands[:5]]}, cancel=ctx.cancel)
        ctx.check_cancel()
        if pick is None:
            return Result("cancelled", "Find", phrases.CANCELLED)
        try:
            ref = cands[int(pick)]
        except (ValueError, IndexError, TypeError):
            return Result("cancelled", "Find", phrases.CANCELLED)
    ctx.app_dir = s.app_dir(ref.slug)
    trust = sv.trust_meta(ref)

    # CLONE to a temp folder (no hooks, nothing executed), then PLAN
    ctx.step(stage=Stage.CLONE, detail=phrases.CLONING.format(repo=f"{ref.owner}/{ref.name}"))
    tmp_root = Path(tempfile.mkdtemp(prefix="nimbus-clone-"))
    tmp = tmp_root / ref.name
    final: Path | None = None
    try:
        try:
            ref.sha = sv.clone(ref, tmp)
        except Exception as e:  # noqa: BLE001
            return Result("failed", "Clone", f"Could not download {ref.owner}/{ref.name}: {str(e)[:200]}")
        ctx.check_cancel()
        trust.flags = list(trust.flags) + list(sv.scan_tree(tmp))
        ctx.step(stage=Stage.PLAN, detail=phrases.PLANNING.format(repo=ref.name))
        plan = sv.plan(ref, tmp, trust, s)
        plan.repo, plan.trust = ref, trust
        plan.id = plan.id or uuid.uuid4().hex[:12]
        if not plan.steps:
            return Result("failed", "Plan", phrases.NO_PLAN.format(repo=ref.name))
        # drop what the safety rules refuse, and say so
        kept = []
        for st in plan.steps:
            verdict, why = safety.check(st.command_text(), tainted=st.source != "detector")
            if verdict == safety.DENY:
                plan.warnings.append(phrases.BLOCKED.format(title=st.title or st.id, why=why))
            else:
                kept.append(st)
        plan.steps = kept
        if not plan.steps:
            return Result("failed", "Plan", phrases.NO_PLAN.format(repo=ref.name))
        if any(f.severity == "block" for f in trust.flags) and plan.tier < Tier.CONTAINER:
            plan.warnings.append("This repo has a blocking trust flag: container-only unless you choose run anyway.")

        # APPROVAL: one card for the plan; nothing runs before a yes
        decision = ctx.interact.ask("repo_plan", {"plan": plan.to_card(), "text": phrases.ASK_PLAN.format(repo=ref.name)},
                                    timeout=s.plan_timeout_s, cancel=ctx.cancel)
        ctx.check_cancel()
        if isinstance(decision, str):
            decision = {"decision": decision}
        if not decision or decision.get("decision") != "yes":
            return Result("cancelled", "Plan", phrases.DECLINED.format(repo=ref.name))
        opts = decision.get("opts") or {}
        skip = set(opts.get("skip_steps") or [])
        if skip:
            plan.steps = [st for st in plan.steps if st.id not in skip]
        if opts.get("projects_dir"):
            s.projects_dir = Path(str(opts["projects_dir"])).expanduser()
        if not opts.get("allow_elevation", True):
            plan.steps = [st for st in plan.steps if st not in plan.elevation_steps]

        # move the clone into place only after the yes
        final = s.clone_dir(ref.name)
        final.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(tmp), str(final))
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)

    app = ctx.app_dir
    (app / "logs").mkdir(parents=True, exist_ok=True)
    (app / "plan.json").write_text(json.dumps(plan.to_json()))
    _save_state(app, plan_sha256=plan.sha256(), clone=str(final), stage="Install", done=[], attempts={}, lessons=[])
    ex = Executor(final, app / "home", app / "logs" / "setup.log", plan.step_hashes(), ctx.redactor, s, ctx.cancel,
                  on_line=lambda line: ctx.step(log=line))
    stopper = None
    try:
        ctx.services.env(ctx, plan, final)
        tried: list[str] = []
        for i, st in enumerate(plan.steps):
            ctx.check_cancel()
            stage = st.stage if isinstance(st.stage, Stage) else Stage(st.stage)
            ctx.step(stage=stage, substep=st.title, detail=st.title, attempt=0,
                     percent=int(100 * i / max(1, len(plan.steps))))
            res = _do_step(ctx, ex, plan, st, final, tried)
            if res is not None:
                return res
            _save_state(app, done=_load_state(app).get("done", []) + [st.id])

        rec = _record(plan, final, ctx)
        # RUN + VERIFY
        ctx.step(stage=Stage.RUN, substep="Starting", detail="Starting the app", percent=0)
        stopper = ctx.services.start(ctx, plan, final, rec)
        ctx.step(stage=Stage.VERIFY, substep="Checking it works", detail="Checking it works")
        outcome, how = "installed_unverified", ""
        chk = plan.launch.check or next((st.verify for st in reversed(plan.steps) if st.verify), None)
        if chk:
            ok, detail = ex.check(chk, final)
            ex.note(f"verify: {detail}")
            outcome = "verified" if ok else "installed_unverified"
            if not ok:
                how = f"Check said: {detail}."
        else:
            how = "No automatic check was available."
        rec.status = outcome
        # LAUNCHER + registry
        ctx.step(stage=Stage.LAUNCHER, detail="Creating the launcher")
        rec.paths["launcher_files"] = list(ctx.services.launcher(ctx, plan, rec) or [])
        ctx.registry.add(rec)
        _save_state(app, stage="Done")
        fmt = phrases.VERIFIED if outcome == "verified" else phrases.UNVERIFIED
        name = ref.name
        return Result(outcome, "Done", fmt.format(name=name, how=(how + " " + phrases.HOW.format(name=name)).strip()),
                      str(app / "logs" / "setup.log"), tried, slug=ref.slug)
    finally:
        ex.close()
        if callable(stopper) and ctx.cancel.is_set():
            stopper()


def _record(plan: Plan, clone: Path, ctx: Ctx) -> AppRecord:
    ref = plan.repo
    now = time.time()
    return AppRecord(slug=ref.slug, name=ref.name, repo_url=ref.url, commit=ref.sha or "", branch=ref.default_branch,
                     installed_at=now, updated_at=now, tier=plan.tier, stack=list(plan.stack),
                     paths={"clone": str(clone), "data": str(ctx.app_dir), "launcher_files": []},
                     plan_sha256=plan.sha256(), launch=plan.launch, env_keys=[k.name for k in plan.env_keys],
                     system_items=[{"manager": "", "name": st.title, "installed_by_nimbus": True, "remove_cmd": ""}
                                   for st in plan.elevation_steps],
                     trust={"score": plan.trust.score, "flags": [f.to_json() for f in plan.trust.flags]})


def _do_step(ctx: Ctx, ex: Executor, plan: Plan, st: Step, clone: Path, tried: list[str]) -> Result | None:
    """Run one step with up to max_attempts repairs. None = success; a Result = stop the whole run."""
    s = ctx.settings
    lessons = _load_state(ctx.app_dir).get("lessons", [])
    cur, attempt = st, 0
    while True:
        ctx.check_cancel()
        ok, tail = False, []
        try:
            if cur.needs_elevation or cur.tier == Tier.SYSTEM:
                if cur.sha() not in ex.approved:
                    raise NotApproved(cur.title)
                ctx.step(substep=phrases.NEED_ELEVATION.format(title=cur.title))
                ok = ctx.services.elevate(ctx, cur)
                if ok and cur.verify:
                    ok, detail = ex.check(cur.verify, clone)
                    tail = [detail]
                ex.note(f"elevated step {'done' if ok else 'not done'}: {cur.title}")
            else:
                res = ex.run(cur, tainted=cur.source != "detector")
                ok, tail = res.ok, res.tail
                if res.cancelled:
                    raise Stop(Result("cancelled", cur.stage.value, phrases.CANCELLED))
                if ok and cur.verify:
                    ok, detail = ex.check(cur.verify, clone)
                    if not ok:
                        tail = tail + [f"check failed: {detail}"]
        except LimitReached as e:
            msg = phrases.LIMIT_CMDS.format(n=s.max_cmds) if "commands" in str(e) else phrases.LIMIT_TIME
            return Result("stuck", cur.stage.value, msg, str(ex.log_path), tried)
        except (Blocked, NotApproved) as e:
            tail = [f"refused: {e}"]
            ex.note(tail[0])
        if ok:
            return None
        tried.append(f"{cur.title}: {cur.command_text()[:120]}")
        if cur.optional:
            ex.note(f"optional step failed, continuing: {cur.title}")
            return None
        attempt += 1
        if attempt > s.max_attempts:
            return Result("stuck", cur.stage.value, phrases.STUCK.format(title=st.title or st.id, log=ex.log_path),
                          str(ex.log_path), tried)
        ctx.step(attempt=attempt, substep=phrases.RETRY.format(n=attempt, max=s.max_attempts))
        lessons.append(f"attempt {attempt} of '{cur.title}' failed: {' | '.join(tail[-3:])[:300]}")
        _save_state(ctx.app_dir, lessons=lessons, attempts={st.id: attempt})
        fix = ctx.services.repair(cur, tail, attempt, list(lessons), plan)
        if fix is None:
            return Result("stuck", cur.stage.value, phrases.STUCK.format(title=st.title or st.id, log=ex.log_path),
                          str(ex.log_path), tried)
        fix.source = "advisor" if fix.source == "detector" else fix.source
        verdict, why = safety.check(fix.command_text(), tainted=True)
        if verdict == safety.DENY:
            lessons.append(f"refused suggestion {fix.command_text()[:80]}: {why}")
            continue
        if fix.sha() not in ex.approved:  # plan-delta card: anything outside the approved plan asks again
            ans = ctx.interact.ask("repo_plan", {"delta": True, "step": {"title": fix.title, "command": fix.command_text(),
                                                                       "elevation": fix.needs_elevation},
                                                 "text": f"Also run this to fix {st.title}?"}, cancel=ctx.cancel)
            ctx.check_cancel()
            if isinstance(ans, dict):
                ans = ans.get("decision")
            if ans != "yes":
                return Result("stuck", cur.stage.value, phrases.STUCK.format(title=st.title or st.id, log=ex.log_path),
                              str(ex.log_path), tried)
            ex.approve(fix)
        cur = fix
