"""Document, whiteboard and receipt scanner.

"scan this page" / "scan the whiteboard" / "scan this receipt" / "take notes from this": the camera is leased for up to
3 s at 3 fps, the sharpest frame is cut out and flattened (camera/docscan_cv.py), read with vision.ocr, and turned into
clean text plus a short summary (page), tidy notes plus a to-do list (whiteboard, notes) or a table of fields
(receipt). The corrected image lives in memory only: nothing is written unless the user then says "save this scan",
and that needs a yes on a confirm first (the one explicit-save exception).

Privacy: OCR and vision are local unless the user turned on cloud frames for this feature. Text that looks like a card
or ID number is masked, never copied, never put in notes, and not sent to a second model call.
"""
import base64
import json
import os
import re
import threading
import time
from datetime import date, datetime

import numpy as np

from .. import docscan_cv, kill
from ..errors import CameraError
from . import FeatureSpec, Result, register_feature

FEATURE_ID = "doc-scan"
TONE = "#ffd18c"
ICON = "document_scanner"
KEEP_S = 600            # how long the last scan stays in memory for "save this scan"
SAVE_DIR_NAME = "Nimbus scans"

_NOUN = r"(?:page|document|doc|paper|receipt|bill|invoice|whiteboard|white\s+board|board)"
SCAN_RES = (
    r"^\W*(?:(?:hey\s+)?nimbus\W+)?(?:please\s+)?scan\s+(?:this|that)(?:\s+" + _NOUN + r")?\W*$",
    r"^\W*(?:(?:hey\s+)?nimbus\W+)?(?:please\s+)?scan\s+(?:the|my)\s+" + _NOUN + r"\W*$",
    r"^\W*(?:(?:hey\s+)?nimbus\W+)?(?:please\s+)?take\s+notes\s+from\s+this\W*$",
)
SAVE_RE = re.compile(r"^\W*(?:(?:hey\s+)?nimbus\W+)?(?:please\s+)?save\s+(?:this|that|the)\s+scan\W*$", re.I)
SAVE_PHRASE = r"^\W*(?:(?:hey\s+)?nimbus\W+)?(?:please\s+)?save\s+(?:this|that|the)\s+scan\W*$"

_last = {"img": None, "t": 0.0}
_last_lock = threading.Lock()
_clock = time.time


# ------------------------------------------------------------------------------------------ in-memory last scan
def _remember(img) -> None:
    kill.add_listener(_on_kill)       # (idempotent) "camera off" drops the picture from memory
    with _last_lock:
        _last["img"], _last["t"] = img, _clock()


def forget_last() -> None:
    with _last_lock:
        _last["img"], _last["t"] = None, 0.0


def last_scan():
    with _last_lock:
        if _last["img"] is None or _clock() - _last["t"] > KEEP_S:
            return None
        return _last["img"]


def _on_kill(tripped: bool) -> None:
    if tripped:
        forget_last()


kill.add_listener(_on_kill)


# ------------------------------------------------------------------------------------------ mode
def detect_mode(text: str) -> str:
    t = (text or "").lower()
    if re.search(r"\b(receipt|bill|invoice)\b", t):
        return "receipt"
    if re.search(r"\bwhite\s*board\b|\bboard\b", t):
        return "whiteboard"
    if "take notes" in t:
        return "notes"
    return "page"


