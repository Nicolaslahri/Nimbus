"""Newsletter sweep and bulk unsubscribe.

Flow (three spoken steps, nothing happens before the last one):
  1. "clean up newsletters": read-only scan of recent inbox headers. Senders that send List-Unsubscribe are grouped
     by volume and how often you opened them, and shown as a numbered checklist card.
  2. "unsubscribe from 1, 3 and 5" (or "all"): a PREVIEW. It counts what would happen and changes nothing.
  3. "confirm unsubscribe": for each chosen sender, fires a one-click unsubscribe (RFC 8058 POST), or opens a
     prefilled mailto draft (you press Send), or opens the sender's unsubscribe page. Then adds an archive rule
     and moves that sender's existing mail out of the inbox (archive, never delete).

Mail access is the same IMAP app-password setup as integrations.py. Scanning opens the inbox read-only.
"""
from __future__ import annotations

import email
import email.header
import email.utils
import imaplib
import ipaddress
import json
import os
import re
import socket
import threading
import time
import urllib.parse
import urllib.request

import integrations

PLAN_TTL = 600           # seconds a checklist / preview stays valid
SCAN_LIMIT = 600         # newest inbox messages read
HEADERS = "(FLAGS BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE LIST-UNSUBSCRIBE LIST-UNSUBSCRIBE-POST)])"
ONE_CLICK_BODY = b"List-Unsubscribe=One-Click"
UA = {"User-Agent": "Nimbus desktop assistant", "Content-Type": "application/x-www-form-urlencoded"}

_lock = threading.Lock()
_plan: dict = {}         # {"at", "senders": [...], "chosen": [...], "dry": bool}


def config_dir() -> str:
    import quick
    return quick.CONFIG_DIR


def rules_path() -> str:
    return os.path.join(config_dir(), "unsub-rules.json")


# ================================================================ parsing

def _dec(s: str) -> str:
    try:
        return str(email.header.make_header(email.header.decode_header(s or ""))).strip()
    except Exception:  # noqa: BLE001
        return (s or "").strip()


def parse_list_unsubscribe(value: str, post: str = "") -> dict:
    """Pick the best unsubscribe method out of a List-Unsubscribe header (and List-Unsubscribe-Post)."""
    items = re.findall(r"<([^>]+)>", value or "")
    https = next((u.strip() for u in items if u.strip().lower().startswith("https://")), "")
    http = next((u.strip() for u in items if u.strip().lower().startswith("http://")), "")
    mailto = next((u.strip() for u in items if u.strip().lower().startswith("mailto:")), "")
    one_click = bool(https) and "list-unsubscribe=one-click" in (post or "").lower().replace(" ", "")
    if one_click:
        method, target = "one-click", https
    elif mailto:
        method, target = "mailto", mailto
    elif https or http:
        method, target = "web", https or http
    else:
        method, target = "", ""
    return {"method": method, "target": target, "https": https, "mailto": mailto, "web": https or http}


def scan_headers(raw: list[tuple[bytes, bytes]]) -> list[dict]:
    """raw: [(flags-and-meta, header bytes)]. Groups messages that offer List-Unsubscribe by sender address."""
    groups: dict[str, dict] = {}
    for meta, hdr in raw:
        h = email.message_from_bytes(hdr)
        lu = _dec(h.get("List-Unsubscribe", ""))
        if not lu:
            continue
        name, addr = email.utils.parseaddr(_dec(h.get("From", "")))
        addr = addr.lower()
        if not addr:
            continue
        g = groups.setdefault(addr, {"address": addr, "name": name or addr, "count": 0, "seen": 0, "subject": "",
                                     "unsub": {}})
        g["count"] += 1
        if rb"\Seen" in meta or b"\\Seen" in meta:
            g["seen"] += 1
        if not g["subject"]:
            g["subject"] = _dec(h.get("Subject", ""))
        u = parse_list_unsubscribe(lu, _dec(h.get("List-Unsubscribe-Post", "")))
        if u["method"] and (not g["unsub"] or _rank(u["method"]) < _rank(g["unsub"]["method"])):
            g["unsub"] = u
    out = []
    for g in groups.values():
        if not g["unsub"]:
            continue
        g["open_rate"] = round(100 * g["seen"] / g["count"]) if g["count"] else 0
        out.append(g)
    # most mail you ignore first: high volume, low open rate
    out.sort(key=lambda g: (-(g["count"] - g["seen"]), g["open_rate"], g["address"]))
    return out


def _rank(method: str) -> int:
    return {"one-click": 0, "mailto": 1, "web": 2}.get(method, 9)


# ================================================================ scanning (IMAP, read-only)

def fetch_raw(limit: int = SCAN_LIMIT) -> list[tuple[bytes, bytes]]:
    c = integrations._mail_cfg()
    box = imaplib.IMAP4_SSL(c["host"], timeout=20)
    rows: list[tuple[bytes, bytes]] = []
    try:
        box.login(c["user"], c["password"])
        box.select("INBOX", readonly=True)
        _, data = box.search(None, "ALL")
        ids = data[0].split()[-limit:]
        for i in range(0, len(ids), 100):
            chunk = b",".join(ids[i:i + 100]).decode()
            _, resp = box.fetch(chunk, HEADERS)
            for part in resp:
                if isinstance(part, tuple):
                    rows.append((part[0], part[1]))
    finally:
        try:
            box.logout()
        except Exception:  # noqa: BLE001
            pass
    return rows


