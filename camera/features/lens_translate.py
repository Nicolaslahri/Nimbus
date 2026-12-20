"""Lens translate: hold up a menu, label, sign or package and Nimbus translates it and can read it aloud.

Flow: lease the camera at 3 fps for up to 2 s, pick the sharpest frame, OCR it (with a confidence and a guess at the
language), then ask the local chat model to translate the text line by line. Only the OCR text goes to the translator,
never the picture. With cloud off (the default) the translator is a local endpoint; a cloud model is used only when
the user turned on "send frames to cloud" for this feature. Nothing is saved, and the lease is closed before the
translation starts.
"""
import json
import re
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

from .. import consent
from ..errors import CameraError
from . import FeatureSpec, Result, register_feature

FEATURE_ID = "lens-translate"
LEASE_FPS = 3
LEASE_SECONDS = 2.0
MIN_CONFIDENCE = 0.55
FOOTNOTE = "Camera used for 2 s, nothing saved"
UNREADABLE = "I could not read this clearly, hold it steadier or closer"
TONE = "#92d6ff"

# ------------------------------------------------------------------ phrases

LANGS = {
    "english": "English", "hindi": "Hindi", "french": "French", "spanish": "Spanish", "german": "German",
    "italian": "Italian", "portuguese": "Portuguese", "dutch": "Dutch", "russian": "Russian", "japanese": "Japanese",
    "chinese": "Chinese", "mandarin": "Chinese", "cantonese": "Cantonese", "korean": "Korean", "arabic": "Arabic",
    "turkish": "Turkish", "polish": "Polish", "greek": "Greek", "thai": "Thai", "vietnamese": "Vietnamese",
    "indonesian": "Indonesian", "swedish": "Swedish", "norwegian": "Norwegian", "danish": "Danish", "finnish": "Finnish",
    "czech": "Czech", "hebrew": "Hebrew", "bengali": "Bengali", "tamil": "Tamil", "telugu": "Telugu",
    "marathi": "Marathi", "gujarati": "Gujarati", "punjabi": "Punjabi", "urdu": "Urdu", "malayalam": "Malayalam",
    "kannada": "Kannada", "ukrainian": "Ukrainian", "romanian": "Romanian", "hungarian": "Hungarian",
}
_LANG_ALT = "|".join(sorted(LANGS, key=len, reverse=True))
_TO = rf"(?:\s+(?:in|into|to)\s+(?P<lang>{_LANG_ALT}))?"
_NAME = r"(?:(?:hey\s+)?nimbus[,\s]+)?(?:please\s+)?"
_THING = r"(?:this|that|it|the\s+(?:menu|label|sign|text|packaging|box|page))"

TRANSLATE_PHRASES = [
    rf"^\W*{_NAME}translate\s+{_THING}{_TO}\W*$",
    rf"^\W*{_NAME}what\s+does\s+{_THING}\s+say{_TO}\W*$",
    rf"^\W*{_NAME}read\s+{_THING}{_TO}\W*$",
]
SAY_ALOUD_PHRASES = [r"^\W*(?:(?:hey\s+)?nimbus[,\s]+)?(?:please\s+)?(?:say\s+(?:it|that)\s+out\s+loud|read\s+(?:it|that)\s+(?:out\s+loud|aloud)|say\s+(?:it|that)\s+aloud)\W*$"]
_TRANSLATE_RES = [re.compile(p, re.I) for p in TRANSLATE_PHRASES]
_ALOUD_RES = [re.compile(p, re.I) for p in SAY_ALOUD_PHRASES]
_SPOKEN_RE = re.compile(rf"^\W*{_NAME}read\s+{_THING}\s+(?:in|into|to)\s+(?P<lang>{_LANG_ALT})\W*$", re.I)


@dataclass
class Request:
    kind: str                 # "translate" or "aloud"
    target: str | None = None   # a language named in the phrase, normalised ("French"), or None
    spoken: bool = False      # "read this in <language>": read the translation out too


def parse_phrase(text: str) -> Request | None:
    t = (text or "").strip()
    for rx in _ALOUD_RES:
        if rx.match(t):
            return Request("aloud")
    for i, rx in enumerate(_TRANSLATE_RES):
        m = rx.match(t)
        if m:
            lang = m.group("lang")
            return Request("translate", LANGS[lang.lower()] if lang else None, spoken=(i == 2 and bool(lang)))
    return None