# ------------------------------------------------------------------------------------------ sensitive text
_CARD_RE = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
_ID_RES = (("Aadhaar", re.compile(r"(?<!\d)(?<!\d\s)\d{4}\s\d{4}\s\d{4}(?!\s?\d)")),
           ("PAN", re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")),
           ("SSN", re.compile(r"(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)")))


def _luhn(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2:
            d = d * 2 - 9 if d * 2 > 9 else d * 2
        total += d
    return total % 10 == 0


def _card_spans(text: str) -> list:
    spans = []
    for m in _CARD_RE.finditer(text or ""):
        digits = re.sub(r"\D", "", m.group(0))
        if 13 <= len(digits) <= 19 and _luhn(digits):
            spans.append((m.start(), m.end()))
    return spans


def sensitive_kinds(text: str) -> list:
    """['card'] / ['Aadhaar', ...]: what private-looking numbers the text holds."""
    kinds = ["card"] if _card_spans(text) else []
    kinds += [name for name, rx in _ID_RES if rx.search(text or "")]
    return kinds


def mask_sensitive(text: str) -> str:
    out = text or ""
    for a, b in reversed(_card_spans(out)):
        digits = re.sub(r"\D", "", out[a:b])
        out = out[:a] + "•••• " + digits[-4:] + out[b:]
    for _, rx in _ID_RES:
        out = rx.sub(lambda m: "•••• " + re.sub(r"\W", "", m.group(0))[-4:], out)
    return out


def sensitive_notice(kinds: list) -> str:
    if "card" in kinds:
        return "This looks like a card number, keeping it local and not copying it"
    return "This looks like an ID number, keeping it local and not copying it"


# ------------------------------------------------------------------------------------------ text helpers
def clean_text(raw: str) -> str:
    """OCR text with the hard line wraps and hyphen breaks undone; blank lines stay as paragraph breaks."""
    paras, cur = [], []
    for line in (raw or "").replace("\r", "").split("\n"):
        s = re.sub(r"[ \t]+", " ", line).strip()
        if not s:
            if cur:
                paras.append(cur)
            cur = []
        else:
            cur.append(s)
    if cur:
        paras.append(cur)
    out = []
    for lines in paras:
        buf = lines[0]
        for nxt in lines[1:]:
            if buf.endswith("-") and nxt[:1].islower():
                buf = buf[:-1] + nxt
            elif buf[-1] not in ".!?:;" and nxt[:1].islower() and not re.match(r"^[-*•\d]", nxt):
                buf += " " + nxt
            else:
                out.append(buf)
                buf = nxt
        out.append(buf)
        out.append("")
    return "\n".join(out).strip()


def fallback_summary(text: str, n: int = 3) -> list:
    """No model: the first n sentences, shortened."""
    sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text or "") if len(s.strip()) > 12]
    return [s if len(s) <= 140 else s[:137].rstrip() + "..." for s in sents[:n]]


def _bullets(block: str) -> list:
    return [re.sub(r"^\s*(?:[-*•]|\d+[.)])\s*", "", ln).strip() for ln in block.splitlines()
            if re.match(r"^\s*(?:[-*•]|\d+[.)])\s+\S", ln)]


_TODO_LINE = re.compile(r"^\s*(?:[-*•]\s*)?(?:\[\s?\]|☐|□|to[\s-]?do\b\s*[:\-]?|action(?:\s+items?)?\s*[:\-])\s*(?P<t>\S.*)$", re.I)
_TODO_HEAD = re.compile(r"^\s*(?:#+\s*)?(?:to[\s-]?do|action\s+items?|next\s+steps?)s?\s*:?\s*$", re.I)


def extract_todos(text: str) -> list:
    todos, in_block = [], False
    for ln in (text or "").splitlines():
        if _TODO_HEAD.match(ln):
            in_block = True
            continue
        if not ln.strip():
            in_block = False
            continue
        m = _TODO_LINE.match(ln)
        if m:
            todos.append(m.group("t").strip())
        elif in_block:
            item = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s*", "", ln).strip()
            if item:
                todos.append(item)
    seen, out = set(), []
    for t in todos:
        if t.lower() not in seen:
            seen.add(t.lower())
            out.append(t)
    return out


def tidy_notes_fallback(text: str) -> str:
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in (text or "").splitlines() if ln.strip()]
    out = []
    for ln in lines:
        if _TODO_HEAD.match(ln) or _TODO_LINE.match(ln):
            continue
        if len(ln) < 40 and (ln.isupper() or ln.endswith(":")):
            out.append("\n## " + ln.rstrip(":").title())
        else:
            out.append("- " + re.sub(r"^\s*[-*•]\s*", "", ln))
    return "\n".join(out).strip()


