"""Where added widgets and their own data (todo lists) live: JSON files in the Nimbus config folder.

Written atomically and readable by the user only (chmod 600 on Linux/macOS; on Windows the folder is already inside
the user profile). A damaged file is kept aside as *.bad instead of being overwritten."""
from __future__ import annotations

import json
import os
import secrets
import threading

from . import adapters

_LOCK = threading.RLock()


class Store:
    def __init__(self, folder: str | None = None) -> None:
        self.folder = folder or adapters.config_dir()
        self.layout_path = os.path.join(self.folder, "widgets.json")
        self.data_path = os.path.join(self.folder, "widget-data.json")

    # ---- plumbing
    def _read(self, path: str, empty: dict) -> dict:
        try:
            with open(path, encoding="utf-8") as f:
                v = json.load(f)
            if isinstance(v, dict):
                return v
            raise ValueError("not an object")
        except FileNotFoundError:
            return empty
        except (OSError, ValueError):
            try:
                os.replace(path, path + ".bad")
            except OSError:
                pass
            return empty

    def _write(self, path: str, value: dict) -> None:
        os.makedirs(self.folder, exist_ok=True)
        tmp = f"{path}.{os.getpid()}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(value, f, ensure_ascii=False, indent=1)
        if os.name != "nt":
            os.chmod(tmp, 0o600)
        os.replace(tmp, path)

    # ---- added widgets
    def instances(self) -> list[dict]:
        with _LOCK:
            v = self._read(self.layout_path, {"v": 1, "instances": []}).get("instances", [])
        return [i for i in v if isinstance(i, dict) and i.get("uid") and i.get("type")]

    def _save_instances(self, items: list[dict]) -> None:
        self._write(self.layout_path, {"v": 1, "instances": items})

    def add_instance(self, type_: str, params: dict) -> dict:
        with _LOCK:
            items = self.instances()
            inst = {"uid": f"{type_}-{secrets.token_hex(3)}", "type": type_, "params": params}
            self._save_instances(items + [inst])
            return inst

    def update_instance(self, uid: str, params: dict) -> dict | None:
        with _LOCK:
            items = self.instances()
            for i in items:
                if i["uid"] == uid:
                    i["params"] = params
                    self._save_instances(items)
                    return i
        return None

    def remove_instance(self, uid: str) -> bool:
        with _LOCK:
            items = self.instances()
            kept = [i for i in items if i["uid"] != uid]
            if len(kept) == len(items):
                return False
            self._save_instances(kept)
            return True

    # ---- per-widget data (todo lists), keyed by name
    def data(self, name: str, default):
        with _LOCK:
            return self._read(self.data_path, {}).get(name, default)

    def set_data(self, name: str, value) -> None:
        with _LOCK:
            d = self._read(self.data_path, {})
            d[name] = value
            self._write(self.data_path, d)