# ------------------------------------------------------------------ frames

def sharpness(img) -> float:
    """Variance of a Laplacian-style second difference of the grey image: higher is sharper. numpy only."""
    import numpy as np  # noqa: PLC0415
    a = np.asarray(img, dtype=np.float32)
    if a.ndim == 3:
        a = a.mean(axis=2)
    if a.shape[0] < 3 or a.shape[1] < 3:
        return 0.0
    lap = a[:-2, 1:-1] + a[2:, 1:-1] + a[1:-1, :-2] + a[1:-1, 2:] - 4 * a[1:-1, 1:-1]
    return float(lap.var())


def sharpest(frames):
    """The frame (a Frame or a bare image) with the highest sharpness, or None for an empty list."""
    best, best_s = None, -1.0
    for f in frames or []:
        s = sharpness(getattr(f, "data", f))
        if s > best_s:
            best, best_s = f, s
    return best


# ------------------------------------------------------------------ OCR

@dataclass
class OcrResult:
    lines: list = field(default_factory=list)
    confidence: float = 0.0      # 0..1
    lang: str | None = None      # best guess, None if unknown

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


_SCRIPTS = [  # (regex of the script, language name)
    (r"[ऀ-ॿ]", "Hindi"), (r"[぀-ヿ]", "Japanese"), (r"[가-힯]", "Korean"),
    (r"[一-鿿]", "Chinese"), (r"[؀-ۿ]", "Arabic"), (r"[Ѐ-ӿ]", "Russian"),
    (r"[฀-๿]", "Thai"), (r"[Ͱ-Ͽ]", "Greek"), (r"[֐-׿]", "Hebrew"),
    (r"[ঀ-৿]", "Bengali"), (r"[஀-௿]", "Tamil"),
]
_STOP = {
    "French": "le la les des du de et un une avec sans au aux pour sur dans est",
    "Spanish": "el la los las del de y un una con sin para por en es al",
    "German": "der die das und mit ohne ein eine für auf im ist vom zum",
    "Italian": "il lo la gli le di del e un una con senza per su in è al",
    "Portuguese": "o a os as do da dos das e um uma com sem para por em é",
    "English": "the and with without of for on in is a an to from",
}
_STOPSETS = {k: set(v.split()) for k, v in _STOP.items()}