# ------------------------------------------------------------------------------------------ receipt parser
_CUR = r"(?:₹|rs\.?|inr|\$|€|£|eur|usd)"
_AMT_END = re.compile(r"(?P<n>-?\d[\d.,]*)\s*" + _CUR + r"?\s*[A-Za-z]?\s*$", re.I)
_AMT_ANY = re.compile(r"(?<![\w.,])-?\d[\d.,]*\d(?![\w])|(?<![\w.,])\d(?![\w.,])")
_MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_TOTAL_KW = re.compile(r"\b(grand\s*total|net\s+payable|net\s+total|amount\s+(?:due|payable|paid)|total\s+(?:due|amount|payable)|balance\s+due|total|summe|gesamt|betrag)\b", re.I)
_NOT_TOTAL = re.compile(r"sub\s*-?\s*total|total\s+(?:items?|qty|quantity|units?|savings?|discount)|items?\s+total|total\s+(?:tax|gst|vat|cgst|sgst)", re.I)
_SUBTOTAL = re.compile(r"sub\s*-?\s*total|taxable|zwischensumme", re.I)
_TAX_KW = re.compile(r"\b(cgst|sgst|utgst|igst|gst|vat|tax|mwst|ust|cess)\b", re.I)
_TOTAL_TAX = re.compile(r"total\s+(?:tax|gst|vat)|(?:tax|gst|vat)\s+total", re.I)
_JUNK_LINE = re.compile(r"gstin|\bgst\s*no|phone|\btel\b|\bph\b|mobile|invoice\s*(?:no|#)|bill\s*(?:no|#)|\bcashier\b|\btable\b|www\.|@|\border\b|\bdate\b|\btime\b|"
                        r"thank|welcome|visit|\bchange\b|\bcash\b|\bcard\b|\bupi\b|\bpaid\b|round\s*off|\bhsn\b|\bqty\b.*\bamount\b|\bdescription\b|\bitem\b.*\bprice\b", re.I)
_HEADER_JUNK = re.compile(r"receipt|invoice|bill|cash\s*memo|gstin|^tel|phone|welcome|thank|date|www\.|@|^\W*\d|tax", re.I)


def to_float(s: str):
    """'1,234.50' / '3,60' / '1.234,50' / '₹ 31' -> float, or None."""
    s = re.sub(r"[^\d.,-]", "", s or "")
    if not re.search(r"\d", s):
        return None
    neg = s.startswith("-")
    s = s.lstrip("-")
    if "," in s and "." in s:
        dec = "," if s.rfind(",") > s.rfind(".") else "."
        thou = "." if dec == "," else ","
        s = s.replace(thou, "").replace(dec, ".")
    elif "," in s:
        s = s.replace(",", ".") if (s.count(",") == 1 and re.search(r",\d{1,2}$", s)) else s.replace(",", "")
    elif s.count(".") > 1:
        s = s.replace(".", "")
    try:
        v = float(s)
    except ValueError:
        return None
    return -v if neg else v


def _last_amount(line: str, need_decimals: bool = False, strip_pct: bool = True):
    """(value, start_index) of the amount at the end of the line, percentages removed."""
    clean = re.sub(r"\d+(?:[.,]\d+)?\s*%", " ", line) if strip_pct else line
    m = _AMT_END.search(clean.rstrip())
    if not m:
        return None
    raw = m.group("n")
    if need_decimals and not re.search(r"[.,]\d{1,2}$", raw):
        return None
    v = to_float(raw)
    return None if v is None else (v, m.start("n"), clean)


