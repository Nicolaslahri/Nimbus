"""Screen text actions: read the text on the screen, a window or a selected region, and copy it, translate it,
summarise it or turn a table into CSV.

How the text is read: Tesseract when it is installed (fast, offline, nothing leaves the PC). Without it the
screenshot goes to the model, if the model can see. A model that cannot see gets an offer to install Tesseract
(the user is asked first; nothing is installed silently). Translating, summarising and CSV work on the OCR text, so
they cost one short text-only model turn instead of an image.

This module never imports nimbusd (it runs as __main__): the daemon hands in `emit`, `make_brain` and `confirm`.
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time

from PIL import Image, ImageOps

WIN = sys.platform.startswith("win")
HOME = os.path.expanduser("~")
LABELS = {"ocr": "Read the text", "translate": "Translate the screen", "summarize": "Summarize the screen",
          "table": "Table to CSV", "install": "Install Tesseract"}

# ---------------------------------------------------------------- what was said

_TARGET_WORDS = r"(?:image|picture|photo|screenshot|window|screen|region|selection|area|app|pic|page|tab|document|pdf)"
_THE = r"(?:(?:all\s+)?(?:of\s+)?(?:the|this|that|my|these|current|active|focused|a)\s+)?"
_ON = r"(?:from|in|on|of|off|out of|inside|within)"
_LANGS = r"([a-z]{3,12})"
_FILLER = re.compile(r"^(?:please\s+|can you\s+|could you\s+|just\s+)+", re.I)


def _target(low: str) -> str:
    if re.search(r"\b(?:region|selection|select|area|snip|part of|piece of|bit of|crop)\b", low):
        return "region"
    if re.search(r"\b(?:window|app|image|picture|photo|pic|screenshot|page|tab|document|pdf)\b", low):
        return "window"
    if re.search(r"\b(?:screen|display|monitor)\b", low):
        return "screen"
    return "window"


def match(text: str):
    """(spoken label, action) for a screen-text request, else None. Anchored so ordinary chatter is left alone."""
    low = _FILLER.sub("", re.sub(r"\s+", " ", text.strip().lower().rstrip(".!?,").strip()))
    if not low or len(low.split()) > 16:
        return None
    if re.fullmatch(r"(?:install|set up|get|add)\s+tesseract(?:\s+ocr)?(?:\s+(?:for me|please))?", low):
        return LABELS["install"], {"do": "screen_text", "op": "install"}
    # "extract the table to CSV", "turn this table into a spreadsheet"
    if re.search(r"\btable\b", low) and re.search(r"\b(?:csv|spreadsheet|excel)\b", low) and \
            re.match(r"(?:extract|export|turn|convert|copy|get|make|save|pull|grab|put)\b", low):
        return "Reading the table", {"do": "screen_text", "op": "table", "target": _target(low)}
    if re.match(r"translate\b", low) and re.search(
            r"\b(?:screen|window|image|picture|photo|screenshot|region|selection|area|what(?:'s| is| was) (?:on|in|here))\b|"
            r"\bthe text (?:on|in|here)\b", low):
        m = re.search(r"\b(?:in)?to\s+" + _LANGS + r"$", low)
        lang = (m.group(1) if m and m.group(1) not in ("the", "my", "this", "that", "clipboard") else "english").title()
        return f"Translating to {lang}", {"do": "screen_text", "op": "translate", "target": _target(low), "lang": lang}
    if re.match(r"(?:summari[sz]e|sum up|tl;?dr(?: of)?|give me a summary of|give me the gist of)\b", low) and re.search(
            r"\b(?:screen|window|image|picture|photo|screenshot|region|selection|area|app)\b|what(?:'s| is) (?:on|in|here)", low):
        return "Summarizing the screen", {"do": "screen_text", "op": "summarize", "target": _target(low)}
    if re.fullmatch(r"ocr(?:\s+(?:this|that|it))?", low) or re.fullmatch(r"(?:ocr|scan)\s+" + _THE + _TARGET_WORDS, low) or re.fullmatch(
            r"(?:copy|grab|get|extract|read|pull|scan|ocr|transcribe|select|snip|capture|take)\s+(?:out\s+)?" + _THE +
            r"(?:text|words|writing|letters|characters)\s*(?:" + _ON + r"\s+" + _THE + _TARGET_WORDS + r"|here)?(?:\s+(?:to|into) (?:the )?clipboard)?",
            low):
        return "Reading the text", {"do": "screen_text", "op": "ocr", "target": _target(low)}
    if re.fullmatch(r"(?:copy|grab|get|extract|ocr|scan|transcribe)\s+(?:the\s+)?(?:text\s+)?(?:" + _ON + r"\s+)?" + _THE + _TARGET_WORDS +
                    r"\s*(?:text|to text|as text)?", low) and re.search(r"\btext\b|\bocr\b|\bscan\b|\btranscribe\b", low):
        return "Reading the text", {"do": "screen_text", "op": "ocr", "target": _target(low)}
    return None


# ---------------------------------------------------------------- capture

class ScreenTextError(Exception):
    pass


def _geo_window() -> str | None:
    import desktop
    try:
        w = desktop.hypr("activewindow")
    except Exception:  # noqa: BLE001
        return None
    if not w or not w.get("size") or w["size"][0] < 4:
        return None
    (x, y), (ww, hh) = w["at"], w["size"]
    return f"{int(x)},{int(y)} {int(ww)}x{int(hh)}"


def _geo_screen() -> str:
    import desktop
    mons = desktop.hypr("monitors")
    m = next((m for m in mons if m.get("focused")), mons[0] if mons else None)
    if not m:
        raise ScreenTextError("I cannot find the screen")
    sc = float(m.get("scale") or 1) or 1
    return f"{int(m['x'])},{int(m['y'])} {int(m['width'] / sc)}x{int(m['height'] / sc)}"


def pick_region() -> str | None:
    """Let the user drag a rectangle (slurp). None when they press Escape or there is no picker."""
    if WIN or not shutil.which("slurp"):
        return None
    try:
        p = subprocess.run(["slurp", "-f", "%x,%y %wx%h"], capture_output=True, text=True, timeout=60, encoding="utf-8")
    except subprocess.TimeoutExpired:
        return None
    geo = p.stdout.strip()
    return geo if p.returncode == 0 and re.fullmatch(r"-?\d+,-?\d+ \d+x\d+", geo) else None


def capture(target: str, picker=pick_region, grab=None) -> Image.Image:
    """The picture to read: a dragged region, the focused window, or the focused monitor."""
    import desktop
    grab = grab or desktop.grab_region
    geo = None
    if target == "region":
        geo = picker()
        if not geo:
            raise ScreenTextError("Cancelled" if not WIN and shutil.which("slurp") else
                                  "Picking a region is not available here; try the window or the screen")
    elif target == "window":
        geo = _geo_window()
    if not geo:
        geo = _geo_screen()
    try:
        return grab(geo)
    except Exception as e:  # noqa: BLE001
        raise ScreenTextError(f"Could not take the screenshot ({e})") from e


# ---------------------------------------------------------------- tesseract

def find_tesseract() -> str | None:
    exe = shutil.which("tesseract")
    if exe:
        return exe
    if WIN:
        for base in (os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")):
            p = os.path.join(base, "Tesseract-OCR", "tesseract.exe")
            if os.path.exists(p):
                return p
    return None


_LANG_CACHE: dict[str, str] = {}


def lang_arg(exe: str) -> str:
    """"eng" plus up to two other installed languages (more makes it slower and less sure); "eng" if listing fails."""
    if exe in _LANG_CACHE:
        return _LANG_CACHE[exe]
    langs = ["eng"]
    try:
        out = subprocess.run([exe, "--list-langs"], capture_output=True, text=True, timeout=10, encoding="utf-8").stdout.split()
        have = [l for l in out if re.fullmatch(r"[a-z_]{3,12}", l) and l not in ("osd", "snum", "equ", "eng", "List", "of", "available", "languages", "in")]
        if "eng" not in out and have:
            langs = []
        langs += have[:2]
    except Exception:  # noqa: BLE001
        pass
    _LANG_CACHE[exe] = "+".join(langs) or "eng"
    return _LANG_CACHE[exe]


def prepare(img: Image.Image) -> Image.Image:
    """Greyscale, dark themes inverted (Tesseract reads dark text on light), small pictures doubled."""
    g = ImageOps.grayscale(img)
    if max(g.size) < 1400:
        g = g.resize((g.width * 2, g.height * 2), Image.LANCZOS)
    hist = g.resize((64, 64)).histogram()
    mean = sum(i * n for i, n in enumerate(hist)) / max(1, sum(hist))
    if mean < 110:
        g = ImageOps.invert(g)
    return ImageOps.autocontrast(g)


def ocr_local(img: Image.Image, psm: int = 3) -> str | None:
    """The text Tesseract finds, "" if none, None if Tesseract is missing or failed."""
    exe = find_tesseract()
    if not exe:
        return None
    buf = io.BytesIO()
    prepare(img).save(buf, "PNG")
    try:
        p = subprocess.run([exe, "stdin", "stdout", "-l", lang_arg(exe), "--psm", str(psm)], input=buf.getvalue(),
                           capture_output=True, timeout=90)
    except Exception:  # noqa: BLE001
        return None
    if p.returncode != 0:
        return None
    return tidy(p.stdout.decode("utf-8", "replace"))


def tidy(text: str) -> str:
    lines = [re.sub(r"[ \t]+$", "", l) for l in text.replace("\x0c", "").splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def garbled(text: str) -> bool:
    """OCR noise: almost nothing readable (a photo, a language that is not installed)."""
    chars = [c for c in text if not c.isspace()]
    if len(chars) < 3:
        return True
    return sum(c.isalnum() for c in chars) / len(chars) < 0.55


# ---------------------------------------------------------------- tables

def text_to_csv(text: str) -> str:
    """No-model fallback: columns are separated by tabs, pipes or runs of 2+ spaces."""
    rows = []
    for line in text.splitlines():
        if not line.strip() or re.fullmatch(r"[\s|+\-=_:]+", line):
            continue
        if "\t" in line:
            cells = line.split("\t")
        elif "|" in line:
            cells = line.strip().strip("|").split("|")
        else:
            cells = re.split(r"\s{2,}", line.strip())
        rows.append([c.strip() for c in cells])
    out = io.StringIO()
    csv.writer(out, lineterminator="\n").writerows(rows)
    return out.getvalue().strip()


def save_csv(text: str, folder: str | None = None) -> str:
    folder = folder or os.path.join(HOME, "Downloads")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, time.strftime("nimbus-table-%Y%m%d-%H%M%S.csv"))
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text + "\n")
    return path


# ---------------------------------------------------------------- the model

PROMPT = """You are the screen-text reader inside Nimbus, a desktop assistant. You get one JSON task, and either a \
screenshot or "ocr_text" (text a program already read from the screenshot; it can contain small mistakes: fix \
obvious ones, never invent text that is not there). Do exactly the task. Reply with ONE JSON object: \
{"text": "<the result>", "summary": "<at most 12 words: what you found or did, in the user's language>"}. \
"text" holds only the result, no commentary, no markdown fences. If there is no text, "text" is an empty string."""

TASKS = {
    "ocr": "Transcribe all the text in the picture exactly, in reading order, keeping line breaks. Do not translate or summarise.",
    "translate": "Translate all the text to {lang}. Keep the line breaks and the order. Output only the translation.",
    "summarize": "Summarise what is shown: one plain sentence saying what it is, then at most five short points, each on "
                 "its own line starting with '- '. Plain text.",
    "table": "Find the table (or the data laid out in columns) and output it as CSV: first line the header if it has "
             "one, one line per row, comma separated, fields containing commas, quotes or newlines in double quotes, "
             "no markdown, no padding spaces.",
}


def can_see(brain) -> bool:
    prov = getattr(brain, "prov", None)
    return not (isinstance(prov, dict) and prov.get("vision") is False)


def _png_b64(img: Image.Image) -> str:
    import base64
    img = img.convert("RGB")
    img.thumbnail((2200, 2200))
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=False)
    return base64.b64encode(buf.getvalue()).decode()


def ask_model(brain, op: str, lang: str, *, text: str | None = None, img: Image.Image | None = None) -> tuple[str, str]:
    task = {"task": TASKS[op].format(lang=lang or "English")}
    content: list = []
    if text is not None:
        task["ocr_text"] = text[:20000]
    elif img is not None:
        content.append({"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": _png_b64(img)}})
    content.append({"type": "text", "text": json.dumps(task, ensure_ascii=False)})
    r = brain.ask(content)
    out = r.get("text", "")
    if isinstance(out, list):
        out = "\n".join(map(str, out))
    return tidy(str(out)), str(r.get("summary") or "")


# ---------------------------------------------------------------- clipboard

def copy_text(text: str) -> bool:
    try:
        if WIN:
            import winsys
            winsys.clipboard_set(text)
            return True
        if shutil.which("wl-copy"):
            subprocess.run(["wl-copy"], input=text.encode(), timeout=3)
            return True
        if shutil.which("xclip"):
            subprocess.run(["xclip", "-selection", "clipboard"], input=text.encode(), timeout=3)
            return True
    except Exception:  # noqa: BLE001
        pass
    return False


# ---------------------------------------------------------------- installing tesseract

def install_argv() -> tuple[list[str], str] | None:
    """(command, human description) that installs Tesseract with this system's package manager, or None."""
    if WIN:
        if shutil.which("winget"):
            return (["winget", "install", "--id", "UB-Mannheim.TesseractOCR", "-e", "--silent",
                     "--accept-package-agreements", "--accept-source-agreements"], "winget install UB-Mannheim.TesseractOCR")
        return None
    if not shutil.which("pkexec"):
        return None
    if shutil.which("pacman"):
        return ["pkexec", "pacman", "-S", "--noconfirm", "--needed", "tesseract", "tesseract-data-eng"], "pacman -S tesseract tesseract-data-eng"
    if shutil.which("apt-get"):
        return ["pkexec", "apt-get", "install", "-y", "tesseract-ocr"], "apt-get install tesseract-ocr"
    if shutil.which("dnf"):
        return ["pkexec", "dnf", "install", "-y", "tesseract"], "dnf install tesseract"
    return None


