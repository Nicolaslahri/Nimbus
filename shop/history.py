# SPDX-License-Identifier: MIT
# Copyright (c) Nimbus contributors. See LICENSE.
"""Local order history. No secrets: merchant, items, totals, address HANDLE, masked payment label, order id.

It backs "same as last time" and the per-day limit. A pending order (Pay pressed, result not yet read) counts toward
the day, so a crash or a slow bank page can never reopen the budget. An unreadable history file fails closed."""
from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, replace
from typing import Any, Callable, Iterable, Optional

from wallet import redact

from .intent import clean_text

STATUSES = ("pending", "placed", "failed", "cancelled")
COUNTED = ("pending", "placed")          # statuses that use up the day's budget
IST_OFFSET_S = 19800
MAX_RECORDS = 500
_ORDER_ID = re.compile(r"^[A-Za-z0-9_#-]{3,40}$")


try:
    import fcntl
except ImportError:          # Windows: the in-process lock still applies; msvcrt locking is used below
    fcntl = None  # type: ignore[assignment]
try:
    import msvcrt
except ImportError:
    msvcrt = None  # type: ignore[assignment]

_LOCKS: dict[str, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()


def _path_lock(path: str) -> threading.RLock:
    """One lock per history file, shared by every OrderHistory object in this process that points at it."""
    key = os.path.realpath(path)
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(key, threading.RLock())


class HistoryError(Exception):
    pass


class HistoryCorrupt(HistoryError):
    """The history file exists but cannot be trusted. Spending checks refuse to run on it."""


class LimitExceeded(HistoryError):
    pass


@dataclass(frozen=True)
class HistItem:
    name: str
    quantity: int
    unit_price_paise: int


@dataclass(frozen=True)
class OrderRecord:
    record_id: str
    merchant_origin: str
    merchant_name: str
    items: tuple[HistItem, ...]
    total_paise: int
    address_handle: str
    status: str = "pending"
    created_at: float = 0.0
    updated_at: float = 0.0
    payment_label: str = ""
    order_id: str = ""
    eta_text: str = ""
    cart_hash: str = ""
    intent_hash: str = ""
    task_id: str = ""

    def to_dict(self) -> dict:
        d = {k: getattr(self, k) for k in self.__dataclass_fields__ if k != "items"}
        d["items"] = [{"name": i.name, "quantity": i.quantity, "unit_price_paise": i.unit_price_paise} for i in self.items]
        return d

    @classmethod
    def from_dict(cls, d: Any) -> "OrderRecord":
        if not isinstance(d, dict):
            raise HistoryCorrupt("record is not an object")
        try:
            items = tuple(HistItem(str(i["name"]), int(i["quantity"]), int(i["unit_price_paise"])) for i in d["items"])
            rec = cls(
                record_id=str(d["record_id"]), merchant_origin=str(d["merchant_origin"]), merchant_name=str(d["merchant_name"]),
                items=items, total_paise=int(d["total_paise"]), address_handle=str(d["address_handle"]),
                status=str(d.get("status", "pending")), created_at=float(d.get("created_at", 0)),
                updated_at=float(d.get("updated_at", 0)), payment_label=str(d.get("payment_label", "")),
                order_id=str(d.get("order_id", "")), eta_text=str(d.get("eta_text", "")),
                cart_hash=str(d.get("cart_hash", "")), intent_hash=str(d.get("intent_hash", "")), task_id=str(d.get("task_id", "")))
        except (KeyError, TypeError, ValueError) as e:
            raise HistoryCorrupt("bad record") from e
        if rec.status not in STATUSES:
            raise HistoryCorrupt("bad status")
        return rec


def _scrub(s: Any, limit: int) -> str:
    return redact.scrub_line(clean_text(s, limit))


def sanitize_record(r: OrderRecord) -> OrderRecord:
    """Bound and scrub every free-text field before it is written."""
    oid = clean_text(r.order_id, 40)
    return replace(
        r, merchant_name=_scrub(r.merchant_name, 60),
        items=tuple(HistItem(_scrub(i.name, 120), max(0, int(i.quantity)), int(i.unit_price_paise)) for i in r.items),
        payment_label=_scrub(r.payment_label, 60), eta_text=_scrub(r.eta_text, 60),
        order_id=oid if _ORDER_ID.match(oid) else "", task_id=clean_text(r.task_id, 64))


def day_start(now: float, tz_offset_s: int = IST_OFFSET_S) -> float:
    """Epoch seconds of local midnight (default India Standard Time) for the day containing `now`."""
    local = now + tz_offset_s
    return (local - local % 86400) - tz_offset_s


class OrderHistory:
    """JSON file under the wallet dir (0600), written atomically. Single process. `reserve` checks the day limit and
    records the pending order under one lock, so two flows cannot both pass the same budget."""

    def __init__(self, path: Optional[str] = None, *, clock: Callable[[], float] = time.time,
                 tz_offset_s: int = IST_OFFSET_S) -> None:
        if path is None:
            from wallet.config import wallet_dir
            path = os.path.join(wallet_dir(), "orders.json")
        self.path = path
        self._clock = clock
        self.tz = tz_offset_s
        self._lock = _path_lock(path)

    @contextlib.contextmanager
    def _txn(self):
        """Read-modify-write under this process's lock for the file and an OS file lock, so a second Nimbus process
        (or a second history object) cannot pass the same day budget at the same moment."""
        with self._lock:
            d = os.path.dirname(self.path) or "."
            os.makedirs(d, exist_ok=True)
            fd = os.open(self.path + ".lock", os.O_RDWR | os.O_CREAT, 0o600)
            try:
                if fcntl is not None:
                    fcntl.flock(fd, fcntl.LOCK_EX)
                elif msvcrt is not None:
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
                yield
            finally:
                try:
                    if fcntl is not None:
                        fcntl.flock(fd, fcntl.LOCK_UN)
                    elif msvcrt is not None:
                        os.lseek(fd, 0, os.SEEK_SET)
                        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                finally:
                    os.close(fd)

    # ---- storage
    def _load(self) -> list[OrderRecord]:
        try:
            with open(self.path, "rb") as f:
                raw = f.read()
        except FileNotFoundError:
            return []
        except OSError as e:
            raise HistoryCorrupt("history file unreadable") from e
        if not raw.strip():
            return []
        try:
            data = json.loads(raw)
        except ValueError as e:
            raise HistoryCorrupt("history file is not valid JSON") from e
        if not isinstance(data, dict) or not isinstance(data.get("orders"), list):
            raise HistoryCorrupt("history file has the wrong shape")
        return [OrderRecord.from_dict(d) for d in data["orders"]]

    def _save(self, recs: list[OrderRecord]) -> None:
        recs = sorted(recs, key=lambda r: r.created_at)[-MAX_RECORDS:]
        d = os.path.dirname(self.path) or "."
        os.makedirs(d, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".orders-", dir=d)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"v": 1, "orders": [r.to_dict() for r in recs]}, f, separators=(",", ":"))
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    # ---- writes
    def new_record(self, **kw: Any) -> OrderRecord:
        now = self._clock()
        kw.setdefault("record_id", uuid.uuid4().hex[:16])
        kw.setdefault("created_at", now)
        kw.setdefault("updated_at", now)
        return sanitize_record(OrderRecord(**kw))

    def add(self, rec: OrderRecord) -> OrderRecord:
        rec = sanitize_record(rec)
        with self._txn():
            recs = self._load()
            if any(r.record_id == rec.record_id for r in recs):
                raise HistoryError("duplicate record id")
            recs.append(rec)
            self._save(recs)
        return rec

    def reserve(self, rec: OrderRecord, *, per_day_paise: Optional[int], allow_over: bool = False) -> OrderRecord:
        """Atomically check the day budget and store `rec` as pending. Raises LimitExceeded when it would go over and
        the user did not acknowledge an over-limit confirmation."""
        rec = sanitize_record(replace(rec, status="pending"))
        with self._txn():
            recs = self._load()
            spent = self._spent(recs, self._clock())
            if per_day_paise is not None and not allow_over and spent + rec.total_paise > per_day_paise:
                raise LimitExceeded("per-day limit would be exceeded")
            recs.append(rec)
            self._save(recs)
        return rec

    def update(self, record_id: str, *, status: Optional[str] = None, order_id: Optional[str] = None,
               eta_text: Optional[str] = None) -> OrderRecord:
        if status is not None and status not in STATUSES:
            raise HistoryError("bad status")
        with self._txn():
            recs = self._load()
            for i, r in enumerate(recs):
                if r.record_id == record_id:
                    new = replace(r, updated_at=self._clock(), status=status or r.status,
                                  order_id=order_id if order_id is not None else r.order_id,
                                  eta_text=eta_text if eta_text is not None else r.eta_text)
                    recs[i] = sanitize_record(new)
                    self._save(recs)
                    return recs[i]
        raise HistoryError("no such record")

    def forget_all(self) -> None:
        with self._txn():
            try:
                os.unlink(self.path)
            except FileNotFoundError:
                pass

    # ---- reads
    def all(self) -> list[OrderRecord]:
        with self._lock:
            return sorted(self._load(), key=lambda r: r.created_at)

    def get(self, record_id: str) -> Optional[OrderRecord]:
        return next((r for r in self.all() if r.record_id == record_id), None)

    def last_order(self, merchant_origin: Optional[str] = None, *, statuses: Iterable[str] = ("placed",)) -> Optional[OrderRecord]:
        st = tuple(statuses)
        for r in reversed(self.all()):
            if r.status in st and (merchant_origin is None or r.merchant_origin == merchant_origin):
                return r
        return None

    def has_ordered_from(self, merchant_origin: str) -> bool:
        """True after at least one order that actually went through. A failed or cancelled try does not make a
        merchant familiar."""
        return self.last_order(merchant_origin) is not None

    def _spent(self, recs: list[OrderRecord], now: float) -> int:
        start = day_start(now, self.tz)
        return sum(r.total_paise for r in recs if r.status in COUNTED and start <= r.created_at < start + 86400)

    def spent_today(self, now: Optional[float] = None) -> int:
        with self._lock:
            return self._spent(self._load(), self._clock() if now is None else now)
