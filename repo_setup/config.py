"""Settings and where things live. Tests point `data_dir` and `projects_dir` at a temp folder."""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

WIN = sys.platform.startswith("win")


def default_data_dir() -> Path:
    if WIN:
        return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local")) / "nimbus" / "apps"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "nimbus" / "apps"


@dataclass
class Settings:
    projects_dir: Path = field(default_factory=lambda: Path.home() / "Projects")
    data_dir: Path = field(default_factory=default_data_dir)
    github_token: str = ""  # optional; never logged
    max_attempts: int = 3  # repairs per failing step
    max_cmds: int = 40
    cmd_timeout_s: int = 300
    build_timeout_s: int = 1800
    total_timeout_s: int = 90 * 60
    auto_container_below_trust: int = 40
    allow_system_installs: bool = False
    plan_timeout_s: int = 600

    @classmethod
    def from_dict(cls, d: dict | None) -> "Settings":
        s = cls()
        for k, v in (d or {}).items():
            key = k.removeprefix("repo_setup.")
            if hasattr(s, key) and v not in (None, ""):
                cur = getattr(s, key)
                setattr(s, key, Path(os.path.expanduser(str(v))) if isinstance(cur, Path) else type(cur)(v))
        return s

    def app_dir(self, slug: str) -> Path:
        return Path(self.data_dir) / slug

    def clone_dir(self, name: str) -> Path:
        """<projects>/<name>, with -2, -3... on a collision. Never overwrites."""
        base = Path(self.projects_dir)
        path, n = base / name, 2
        while path.exists():
            path, n = base / f"{name}-{n}", n + 1
        return path
