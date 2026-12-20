"""Paired-device registry: public keys only, JSON file mode 600.

Layout of devices.json:
    {"version": 1, "devices": {"<id>": {"id","name","pub","created","last_seen"}}}

`pub` is the base64url raw P-256 point. No secrets live here. Revoking removes
the entry and fires the revoke listeners so the gateway can close live sockets
immediately. Thread-safe; writes are atomic (temp file + rename).
"""
import json
import os
import tempfile
import threading
import time

from . import auth

DEFAULT_PATH = os.path.join(
    os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state"),
    "nimbus", "phone", "devices.json")

LAST_SEEN_WRITE_EVERY_S = 60
NAME_MAX = 40


class RegistryError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def clean_name(name):
    """Printable, single-line, bounded device name (it is shown on the PC approval card)."""
    s = "".join(c for c in str(name or "") if c.isprintable() and c not in "<>\r\n\t").strip()
    return s[:NAME_MAX] or "Phone"


class DeviceRegistry:
    def __init__(self, path=DEFAULT_PATH, max_devices=5, clock=time.time):
        self.path = path
        self.max_devices = max_devices
        self._clock = clock
        self._lock = threading.RLock()
        self._devices = {}
        self._listeners = []
        self._last_write = 0.0
        self._load()

    # -- persistence ------------------------------------------------------

    def _load(self):
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            # unreadable registry: keep a copy for inspection, start empty (fail closed)
            try:
                os.replace(self.path, self.path + ".corrupt")
            except OSError:
                pass
            return
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass
        for did, d in (data.get("devices") or {}).items():
            try:
                raw = auth.normalize_public_key(d["pub"])
                if auth.device_id_for(raw) != did:
                    continue
                self._devices[did] = {"id": did, "name": clean_name(d.get("name")), "pub": d["pub"],
                                      "created": float(d.get("created", 0)),
                                      "last_seen": float(d.get("last_seen", 0))}
            except (KeyError, ValueError, TypeError):
                continue

    def _save(self):
        d = os.path.dirname(self.path) or "."
        os.makedirs(d, mode=0o700, exist_ok=True)
        payload = json.dumps({"version": 1, "devices": self._devices}, indent=1, sort_keys=True)
        fd, tmp = tempfile.mkstemp(dir=d, prefix=".devices-")
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(payload)
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        self._last_write = self._clock()

    # -- queries ----------------------------------------------------------

    @staticmethod
    def _public(d):
        return {"id": d["id"], "name": d["name"], "fingerprint": auth.short_fingerprint(auth.b64u_decode(d["pub"])),
                "created": d["created"], "last_seen": d["last_seen"]}

    def get(self, device_id):
        """Full record incl. `pub_raw` bytes (internal use), or None."""
        with self._lock:
            d = self._devices.get(device_id)
            if not d:
                return None
            out = dict(d)
            out["pub_raw"] = auth.b64u_decode(d["pub"])
            return out

    def list(self):
        """Safe-to-send list (no key material beyond the fingerprint), newest first."""
        with self._lock:
            return sorted((self._public(d) for d in self._devices.values()),
                          key=lambda x: x["created"], reverse=True)

    def __len__(self):
        with self._lock:
            return len(self._devices)

    def has_capacity(self):
        with self._lock:
            return len(self._devices) < self.max_devices

    # -- mutations --------------------------------------------------------

    def add(self, name, pub):
        """Register a device. `pub` is base64url (raw point or SPKI). Returns its public record."""
        raw = auth.normalize_public_key(pub)
        did = auth.device_id_for(raw)
        with self._lock:
            if did in self._devices:
                raise RegistryError("already_paired")
            if len(self._devices) >= self.max_devices:
                raise RegistryError("too_many_devices")
            now = self._clock()
            self._devices[did] = {"id": did, "name": clean_name(name), "pub": auth.b64u_encode(raw),
                                  "created": now, "last_seen": 0.0}
            self._save()
            return self._public(self._devices[did])

    def touch(self, device_id):
        """Update last_seen; disk writes are throttled to one per minute."""
        with self._lock:
            d = self._devices.get(device_id)
            if not d:
                return
            d["last_seen"] = self._clock()
            if self._clock() - self._last_write >= LAST_SEEN_WRITE_EVERY_S:
                try:
                    self._save()
                except OSError:
                    pass

    def rename(self, device_id, name):
        with self._lock:
            if device_id not in self._devices:
                raise RegistryError("unknown_device")
            self._devices[device_id]["name"] = clean_name(name)
            self._save()

    def on_revoke(self, callback):
        """callback(device_id) runs after a device is removed (close its sockets here)."""
        self._listeners.append(callback)

    def revoke(self, device_id):
        with self._lock:
            if self._devices.pop(device_id, None) is None:
                return False
            self._save()
        self._notify([device_id])
        return True

    def revoke_all(self):
        with self._lock:
            ids = list(self._devices)
            self._devices.clear()
            self._save()
        self._notify(ids)
        return ids

    def _notify(self, ids):
        for did in ids:
            for cb in list(self._listeners):
                try:
                    cb(did)
                except Exception:
                    pass  # one broken listener must not keep a device alive