def parse_date(text: str):
    """First date found, as an ISO string. dd/mm/yyyy unless the numbers force mm/dd."""
    for m in re.finditer(r"(?<!\d)(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?!\d)", text):
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
        except ValueError:
            continue
    for m in re.finditer(r"(?<![\d.])(\d{1,2})[-/.](\d{1,2})[-/.](\d{2,4})(?!\d)", text):
        a, b, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        y += 2000 if y < 100 else 0
        d, mo = (b, a) if (b > 12 and a <= 12) else (a, b)
        try:
            return date(y, mo, d).isoformat()
        except ValueError:
            continue
    for m in re.finditer(r"(?<!\d)(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]{3})[a-z]*\.?,?\s+(\d{2,4})(?!\d)", text):
        mo = _MONTHS.get(m.group(2).lower())
        y = int(m.group(3)) + (2000 if int(m.group(3)) < 100 else 0)
        try:
            if mo:
                return date(y, mo, int(m.group(1))).isoformat()
        except ValueError:
            continue
    for m in re.finditer(r"\b([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\b", text):
        mo = _MONTHS.get(m.group(1).lower())
        try:
            if mo:
                return date(int(m.group(3)), mo, int(m.group(2))).isoformat()
        except ValueError:
            continue
    return None


def _merchant(lines: list) -> str:
    for ln in lines[:8]:
        s = re.sub(r"^[\W_]+|[\W_]+$", "", ln).strip()
        if len(re.findall(r"[A-Za-z]", s)) >= 3 and not _HEADER_JUNK.search(s) and not parse_date(s):
            return s
    return ""


def _item_from_line(line: str):
    got = _last_amount(line, strip_pct=False)
    if not got:
        return None
    amount, start, clean = got
    head = clean[:start].strip()
    qty, name = "1", head
    m = re.search(r"(?P<q>\d+(?:\.\d+)?)\s*[x×@*]\s*(?P<r>\d[\d.,]*)\s*$", head, re.I)
    m2 = re.search(r"\s(?P<q>\d{1,3})\s+(?P<r>\d[\d.,]*[.,]\d{1,2})\s*$", head)
    lead = re.match(r"^(?P<q>\d{1,3})\s*[x×]\s*(?P<n>.+)$", head, re.I)
    if m:
        qty, name = m.group("q"), head[:m.start()].strip()
    elif m2:
        qty, name = m2.group("q"), head[:m2.start()].strip()
    elif lead:
        qty, name = lead.group("q"), lead.group("n").strip()
    name = re.sub(r"^[\W_]+|[\W_]+$", "", name)
    if len(re.findall(r"[A-Za-z]", name)) < 2 or (not re.search(r"[.,]\d{1,2}$", clean.rstrip()) and not m and not m2 and not lead):
        return None
    return {"name": name, "qty": qty, "amount": amount}


def parse_receipt(text: str) -> dict:
    """OCR text -> {merchant, date, currency, items[{name, qty, amount}], subtotal, tax, tax_lines, total}. Missing = None."""
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in (text or "").replace("\r", "").split("\n")]
    lines = [ln for ln in lines if ln]
    cur = ""
    low = (text or "").lower()
    if "₹" in low or re.search(r"\brs\.?\s*\d|\binr\b|\bgst\b|\bcgst\b", low):
        cur = "₹"
    elif "€" in low or "eur" in low or "mwst" in low:
        cur = "€"
    elif "£" in low:
        cur = "£"
    elif "$" in low:
        cur = "$"
    total = subtotal = None
    total_rank = -1
    tax_lines, tax_total, items = [], None, []
    in_items = True
    for ln in lines:
        low_ln = ln.lower()
        if _TOTAL_TAX.search(ln):
            got = _last_amount(ln)
            if got:
                tax_total = got[0]
            in_items = False
            continue
        if _SUBTOTAL.search(ln):
            got = _last_amount(ln)
            if got and subtotal is None:
                subtotal = got[0]
            in_items = False
            continue
        if _TOTAL_KW.search(ln) and not _NOT_TOTAL.search(ln) and not _TAX_KW.search(re.sub(r"total", "", low_ln)):
            got = _last_amount(ln)
            if got:
                rank = 2 if re.search(r"grand|net\s+payable|amount\s+(?:due|payable)|balance\s+due", ln, re.I) else 1
                if rank >= total_rank:
                    total, total_rank = got[0], rank
            in_items = False
            continue
        if _TAX_KW.search(ln) and not re.search(r"gstin|gst\s*no|taxable|hsn|invoice", ln, re.I):
            got = _last_amount(ln)
            if got and re.search(r"%|tax|gst|vat|mwst", ln, re.I):
                label = re.sub(r"\s*[\d.,]+\s*$", "", re.sub(r"\d+(?:[.,]\d+)?\s*%", "", ln)).strip(" :@-")
                tax_lines.append({"label": label or "Tax", "amount": got[0]})
            in_items = False
            continue
        if in_items and not _JUNK_LINE.search(ln) and not parse_date(ln):
            it = _item_from_line(ln)
            if it and ln is not lines[0]:
                items.append(it)
    tax = tax_total if tax_total is not None else (round(sum(t["amount"] for t in tax_lines), 2) if tax_lines else None)
    if total is None and items:
        total = round(sum(i["amount"] for i in items) + (tax or 0), 2)
    return {"merchant": _merchant(lines), "date": parse_date(text or ""), "currency": cur, "items": items,
            "subtotal": subtotal, "tax": tax, "tax_lines": tax_lines, "total": total}