def guess_language(text: str) -> str | None:
    """A cheap guess from the script, or common words for Latin text. None when unsure (the model decides)."""
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return None
    for rx, name in _SCRIPTS:
        if len(re.findall(rx, text)) >= max(2, len(letters) // 3):
            return name
    words = re.findall(r"[^\W\d_]+", text.lower())
    if len(words) < 3:
        return None
    scores = {k: sum(w in s for w in words) for k, s in _STOPSETS.items()}
    ranked = sorted(scores.items(), key=lambda kv: -kv[1])
    if ranked[0][1] >= 2 and ranked[0][1] > ranked[1][1]:
        return ranked[0][0]
    return None


def text_confidence(text: str) -> float:
    """When the OCR engine gives no score: share of the text that looks like writing rather than noise."""
    s = (text or "").strip()
    if len(s) < 3:
        return 0.0
    ok = sum(c.isalnum() or c in " .,:;'-/&%$€£₹()!?\n\t" for c in s)
    words = re.findall(r"\w{2,}", s)
    return round(min(1.0, ok / len(s)) * (1.0 if len(words) >= 2 else 0.6), 3)


def _lines_with_columns(words) -> list:
    """words: [(line_key, left, text)] -> lines where a wide gap between words becomes a tab (menu price column)."""
    by = {}
    for key, left, w in words:
        by.setdefault(key, []).append((left, w))
    out = []
    for key in sorted(by):
        ws = sorted(by[key])
        if len(ws) == 1:
            out.append(ws[0][1])
            continue
        gaps = [b[0] - a[0] for a, b in zip(ws, ws[1:])]
        typical = sorted(gaps)[len(gaps) // 2] or 1
        parts = [ws[0][1]]
        for g, (_, w) in zip(gaps, ws[1:]):
            parts.append(("\t" if g > typical * 3 else " ") + w)
        out.append("".join(parts))
    return out


def _tesseract(img) -> OcrResult | None:
    """Tesseract with word confidences, when it is installed. None when it is not (the caller falls back)."""
    import shutil  # noqa: PLC0415
    exe = shutil.which("tesseract")
    if not exe:
        try:
            import optional_parts  # noqa: PLC0415
            exe = optional_parts.find_tesseract()   # Windows: Program Files, which is not on PATH
        except Exception:  # noqa: BLE001
            exe = ""
    if not exe:
        return None
    try:
        import pytesseract  # noqa: PLC0415
        from PIL import Image  # noqa: PLC0415
    except ImportError:
        return None
    pytesseract.pytesseract.tesseract_cmd = exe
    d = pytesseract.image_to_data(Image.fromarray(img[:, :, ::-1]), output_type=pytesseract.Output.DICT)
    words, confs = [], []
    for i, w in enumerate(d["text"]):
        try:
            c = float(d["conf"][i])
        except (TypeError, ValueError):
            continue
        if c < 0 or not str(w).strip():
            continue
        words.append(((d["block_num"][i], d["par_num"][i], d["line_num"][i]), d["left"][i], str(w).strip()))
        confs.append(c / 100.0)
    lines = _lines_with_columns(words)
    return OcrResult(lines, sum(confs) / len(confs) if confs else 0.0, guess_language("\n".join(lines)))


def read_text(vision, img) -> OcrResult:
    """OCR through ctx.vision. A vision object may return an OcrResult (or a dict with text/confidence/lang); a plain
    string is taken as is, with a confidence worked out from how much of it looks like writing."""
    got = vision.ocr(img, feature_id=FEATURE_ID)
    if isinstance(got, OcrResult):
        return got
    if isinstance(got, dict):
        lines = got.get("lines") or str(got.get("text", "")).splitlines()
        return OcrResult([l for l in lines if l.strip()], float(got.get("confidence", 0.0)), got.get("lang"))
    text = str(got or "")
    lines = [l.rstrip() for l in text.splitlines() if l.strip()]
    return OcrResult(lines, text_confidence(text), guess_language(text))


# ------------------------------------------------------------------ translation

_PRICE_RE = re.compile(r"(?:[$€£₹¥]\s?\d[\d.,]*|\d[\d.,]*\s?(?:[$€£₹¥]|€|rs\.?|inr|usd|eur))", re.I)


def build_prompt(lines, target: str, source: str | None = None) -> tuple:
    """(system, user) for the translator. The lines are numbered so the answer keeps their order, and prices,
    numbers and tab-separated columns are to be copied through unchanged."""
    system = (f"You translate text that was read from a photo of a menu, label, sign or package into {target}. "
              "Reply with one line per numbered input line, in the same order, formatted exactly as 'N|translation'. "
              "Do not merge, drop, reorder or add lines. Keep prices, numbers, units and symbols exactly as written, "
              "and keep a TAB between a dish name and its price. Do not explain anything. "
              f"If a line is already in {target}, copy it unchanged.")
    src = f" (it looks like {source})" if source else ""
    body = "\n".join(f"{i}|{ln}" for i, ln in enumerate(lines, 1))
    return system, f"Translate into {target}{src}:\n{body}"


def parse_answer(answer: str, lines) -> list:
    """Map the model's 'N|text' lines back onto the input lines. A missing line keeps its original text."""
    got = {}
    for raw in (answer or "").splitlines():
        m = re.match(r"^\s*(\d+)\s*[|:.)]\s?(.*)$", raw)
        if m:
            got[int(m.group(1))] = m.group(2).rstrip()
    out = []
    for i, original in enumerate(lines, 1):
        t = got.get(i, original)
        # a price in the original must survive; if the model dropped it, put the original price back
        for price in _PRICE_RE.findall(original):
            if price.strip() and price.strip() not in t:
                t = t.rstrip() + "\t" + price.strip() if "\t" in original else t.rstrip() + " " + price.strip()
        out.append(t)
    return out


def _is_local(url: str) -> bool:
    from ..vision import _is_local_host  # noqa: PLC0415
    return _is_local_host(urllib.parse.urlparse(url).hostname or "")


def default_chat(system: str, user: str, *, cloud: bool) -> str:
    """One text-only chat call to the daemon's own chat model: a local endpoint, or a cloud one only when cloud=True
    (the user's per-feature consent). Raises CameraError when there is no endpoint of the right kind."""
    from .. import vision  # noqa: PLC0415
    ep = vision.default_endpoints(cloud)
    if ep is None:
        raise CameraError("no cloud model is set up" if cloud else "no local model is running")
    if bool(ep.cloud) != cloud or (not cloud and not _is_local(ep.url)):
        raise CameraError("the model does not match the consent")
    body = {"model": ep.model, "temperature": 0.1, "max_tokens": 1500, "stream": False,
            "chat_template_kwargs": {"enable_thinking": False},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
    req = urllib.request.Request(ep.url.rstrip("/") + "/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {ep.key}"} if ep.key else {})})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            text = json.load(r)["choices"][0]["message"]["content"] or ""
    except Exception as e:  # noqa: BLE001
        raise CameraError(f"the model did not answer: {e}") from e
    return re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()