def manual_install_hint() -> str:
    if WIN:
        return "winget install UB-Mannheim.TesseractOCR"
    for pm, cmd in (("pacman", "sudo pacman -S tesseract tesseract-data-eng"), ("apt-get", "sudo apt install tesseract-ocr"),
                    ("dnf", "sudo dnf install tesseract")):
        if shutil.which(pm):
            return cmd
    return "install the tesseract package"


def install(emit, confirm) -> str:
    """Ask first, then install. Returns what to tell the user."""
    if find_tesseract():
        return "Tesseract is already installed."
    plan = install_argv()
    if not plan:
        hint = manual_install_hint()
        copy_text(hint)
        return f"I cannot install it from here. The command is on your clipboard: {hint}"
    argv, human = plan
    if not confirm(f"Install the Tesseract text reader ({human})? You will be asked for your password."):
        return "Okay, not installing it."
    emit("status", "Installing Tesseract…")
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=900, encoding="utf-8")
    except Exception as e:  # noqa: BLE001
        return f"The install did not run: {e}"
    _LANG_CACHE.clear()
    if p.returncode == 0 and find_tesseract():
        return "Tesseract is installed. Reading text is instant from now on."
    return f"The install failed ({(p.stderr or p.stdout).strip()[-160:] or 'exit ' + str(p.returncode)}). Try: {manual_install_hint()}"


