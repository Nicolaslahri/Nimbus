"""What the "installed apps" list shows. Plain data for the QML card: no secrets, no commands, names only.

`rows()` is what `repo_apps` carries; `removal()` is what the uninstall confirmation lists, taken from the app's own
record so the card never shows something the uninstall will not do."""
from __future__ import annotations

import time
from pathlib import Path

from .model import AppRecord

KEEP_DATA = "Your own data is kept unless you choose to delete it."


def _short(path: str) -> str:
    home = str(Path.home())
    return "~" + path[len(home):] if path.startswith(home + "/") or path == home else path


def removal(rec: AppRecord) -> dict:
    """{"remove": [...], "data": [...], "system": [...]}. Strings only, home folder shortened."""
    paths = rec.paths or {}
    remove: list[str] = []
    for key in ("clone", "venv"):
        if paths.get(key):
            remove.append(_short(str(paths[key])))
    for f in paths.get("launcher_files") or []:
        remove.append(_short(str(f)))
    for kind, names in (rec.containers or {}).items():
        for n in (names if isinstance(names, (list, tuple)) else [names]):
            if n:
                remove.append(f"{kind}: {n}")
    data = [_short(str(paths["data"]))] if paths.get("data") else []
    system = [str(it.get("name") or it.get("title") or it.get("cmd") or it) for it in rec.system_items or []]
    return {"remove": remove, "data": data, "system": system}


def row(rec: AppRecord, status: dict, app_dir: str = "") -> dict:
    launch = rec.launch
    running = bool(status.get("running"))
    url = (status.get("url") or launch.url or "") if (running or launch.url) else ""
    return {
        "slug": rec.slug, "name": rec.name or rec.slug, "repo_url": rec.repo_url,
        "commit": (rec.commit or "")[:7], "branch": rec.branch, "status": rec.status,
        "running": running, "url": url, "kind": launch.kind, "can_start": bool(launch.argv),
        "stack": list(rec.stack or []), "trust": (rec.trust or {}).get("level", ""),
        "installed_at": rec.installed_at, "updated_at": rec.updated_at or rec.installed_at,
        "folder": str((rec.paths or {}).get("clone", "")),
        "removal": removal(rec),
        "log": str(Path(app_dir) / "logs" / "setup.log") if app_dir else "",
    }


def rows(registry, supervisor, data_dir: str = "") -> list[dict]:
    out = []
    for rec in registry.list_apps():
        try:
            st = supervisor.status(rec.slug)
        except Exception:  # noqa: BLE001 - a broken pid file must not hide the list
            st = {"running": False}
        out.append(row(rec, st, str(Path(data_dir) / rec.slug) if data_dir else ""))
    out.sort(key=lambda r: (not r["running"], -(r["updated_at"] or 0), r["name"].lower()))
    return out


def publish(svc, show: bool = False) -> list[dict]:
    """Send the list to the UI. `show` opens the card; otherwise the card only refreshes if it is already open."""
    data = rows(svc.registry(), svc.supervisor, str(svc.settings().data_dir))
    svc.emit("repo_apps", {"apps": data, "show": show, "t": time.time()})
    return data