# ------------------------------------------------------------------ the feature

_last = {"text": "", "target": ""}   # the latest translation, for "say it out loud" (memory only, not stored)


def build_card(original: str, translation: str, target: str) -> dict:
    return {"type": "info", "icon": "translate", "tone": TONE, "title": "Translation", "original": original,
            "translation": translation, "text": translation, "lang": target, "footnote": FOOTNOTE,
            "buttons": [{"label": "Copy", "action": "copy", "arg": translation},
                        {"label": "Read aloud", "action": "read_aloud", "arg": translation}]}


def run(ctx, text: str, *, chat=None) -> Result:
    req = parse_phrase(text)
    if req is None:
        return Result(ok=False, text="")
    if req.kind == "aloud":
        if not _last["text"]:
            ctx.say("There is nothing to read yet. Hold something up and say translate this.")
            return Result(ok=False, text="nothing to read")
        ctx.say(_last["text"])
        return Result(ok=True, text=_last["text"])

    target = req.target or ctx.settings("target_language", None) or "English"
    with ctx.broker.lease(FEATURE_ID, "read held-up text", fps=LEASE_FPS, ttl_s=LEASE_SECONDS) as lease:
        frames = lease.frames(n=3, timeout_s=LEASE_SECONDS)
        best = sharpest(frames)
        ocr = read_text(ctx.vision, getattr(best, "data", best)) if best is not None else OcrResult()
    # the camera is closed from here on; only text is used

    if best is None or not ocr.lines or ocr.confidence < MIN_CONFIDENCE:
        ctx.say(UNREADABLE)
        ctx.status(UNREADABLE)
        return Result(ok=False, text=UNREADABLE)

    if ocr.lang and ocr.lang.lower() == target.lower():
        msg = f"That is already in {target}."
        ctx.card(build_card(ocr.text, ocr.text, target))
        ctx.say(msg)
        _last.update(text=ocr.text, target=target)
        return Result(ok=True, text=msg)

    cloud = consent.cloud_allowed(FEATURE_ID)
    system, user = build_prompt(ocr.lines, target, ocr.lang)
    if cloud:
        ctx.status("Sending the text to a cloud model for translation")
    answer = (chat or default_chat)(system, user, cloud=cloud)
    translated = "\n".join(parse_answer(answer, ocr.lines))
    _last.update(text=translated, target=target)
    ctx.card(build_card(ocr.text, translated, target))
    spoken = re.sub(r"\s*\t\s*", ", ", translated).replace("\n", ". ") if req.spoken else ""
    if req.spoken:
        ctx.say(spoken)
    else:
        ctx.say("Here is the translation. Say it out loud to hear it.")
    return Result(ok=True, text=translated, card=None, data={"target": target, "lang": ocr.lang})


SPEC = FeatureSpec(
    id=FEATURE_ID, title="Lens translate", icon="translate", default_fps=LEASE_FPS,
    phrases=TRANSLATE_PHRASES + SAY_ALOUD_PHRASES, needs_vision=True, cloud_capable=True, run=run,
    description="Translate held-up text (menus, labels, signs) and read it aloud. One 2 s look, nothing saved.")

register_feature(SPEC)