# ---------------------------------------------------------------- the action

_OFFERED = {"done": False}
TIP = " Say “install tesseract” for faster reading that stays on your PC."


def _words(text: str) -> int:
    return len(text.split())


def run(a: dict, emit, make_brain, confirm, *, capture_fn=capture, save_dir: str | None = None) -> str:
    """Do one screen-text action. `make_brain(prompt)` gives a model brain, `confirm(summary)` asks the user.
    Everything the user should see goes through `emit`; the return value is the log line for the task."""
    op, target, lang = a.get("op"), a.get("target") or "window", a.get("lang") or "English"

    def say(msg: str, card: dict | None = None) -> str:
        if card:
            emit("card", {"type": "answer", **card})
        emit("say", msg)
        return msg

    if op == "install":
        return say(install(emit, confirm))
    if target == "region":
        emit("status", "Drag over the text to read")
    else:
        emit("status", "Reading the screen…")
    try:
        img = capture_fn(target)
    except ScreenTextError as e:
        return say(str(e))
    tip = ""
    text: str | None = ocr_local(img, psm=6 if op == "table" else 3)
    have_tess = find_tesseract() is not None
    if text is not None and garbled(text):
        text = None  # a photo or a language that is not installed: the model may do better
    if text is None and not have_tess and not _OFFERED["done"]:
        tip = TIP
    brain = None
    try:
        if op == "ocr":
            if text is None:
                brain = make_brain(PROMPT)
                if not can_see(brain):
                    brain.close()
                    brain = None
                    if have_tess:
                        return say("I could not find any text there.")
                    if confirm("This model cannot read screenshots. Install the Tesseract text reader so Nimbus can read the screen on your PC?"):
                        msg = install(emit, lambda _s: True)
                        _OFFERED["done"] = True
                        if find_tesseract():
                            return run(a, emit, make_brain, confirm, capture_fn=lambda _t: img, save_dir=save_dir)
                        return say(msg)
                    _OFFERED["done"] = True
                    return say("Okay. This model cannot read screenshots, so I cannot read the text.")
                text, _ = ask_model(brain, "ocr", lang, img=img)
            if not text:
                return say("I could not find any text there.")
            copied = copy_text(text)
            msg = f"Copied {_words(text)} words" if copied else f"Read {_words(text)} words (no clipboard tool found)"
            _OFFERED["done"] = _OFFERED["done"] or bool(tip)
            return say(msg + "." + tip, {"q": "Text from the screen", "text": text})
        # translate, summarize, table: text-only when OCR worked, else the picture
        brain = make_brain(PROMPT)
        use_img = text is None
        if use_img and not can_see(brain):
            return say("I need Tesseract or a model that can see to read the screen." + (f" {manual_install_hint()}" if not have_tess else ""))
        try:
            out, summary = ask_model(brain, op, lang, text=None if use_img else text, img=img if use_img else None)
        except Exception as e:  # noqa: BLE001
            if op == "table" and text:
                out, summary = text_to_csv(text), "Table read without the AI"
            else:
                return say(f"The AI could not do that: {e}")
        if not out:
            return say("I could not find anything to work with there.")
        if op == "table":
            path = ""
            try:
                path = save_csv(out, save_dir)
            except OSError:
                pass
            copied = copy_text(out)
            rows = len(out.splitlines())
            msg = f"Table copied as CSV, {rows} rows" + (f", saved to {os.path.basename(path)}" if path else "") if copied else \
                f"Table read, {rows} rows" + (f", saved to {path}" if path else "")
            _OFFERED["done"] = _OFFERED["done"] or bool(tip)
            return say(msg + "." + tip, {"q": "Table as CSV", "text": out})
        copied = copy_text(out)
        _OFFERED["done"] = _OFFERED["done"] or bool(tip)
        if op == "translate":
            return say(f"Translated to {lang}" + (" and copied" if copied else "") + "." + tip,
                       {"q": f"Screen in {lang}", "text": out})
        spoken = out.split("\n\n")[0].replace("\n- ", ". ").lstrip("- ")[:320]
        return say(spoken + tip, {"q": "Summary of the screen", "text": out})
    finally:
        if brain is not None:
            try:
                brain.close()
            except Exception:  # noqa: BLE001
                pass
