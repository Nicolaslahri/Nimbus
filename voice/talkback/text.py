"""Text shaping for talkback: turn on-screen text into something a TTS engine reads naturally.

Pure functions, no audio or model imports.
  normalise(text, lang)      markdown, URLs, paths, emoji, code, numbers, times, units, INR currency
  detect_lang(text)          "en" | "hi" (Devanagari) | "hinglish" (romanised Hindi)
  route_voice(text, voice)   pick the Hindi voice for Hindi/Hinglish text, keeping the user's gender if possible
  to_devanagari(text)        light dictionary transliteration of common Hinglish words (Hindi voices need Devanagari)
  first_sentence(text, n)    short spoken version of a long line
"""
import re
from typing import List, Optional

from .core import VOICES, get_voice, _sentences

# ---------------------------------------------------------------------------------------------- numbers

_ONES = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
         "seventeen eighteen nineteen").split()
_TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()
_SCALES = ((10 ** 12, "trillion"), (10 ** 9, "billion"), (10 ** 6, "million"), (1000, "thousand"))


def _below_1000(n: int) -> str:
    out = []
    if n >= 100:
        out.append(_ONES[n // 100] + " hundred")
        n %= 100
    if n >= 20:
        out.append(_TENS[n // 10] + (("-" + _ONES[n % 10]) if n % 10 else ""))
    elif n or not out:
        out.append(_ONES[n])
    return " ".join(out)


def int_to_words(n: int) -> str:
    """Western grouping: 1234567 -> 'one million two hundred thirty-four thousand five hundred sixty-seven'."""
    if n < 0:
        return "minus " + int_to_words(-n)
    if n < 1000:
        return _below_1000(n)
    parts = []
    for size, name in _SCALES:
        if n >= size:
            parts.append(_below_1000(n // size) + " " + name if size < 10 ** 15 else "")
            n %= size
    if n:
        parts.append(_below_1000(n))
    return " ".join(p for p in parts if p)


def int_to_words_indian(n: int) -> str:
    """Indian grouping for money: 150000 -> 'one lakh fifty thousand', 25000000 -> 'two crore fifty lakh'."""
    if n < 0:
        return "minus " + int_to_words_indian(-n)
    if n < 100000:
        return int_to_words(n)
    parts = []
    crore, n = divmod(n, 10 ** 7)
    lakh, n = divmod(n, 10 ** 5)
    if crore:
        parts.append(int_to_words(crore) + " crore")   # crores above 99 stay western-worded: 'one hundred crore'
    if lakh:
        parts.append(int_to_words(lakh) + " lakh")
    if n:
        parts.append(int_to_words(n))
    return " ".join(parts)


def _year_to_words(y: int) -> str:
    if 2000 <= y <= 2009:
        return int_to_words(y)
    hi, lo = divmod(y, 100)
    if lo == 0:
        return int_to_words(hi) + " hundred"
    return int_to_words(hi) + (" oh " + _ONES[lo] if lo < 10 else " " + int_to_words(lo))


def _digits(s: str) -> str:
    return " ".join(_ONES[int(c)] for c in s if c.isdigit())


def _num(s: str) -> str:
    """'1,234' / '3.14' / '12' to words."""
    s = s.replace(",", "")
    if "." in s:
        whole, frac = s.split(".", 1)
        return (int_to_words(int(whole or "0")) + " point " + _digits(frac)).strip()
    if len(s) >= 10 and not s.startswith("0"):
        return _digits(s)                       # phone-like strings read digit by digit
    if len(s) > 1 and s.startswith("0"):
        return _digits(s)
    return int_to_words(int(s))


_ORD_IRREG = {"one": "first", "two": "second", "three": "third", "five": "fifth", "eight": "eighth", "nine": "ninth",
              "twelve": "twelfth"}


def _ordinal(n: int) -> str:
    w = int_to_words(n)
    head, sep, last = w.rpartition(" ")
    if "-" in last:
        a, _, b = last.partition("-")
        last, pre = b, a + "-"
    else:
        pre = ""
    if last in _ORD_IRREG:
        last = _ORD_IRREG[last]
    elif last.endswith("y"):
        last = last[:-1] + "ieth"
    else:
        last += "th"
    return (head + sep if sep else "") + pre + last


# ---------------------------------------------------------------------------------------------- units / symbols

# (singular, plural). Case-sensitive keys; plain-letter units only match glued to the number ("5m", not "5 m").
_UNITS = {
    "km": ("kilometre", "kilometres"), "m": ("metre", "metres"), "cm": ("centimetre", "centimetres"),
    "mm": ("millimetre", "millimetres"), "mi": ("mile", "miles"), "ft": ("foot", "feet"), "in": None,
    "kg": ("kilogram", "kilograms"), "g": ("gram", "grams"), "mg": ("milligram", "milligrams"),
    "lb": ("pound", "pounds"), "lbs": ("pound", "pounds"),
    "L": ("litre", "litres"), "l": ("litre", "litres"), "ml": ("millilitre", "millilitres"),
    "KB": ("kilobyte", "kilobytes"), "MB": ("megabyte", "megabytes"), "GB": ("gigabyte", "gigabytes"),
    "TB": ("terabyte", "terabytes"), "kb": ("kilobit", "kilobits"), "Mbps": ("megabit per second", "megabits per second"),
    "Gbps": ("gigabit per second", "gigabits per second"),
    "ms": ("millisecond", "milliseconds"), "s": ("second", "seconds"), "sec": ("second", "seconds"),
    "min": ("minute", "minutes"), "mins": ("minute", "minutes"), "h": ("hour", "hours"), "hr": ("hour", "hours"),
    "hrs": ("hour", "hours"), "Hz": ("hertz", "hertz"), "kHz": ("kilohertz", "kilohertz"),
    "MHz": ("megahertz", "megahertz"), "GHz": ("gigahertz", "gigahertz"),
    "W": ("watt", "watts"), "kW": ("kilowatt", "kilowatts"), "V": ("volt", "volts"), "mAh": ("milliamp hour", "milliamp hours"),
    "px": ("pixel", "pixels"), "fps": ("frame per second", "frames per second"), "dpi": ("dots per inch", "dots per inch"),
    "rpm": ("r p m", "r p m"), "kmh": ("kilometre per hour", "kilometres per hour"),
    "km/h": ("kilometre per hour", "kilometres per hour"), "mph": ("mile per hour", "miles per hour"),
}
_UNITS = {k: v for k, v in _UNITS.items() if v}
_GLUED_ONLY = {"m", "g", "s", "h", "l", "L", "V", "W", "mi", "ft"}
_UNIT_ALT = "|".join(sorted((re.escape(k) for k in _UNITS), key=len, reverse=True))

_ACRONYMS = {  # spelled out; everything else in capitals is left to the engine
    "CPU": "C P U", "GPU": "G P U", "UI": "U I", "UX": "U X", "API": "A P I", "URL": "U R L", "URLs": "U R Ls",
    "SQL": "sequel", "JSON": "jason", "HTML": "H T M L", "CSS": "C S S", "USB": "U S B", "SSD": "S S D",
    "NVMe": "N V M E", "LLM": "L L M", "TTS": "T T S", "STT": "S T T", "AI": "A I", "OS": "O S", "PC": "P C",
    "PDF": "P D F", "RGB": "R G B", "VRAM": "V ram", "SSH": "S S H", "DNS": "D N S", "VPN": "V P N", "IP": "I P",
    "ID": "I D", "OK": "okay", "TV": "T V", "UK": "U K", "USA": "U S A", "GST": "G S T", "UPI": "U P I",
    "KYC": "K Y C", "PAN": "pan", "EMI": "E M I", "CSV": "C S V", "MP3": "M P 3", "MP4": "M P 4", "4K": "four K",
    "8K": "eight K", "HDR": "H D R", "CLI": "C L I", "GUI": "G U I", "QML": "Q M L", "SDK": "S D K",
}
_ABBR = (
    (r"\be\.g\.", "for example"), (r"\bi\.e\.", "that is"), (r"\betc\.", "and so on"), (r"\bvs\.?(?=\s)", "versus"),
    (r"\bapprox\.", "approximately"), (r"\bDr\.", "Doctor"), (r"\bMr\.", "Mister"), (r"\bMrs\.", "Missus"),
    (r"\bMs\.", "Miz"), (r"\bSt\.(?=\s+[A-Z])", "Saint"), (r"\bw/o\b", "without"), (r"\bw/(?=\s)", "with"),
    (r"\bwrt\b", "with respect to"), (r"\bFYI\b", "for your information"), (r"\bASAP\b", "as soon as possible"),
)

_MONTHS = {"Jan": "January", "Feb": "February", "Mar": "March", "Apr": "April", "Jun": "June", "Jul": "July",
           "Aug": "August", "Sep": "September", "Oct": "October", "Nov": "November", "Dec": "December"}

_EMOJI = re.compile(
    "[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U00002B00-\U00002BFF\U0001F900-\U0001F9FF\U0000FE00-\U0000FE0F"
    "\U0000200D\U000020E3\U00002190-\U000021FF\U00002300-\U000023FF\U000025A0-\U000025FF\U00002700-\U000027BF]+")

_CUR_SYM = {"$": ("dollar", "dollars"), "€": ("euro", "euros"), "£": ("pound", "pounds"), "¥": ("yen", "yen")}


# ---------------------------------------------------------------------------------------------- markdown, urls, code

_FENCE = re.compile(r"```.*?(?:```|\Z)|~~~.*?(?:~~~|\Z)", re.S)
_INLINE_CODE = re.compile(r"`([^`\n]+)`")
_URL = re.compile(r"\b(?:https?://|www\.)([^\s/)>\]]+)(?:/[^\s)>\]]*)?", re.I)
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")
_PATH = re.compile(r"(?<![\w:/])(?:~|\.{1,2}|[A-Za-z]:)?(?:[\\/][\w.@+\- ]*[\w.@+\-])+(?:[\\/])?(?=[\s,;:)\]]|[.!?](?:\s|$)|$)")
_MD_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_TAG = re.compile(r"</?[a-zA-Z][^>]*>")


def _speak_domain(host: str) -> str:
    host = re.sub(r"^www\.", "", host.split(":")[0].lower())
    return host.replace(".", " dot ")


def _speak_identifier(s: str) -> str:
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", s)
    return re.sub(r"[_\-.]+", " ", s).strip().lower()


def _inline_code(m) -> str:
    s = m.group(1).strip()
    if re.fullmatch(r"[\w.\-]{1,40}", s):
        return _speak_identifier(s)
    return "a code snippet" if len(s) > 12 else ""


def _path_name(m) -> str:
    raw = m.group(0).strip()
    tail = raw[len(raw.rstrip(".")):]              # sentence full stop swallowed by the match
    p = raw.rstrip(".").rstrip("/\\")
    base = re.split(r"[\\/]", p)[-1]
    if not base or base in ("~", ".", ".."):
        return "that folder" + tail
    if "." in base.strip("."):
        stem, _, ext = base.rpartition(".")
        return _speak_identifier(stem) + " dot " + ext.lower() + tail
    return _speak_identifier(base) + tail


def strip_markup(text: str) -> str:
    """Markdown, HTML, code fences, URLs, emails, paths and emoji out; speakable prose left."""
    t = _FENCE.sub(" ", text)
    t = _INLINE_CODE.sub(_inline_code, t)
    t = _MD_LINK.sub(lambda m: m.group(1) or "", t)
    t = _URL.sub(lambda m: _speak_domain(m.group(1)), t)
    t = _EMAIL.sub("an email address", t)
    t = _TAG.sub(" ", t)
    t = _PATH.sub(_path_name, t)
    t = re.sub(r"^\s{0,3}#{1,6}\s*", "", t, flags=re.M)               # headings
    t = re.sub(r"^\s*>+\s?", "", t, flags=re.M)                       # quotes
    t = re.sub(r"^\s*(?:[-*+•]|\d{1,3}[.)])\s+", "", t, flags=re.M)   # list markers (numbers follow the text order)
    t = re.sub(r"^\s*\|?[\s:|-]{3,}\|?\s*$", " ", t, flags=re.M)      # table rules
    t = re.sub(r"\s*\|\s*", ", ", t)                                  # table cells
    t = re.sub(r"(\*\*|__|\*|~~)(?=\S)(.+?)(?<=\S)\1", r"\2", t)      # emphasis
    t = re.sub(r"(?<!\w)_(?=\S)([^_\n]+?)(?<=\S)_(?!\w)", r"\1", t)    # _single underscore_ emphasis
    t = re.sub(r"[*_~]{2,}", "", t)
    t = _EMOJI.sub(" ", t)
    t = re.sub(r"[\u200b\ufeff\u00ad]", "", t)
    return t


# ---------------------------------------------------------------------------------------------- numbers etc.

def _plural(n_text: str, forms) -> str:
    return forms[0] if n_text in ("1", "1.0") else forms[1]


def _money_words(amount: str, major, minor, indian=False) -> str:
    amount = amount.replace(",", "")
    whole, _, frac = amount.partition(".")
    n = int(whole or "0")
    say = int_to_words_indian if indian else int_to_words
    out = say(n) + " " + (major[0] if n == 1 else major[1])
    if frac and int(frac[:2].ljust(2, "0")):
        p = int(frac[:2].ljust(2, "0"))
        out += " " + int_to_words(p) + " " + (minor[0] if p == 1 else minor[1])
    return out


_INR = ("rupee", "rupees")
_PAISE = ("paisa", "paise")
_AMT = r"(\d[\d,]*(?:\.\d+)?)"
_MULT = {"k": 1000, "l": 10 ** 5, "lac": 10 ** 5, "lakh": 10 ** 5, "lakhs": 10 ** 5, "cr": 10 ** 7,
         "crore": 10 ** 7, "crores": 10 ** 7, "m": 10 ** 6, "mn": 10 ** 6, "bn": 10 ** 9, "b": 10 ** 9}


def _inr(m) -> str:
    amt, suf = m.group(1), (m.group(2) or "").lower()
    if suf in _MULT:
        val = float(amt.replace(",", ""))
        if suf in ("l", "lac", "lakh", "lakhs", "cr", "crore", "crores"):
            unit = "lakh" if _MULT[suf] == 10 ** 5 else "crore"
            n = amt.replace(",", "")
            return _num(n) + " " + unit + " rupees"
        return int_to_words(int(val * _MULT[suf])) + " rupees"
    return _money_words(amt, _INR, _PAISE, indian=True)


def _ampm(s: Optional[str]) -> str:
    return " " + " ".join(c for c in s.lower().replace(".", "") if c.isalpha()) if s else ""


def _time(m) -> str:
    h, mi, ap = int(m.group(1)), int(m.group(2)), m.group(3)
    if h > 24 or mi > 59:
        return m.group(0)
    hw = int_to_words(h)
    if mi == 0:
        return hw + (_ampm(ap) if ap else " o'clock")
    return hw + (" oh " + _ONES[mi] if mi < 10 else " " + int_to_words(mi)) + _ampm(ap)


def normalise_numbers(t: str) -> str:
    t = re.sub(r"(?<=\d) (Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)\b\.?", lambda m: " " + _MONTHS[m.group(1)[:3]], t)
    # versions, IPs and dotted sequences: digits joined by 'point'
    t = re.sub(r"\bv(\d+(?:\.\d+){1,3})\b", lambda m: "version " + " point ".join(int_to_words(int(x)) for x in m.group(1).split(".")), t)
    t = re.sub(r"\b\d+(?:\.\d+){2,}\b", lambda m: " point ".join(int_to_words(int(x)) for x in m.group(0).split(".")), t)
    # clock times
    t = re.sub(r"\b(\d{1,2}):(\d{2})(?::\d{2})?\s?([ap]m|[ap]\.m\.)?(?![\w:])", _time, t, flags=re.I)
    t = re.sub(r"\b(\d{1,2})\s?([ap]m|[ap]\.m\.)(?!\w)", lambda m: int_to_words(int(m.group(1))) + _ampm(m.group(2)), t, flags=re.I)
    # INR: symbol / Rs / INR prefix, or 'rupees' suffix; lakh/crore/k multipliers
    t = re.sub(r"(?:₹|\bRs\.?|\bINR)\s?" + _AMT + r"\s?(lakhs?|lac|crores?|cr|k|l)?\b(?!\w)", _inr, t, flags=re.I)
    t = re.sub(_AMT + r"\s?(?:rupees|rupaye|rs\b\.?)", lambda m: _money_words(m.group(1), _INR, _PAISE, True), t, flags=re.I)
    t = re.sub(r"(\d[\d,]*(?:\.\d+)?)\s(lakhs?|crores?)\b", lambda m: _num(m.group(1)) + " " + m.group(2).lower().rstrip("s"), t, flags=re.I)
    # other currencies
    t = re.sub(r"([$€£¥])\s?" + _AMT + r"\s?(k|m|mn|bn|b)?\b", lambda m: _money_words(
        str(int(float(m.group(2).replace(",", "")) * _MULT[m.group(3).lower()])) if m.group(3) else m.group(2),
        _CUR_SYM[m.group(1)], ("cent", "cents")), t, flags=re.I)
    # percent, degrees
    t = re.sub(_AMT + r"\s?%", lambda m: _num(m.group(1)) + " percent", t)
    t = re.sub(r"(-?)(\d+(?:\.\d+)?)\s?°\s?([CF])\b", lambda m: ("minus " if m.group(1) else "") + _num(m.group(2)) +
               " degrees " + ("Celsius" if m.group(3) == "C" else "Fahrenheit"), t)
    t = re.sub(r"(-?)(\d+(?:\.\d+)?)\s?°", lambda m: ("minus " if m.group(1) else "") + _num(m.group(2)) + " degrees", t)
    # ordinals
    t = re.sub(r"\b(\d{1,4})(st|nd|rd|th)\b", lambda m: _ordinal(int(m.group(1))), t, flags=re.I)
    # units
    def unit(m):
        num, sp, u = m.group(1), m.group(2), m.group(3)
        if u in _GLUED_ONLY and sp:
            return m.group(0)
        if u == "in":
            return m.group(0)
        forms = _UNITS.get(u)
        if not forms:
            return m.group(0)
        return _num(num) + " " + _plural(num.replace(",", ""), forms)
    t = re.sub(r"(?<![\w.])(\d[\d,]*(?:\.\d+)?)(\s?)(" + _UNIT_ALT + r")(?![\w/])", unit, t)
    # ranges and plain years/numbers
    t = re.sub(r"(?<=\d)\s?[–-]\s?(?=\d)", " to ", t)
    t = re.sub(r"\b(in|since|until|by|from|of|year|during|before|after)\s+(1[1-9]\d\d|20\d\d)\b",
               lambda m: m.group(1) + " " + _year_to_words(int(m.group(2))), t, flags=re.I)
    t = re.sub(r"(?<![\w.])\d[\d,]*(?:\.\d+)?(?![\w])", lambda m: _num(m.group(0).rstrip(",")), t)
    t = re.sub(r"\b(\d+)x\b", lambda m: _num(m.group(1)) + " times", t)
    return t


def _symbols(t: str) -> str:
    for pat, rep in _ABBR:
        t = re.sub(pat, rep, t)
    t = re.sub(r"\s*&\s*", " and ", t)
    t = re.sub(r"(?<=\w)@(?=\w)", " at ", t)
    t = re.sub(r"\s=>?\s", " equals ", t)
    t = re.sub(r"\s->\s|\s→\s", " to ", t)
    t = re.sub(r"(?<=\w)\s\+\s(?=\w)", " plus ", t)
    t = re.sub(r"(?<=\w)/(?=[A-Za-z])", " or ", t)
    t = re.sub(r"#(\d+)", r"number \1", t)
    t = re.sub(r"[#^<>{}\[\]\\|~]+", " ", t)
    t = re.sub(r"\b[A-Za-z]*[A-Z][A-Za-z0-9]*\b", lambda m: _ACRONYMS.get(m.group(0), m.group(0)), t)
    t = re.sub(r"(?<!\w)\.{3,}", "…", t)
    t = t.replace("—", ", ").replace(" – ", ", ")
    return t


def _tidy(t: str) -> str:
    t = re.sub(r"[ \t\r\f\v]*(?:\n[ \t\r\f\v]*)+", ". ", t.strip())
    t = re.sub(r"([.!?…।:;,])\s*\.(?=\s|$)", r"\1", t)      # '.. ' left by joined lines
    t = re.sub(r"\s+([,.;:!?।])", r"\1", t)
    t = re.sub(r",\s*,+", ",", t)
    t = re.sub(r"\.\s*\.", ".", t)
    t = re.sub(r"\s{2,}", " ", t)
    return t.strip(" ,;")


def normalise(text: str, lang: str = "en") -> str:
    """Full prep for one line of text. `lang` is 'en', 'hi' or 'hinglish' (see detect_lang).
    For Hindi, numbers stay as digits (the Hindi phonemiser reads them) and only INR words change."""
    if not text:
        return ""
    t = strip_markup(text)
    if lang in ("hi", "hinglish"):
        t = re.sub(r"(?:₹|\bRs\.?|\bINR)\s?" + _AMT, lambda m: m.group(1).replace(",", "") + " रुपये", t, flags=re.I)
        t = re.sub(r"\s*&\s*", " और ", t)
        if lang == "hinglish":
            t = to_devanagari(t)
        return _tidy(t)
    t = normalise_numbers(t)
    t = _symbols(t)
    return _tidy(t)


# ---------------------------------------------------------------------------------------------- language

_DEVANAGARI = re.compile(r"[\u0900-\u097F]")
_LATIN_WORD = re.compile(r"[A-Za-z]+")

# romanised Hindi -> Devanagari. Words that are also common English are only used for transliteration, not detection.
_HINGLISH = {
    "hai": "है", "hain": "हैं", "hoon": "हूँ", "hun": "हूँ", "tha": "था", "thi": "थी", "kya": "क्या", "kyun": "क्यों",
    "kyon": "क्यों", "kaise": "कैसे", "kab": "कब", "kahan": "कहाँ", "kaun": "कौन", "kitna": "कितना", "kitni": "कितनी",
    "nahi": "नहीं", "nahin": "नहीं", "haan": "हाँ", "mujhe": "मुझे", "mera": "मेरा", "meri": "मेरी", "mere": "मेरे",
    "tum": "तुम", "tumhe": "तुम्हें", "aap": "आप", "aapka": "आपका", "aapki": "आपकी", "aapke": "आपके", "hum": "हम",
    "yeh": "यह", "ye": "यह", "woh": "वह", "wo": "वह", "ko": "को", "ka": "का", "ki": "की", "ke": "के", "se": "से",
    "mein": "में", "aur": "और", "ya": "या", "lekin": "लेकिन", "magar": "मगर", "bhi": "भी", "abhi": "अभी",
    "kal": "कल", "aaj": "आज", "phir": "फिर", "bas": "बस", "bahut": "बहुत", "accha": "अच्छा", "achha": "अच्छा",
    "theek": "ठीक", "thik": "ठीक", "sahi": "सही", "karo": "करो", "karna": "करना", "karke": "करके", "kiya": "किया",
    "raha": "रहा", "rahi": "रही", "rahe": "रहे", "chalo": "चलो", "chahiye": "चाहिए", "sakta": "सकता",
    "sakti": "सकती", "batao": "बताओ", "bhejo": "भेजो", "dekho": "देखो", "suno": "सुनो", "ruko": "रुको",
    "band": "बंद", "aaya": "आया", "aayi": "आई", "bill": "बिल", "shuru": "शुरू", "khatam": "खत्म", "gaya": "गया", "gayi": "गई", "mila": "मिला", "milega": "मिलेगा",
    "hoga": "होगा", "hogi": "होगी", "kuch": "कुछ", "sab": "सब", "koi": "कोई", "naya": "नया", "purana": "पुराना",
    "paisa": "पैसा", "rupaye": "रुपये", "ghanta": "घंटा", "kaam": "काम", "abhi": "अभी", "dobara": "दोबारा",
    "samajh": "समझ", "pata": "पता", "wala": "वाला", "wali": "वाली", "liye": "लिए", "baad": "बाद", "pehle": "पहले",
    "sirf": "सिर्फ़", "zaroor": "ज़रूर", "shukriya": "शुक्रिया", "dhanyavaad": "धन्यवाद", "namaste": "नमस्ते",
    "bilkul": "बिल्कुल", "thoda": "थोड़ा", "zyada": "ज़्यादा", "jaldi": "जल्दी", "dhire": "धीरे", "kholo": "खोलो",
    "subah": "सुबह", "shaam": "शाम", "raat": "रात", "din": "दिन", "dopahar": "दोपहर", "baje": "बजे", "baja": "बजा",
    "laga": "लगा", "lagao": "लगाओ", "diya": "दिया", "liya": "लिया", "kar_diya": "कर दिया", "chahta": "चाहता",
    "ek": "एक", "teen": "तीन", "paanch": "पाँच", "chhe": "छह", "saat": "सात", "aath": "आठ", "nau": "नौ", "dus": "दस",
    "gyarah": "ग्यारह", "barah": "बारह", "kuchh": "कुछ", "kaafi": "काफ़ी", "poora": "पूरा", "ho_gaya": "हो गया",

    "bolo": "बोलो", "likho": "लिखो", "padho": "पढ़ो", "chalu": "चालू", "bhai": "भाई", "yaar": "यार", "kripya": "कृपया",
    # collision-prone words: only transliterated, never counted as Hindi evidence
    "to": "तो", "me": "में", "main": "मैं", "is": "इस", "par": "पर", "ab": "अब", "ho": "हो", "hi": "ही", "pe": "पे",
    "kar": "कर", "do": "दो", "us": "उस", "na": "ना", "ha": "हाँ", "mil": "मिल", "bata": "बता",
    # English words that Hinglish speakers use, in the way they say them
    "file": "फ़ाइल", "folder": "फ़ोल्डर", "message": "मैसेज", "mail": "मेल", "email": "ईमेल", "time": "टाइम",
    "battery": "बैटरी", "ok": "ओके", "okay": "ओके", "song": "गाना", "video": "वीडियो", "phone": "फ़ोन",
    "call": "कॉल", "app": "ऐप", "screen": "स्क्रीन", "volume": "वॉल्यूम", "reminder": "रिमाइंडर", "alarm": "अलार्म",
    "minute": "मिनट", "minutes": "मिनट", "hour": "घंटा", "hours": "घंटे", "meeting": "मीटिंग", "download": "डाउनलोड",
    "internet": "इंटरनेट", "wifi": "वाई-फ़ाई", "password": "पासवर्ड", "weather": "मौसम", "result": "रिज़ल्ट",
    "done": "डन", "sir": "सर", "sorry": "सॉरी", "thanks": "थैंक्स", "please": "प्लीज़", "yes": "यस", "no": "नो",
}
_AMBIGUOUS = {"to", "me", "main", "is", "par", "ab", "ho", "hi", "pe", "kar", "do", "us", "na", "ha", "mil", "bata",
              "file", "folder", "message", "mail", "email", "time", "battery", "ok", "okay", "song", "video", "phone",
              "call", "app", "screen", "volume", "reminder", "alarm", "minute", "minutes", "hour", "hours", "meeting",
              "download", "internet", "wifi", "password", "weather", "result", "done", "sir", "sorry", "thanks",
              "please", "yes", "no", "hun", "ye", "wo", "ka", "ki", "ke", "se", "ko", "tha", "thi", "bas", "band", "kal"}
_MARKERS = {w for w in _HINGLISH if w not in _AMBIGUOUS}


def detect_lang(text: str) -> str:
    """'hi' if mostly Devanagari, 'hinglish' if romanised Hindi (>= 2 clear Hindi words and >= 25% of words),
    else 'en'. English with a stray Hindi word stays 'en'."""
    if not text:
        return "en"
    clean = _URL.sub(" ", _FENCE.sub(" ", text))
    dev = len(_DEVANAGARI.findall(clean))
    lat = len(re.findall(r"[A-Za-z]", clean))
    if dev and dev >= lat * 0.5:
        return "hi"
    words = [w.lower() for w in _LATIN_WORD.findall(clean)]
    if not words:
        return "hi" if dev else "en"
    hits = sum(1 for w in words if w in _MARKERS)
    if hits >= 2 and hits / len(words) >= 0.25:
        return "hinglish"
    if dev:
        return "hi"        # mixed script with some Devanagari: the Hindi voice copes better than the English one
    return "en"


def to_devanagari(text: str) -> str:
    """Dictionary transliteration of known Hinglish and loaned English words. Unknown Latin words stay as they are
    (the Hindi voice then reads them with Hindi rules, which is why this needs a native-speaker check)."""
    def sub(m):
        w = m.group(0)
        return _HINGLISH.get(w.lower(), w)
    out = re.sub(r"[A-Za-z]+", sub, text)
    if _DEVANAGARI.search(out):
        out = re.sub(r"\.(?=\s|$)", "।", out)       # full stop to danda once the line is Devanagari
    return out


def _gender(voice) -> str:
    st = (voice.style or "").lower()
    return "f" if "female" in st or "woman" in st else "m"


def route_voice(text: str, voice_id: Optional[str], auto: bool = True) -> str:
    """Voice id to use for this text. Hindi/Hinglish text goes to a Hindi voice (same gender as the chosen voice,
    default Meera); English text goes back to the user's English voice. A user who picked a Hindi voice keeps it for
    Hindi and falls back to Atlas for pure English only when `auto` is on and the text is English."""
    cur = get_voice(voice_id)
    if not auto:
        return cur.id
    lang = detect_lang(text)
    if lang == "en":
        if cur.lang == "en":
            return cur.id
        return "atlas" if _gender(cur) == "m" else "isla"      # Hindi voice chosen, English line: closest English voice
    if cur.lang == "hi":
        return cur.id
    return "arjun" if _gender(cur) == "m" and _is_male_en(cur) else "meera"


def _is_male_en(v) -> bool:
    return v.id in ("atlas", "sterling")


# ---------------------------------------------------------------------------------------------- short versions

def word_count(text: str) -> int:
    return len(re.findall(r"\S+", text))


def first_sentence(text: str, max_words: int = 40) -> str:
    """First whole sentence of `text`, cut at a comma if it alone exceeds max_words."""
    sents = _sentences(text.strip())
    s = sents[0].strip() if sents else text.strip()
    words = s.split()
    if len(words) <= max_words:
        return s
    cut = words[:max_words]
    for i in range(len(cut) - 1, max(max_words // 2, 3), -1):
        if cut[i].endswith((",", ";", ":")):
            cut = cut[:i + 1]
            break
    return " ".join(cut).rstrip(",;: ") + "."
