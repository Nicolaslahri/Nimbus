"""Derive the expected handoff kinds of a corpus fixture from its JSON annotations (not from the HTML).

The annotations were written independently of the detector, so agreement is evidence. "hard" labels have an
explicit handoff statement in the fixture; "soft" labels are weaker hints (reported, not gated).
"""
from __future__ import annotations

import re

from checkout.types import HandoffKind as K

EQUIV = {
    K.OTP: {K.OTP, K.THREEDS_OTP},
    K.THREEDS_OTP: {K.THREEDS_OTP, K.THREEDS_APP},
    K.THREEDS_APP: {K.THREEDS_OTP, K.THREEDS_APP},
    K.UPI_QR: {K.UPI_QR, K.UPI_APPROVAL},
    K.UPI_APPROVAL: {K.UPI_QR, K.UPI_APPROVAL},
    K.NETBANKING: {K.NETBANKING, K.BANK_PAGE},
    K.BANK_PAGE: {K.NETBANKING, K.BANK_PAGE},
}


def _walk(o, out):
    if isinstance(o, dict):
        for k, v in o.items():
            out.append(str(k))
            _walk(v, out)
    elif isinstance(o, list):
        for v in o:
            _walk(v, out)
    elif o is not None:
        out.append(str(o))


def expected_handoffs(relpath: str, meta: dict) -> tuple[set, set]:
    """-> (hard_kinds, soft_kinds)"""
    parts: list[str] = []
    _walk(meta, parts)
    blob = (" | ".join(parts) + " | " + relpath).lower()
    sem = []
    for f in meta.get("fields", []) if isinstance(meta.get("fields"), list) else []:
        if isinstance(f, dict):
            sem.append(str(f.get("semantic", "")).lower())
    keyed = " ".join(str(meta.get(k, "")).lower() for k in ("pattern", "handoff", "page_type", "page_kind", "step",
                                                            "stepType", "kind", "nimbus_action", "fixture"))
    hard: set = set()
    soft: set = set()
    path = relpath.lower()
    if "captcha" in path or "captcha" in keyed:
        hard.add(K.CAPTCHA)
    if "3ds" in path or "3ds" in keyed or "3d_secure" in keyed:
        hard.add(K.THREEDS_OTP if any("otp" in s for s in sem) or "otp" in keyed.replace("app_approval", "") else
                 K.THREEDS_APP)
    elif any(re.search(r"(^|[._-])otp([._-]|$)|otp\.|\.otp", s) and "alternative" not in s for s in sem) or re.search(r"login[-_.]otp|login-2-otp",
                                                                                              path + keyed):
        hard.add(K.OTP)
    pk_keys = " ".join(str(meta.get(k, "")).lower() for k in ("pattern", "handoff") if "_or_" not in str(meta.get(k)))
    if "passkey" in path or "passkey" in pk_keys:
        hard.add(K.PASSKEY)
    elif "passkey" in blob or "webauthn" in blob:
        soft.add(K.PASSKEY)
    if "captcha" in blob and K.CAPTCHA not in hard:
        soft.add(K.CAPTCHA)
    if re.search(r"\bqr\b", blob):
        soft.add(K.UPI_QR)
    if "social_login" in keyed or "button-handoff" in path:
        hard.add(K.SOCIAL_LOGIN)
    elif "social_handoff" in blob:
        soft.add(K.SOCIAL_LOGIN)
    if "magic" in path or "magic" in keyed:
        hard.add(K.MAGIC_LINK)
    if "upi_app_approval" in blob:
        hard.add(K.UPI_APPROVAL)
    elif "upi_intent_or_qr" in blob or "upi-intent-qr" in path:
        hard.add(K.UPI_QR)
    if any(re.search(r"cvv|csc|cvc", s) for s in sem) or "cvv" in path:
        # a single opaque PSP frame hides the CVC from any observer; the engine hands that whole step over
        (soft if "payment-element" in path else hard).add(K.CVV)
    if "age-gate" in path or "gate.age" in blob or "age-gate" in keyed:
        hard.add(K.AGE_GATE)
    if "prescription" in keyed or any("prescription" in s or "file" in s for s in sem):
        hard.add(K.FILE_UPLOAD)
    if "netbanking" in blob or "net banking" in blob:
        soft.add(K.NETBANKING)
    if "hosted_payment_page_redirect" in blob or "gateway_redirect" in blob:
        soft.add(K.BANK_PAGE)
    if "geolocate" in blob:
        soft.add(K.GEOLOCATION)
    return hard, soft