def scan(raw: list | None = None) -> dict:
    """Step 1. Returns a quick.run-style result; stores the checklist for step 2."""
    rows = fetch_raw() if raw is None else raw
    ruled = set(load_rules())
    senders = [s for s in scan_headers(rows) if s["address"] not in ruled][:12]
    with _lock:
        _plan.clear()
        _plan.update({"at": time.time(), "senders": senders, "chosen": [], "dry": False})
    if not senders:
        return {"say": "No newsletters to clean up",
                "card": {"type": "info", "icon": "mark_email_read", "title": "Inbox is clean",
                         "text": "No senders with an unsubscribe link in your recent mail"}}
    items = [f"☐ {i}. {s['name']}: {s['count']} emails, {s['open_rate']}% opened" for i, s in enumerate(senders, 1)]
    return {"say": f"Found {len(senders)} newsletters. Say which to unsubscribe from, like 1 and 3, or all",
            "card": {"type": "notes", "icon": "unsubscribe", "title": "Newsletter cleanup", "items": items}}


# ================================================================ step 2: choose + preview

def parse_choice(text: str, n: int) -> list[int]:
    """'1, 3 and 5' / 'all' / 'the top 3' / '2 to 4' -> zero-based indexes."""
    t = text.lower()
    if re.search(r"\ball\b|\bevery\b|\beverything\b", t):
        return list(range(n))
    m = re.search(r"top\s+(\d+)|first\s+(\d+)", t)
    if m:
        return list(range(min(n, int(m.group(1) or m.group(2)))))
    picks: set[int] = set()
    for a, b in re.findall(r"(\d+)\s*(?:to|-|through)\s*(\d+)", t):
        picks.update(range(int(a), int(b) + 1))
    t2 = re.sub(r"(\d+)\s*(?:to|-|through)\s*(\d+)", " ", t)
    picks.update(int(x) for x in re.findall(r"\d+", t2))
    return sorted(p - 1 for p in picks if 1 <= p <= n)


def _live_plan() -> dict | None:
    with _lock:
        if _plan and time.time() - _plan["at"] < PLAN_TTL:
            return _plan
    return None


def preview(text: str) -> dict:
    """Step 2. Counts only; nothing is sent, opened or moved."""
    p = _live_plan()
    if not p:
        return {"say": "No newsletter list yet. Say clean up newsletters first"}
    idx = parse_choice(text, len(p["senders"]))
    if not idx:
        return {"say": "Which ones? Say numbers like 1 and 3, or all"}
    chosen = [p["senders"][i] for i in idx]
    with _lock:
        p["chosen"], p["dry"], p["at"] = chosen, True, time.time()
    lines, total = [], 0
    for s in chosen:
        total += s["count"]
        how = {"one-click": "one-click unsubscribe", "mailto": "unsubscribe email draft (you press Send)",
               "web": "opens their unsubscribe page"}[s["unsub"]["method"]]
        lines.append(f"{s['name']}: {how}, archive {s['count']} emails")
    lines.append("Nothing changed yet. Say confirm unsubscribe to go, or cancel")
    return {"say": f"Preview: {len(chosen)} senders, {total} emails to archive. Say confirm unsubscribe to go ahead",
            "card": {"type": "notes", "icon": "unsubscribe", "title": f"Unsubscribe from {len(chosen)}? (preview)",
                     "items": lines}}


def cancel() -> dict:
    with _lock:
        _plan.clear()
    return {"say": "Cancelled, nothing was changed"}


# ================================================================ step 3: act

