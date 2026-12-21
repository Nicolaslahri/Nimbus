"""The real wiring: every part plugged into `Services`. Tests build their own `Services` with fakes."""
from __future__ import annotations

from . import advisor, elevate, envfile, finder, fixer, launcher, planner, trust, verify
from .pipeline import Services


def _plan(ref, root, trust_report, settings, adv=None):
    p = planner.plan(ref, root, trust_report, settings)
    if adv is not None and not p.launch.argv:
        # the rules found nothing to start: the model reads the README, build and CI files and says how the author
        # meant it to run (live 2026-12-21: a Windows desktop app whose README says `docker run ...`; the owner:
        # "it's Sonnet, it should figure this out"). Its steps are checked by validate_steps like every advisor step.
        try:
            import sys  # noqa: PLC0415
            ap = adv.plan(root, {"name": ref.name, "platform": sys.platform, "detected": list(p.stack),
                                 "note": "the rule-based planner found no command to start it"})
            run = ap.run or {}
            if run.get("argv"):
                from .model import LaunchSpec  # noqa: PLC0415
                port = int(run.get("port") or 0)
                p.steps = list(ap.steps) or list(p.steps)
                p.launch = LaunchSpec(argv=list(run["argv"]), cwd=str(run.get("cwd") or "."), kind=str(run.get("kind") or "server"),
                                      port=port, url=f"http://127.0.0.1:{port}/" if port else "")
                p.stack = list(p.stack) + [f"advisor:{ap.route}"]
                p.warnings = list(p.warnings) + [f"Planned by reading the README: {d}" for d in ap.doubts[:3]]
        except Exception:  # noqa: BLE001 - the rule-based plan stands
            pass
    p.env_keys = envfile.merge_keys(envfile.discover(root), p.env_keys)  # the card lists key names before the yes
    return p


def real_services(settings, use_advisor: bool = True) -> Services:
    """`settings` is a Settings or a callable returning one (the daemon re-reads it per job)."""
    adv = advisor.make_advisor(enabled=use_advisor)
    repair = fixer.Fixer(settings, adv)
    return Services(
        resolve=finder.resolve_safe,
        trust_meta=trust.trust_meta,
        clone=finder.clone,
        scan_tree=trust.scan_tree,
        rescore=trust.rescore,
        plan=lambda ref, root, trust_report, st: _plan(ref, root, trust_report, st, adv),
        repair=repair,
        env=envfile.build,
        elevate=elevate.Elevator(),
        launcher=launcher.create,
        start=verify.start,
    )
