"""Installed-app store: apps/<slug>/manifest.json plus apps/index.json. Atomic writes; names only, never secrets."""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from pathlib import Path

from .model import AppRecord

_lock = threading.RLock()


def _atomic(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, sort_keys=True)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


class Registry:
    def __init__(self, root):
        self.root = Path(root)

    def _manifest(self, slug: str) -> Path:
        return self.root / slug / "manifest.json"

    def _index(self) -> Path:
        return self.root / "index.json"

    def add(self, rec: AppRecord) -> None:
        if not re.fullmatch(r"[a-z0-9][a-z0-9._-]*", rec.slug):
            raise ValueError("bad slug")
        with _lock:
            _atomic(self._manifest(rec.slug), rec.to_json())
            idx = {r["slug"]: r for r in self._read_index()}
            idx[rec.slug] = {"slug": rec.slug, "name": rec.name, "status": rec.status, "repo_url": rec.repo_url}
            _atomic(self._index(), {"apps": sorted(idx.values(), key=lambda r: r["slug"])})

    def _read_index(self) -> list[dict]:
        try:
            return json.loads(self._index().read_text(encoding="utf-8"))["apps"]
        except (OSError, ValueError, KeyError):
            return []

    def get(self, slug: str) -> AppRecord | None:
        try:
            return AppRecord.from_json(json.loads(self._manifest(slug).read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return None

    def list_apps(self) -> list[AppRecord]:
        return [r for r in (self.get(i["slug"]) for i in self._read_index()) if r]

    def find(self, query: str) -> AppRecord | None:
        """Exact slug or name first, then a unique substring match ("immich" -> immich-app-immich)."""
        q = re.sub(r"[^a-z0-9]+", "", query.lower())
        if not q:
            return None
        apps = self.list_apps()
        norm = lambda s: re.sub(r"[^a-z0-9]+", "", s.lower())  # noqa: E731
        for r in apps:
            if q in (norm(r.slug), norm(r.name)):
                return r
        hits = [r for r in apps if q in norm(r.slug) or q in norm(r.name)]
        return hits[0] if len(hits) == 1 else None

    def remove(self, slug: str) -> None:
        with _lock:
            try:
                self._manifest(slug).unlink()
            except OSError:
                pass
            idx = [r for r in self._read_index() if r["slug"] != slug]
            _atomic(self._index(), {"apps": idx})