def _public_https(url: str) -> bool:
    """One-click POSTs go to https hosts on the public internet only, never to this machine or the LAN."""
    u = urllib.parse.urlparse(url)
    if u.scheme != "https" or not u.hostname:
        return False
    try:
        for fam, _, _, _, addr in socket.getaddrinfo(u.hostname, u.port or 443, proto=socket.IPPROTO_TCP):
            ip = ipaddress.ip_address(addr[0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                return False
    except (OSError, ValueError):
        return False
    return True


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):  # noqa: D401
        return None


def one_click_post(url: str, opener=None) -> bool:
    """RFC 8058: POST List-Unsubscribe=One-Click, no cookies, no redirects. True on a 2xx answer."""
    if opener is None and not _public_https(url):
        return False
    req = urllib.request.Request(url, data=ONE_CLICK_BODY, headers=UA, method="POST")
    try:
        r = (opener or urllib.request.build_opener(_NoRedirect)).open(req, timeout=10)
        return 200 <= getattr(r, "status", r.getcode()) < 300
    except Exception:  # noqa: BLE001
        return False


def mailto_url(target: str) -> str:
    """A mailto: from List-Unsubscribe, with a subject filled in if the sender gave none."""
    u = urllib.parse.urlparse(target)
    q = urllib.parse.parse_qs(u.query)
    if "subject" not in q:
        q["subject"] = ["unsubscribe"]
    return "mailto:" + urllib.parse.quote(urllib.parse.unquote(u.path), safe="@,+") + "?" + \
        urllib.parse.urlencode({k: v[0] for k, v in q.items()}, quote_via=urllib.parse.quote)


def unsubscribe_one(s: dict, open_url, opener=None) -> str:
    """Returns what happened: 'unsubscribed', 'draft', 'page' or 'failed'. open_url opens a mailto/web target."""
    u = s["unsub"]
    if u["method"] == "one-click":
        if one_click_post(u["https"], opener):
            return "unsubscribed"
        u = {"method": "mailto" if u.get("mailto") else "web", "mailto": u.get("mailto"), "web": u.get("web")}
    if u["method"] == "mailto" and u.get("mailto"):
        open_url(mailto_url(u["mailto"]))
        return "draft"
    if u.get("web"):
        open_url(u["web"])
        return "page"
    return "failed"


# ---- archive rules (Nimbus's own; IMAP has no server-side filters)

def load_rules() -> list[str]:
    try:
        with open(rules_path(), encoding="utf-8") as f:
            return list(json.load(f).get("archive_senders", []))
    except (OSError, ValueError):
        return []


def save_rules(senders: list[str]) -> None:
    path = rules_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"archive_senders": sorted(set(senders))}, f, indent=1)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def archive_existing(addresses: list[str]) -> int:
    """Move that sender's mail out of the inbox. Gmail: drop the Inbox label. Others: MOVE to Archive. Never deletes."""
    c = integrations._mail_cfg()
    gmail = "gmail" in c["host"]
    box = imaplib.IMAP4_SSL(c["host"], timeout=20)
    moved = 0
    try:
        box.login(c["user"], c["password"])
        box.select("INBOX")
        folder = None
        if not gmail:
            _, lst = box.list()
            flat = [(x or b"").decode(errors="ignore").rsplit(" ", 1)[-1].strip('"') for x in lst or []]
            folder = next((f for f in flat if f.lower() in ("archive", "archives")), None)
            if not folder:
                return 0
        for a in addresses:
            _, d = box.search(None, "FROM", f'"{a}"')
            ids = d[0].split()
            if not ids:
                continue
            rng = b",".join(ids).decode()
            if gmail:
                box.store(rng, "-X-GM-LABELS", r"\Inbox")
            else:
                box.copy(rng, f'"{folder}"')
                box.store(rng, "+FLAGS", r"\Deleted")
                box.expunge()
            moved += len(ids)
    finally:
        try:
            box.logout()
        except Exception:  # noqa: BLE001
            pass
    return moved


def confirm(open_url, opener=None, archive=archive_existing) -> dict:
    """Step 3. Only runs after a preview for these exact senders."""
    p = _live_plan()
    if not p or not p.get("dry") or not p.get("chosen"):
        return {"say": "Nothing to confirm. Say clean up newsletters first"}
    chosen = p["chosen"]
    results = {}
    for s in chosen:
        results[s["address"]] = unsubscribe_one(s, open_url, opener)
    ok = [s for s in chosen if results[s["address"]] != "failed"]
    save_rules(load_rules() + [s["address"] for s in ok])
    _last_rules[:] = [s["address"] for s in ok]
    try:
        moved = archive([s["address"] for s in ok])
    except Exception:  # noqa: BLE001
        moved = -1
    with _lock:
        _plan.clear()
    word = {"unsubscribed": "unsubscribed", "draft": "draft opened, press Send", "page": "page opened, finish there",
            "failed": "failed"}
    items = [f"{s['name']}: {word[results[s['address']]]}" for s in chosen]
    items.append(f"Archived {moved} emails" if moved >= 0 else "Could not archive existing mail")
    n_done = sum(1 for r in results.values() if r == "unsubscribed")
    return {"say": f"{n_done} unsubscribed, {sum(1 for r in results.values() if r in ('draft', 'page'))} need you to finish",
            "card": {"type": "notes", "icon": "unsubscribe", "title": "Newsletter cleanup done", "items": items}}


def pick_and_go(text: str, open_url, opener=None, archive=archive_existing) -> dict:
    """Choose senders and unsubscribe right away: no second 'confirm' step. The result lists what was done, and
    'undo unsubscribe' (undo_last) lifts the archive rule again."""
    r = preview(text)
    p = _live_plan()
    if not p or not p.get("chosen"):
        return r
    return confirm(open_url, opener, archive)


_last_rules: list[str] = []


def undo_last() -> dict:
    """Take the archive rules the last cleanup added back out (mail already archived stays in the archive)."""
    if not _last_rules:
        return {"say": "No newsletter cleanup to undo"}
    gone, _last_rules[:] = list(_last_rules), []
    save_rules([a for a in load_rules() if a not in gone])
    return {"say": f"Undone: {len(gone)} sender{'s' if len(gone) != 1 else ''} will land in your inbox again. Mail already archived stays in the archive."}
