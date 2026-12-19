"""Plain data for repo setup. Everything round-trips through JSON; the plan hash is what an approval covers."""
from __future__ import annotations

import dataclasses
import hashlib
import json
import typing
from dataclasses import dataclass, field
from enum import Enum, IntEnum


class Stage(str, Enum):
    FIND = "Find"
    PLAN = "Plan"
    CLONE = "Clone"
    INSTALL = "Install"
    BUILD = "Build"
    RUN = "Run"
    VERIFY = "Verify"
    LAUNCHER = "Launcher"
    DONE = "Done"


STAGE_NAMES = [s.value for s in Stage if s is not Stage.DONE]


class Tier(IntEnum):
    LOCAL = 1      # project-local: venv, node_modules, nothing outside the folder
    CONTAINER = 2  # docker/podman
    SYSTEM = 3     # pacman/apt/winget, global installs; per-step approval only


OUTCOMES = ("verified", "installed_unverified", "stuck", "cancelled", "failed")


def _jsonable(v):
    if dataclasses.is_dataclass(v) and not isinstance(v, type):
        return {f.name: _jsonable(getattr(v, f.name)) for f in dataclasses.fields(v)}
    if isinstance(v, Enum):
        return v.value
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    if isinstance(v, dict):
        return {k: _jsonable(x) for k, x in v.items()}
    return v


class _Json:
    def to_json(self) -> dict:
        return _jsonable(self)

    @classmethod
    def from_json(cls, data: dict):
        hints = typing.get_type_hints(cls)
        kwargs = {}
        for f in dataclasses.fields(cls):
            if f.name in data:
                kwargs[f.name] = _build(hints[f.name], data[f.name])
        return cls(**kwargs)


def _build(hint, value):
    if value is None:
        return None
    origin = typing.get_origin(hint)
    args = typing.get_args(hint)
    if origin in (typing.Union, getattr(__import__("types"), "UnionType", ())):
        inner = [a for a in args if a is not type(None)]
        return _build(inner[0], value) if len(inner) == 1 else value
    if origin is list:
        return [_build(args[0], x) for x in value]
    if origin is dict:
        return dict(value)
    if isinstance(hint, type):
        if issubclass(hint, _Json):
            return hint.from_json(value)
        if issubclass(hint, Enum):
            return hint(value)
    return value


@dataclass
class RepoRef(_Json):
    owner: str = ""
    name: str = ""
    url: str = ""
    default_branch: str = "main"
    stars: int = 0
    forks: int = 0
    license: str | None = None
    pushed_at: str = ""
    created_at: str = ""
    archived: bool = False
    fork: bool = False
    owner_type: str = ""
    owner_created_at: str = ""
    description: str = ""
    topics: list[str] = field(default_factory=list)
    size_kb: int = 0
    sha: str | None = None

    @property
    def slug(self) -> str:
        import re
        return re.sub(r"[^a-z0-9._-]+", "-", f"{self.owner}-{self.name}".lower()).strip("-")


@dataclass
class Flag(_Json):
    id: str = ""
    severity: str = "info"  # info | warn | block
    file: str = ""
    line: int = 0
    text: str = ""
    why: str = ""


@dataclass
class TrustReport(_Json):
    score: int = 50
    level: str = "medium"  # high | medium | low
    signals: list[dict] = field(default_factory=list)
    flags: list[Flag] = field(default_factory=list)


@dataclass
class Check(_Json):
    kind: str = "cmd"  # cmd | http | port | process | file
    spec: dict = field(default_factory=dict)
    timeout_s: int = 60


@dataclass
class Step(_Json):
    id: str = ""
    stage: Stage = Stage.INSTALL
    title: str = ""
    argv: list[str] = field(default_factory=list)
    shell: str | None = None
    cwd: str = "."  # relative to the clone
    env: dict = field(default_factory=dict)
    tier: Tier = Tier.LOCAL
    needs_elevation: bool = False
    timeout_s: int = 300
    network: bool = True
    writes: list[str] = field(default_factory=list)
    verify: Check | None = None
    source: str = "detector"  # detector | advisor | readme | ci
    optional: bool = False

    def command_text(self) -> str:
        return self.shell if self.shell else " ".join(self.argv)

    def sha(self) -> str:
        """What an approval binds to: the command, where it runs, its environment, elevation and the check that
        runs afterwards (a verify command is a command too)."""
        body = json.dumps([self.argv, self.shell, self.cwd, sorted(self.env.items()), int(self.tier),
                           self.needs_elevation, _jsonable(self.verify)], sort_keys=True)
        return hashlib.sha256(body.encode()).hexdigest()