def format_receipt(f: dict) -> str:
    cur = f.get("currency") or ""
    money = lambda v: "-" if v is None else f"{cur}{v:,.2f}"  # noqa: E731
    head = [f"Merchant: {f.get('merchant') or '-'}", f"Date: {f.get('date') or '-'}",
            f"Total: {money(f.get('total'))}", f"Tax: {money(f.get('tax'))}"]
    for t in f.get("tax_lines") or []:
        head.append(f"  {t['label']}: {money(t['amount'])}")
    rows = [("Item", "Qty", "Amount")] + [(i["name"], str(i["qty"]), money(i["amount"])) for i in f.get("items") or []]
    wn = max(len(r[0]) for r in rows)
    wq = max(len(r[1]) for r in rows)
    wa = max(len(r[2]) for r in rows)
    table = ["", f"{rows[0][0]:<{wn}} | {rows[0][1]:>{wq}} | {rows[0][2]:>{wa}}", f"{'-' * wn}-+-{'-' * wq}-+-{'-' * wa}"]
    table += [f"{n:<{wn}} | {q:>{wq}} | {a:>{wa}}" for n, q, a in rows[1:]]
    return "\n".join(head + (table if len(rows) > 1 else []))


# ------------------------------------------------------------------------------------------ invoice, notes, save
def invoice_module():
    """The f2-gst-invoice module if it is there, else None (then the Send to invoice button is not shown)."""
    try:
        import invoices  # noqa: PLC0415
    except Exception:  # noqa: BLE001
        return None
    return invoices if hasattr(invoices, "create_invoice") else None


def invoice_request(f: dict) -> dict:
    items = []
    for it in f.get("items") or []:
        try:
            qty = float(it["qty"]) or 1.0
        except (TypeError, ValueError):
            qty = 1.0
        items.append({"qty": f"{qty:g}", "rate": f"{it['amount'] / qty:.2f}", "desc": it["name"], "unit": ""})
    if not items and f.get("total") is not None:
        items.append({"qty": "1", "rate": f"{(f.get('subtotal') or f['total']):.2f}", "desc": "", "unit": ""})
    return {"customer": f.get("merchant") or "Customer", "items": items, "gst": None, "gstin": None, "hsn": None}


def send_to_invoice(fields: dict, emit, mod=None) -> bool:
    mod = mod or invoice_module()
    if mod is None:
        emit("say", "The invoice tool is not installed.")
        return False
    req = invoice_request(fields)
    if not req["items"]:
        emit("say", "There are no line items to put on an invoice.")
        return False
    try:
        res = mod.create_invoice(req)
    except ValueError as e:
        emit("say", str(e))
        return False
    emit("card", {"type": "info", "icon": "receipt_long", "title": f"Invoice {res.get('number', '')}".strip(),
                  "text": f"{res.get('customer', req['customer'])}: saved {res.get('path', '')}".strip()})
    emit("say", "Invoice made.")
    return True


