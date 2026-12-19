# SPDX-License-Identifier: MIT
# Copyright (c) Nimbus contributors. See LICENSE.
"""Shared value types. Handles and hints are the only wallet data the model may see."""
from __future__ import annotations

import enum
import re
from dataclasses import dataclass, field

_SLUG = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


class ItemKind(str, enum.Enum):
    LOGIN = "login"
    CARD = "card"
    UPI = "upi"
    ADDR = "addr"


class FillRole(str, enum.Enum):
    USERNAME = "username"
    PASSWORD = "password"
    TOTP = "totp"
    CC_NUMBER = "cc-number"
    CC_EXP = "cc-exp"
    CC_NAME = "cc-name"
    CC_CSC = "cc-csc"
    ADDRESS_LINE1 = "address-line1"
    ADDRESS_LINE2 = "address-line2"
    ADDRESS_CITY = "address-city"
    ADDRESS_STATE = "address-state"
    ADDRESS_POSTAL = "address-postal"
    PHONE = "phone"
    UPI_ID = "upi-id"


ROLES_BY_KIND: dict[ItemKind, frozenset[FillRole]] = {
    ItemKind.LOGIN: frozenset({FillRole.USERNAME, FillRole.PASSWORD, FillRole.TOTP}),
    ItemKind.CARD: frozenset({FillRole.CC_NUMBER, FillRole.CC_EXP, FillRole.CC_NAME, FillRole.CC_CSC}),
    ItemKind.UPI: frozenset({FillRole.UPI_ID}),
    ItemKind.ADDR: frozenset({FillRole.ADDRESS_LINE1, FillRole.ADDRESS_LINE2, FillRole.ADDRESS_CITY,
                              FillRole.ADDRESS_STATE, FillRole.ADDRESS_POSTAL, FillRole.PHONE}),
}
# Roles that may be filled into a listed cross-origin payment iframe. Logins and addresses never are.
PAYMENT_ROLES = frozenset({FillRole.CC_NUMBER, FillRole.CC_EXP, FillRole.CC_NAME, FillRole.CC_CSC, FillRole.UPI_ID})


class WalletError(Exception):
    """Base class. Messages must never contain secret values."""


class InvalidHandle(WalletError, ValueError):
    pass


@dataclass(frozen=True)
class Handle:
    kind: ItemKind
    slug: str

    def __post_init__(self) -> None:
        try:
            object.__setattr__(self, "kind", ItemKind(self.kind))
        except ValueError:
            raise InvalidHandle(f"unknown handle kind: {str(self.kind)[:20]!r}") from None
        if not isinstance(self.slug, str) or not _SLUG.match(self.slug):
            raise InvalidHandle("handle slug must be 1-64 chars of a-z 0-9 . _ - and start with a letter or digit")

    def __str__(self) -> str:
        return f"{self.kind.value}:{self.slug}"

    @classmethod
    def parse(cls, text: "str | Handle") -> "Handle":
        if isinstance(text, Handle):
            return text
        if not isinstance(text, str) or text.count(":") != 1:
            raise InvalidHandle("a handle looks like kind:slug")
        kind, slug = text.split(":")
        return cls(kind, slug)  # type: ignore[arg-type]

    def allows(self, role: "FillRole | str") -> bool:
        try:
            return FillRole(role) in ROLES_BY_KIND[self.kind]
        except ValueError:
            return False


@dataclass(frozen=True)
class OriginBinding:
    """Where an item may be filled. Origins are exact "https://host[:port]" strings (no paths, no wildcards)."""
    origins: list[str] = field(default_factory=list)
    payment_iframe_origins: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        for lst in (self.origins, self.payment_iframe_origins):
            for o in lst:
                if not isinstance(o, str) or not re.fullmatch(r"https://[a-z0-9.-]+(:\d{1,5})?", o):
                    raise ValueError("binding origins must be lowercase https://host[:port], got %r" % (o if isinstance(o, str) else type(o),))

    def to_dict(self) -> dict:
        return {"origins": list(self.origins), "payment_iframe_origins": list(self.payment_iframe_origins)}

    @classmethod
    def from_dict(cls, d: dict) -> "OriginBinding":
        return cls(list(d.get("origins", [])), list(d.get("payment_iframe_origins", [])))


@dataclass(frozen=True)
class MaskedHint:
    handle: Handle
    text: str

    def to_dict(self) -> dict:
        return {"handle": str(self.handle), "text": self.text}
