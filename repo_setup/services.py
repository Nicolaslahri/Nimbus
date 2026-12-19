"""The real wiring: every part plugged into `Services`. Tests build their own `Services` with fakes."""
from __future__ import annotations

from . import advisor, elevate, envfile, finder, fixer, launcher, planner, trust, verify
from .pipeline import Services


def _plan(ref, root, trust_report, settings):
    p = planner.plan(ref, root, trust_report, settings)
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
        plan=_plan,
        repair=repair,
        env=envfile.build,
        elevate=elevate.Elevator(),
        launcher=launcher.create,
        start=verify.start,
    )