@dataclass
class EnvKey(_Json):
    name: str = ""
    kind: str = "ask"  # secret | generated | default | ask
    example: str = ""
    required: bool = True
    hint: str = ""


@dataclass
class LaunchSpec(_Json):
    argv: list[str] = field(default_factory=list)
    cwd: str = "."
    env: dict = field(default_factory=dict)
    kind: str = "cli"  # server | gui | cli | compose
    port: int = 0
    url: str = ""
    check: Check | None = None


@dataclass
class Plan(_Json):
    id: str = ""
    repo: RepoRef = field(default_factory=RepoRef)
    trust: TrustReport = field(default_factory=TrustReport)
    tier: Tier = Tier.LOCAL
    stack: list[str] = field(default_factory=list)
    steps: list[Step] = field(default_factory=list)
    ports: list[int] = field(default_factory=list)
    env_keys: list[EnvKey] = field(default_factory=list)
    est_download_mb: int = 0
    est_disk_mb: int = 0
    runtimes: list[str] = field(default_factory=list)
    launch: LaunchSpec = field(default_factory=LaunchSpec)
    uninstall_paths: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    platform_ok: bool = True
    alt_routes: list[dict] = field(default_factory=list)

    @property
    def elevation_steps(self) -> list[Step]:
        return [s for s in self.steps if s.needs_elevation or s.tier == Tier.SYSTEM]

    def step_hashes(self) -> set[str]:
        return {s.sha() for s in self.steps}

    def sha256(self) -> str:
        body = json.dumps(sorted(s.sha() for s in self.steps) + [self.launch.argv, self.launch.cwd, self.repo.url, int(self.tier)])
        return hashlib.sha256(body.encode()).hexdigest()

    def to_card(self) -> dict:
        """What the plan card shows. No secrets can be in here: env values are never part of a plan."""
        return {
            "plan_id": self.id,
            "repo": {"name": f"{self.repo.owner}/{self.repo.name}", "url": self.repo.url, "stars": self.repo.stars,
                     "pushed_at": self.repo.pushed_at, "license": self.repo.license or "none"},
            "trust": {"score": self.trust.score, "level": self.trust.level,
                      "flags": [f.to_json() for f in self.trust.flags]},
            "tier": int(self.tier), "stack": self.stack, "runtimes": self.runtimes, "ports": self.ports,
            "needs_elevation": bool(self.elevation_steps),
            "steps": [{"id": s.id, "stage": s.stage.value, "title": s.title, "command": s.command_text(),
                       "elevation": s.needs_elevation or s.tier == Tier.SYSTEM, "optional": s.optional,
                       "source": s.source} for s in self.steps],
            "env_keys": [{"name": k.name, "kind": k.kind, "required": k.required, "hint": k.hint} for k in self.env_keys],
            "download_mb": self.est_download_mb, "disk_mb": self.est_disk_mb,
            "warnings": self.warnings, "alt_routes": self.alt_routes,
            "uninstall_paths": self.uninstall_paths,
        }


@dataclass
class Result(_Json):
    outcome: str = "failed"  # see OUTCOMES
    stage: str = ""
    summary: str = ""
    log_path: str = ""
    tried: list[str] = field(default_factory=list)
    slug: str = ""


@dataclass
class AppRecord(_Json):
    slug: str = ""
    name: str = ""
    repo_url: str = ""
    commit: str = ""
    branch: str = ""
    installed_at: float = 0.0
    updated_at: float = 0.0
    tier: Tier = Tier.LOCAL
    stack: list[str] = field(default_factory=list)
    paths: dict = field(default_factory=dict)  # clone, data, venv, launcher_files[]
    plan_sha256: str = ""
    launch: LaunchSpec = field(default_factory=LaunchSpec)
    env_keys: list[str] = field(default_factory=list)  # NAMES only, never values
    containers: dict = field(default_factory=dict)
    system_items: list[dict] = field(default_factory=list)
    runtime_items: list[dict] = field(default_factory=list)
    status: str = "installed_unverified"  # verified | installed_unverified | broken
    trust: dict = field(default_factory=dict)
    schema: int = 1
