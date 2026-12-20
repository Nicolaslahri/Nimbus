# SPDX-License-Identifier: MIT
# Copyright (c) Nimbus contributors. See LICENSE.
"""Append-only, hash-chained JSONL audit log. No secrets: only handles, origins, outcomes and reason codes.

Tamper evidence only (a local attacker can rewrite the whole chain); it is not a trust boundary."""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from typing import Any, Optional

from . import redact
from .config import wallet_dir

ACTIONS = frozenset({"unlock", "lock", "fill", "fill_refused", "order_started", "confirm_shown", "confirm_yes",
                     "pay_clicked", "order_placed", "forget_all", "approve", "event_dropped", "unlock_failed", "revealed", "reveal_refused", "auto_unlock"})
_HANDLE = re.compile(r"^(login|card|upi|addr):[a-z0-9][a-z0-9._-]{0,63}$")
_CODE = re.compile(r"^[a-z0-9_.:-]{0,64}$")
_TEXT = re.compile(r"^[A-Za-z0-9_.:/@%+-]{0,120}$")
GENESIS = "0" * 64


def _clean(key: str, v: Any) -> Any:
    if v is None:
        return None
    if key == "handle":
        v = str(v)
        return v if _HANDLE.match(v) else None
    if key in ("reason", "outcome", "role", "mode"):
        v = str(v)
        return v if _CODE.match(v) else "invalid_code"
    if key in ("origin", "task", "cart_hash", "merchant", "order_id"):
        v = redact.scrub_line(str(v))[:120]
        return v if _TEXT.match(v) else redact.MARK + "]"
    if key in ("tab", "frame"):
        return v if isinstance(v, int) and not isinstance(v, bool) else None
    if key == "total":
        return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None
    return None


class AuditLog:
    def __init__(self, path: Optional[str] = None) -> None:
        self.path = path or os.path.join(wallet_dir(), "audit.jsonl")
        self._lock = threading.Lock()
        self._seq, self._last = self._recover()

    def _recover(self) -> "tuple[int, str]":
        seq, last = 0, GENESIS
        try:
            with open(self.path, "rb") as f:
                for line in f:
                    try:
                        e = json.loads(line)
                        seq, last = int(e["seq"]), e["hash"]
                    except (ValueError, KeyError):
                        pass
        except OSError:
            pass
        return seq, last

    @staticmethod
    def _digest(prev: str, body: dict) -> str:
        return hashlib.sha256((prev + json.dumps(body, sort_keys=True, separators=(",", ":"))).encode()).hexdigest()

    def append(self, action: str, **fields: Any) -> dict:
        if action not in ACTIONS:
            raise ValueError("unknown audit action")
        body: dict = {"ts": round(time.time(), 3), "action": action}
        for k in ("handle", "origin", "outcome", "reason", "role", "tab", "frame", "task", "cart_hash", "total",
                  "merchant", "order_id", "mode"):
            if k in fields:
                c = _clean(k, fields[k])
                if c is not None:
                    body[k] = c
        with self._lock:
            body["seq"] = self._seq + 1
            body["prev"] = self._last
            body["hash"] = self._digest(self._last, {k: v for k, v in body.items() if k not in ("hash", "prev")})
            line = (json.dumps(body, sort_keys=True) + "\n").encode()
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            try:
                os.write(fd, line)
                os.fsync(fd)
            finally:
                os.close(fd)
            self._seq, self._last = body["seq"], body["hash"]
        return body

    def tail(self, n: int = 50) -> list[dict]:
        n = max(1, min(int(n), 500))
        rows: list[dict] = []
        try:
            with open(self.path, "rb") as f:
                for line in f:
                    try:
                        rows.append(json.loads(line))
                    except ValueError:
                        pass
        except OSError:
            return []
        return rows[-n:]

    def verify(self) -> "tuple[bool, int]":
        """(chain intact, entries checked)."""
        prev, count = GENESIS, 0
        try:
            with open(self.path, "rb") as f:
                for line in f:
                    e = json.loads(line)
                    body = {k: v for k, v in e.items() if k not in ("hash", "prev")}
                    if e.get("prev") != prev or e.get("hash") != self._digest(prev, body):
                        return False, count
                    prev, count = e["hash"], count + 1
        except (OSError, ValueError, KeyError):
            return False, count
        return True, count