def handle_action(what: str, arg, emit) -> None:
    """Card buttons. Called from quick.card_action."""
    if what == "doc_add_note":
        import quick  # noqa: PLC0415
        r = quick.add_note(re.sub(r"\s*\n\s*", " | ", str(arg))[:1500])
        if r.get("card"):
            emit("card", r["card"])
        emit("say", "Added to your notes")
    elif what == "doc_invoice":
        try:
            fields = json.loads(arg) if isinstance(arg, str) else dict(arg)
        except (TypeError, ValueError):
            emit("say", "I could not read that receipt back.")
            return
        send_to_invoice(fields, emit)


def png_bytes(img) -> bytes:
    try:
        import cv2  # noqa: PLC0415
        ok, buf = cv2.imencode(".png", img)
        if ok:
            return buf.tobytes()
    except ImportError:
        pass
    import io  # noqa: PLC0415
    from PIL import Image  # noqa: PLC0415
    out = io.BytesIO()
    Image.fromarray(np.ascontiguousarray(img[:, :, ::-1])).save(out, "PNG")
    return out.getvalue()


def save_dir() -> str:
    return os.path.join(os.path.expanduser("~"), "Pictures", SAVE_DIR_NAME)


def write_scan(img) -> str:
    """Write exactly one PNG with a datestamped name under ~/Pictures/Nimbus scans and return its path."""
    d = save_dir()
    os.makedirs(d, exist_ok=True)
    if os.name == "posix":
        os.chmod(d, 0o700)  # scans are IDs, receipts, letters: this folder is for the user alone
    stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    data = png_bytes(img)
    for n in range(100):
        path = os.path.join(d, f"scan_{stamp}{'' if n == 0 else '_' + str(n)}.png")
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)  # owner-only from the first byte
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            return path
        except FileExistsError:
            continue
    raise CameraError("could not pick a file name for the scan")


def _save(ctx) -> Result:
    img = last_scan()
    if img is None:
        ctx.say("There is no recent scan to save. Scan something first.")
        return Result(ok=False, text="no recent scan")
    d = save_dir()
    if not ctx.confirm(f"Save this scan as a PNG in {d.replace(os.path.expanduser('~'), '~', 1)}?"):
        ctx.say("Okay, not saved.")
        return Result(ok=False, text="not saved")
    path = write_scan(img)
    ctx.card({"type": "info", "icon": ICON, "tone": TONE, "title": "Scan saved", "text": path,
              "actions": [{"label": "Open", "icon": "folder_open", "what": "open", "arg": path}]})
    ctx.say("Saved the scan.")
    return Result(ok=True, text=path, data={"path": path})


# ------------------------------------------------------------------------------------------ the scan
def sharpness(img) -> float:
    g = img.astype(np.float32).mean(axis=2)
    return float(np.abs(np.diff(g, axis=0)).mean() + np.abs(np.diff(g, axis=1)).mean())


def _preview(img) -> str:
    try:
        from ..vision import encode_jpeg  # noqa: PLC0415
        step = max(1, max(img.shape[:2]) // 640)
        return "data:image/jpeg;base64," + base64.b64encode(encode_jpeg(img[::step, ::step])).decode()
    except Exception:  # noqa: BLE001  (no preview is better than no scan)
        return ""


def _ask_page(ctx, img, text: str):
    prompt = ("Here is the text read from a scanned page:\n\n" + text[:6000] + "\n\nReply with the line SUMMARY: then exactly "
              "three short bullets starting with '- '. Use only what the page says. Nothing else.")
    try:
        ans = ctx.vision.ask(img, prompt, feature_id=FEATURE_ID)
    except CameraError:
        return []
    return _bullets(ans)[:3]


def _ask_notes(ctx, img, text: str):
    prompt = ("Here is text read from a whiteboard or notes:\n\n" + text[:6000] + "\n\nTidy it into notes. Short headings on "
              "lines starting '## ', facts as '- ' bullets, keep the original wording, fix obvious reading slips, add nothing. "
              "End with a line 'TODO:' followed by one '- ' bullet per action item (leave it out if there are none).")
    try:
        ans = ctx.vision.ask(img, prompt, feature_id=FEATURE_ID)
    except CameraError:
        return "", []
    parts = re.split(r"(?im)^\s*to[\s-]?do\s*:\s*$", ans, maxsplit=1)
    return parts[0].strip(), (_bullets(parts[1]) if len(parts) > 1 else [])


def _grab(ctx):
    with ctx.broker.lease(FEATURE_ID, "scan a document", fps=3, ttl_s=3.0, want="burst") as lease:
        frames = lease.frames(n=4, timeout_s=3.0)
    imgs = [f if isinstance(f, np.ndarray) else f.data for f in frames]
    return max(imgs, key=sharpness) if imgs else None


def run(ctx, text: str) -> Result:
    if SAVE_RE.match(text or ""):
        return _save(ctx)
    mode = detect_mode(text)
    ctx.status("Looking at the page")
    frame = _grab(ctx)
    if frame is None:
        ctx.say("The camera has no picture yet.")
        return Result(ok=False, text="no picture")
    img, quad, found = docscan_cv.scan(frame)
    _remember(img)
    raw = (ctx.vision.ocr(img, feature_id=FEATURE_ID) or "").strip()
    if not raw:
        ctx.card({"type": "info", "icon": ICON, "tone": TONE, "title": "Nothing to read",
                  "text": "I could not read any text. Hold it flat, in good light, and fill the view."})
        ctx.say("I could not read any text.")
        return Result(ok=False, text="no text")
    kinds = sensitive_kinds(raw)
    safe = bool(kinds)
    shown_raw = mask_sensitive(raw)
    fields, todos, body, title = None, [], "", "Page scan"
    if mode == "receipt":
        title = "Receipt scan"
        fields = parse_receipt(raw)
        body = format_receipt(fields)
        if safe:
            body = mask_sensitive(body)
    elif mode in ("whiteboard", "notes"):
        title = "Whiteboard notes" if mode == "whiteboard" else "Notes"
        todos = extract_todos(raw)
        if safe:        # no second model call for private-looking text
            notes = tidy_notes_fallback(shown_raw)
        else:
            notes, more = _ask_notes(ctx, img, raw)
            notes = notes or tidy_notes_fallback(raw)
            seen = {t.lower() for t in todos}
            todos += [t for t in more if t.lower() not in seen]
        body = notes + ("\n\nTo do\n" + "\n".join("- " + t for t in todos) if todos else "")
    else:
        cleaned = clean_text(shown_raw if safe else raw)
        summary = fallback_summary(cleaned) if safe else (_ask_page(ctx, img, raw) or fallback_summary(cleaned))
        body = cleaned + ("\n\nSummary\n" + "\n".join("- " + s for s in summary) if summary else "")
    if not found:
        body = "(No page edge found, used the whole picture.)\n" + body
    actions = []
    if safe:
        body = sensitive_notice(kinds) + "\n\n" + body
    else:
        actions = [{"label": "Copy", "icon": "content_copy", "what": "copy", "arg": body},
                   {"label": "Add to notes", "icon": "edit_note", "what": "doc_add_note", "arg": body}]
        if fields is not None and invoice_module() is not None:
            actions.append({"label": "Send to invoice", "icon": "receipt_long", "what": "doc_invoice", "arg": json.dumps(fields)})
    card = {"type": "info", "icon": ICON, "tone": TONE, "title": title, "text": body, "preview": _preview(img), "actions": actions}
    ctx.card(card)
    ctx.say(sensitive_notice(kinds) if safe else f"Scanned. {title}.")
    return Result(ok=True, text=body, card=None, data={"mode": mode, "found": found, "sensitive": kinds,
                                                       "fields": fields, "todos": todos})


SPEC = FeatureSpec(
    id=FEATURE_ID, title="Document scan", icon=ICON, default_fps=3, phrases=list(SCAN_RES) + [SAVE_PHRASE],
    needs_vision=True, cloud_capable=True, run=run,
    description="Scan a page, whiteboard or receipt into clean text, notes or a table. Nothing is saved unless you say so.")

register_feature(SPEC)
