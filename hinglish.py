"""Hindi and Hinglish commands -> the English phrases Nimbus's instant commands already understand.

normalize("gaana chalao")            -> "play music"
normalize("5 minute ka timer lagao") -> "set a timer for 5 minutes"
normalize("कल का मौसम")                -> "weather tomorrow"
normalize("play some music")         -> None      (English and anything unknown is left alone)

Pure text in, text out: no model, no network, microseconds. Devanagari is first turned into Latin letters, so one
set of rules serves both scripts. The rules only fire on a whole command that is plainly Hindi/Hinglish, so English
(and the model path for everything else) is untouched. The result is a `Translated` str: nimbusd and quick can
tell it was already converted and never convert twice.
"""
from __future__ import annotations

import re
import unicodedata

__all__ = ["normalize", "Translated", "looks_hinglish", "transliterate"]


class Translated(str):
    """English text produced by this module."""


# ---------------------------------------------------------------- Devanagari -> Latin

_CONS = {"क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "n", "च": "ch", "छ": "chh", "ज": "j", "झ": "jh", "ञ": "n",
         "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n", "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n",
         "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m", "य": "y", "र": "r", "ल": "l", "व": "v", "श": "sh",
         "ष": "sh", "स": "s", "ह": "h", "ळ": "l"}
_NUKTA = {"क": "q", "ख": "kh", "ग": "g", "ज": "z", "ड": "d", "ढ": "dh", "फ": "f"}
_VOWEL = {"अ": "a", "आ": "a", "इ": "i", "ई": "i", "उ": "u", "ऊ": "u", "ऋ": "ri", "ए": "e", "ऐ": "ai", "ओ": "o",
          "औ": "au", "ऑ": "o", "ऍ": "e"}
_MATRA = {"ा": "a", "ि": "i", "ी": "i", "ु": "u", "ू": "u", "ृ": "ri", "े": "e", "ै": "ai", "ो": "o", "ौ": "au",
          "ॉ": "o", "ॅ": "e"}
_DIGITS = {ord(c): str(i) for i, c in enumerate("०१२३४५६७८९")}
DEVA = re.compile("[ऀ-ॿ]")


KNOWN: set[str] = set()  # romanised Hindi words the rules know (filled by W() and the signal list)


def _word_to_latin(w: str, delete: bool = True) -> str:
    toks: list[list] = []  # [kind, letters, has inherent a]; kinds: C consonant, V vowel, N nasal, X other
    w = w.replace("ज्ञ", "gy")
    i = 0
    while i < len(w):
        c = w[i]
        if c in _CONS:
            base = _CONS[c]
            if i + 1 < len(w) and w[i + 1] == "़":
                base = _NUKTA.get(c, base)
                i += 1
            toks.append(["C", base, True])
        elif c in _VOWEL:
            toks.append(["V", _VOWEL[c], False])
        elif c in _MATRA:
            if toks and toks[-1][0] == "C":
                toks[-1][2] = False
            toks.append(["V", _MATRA[c], False])
        elif c == "्":
            if toks and toks[-1][0] == "C":
                toks[-1][2] = False
        elif c in "ंँ":
            toks.append(["N", "n", False])
        elif c == "ः":
            toks.append(["X", "h", False])
        elif c != "़":
            toks.append(["X", c, False])
        i += 1
    out: list[str] = []
    for k, (kind, s, inherent) in enumerate(toks):
        if kind == "C" and inherent:
            keep = True
            if k == len(toks) - 1:  # word-final schwa is silent
                keep = False
            elif delete and k > 0 and toks[k - 1][0] == "V" and k + 2 < len(toks) + 0 and toks[k + 1][0] in "CN" and toks[k + 2][0] == "V":
                keep = False  # V C(a) C V: "kitana" -> "kitna"
            out.append(s + ("a" if keep else ""))
        else:
            out.append(s)
    return "".join(out)


# English words people say in Devanagari, as the transliteration above spells them.
_LOAN = {
    "taimar": "timer", "taimr": "timer", "volyum": "volume", "volum": "volume", "vaulyum": "volume", "volyam": "volume",
    "myut": "mute", "anmyut": "unmute", "myuzik": "music", "myujik": "music", "yutyub": "youtube", "yutub": "youtube",
    "yutyoob": "youtube", "spotifai": "spotify", "vedar": "weather", "vedhar": "weather", "braitnes": "brightness",
    "braitanes": "brightness", "skrinshot": "screenshot", "skrinashot": "screenshot", "skrin": "screen",
    "vaiphai": "wifi", "vaifai": "wifi", "blututh": "bluetooth", "blututh": "bluetooth", "lok": "lock", "ple": "play",
    "pos": "pause", "paus": "pause", "sarch": "search", "gugal": "google", "gugl": "google", "krom": "chrome",
    "diskord": "discord", "vhatsap": "whatsapp", "vatsap": "whatsapp", "netfliks": "netflix", "kalendar": "calendar",
    "kailendar": "calendar", "bettri": "battery", "baitri": "battery", "shatdaun": "shutdown", "ristart": "restart",
    "tyab": "tab", "vindo": "window", "vindov": "window", "fulskrin": "fullscreen", "rifresh": "refresh",
    "rilod": "reload", "skrol": "scroll", "nekst": "next", "tarminal": "terminal", "seting": "settings",
    "maik": "mic", "mik": "mic", "minat": "minute", "minit": "minute", "sekand": "second", "men": "mein",
    "not": "note", "nots": "notes", "shedyul": "schedule", "skejul": "schedule", "taib": "tab", "vidiyo": "video",
    "netaphliks": "netflix", "vhatsaaip": "whatsapp", "vhatsaip": "whatsapp", "phesbuk": "facebook", "teligram": "telegram",
    "jimel": "gmail", "oph": "off", "poz": "pause", "kailkuletar": "calculator", "fayarafoks": "firefox", "zum": "zoom",
    "sinh": "singh", "spotiphai": "spotify", "setings": "settings", "vielsi": "vlc", "podkast": "podcast",
    "kailendar": "calendar", "bataree": "battery", "alarm": "alarm", "alaram": "alarm", "alarm": "alarm", "aj": "aaj",
}

CITIES = {"dilli": "Delhi", "munbai": "Mumbai", "mumbai": "Mumbai", "bambai": "Mumbai", "bengaluru": "Bengaluru",
          "bangalaur": "Bengaluru", "banglor": "Bengaluru", "kolkata": "Kolkata", "kalkata": "Kolkata", "chennai": "Chennai",
          "haidrabad": "Hyderabad", "haidarabad": "Hyderabad", "pune": "Pune", "puna": "Pune", "jayapur": "Jaipur",
          "lakhanau": "Lucknow", "lakhnau": "Lucknow", "ahamadabad": "Ahmedabad", "amdavad": "Ahmedabad", "patana": "Patna",
          "indaur": "Indore", "chandigadh": "Chandigarh", "noeda": "Noida", "gudganv": "Gurugram", "gurgaon": "Gurugram",
          "varansi": "Varanasi", "banaras": "Varanasi", "kashi": "Varanasi", "gova": "Goa", "kanpur": "Kanpur",
          "nagpur": "Nagpur", "surat": "Surat", "agra": "Agra", "bhopal": "Bhopal"}


def transliterate(text: str) -> str:
    """Devanagari -> Latin letters (rough, Hindi-style); other characters pass through."""
    if not DEVA.search(text):
        return text
    text = text.translate(_DIGITS).replace("।", ".").replace("॥", ".")

    def one(m: re.Match) -> str:
        # "kitna" (inner schwa dropped) when that is a word the rules know; otherwise keep it ("kesariya")
        dele, keep = _word_to_latin(m.group(0)), _word_to_latin(m.group(0), False)
        return _LOAN.get(dele) or _LOAN.get(keep) or (dele if dele in KNOWN else keep)

    return re.sub(r"[ऀ-ॿ]+", one, text)


# ---------------------------------------------------------------- tolerant spelling

def _tol(word: str) -> str:
    """A romanised Hindi word as a regex that takes the usual spelling variants (gana/gaana, chalao/chalaao...)."""
    out = []
    for ch in re.sub(r"([a-z])\1+", r"\1", word):
        if ch == " ":
            out.append(r"\s*")
        elif ch == "a":
            out.append("a{1,2}")
        elif ch == "i":
            out.append("(?:ii|ee|i)")
        elif ch == "u":
            out.append("(?:uu|oo|u)")
        elif ch in "oe":
            out.append(ch + "{1,2}")
        elif ch == "v":
            out.append("[vw]")
        elif ch == "z":
            out.append("[zj]")
        elif ch.isalpha():
            out.append(ch + "{1,2}")
        else:
            out.append(re.escape(ch))
    return "".join(out)


def W(words: str) -> str:
    """'a|b c' -> a regex group of tolerant alternatives, longest first."""
    alts = sorted((a for a in words.split("|") if a), key=len, reverse=True)
    for a in alts:
        KNOWN.update(a.split())
    return "(?:" + "|".join(_tol(a) for a in alts) + ")"


KAR = W("kar do|kar de|kar dena|kar dijiye|kar dijie|kar lo|kar le|kardo|karde|karo|kariye|kijiye|kijie|karna|kar")
SETV = W("laga do|laga de|laga dena|lagao|lagana|lagado|laga dijiye|lagaiye|set karo|set kar do|set kar dena|set kar|set|"
         "start karo|start kar do|start kar|shuru karo|shuru kar do|shuru kar|chalu karo|chalu kar do|chalu kar|"
         "bana do|banao|bana dena|chala do|chalao|rakh do|rakho|on karo|on kar do")
ZARA = r"(?:\s+(?:na|please|plz|pls|ji|zara|jara|yaar|bhai|toh|to))*"
HAI = r"(?:\s+(?:hai|h|hain|he))?"
PE = W("pe|par|per|mein|me|main|men|se")
GEN = W("ka|ki|ke")

HNUM = {"ek": 1, "do": 2, "teen": 3, "tin": 3, "char": 4, "chaar": 4, "paanch": 5, "panch": 5, "chhe": 6, "che": 6,
        "chhah": 6, "chah": 6, "saat": 7, "sat": 7, "aath": 8, "ath": 8, "nau": 9, "das": 10, "dus": 10,
        "gyarah": 11, "barah": 12, "terah": 13, "chaudah": 14, "pandrah": 15, "solah": 16, "satrah": 17,
        "atharah": 18, "unnis": 19, "bees": 20, "pachis": 25, "tees": 30, "chalis": 40, "pachas": 50,
        "saath": 60, "dedh": 1.5, "dhai": 2.5, "aadha": 0.5, "adha": 0.5, "aadhe": 0.5, "sava": 1.25}
_NUMW = "|".join(sorted((re.escape(k) for k in HNUM), key=len, reverse=True))
NUM = rf"(?:\d+(?:\.\d+)?|{_NUMW})"
UNIT = (rf"(?:{W('ghanta|ghante|ghnta|hours|hour|hrs|hr')}|{W('minute|minutes|minat|minit|mint|mins|min|mnt')}|"
        rf"{W('sekand|sekend|second|seconds|secs|sec')})")
DURH = rf"{NUM}\s*{UNIT}(?:\s*(?:aur\s+)?{NUM}\s*{UNIT})?"
BAAD = W("ke baad|baad|bad|mein|me|main|men|ke andar|andar")


def _numval(s: str) -> float | None:
    s = s.lower()
    if re.fullmatch(r"\d+(?:\.\d+)?", s):
        return float(s)
    return HNUM.get(s)


def _unit_secs(u: str) -> int:
    u = u.lower()
    if u.startswith(("gh", "h")):
        return 3600
    if u.startswith(("mi", "mn")):
        return 60
    return 1


def _parse_dur(s: str) -> float | None:
    total = 0.0
    for n, u in re.findall(rf"({NUM})\s*({UNIT})", s, re.I):
        v = _numval(n)
        if v is not None:
            total += v * _unit_secs(u)
    return total if total > 0 else None


def _fmt_dur(secs: float) -> str:
    secs = int(round(secs))
    if secs % 3600 == 0:
        n, u = secs // 3600, "hour"
    elif secs % 60 == 0:
        n, u = secs // 60, "minute"
    else:
        n, u = secs, "second"
    return f"{n} {u}{'' if n == 1 else 's'}"


# ---------------------------------------------------------------- clock times ("subah 7 baje", "saade 6 baje")

_PERIOD = r"(?:subah|subha|savere|sabere|dopahar|dupahar|dophar|shaam|sham|sandhya|raat|rat)"
CLOCK = (rf"(?:(?P<period>{_PERIOD})\s+)?(?:(?P<frac>saade|sade|sava|paune)\s+)?"
         rf"(?:(?P<n>\d{{1,2}}|{_NUMW})(?:[:.](?P<mm>\d{{2}}))?\s*)?(?P<half>dedh|dhai)?\s*baje")


def _clock(m: re.Match) -> str | None:
    n, frac, mm, half = m.group("n"), m.group("frac"), m.group("mm"), m.group("half")
    period = (m.group("period") or "").lower()
    if half:
        h, minute = (1, 30) if half.lower() == "dedh" else (2, 30)
    else:
        v = _numval(n) if n else None
        if v is None:
            return None
        h, minute = int(v), int(mm or 0)
        f = (frac or "").lower()
        if f in ("saade", "sade"):
            minute = 30
        elif f == "sava":
            minute = 15
        elif f == "paune":
            h, minute = (h - 1) or 12, 45
    if h > 24 or minute > 59 or h < 0:
        return None
    if period in ("subah", "subha", "savere", "sabere"):
        suffix = "am"
    elif period in ("dopahar", "dupahar", "dophar"):
        suffix = "pm"
    elif period in ("shaam", "sham", "sandhya"):
        suffix = "pm"
    elif period in ("raat", "rat"):
        suffix = "am" if h in (12, 1, 2, 3, 4) else "pm"
    else:
        return f"{h}:{minute:02d}" if minute else str(h)
    return f"{h}:{minute:02d} {suffix}" if minute else f"{h} {suffix}"


# ---------------------------------------------------------------- vocabulary

_FILLERS = ("please|plz|pls|kripya|zara|jara|yaar|bhai|bhaiya|arre|are|oye|oi|hey|ok|okay|haan|han|mujhe|mujhko|"
            "mere liye|mere|meri|mera|ek baar|jaldi|abhi|nimbus|nimbas|sir|boss|toh|to|na|ji")
_FILLER_ANY = re.compile(rf"\b(?:{_FILLERS})\b", re.I)
_FILLER_LEAD = re.compile(rf"^(?:{_FILLERS})\s+", re.I)

_SIGNALS = set("""karo kar kariye kijiye karna kardo kholo khol kholiye kholna chalao chala chalu bajao baja lagao laga lagana
badhao badha badhana ghatao ghata roko rok ruko band baje baad mausam mosam gana gaana gane gaane aaj aj kal ka ki ke mein
me pe par per hai hain kya kitna kitne kitni sunao suna batao bata dikhao dikha dhundo dhoondo khojo lo le yaad dilao dilana
agla agli agle pichla pichhla tez dheere dheeme awaz awaaz avaz shuru hatao hata sab neeche niche upar wapas peeche piche
naya naye nayi barish baarish garmi thand sardi tareekh tarikh din samay waqt taimar mujhe aur phir fir uske jaga jagao
utha uthao rakho rakh bhool bhoolo bolo likho padho shant chup mat khatam bacha bachi khaali naam kaun kaunsa konsa
dobara dubara firse phirse thoda zyada kam aage age jao chalo ja jaiye bhejo ruko sunna dekhna""".split())


def _squash(w: str) -> str:
    return re.sub(r"(.)\1+", r"\1", w)


_SIGNALS_SQ = {_squash(w) for w in _SIGNALS}  # "badhaao" and "badhao" are the same word here
KNOWN.update(_SIGNALS)
KNOWN.update(HNUM)


def looks_hinglish(text: str) -> bool:
    """Cheap gate: Devanagari, or at least one tell-tale Hindi word."""
    if DEVA.search(text):
        return True
    return any(_squash(w) in _SIGNALS_SQ for w in re.findall(r"[a-z]+", text.lower()))


def _clean(t: str) -> str:
    t = unicodedata.normalize("NFC", t)
    t = transliterate(t)
    t = re.sub(r"[\"“”‘’!?।|]+", " ", t)
    t = re.sub(r"[,;]+", " ", t)
    t = re.sub(r"\.+(?=\s|$)", "", t)
    t = re.sub(r"\s+", " ", t).strip()
    for _ in range(4):  # "arre bhai please ..."
        n = _FILLER_LEAD.sub("", t, count=1).strip()
        if n == t:
            break
        t = n
    return t


# ---------------------------------------------------------------- the rules

RULES: list = []
APPS = {"youtube", "spotify", "netflix", "chrome", "firefox", "discord", "whatsapp", "telegram", "gmail", "instagram",
        "facebook", "twitter", "chatgpt", "claude", "terminal", "vlc", "steam", "google", "maps", "slack", "zoom", "reddit",
        "github", "calculator", "files", "settings", "code", "obsidian", "notion", "figma", "photoshop", "premiere", "yt"}
_SITEWORD = {"yt": "youtube", "you tube": "youtube", "whats app": "whatsapp"}


def rule(pattern: str):
    rx = re.compile(pattern, re.I | re.S)

    def deco(fn):
        RULES.append((rx, fn))
        return fn
    return deco


def fn_rule(fn):
    RULES.append((None, fn))
    return fn


def _app(x: str) -> str:
    x = x.strip().strip(".")
    return _SITEWORD.get(x.lower(), x)


# --- volume

_VOL = W("volume|awaz|awaaz|avaz|sound|aawaz")
_INC = W("badhao|badha do|badhana|badha|bhadhao|zyada|jyada|tez|up|increase|unchi|unchha|ooncha|oonchi|louder|loud")
_DEC = W("kam kar do|kam|kamm|ghatao|ghata do|ghatana|ghata|down|decrease|dheere|dheema|dheeme|halka|halki|neeche|niche|low|quieter")
_THODA = r"(?:(?:thoda|thodi|bahut|kaafi|ekdum)\s+)?"


@rule(rf"{_VOL}(?:\s+ko)?\s+(\d{{1,3}})\s*(?:%|percent|pratishat)?\s*(?:{PE}\s+)?(?:tak\s+)?(?:{SETV}|{KAR}){ZARA}")
def _vol_set(m):
    return f"set volume to {min(int(m.group(1)), 100)}"


@rule(rf"{_VOL}(?:\s+ko)?\s+(?:full|max|maximum|pura|poora|sau)\s*(?:{SETV}|{KAR})?{ZARA}")
def _vol_max(m):
    return "set volume to 100"


@rule(rf"{_VOL}(?:\s+ko)?\s+{_THODA}(?:(\d{{1,2}})\s*(?:%|percent)?\s+)?{_INC}(?:\s+(?:{KAR}|{SETV}))?{ZARA}")
def _vol_up(m):
    return f"volume up by {m.group(1)}" if m.group(1) else "volume up"


@rule(rf"{_VOL}(?:\s+ko)?\s+{_THODA}(?:(\d{{1,2}})\s*(?:%|percent)?\s+)?{_DEC}(?:\s+(?:{KAR}|{SETV}))?{ZARA}")
def _vol_down(m):
    return f"volume down by {m.group(1)}" if m.group(1) else "volume down"


@rule(rf"(?:{_VOL}\s+)?{_THODA}(?:tez|zor se|jor se)\s*(?:{KAR})?{ZARA}\s*|{_THODA}{_INC}\s+{_VOL}(?:\s+ko)?{ZARA}")
def _vol_up2(m):
    return "volume up" if re.search(rf"{_VOL}|tez|zor|jor", m.group(0), re.I) and not re.fullmatch(r"\s*(?:tez|zor se|jor se)\s*", m.group(0), re.I) else None


@rule(rf"{_THODA}{_DEC}\s+{_VOL}(?:\s+ko)?{ZARA}")
def _vol_down2(m):
    return "volume down"


@rule(rf"(?:mute|chup|chupp|shant){ZARA}(?:\s+{KAR})?{ZARA}|{_VOL}\s+(?:band|off|mute|bandh)(?:\s+{KAR})?{ZARA}")
def _mute(m):
    return "mute"


@rule(rf"(?:unmute|un mute)(?:\s+{KAR})?{ZARA}|{_VOL}\s+(?:on|chalu|shuru|wapas)(?:\s+{KAR})?{ZARA}|mute\s+(?:hata do|hatao|hata|off|band)(?:\s+{KAR})?{ZARA}")
def _unmute(m):
    return "unmute"


# --- brightness

_BRI = W("brightness|roshni|roshani")


@rule(rf"(?:screen\s+(?:ki|ka)\s+)?{_BRI}(?:\s+ko)?\s+(\d{{1,3}})\s*(?:%|percent)?\s*(?:{PE}\s+)?(?:{SETV}|{KAR}){ZARA}")
def _bri_set(m):
    return f"set brightness to {min(int(m.group(1)), 100)}"


@rule(rf"(?:screen\s+(?:ki|ka)\s+)?{_BRI}(?:\s+ko)?\s+{_THODA}{_INC}(?:\s+{KAR})?{ZARA}|{_BRI}\s+{KAR}\s+{_INC}{ZARA}")
def _bri_up(m):
    return "brightness up"


@rule(rf"(?:screen\s+(?:ki|ka)\s+)?{_BRI}(?:\s+ko)?\s+{_THODA}{_DEC}(?:\s+{KAR})?{ZARA}|{_BRI}\s+{KAR}\s+{_DEC}{ZARA}")
def _bri_down(m):
    return "brightness down"


# --- media

_MEDIA_NOUN = W("gaana|gana|gaane|gane|song|songs|music|musik|track|video|videos|podcast|sangeet|gaano|geet")
_PLAYV = W("chalao|chala do|chala de|chala dena|chalana|chalaiye|bajao|baja do|baja de|bajana|baja dena|bajaiye|lagao|laga do|"
           "laga de|lagana|laga dena|play karo|play kar do|play kar|play kariye|play|sunao|suna do|suna de|suna dena|"
           "sunana|sunaiye|sunna hai|sunni hai|sunne hain|sunna|chalu karo|chalu kar do|chalu kar|start karo|"
           "start kar do|shuru karo|shuru kar do|shuru kar|on karo|on kar do")
_PAUSEV = W("band karo|band kar do|band kar|band kariye|band|roko|rok do|rok de|rokna|ruko|rukwao|pause karo|pause kar do|"
            "pause kar|pause|stop karo|stop kar do|stop kar|stop|thehrao|thahro|thehro|bandh karo|off karo|off kar do")
_NEXT = W("agla|agli|agle|aglaa|next|next wala|doosra|dusra|dusri|doosri|aage wala")
_PREV = W("pichla|pichhla|pichli|pichhli|previous|prev|piche wala|peeche wala")
_SKIPV = W("skip karo|skip kar do|skip kar|skip|badlo|badal do|badal de|badalna|change karo|change kar do|change|"
           "chalao|chala do|bajao|baja do|laga do|lagao|sunao|suna do|play karo|play|karo|kar do|kar")


def _hint(noun: str) -> str:
    n = (noun or "").lower()
    if n.startswith("vid"):
        return "video"
    if n.startswith("pod"):
        return "podcast"
    if n.startswith(("mu", "sang")):
        return "music"
    return "song"


@rule(rf"(?:({_MEDIA_NOUN})\s+)?{_NEXT}(?:\s+({_MEDIA_NOUN}))?(?:\s+{_SKIPV})?{ZARA}"
      rf"|({_MEDIA_NOUN})\s+{W('badlo|badal do|badal de|badalna|skip karo|skip kar do|skip kar|skip|change karo|change kar do')}{ZARA}"
      rf"|(?:skip|agla)\s+{KAR}{ZARA}")
def _next(m):
    n = next((g for g in m.groups() if g), "")
    return "next video" if _hint(n) == "video" and n else "next"


@rule(rf"(?:({_MEDIA_NOUN})\s+)?{_PREV}(?:\s+({_MEDIA_NOUN}))?(?:\s+(?:{_SKIPV}|wapas))?{ZARA}")
def _prev(m):
    n = next((g for g in m.groups() if g), "")
    return "previous video" if _hint(n) == "video" and n else "previous"


@rule(rf"(?:({_MEDIA_NOUN})\s+)?(?:dobara|dubara|firse|phirse|phir se|fir se|wapas|shuru se|shuruat se|start se|pehle se)\s+(?:{_PLAYV}|{KAR}){ZARA}")
def _replay(m):
    return "restart the video" if m.group(1) and _hint(m.group(1)) == "video" else "restart the song"


@rule(rf"(\d{{1,3}})\s*(?:s|sec|secs|second|seconds|sekand|sekend)\s*(aage|age|forward|peeche|piche|pichhe|back|wapas)\s*(?:{KAR}|{W('jao|chalo|skip karo|skip kar do|skip|badho|badhao')}){ZARA}")
def _seek(m):
    fwd = m.group(2).lower() in ("aage", "age", "forward")
    return f"skip forward {m.group(1)} seconds" if fwd else f"go back {m.group(1)} seconds"


@rule(rf"(?:ye|yeh|is|abhi)?\s*(?:kaun\s*sa|kon\s*sa|konsa|kaunsa|kya|kaun)\s+(?:{_MEDIA_NOUN})\s+(?:chal raha|baj raha|baj rahi|chal rahi|play ho raha|play ho rahi)(?:\s+hai)?{ZARA}"
      rf"|(?:ye|yeh|is)\s+{_MEDIA_NOUN}\s+(?:ka\s+)?(?:naam|name)\s+(?:kya\s+)?(?:hai|bata|batao|bataiye){ZARA}|(?:ye|yeh)\s+(?:kya|kon\s*sa|kaun\s*sa)\s+{_MEDIA_NOUN}\s+hai{ZARA}")
def _nowplaying(m):
    return "what song is this"


@rule(rf"(shuffle|repeat)\s*(on|off)?\s*{KAR}{ZARA}|(shuffle|repeat)\s+(on|off|band|chalu)(?:\s+{KAR})?{ZARA}")
def _shuffle(m):
    g = [x.lower() for x in m.groups() if x]
    what = next(x for x in g if x in ("shuffle", "repeat"))
    state = "off" if any(x in ("off", "band") for x in g) else "on"
    return f"turn {state} {what}"


@rule(rf"(?:({_MEDIA_NOUN}|(?:ye|yeh|is|isko|ise|isse))\s*(?:ko\s+)?)?(?:abhi\s+)?({_PAUSEV}){ZARA}")
def _pause(m):
    noun, verb = (m.group(1) or "").strip(), m.group(2)
    bare_band = re.fullmatch(rf"{W('band karo|band kar do|band kar|band kariye|band|bandh karo|off karo|off kar do')}", verb, re.I)
    if not noun and bare_band:
        return None  # "band karo" alone could mean anything
    if noun and re.fullmatch(r"(?:ye|yeh|is|isko|ise|isse)", noun, re.I):
        return "pause"
    return f"pause {_hint(noun)}" if noun and _hint(noun) in ("video", "podcast") else "pause"


@rule(rf"(?:({_MEDIA_NOUN})\s+)?{W('chalao|chala do|chala de|chalu karo|chalu kar do|chalu kar|bajao|baja do|baja de|lagao|laga do|laga de|sunao|suna do|play karo|play kar do|play kar|play|resume karo|resume kar do|resume|shuru karo|shuru kar do|shuru kar|start karo|start kar do|on karo|on kar do|continue karo|jari rakho|jaari rakho')}{ZARA}")
def _play(m):
    n = (m.group(1) or "").strip()
    if not n:
        return "play"
    return {"video": "play video", "podcast": "play podcast"}.get(_hint(n), "play music")


# --- timers, alarms, reminders (token-based: word order in Hinglish is free)

_TIMER = re.compile(rf"\b{W('timer|taimar|stopwatch|countdown')}\b", re.I)
_ALARM = re.compile(rf"\b{W('alarm|alaram')}\b", re.I)
_REMIND = re.compile(rf"\b{W('yaad')}\s*{W('dilao|dilana|dila do|dila dena|dilaiye|dila de|dila dijiye|dilado|dilaye|dilata rehna')}\b", re.I)
_WAKE = re.compile(rf"\b{W('jaga|jagao|jagana|jaga do|jaga dena|utha|uthao|uthana|utha do|utha dena')}\b", re.I)
_CLOCK = re.compile(CLOCK, re.I)
_SET_WORDS = re.compile(rf"\b(?:{SETV}|{KAR}|{W('lagao|laga|chalu|shuru|start|bana|banao|rakho|rakh|on')})\b", re.I)
_PARTICLES = re.compile(rf"\b(?:{W('ka|ki|ke|ke liye|liye|ko|mein|me|main|men|hai|h|ek|aaj|kal|ke baad|baad|bad|andar|wala|wali|bas|ye|yeh')})\b", re.I)
_PERIODS = re.compile(rf"\b{_PERIOD}\b", re.I)


def _leftover(rest: str) -> str:
    rest = _SET_WORDS.sub(" ", rest)
    rest = _PARTICLES.sub(" ", rest)
    rest = _FILLER_ANY.sub(" ", rest)
    return re.sub(r"[\s,.]+", "", rest)


@fn_rule
def _timer_alarm(t: str):
    if _REMIND.search(t):
        return _reminder(t)
    if _TIMER.search(t) and not _ALARM.search(t):
        d = re.search(DURH, t, re.I)
        secs = _parse_dur(d.group(0)) if d else None
        if not secs:
            return None
        rest = _TIMER.sub(" ", t[:d.start()] + " " + t[d.end():])
        return None if _leftover(rest) else f"set a timer for {_fmt_dur(secs)}"
    if _WAKE.search(t) and not _ALARM.search(t) and not _CLOCK.search(t):
        d = re.search(rf"{DURH}\s*{BAAD}?", t, re.I)
        secs = _parse_dur(d.group(0)) if d else None
        if secs and not _leftover(_WAKE.sub(" ", t[:d.start()] + " " + t[d.end():])):
            return f"set a timer for {_fmt_dur(secs)}"
    if _ALARM.search(t) or (_WAKE.search(t) and _CLOCK.search(t)):
        c = _CLOCK.search(t)
        if not c or "baje" not in c.group(0).lower():
            return None
        when = _clock(c)
        if not when:
            return None
        rest = _WAKE.sub(" ", _ALARM.sub(" ", t[:c.start()] + " " + t[c.end():]))
        return None if _leftover(_PERIODS.sub(" ", rest)) else f"set an alarm for {when}"
    return None


_EDGE = re.compile(rf"^(?:{W('ki|ke|ko|ka|ke liye|liye|ye|yeh|mujhe|mujhko|bhi|aaj|kal|phir')})\s+|\s+(?:{W('ki|ke|ko|ka|ke liye|liye|bhi|aaj|kal')})$", re.I)


def _reminder(t: str):
    body = _REMIND.sub(" ", t)
    tm = re.search(rf"{DURH}\s*{BAAD}\b", body, re.I)
    c = _CLOCK.search(body)
    if tm:
        secs = _parse_dur(tm.group(0))
        if not secs:
            return None
        when, kind, label = _fmt_dur(secs), "in", body[:tm.start()] + " " + body[tm.end():]
    elif c and "baje" in c.group(0).lower() and _clock(c):
        when, kind, label = _clock(c), "at", body[:c.start()] + " " + body[c.end():]
    else:
        return None
    label = re.sub(r"\s+", " ", _FILLER_ANY.sub(" ", label)).strip(" ,.")
    for _ in range(4):
        n = _EDGE.sub("", label).strip(" ,.")
        if n == label:
            break
        label = n
    if not label:
        return f"set a timer for {when}" if kind == "in" else f"set an alarm for {when}"
    return f"remind me {kind} {when} to {label}"


@rule(rf"(?:(sab|saare|sare|sabhi)\s+)?(timer|alarm|reminder|taimar)s?\s*(?:ko\s+)?(?:band|cancel|delete|hata|hatao|hata do|khatam|rok|roko|rok do|clear|remove|stop|off)\s*(?:{KAR})?{ZARA}")
def _cancel(m):
    kind = {"taimar": "timer"}.get(m.group(2).lower(), m.group(2).lower())
    return f"cancel all {kind}s" if m.group(1) else f"cancel the {kind}"


@rule(rf"(?:timer|taimar)\s+(?:mein|me|main)?\s*(?:kitna|kitne)\s+(?:time|samay|waqt|minute|der)?\s*(?:bacha|bachi|baki|baaki|left|hai)(?:\s+hai)?{ZARA}"
      rf"|(?:kitna|kitne)\s+(?:time|samay|waqt|minute|der)\s+(?:bacha|bachi|baki|baaki|left)\s+hai{ZARA}"
      rf"|(?:timers?|reminders?|alarms?)\s+(?:dikhao|dikha do|batao|bata do|kya hain|kaun se hain)")
def _timers(m):
    return "show my timers"


# --- weather

_WX = re.compile(rf"\b{W('mausam|mosam|weather|wedar|forecast|temperature|tapman|tapaman|taapman')}\b", re.I)
_RAIN = re.compile(rf"\b{W('barish|baarish|baris|varsha|rain|barsaat')}\b", re.I)
_HOT = re.compile(rf"\b{W('garmi|thand|sardi|dhoop|thanda|garam|thandi')}\b", re.I)
_UMB = re.compile(rf"\b{W('chhata|chhatri|chata|chatri|umbrella')}\b", re.I)
_WX_NOISE = re.compile(rf"\b{W('kaisa|kaise|kaisi|kya|hai|hain|ho|hoga|hogi|hoge|raha|rahi|rahe|rahega|rahegi|rahenge|ka|ki|ke|mein|me|main|men|batao|bata|bataiye|dikhao|dikha do|check|karo|kar do|kar|do|de|aaj|abhi|kal|tomorrow|today|sunao|pata|kitna|kitni|kitne|kaun|sa|si|bahar|outside|yahan|yaha|idhar|ab|toh|to|thoda|zara|please|na|ji|bhai|yaar|chahiye|lagega|lagegi|lena|le|ek|sakta|sakti')}\b", re.I)


@fn_rule
def _weather(t: str):
    wx, rain, hot, umb = _WX.search(t), _RAIN.search(t), _HOT.search(t), _UMB.search(t)
    if not (wx or rain or umb or (hot and re.search(r"\b(?:kitni|kitna|kitne|kaisa|kaisi)\b", t, re.I))):
        return None
    if re.search(r"\bparso\b", t, re.I):
        return None
    day = "tomorrow" if re.search(r"\bkal\b", t, re.I) else "today" if re.search(r"\b(?:aaj|aj|abhi|today)\b", t, re.I) else ""
    where = _UMB.sub(" ", _HOT.sub(" ", _RAIN.sub(" ", _WX.sub(" ", t))))
    where = re.sub(r"\s+", " ", _WX_NOISE.sub(" ", where)).strip(" ,.")
    if len(where.split()) > 3 or re.search(r"\d", where):
        return None
    sfx = f" {day}" if day else ""
    if umb:
        return f"do i need an umbrella{sfx}"
    where = CITIES.get(where.lower(), where)
    loc = f" in {where}" if where else ""
    if rain:
        return f"is it going to rain{loc}{sfx}"
    return f"weather{loc}{sfx}"


# --- time and date

@rule(rf"(?:abhi\s+)?kitne\s+baje\s+(?:hain|hai|hue|hue hain|ho gaye|ho gaye hain)?{ZARA}|(?:abhi\s+)?kitna\s+baja\s+(?:hai|h)?{ZARA}"
      rf"|(?:abhi\s+)?(?:kya\s+)?(?:time|samay|waqt)\s+(?:kya\s+|kitna\s+)?(?:hua|hai|ho raha hai|ho gaya hai|batao|bata do|bataiye)(?:\s+(?:hai|hua|hain))?{ZARA}")
def _time(m):
    return "what time is it"


@rule(rf"(?:aa?j\s+)?(?:ki\s+|ka\s+)?(?:kya\s+)?(?:date|tareekh|tarikh)(?:\s+kya)?(?:\s+(?:hai|hain|h|hua|batao|bata do|bataiye))?{ZARA}")
def _date(m):
    return "what's the date"


@rule(rf"aa?j\s+(?:kaun\s*sa|konsa|kaunsa|kya)\s+(?:din|day|waar|vaar)(?:\s+(?:hai|hain|h))?{ZARA}|(?:aa?j\s+)?(?:din|day)\s+(?:kya|kaunsa|konsa)\s+(?:hai|h){ZARA}")
def _day(m):
    return "what day is it"


# --- tabs, windows, keys

_TABW = W("tab|tyab")


@rule(rf"(?:(?:browser\s+mein\s+)?{W('naya|nayi|naye|new|ek naya|ek nayi')}\s+{_TABW}(?:\s+ko)?(?:\s+(?:{W('kholo|khol do|khol de|open karo|open kar do|open kar')}|{SETV}|{KAR}|{W('banao|bana do')}))?){ZARA}")
def _newtab(m):
    return "new tab"


@rule(rf"(?:(?:ye|yeh|is|isko)\s+)?{_TABW}\s+(?:ko\s+)?(?:band|close|bandh)\s*(?:{KAR})?{ZARA}")
def _closetab(m):
    return "close this tab"


@rule(rf"(?:(?:ye|yeh|is|isko|ise)\s+)?(?:window|vindo|windo)\s+(?:ko\s+)?(?:band|close|bandh)\s*(?:{KAR})?{ZARA}|(?:ye|yeh|is)\s+(?:app|application)\s+(?:ko\s+)?(?:band|close)\s*(?:{KAR})?{ZARA}")
def _closewin(m):
    return "close this window"


@rule(rf"{W('agla|next|agle')}\s+{_TABW}(?:\s+(?:{W('pe|par|per')}))?(?:\s+(?:jao|chalo|{KAR}))?{ZARA}")
def _nexttab(m):
    return "next tab"


@rule(rf"{W('pichla|pichhla|previous|prev|pichle')}\s+{_TABW}(?:\s+(?:{W('pe|par|per')}))?(?:\s+(?:jao|chalo|{KAR}))?{ZARA}")
def _prevtab(m):
    return "previous tab"


@rule(rf"(?:(?:page|ye page|yeh page)\s+)?(?:refresh|reload|rifresh|rilod)\s*(?:{KAR})?{ZARA}|page\s+(?:refresh|reload)\s*(?:{KAR})?{ZARA}")
def _refresh(m):
    return "refresh"


@rule(rf"{W('wapas|peeche|piche|pichhe')}\s*(?:{W('jao|chalo|chalein|ja|jaiye')}){ZARA}|{W('pichle page')}\s+{PE}\s+{W('jao|chalo|ja')}{ZARA}")
def _back(m):
    return "go back"


@rule(rf"{W('aage|age')}\s+{W('jao|chalo|chalein|ja|jaiye')}{ZARA}")
def _fwd(m):
    return "go forward"


@rule(rf"(?:screen\s+ko\s+)?(?:full\s*screen|fullscreen|poori screen|puri screen)\s*(?:{KAR}|{SETV}){ZARA}")
def _fullscreen(m):
    return "fullscreen"


@rule(rf"(?:window\s+(?:ko\s+)?)?(minimi[sz]e|maximi[sz]e|chhota|chota|bada)\s*(?:{KAR}){ZARA}")
def _minmax(m):
    return "minimize" if m.group(1).lower().startswith(("min", "chh", "cho")) else "maximize"


@rule(rf"zoom\s+(in|out)\s*{KAR}{ZARA}|zoom\s+{_INC}{ZARA}|zoom\s+{_DEC}{ZARA}")
def _zoom(m):
    g = (m.group(1) or "").lower()
    if g:
        return f"zoom {g}"
    return "zoom out" if re.search(_DEC, m.group(0).split(None, 1)[-1], re.I) else "zoom in"


@rule(rf"(?:(?:{W('neeche|niche')})\s*scroll\s*(?:{KAR})?|scroll\s+(?:{W('neeche|niche|down')})\s*(?:{KAR})?|(?:page\s+)?(?:{W('neeche|niche')})\s+(?:{KAR}|jao|chalo)){ZARA}")
def _scroll_down(m):
    return "scroll down"


@rule(rf"(?:(?:{W('upar|oopar')})\s*scroll\s*(?:{KAR})?|scroll\s+(?:{W('upar|oopar|up')})\s*(?:{KAR})?|(?:page\s+)?(?:{W('upar|oopar')})\s+(?:{KAR}|jao|chalo)){ZARA}")
def _scroll_up(m):
    return "scroll up"


@rule(rf"(?:sab|sabhi|saara|sara|pura|poora)\s+(?:kuch\s+)?(?:select|chun)\s*(?:{KAR}){ZARA}|select\s+all\s*(?:{KAR}){ZARA}")
def _selall(m):
    return "select all"


@rule(rf"(copy|paste|undo|redo|save)\s*(?:{KAR}){ZARA}")
def _keys(m):
    return m.group(1).lower()


@rule(rf"(?:(?:ye|yeh|is)\s+)?(?:app\s+)?(.+?)\s+(?:ko\s+)?{W('force quit|force close|kill')}\s*(?:{KAR})?{ZARA}")
def _kill(m):
    x = _app(m.group(1))
    return f"force quit {x}" if x and len(x.split()) <= 3 else None


@rule(rf"(?:(?:go|chalo|jao)\s+)?(?:workspace|desktop)\s+(\d{{1,2}}|{_NUMW})\s*(?:{PE}\s+)?(?:{W('jao|chalo|ja|jaiye')}|{KAR}){ZARA}"
      rf"|(\d{{1,2}}|{_NUMW})\s*(?:number\s+)?(?:wale\s+)?(?:workspace|desktop)\s*(?:{PE}\s+)?(?:{W('jao|chalo|ja|jaiye')}|{KAR}){ZARA}")
def _workspace(m):
    v = _numval(next(x for x in m.groups() if x))
    return f"go to workspace {int(v)}" if v else None


@rule(rf"(?:(?:ye|yeh|is)\s+)?(?:window\s+)?(?:ko\s+)?(?:workspace|desktop)\s+(\d{{1,2}}|{_NUMW})\s*(?:{PE}\s+)?(?:{W('bhejo|bhej do|le jao|shift karo|shift kar do|move karo|move kar do|rakho|rakh do')})")
def _movews(m):
    v = _numval(m.group(1))
    return f"move this to workspace {int(v)}" if v else None


# --- lock, power, dnd, radios, mic, screenshot

@rule(rf"(?:(?:screen|computer|pc|laptop)\s+(?:ko\s+)?)?lock\s*(?:{KAR})?(?:\s+(?:screen|computer|pc|laptop))?{ZARA}")
def _lock(m):
    return "lock the screen"


@rule(rf"(?:(?:computer|pc|laptop)\s+(?:ko\s+)?)?(sleep|suspend|hibernate|restart|reboot|shutdown|shut down|power off)\s*(?:{KAR})?{ZARA}"
      rf"|(?:computer|pc|laptop)\s+(?:ko\s+)?(band|off)\s*(?:{KAR}){ZARA}")
def _power(m):
    g = next(x for x in m.groups() if x).lower()
    return "shut down" if g in ("band", "off") else g


@rule(rf"(?:do not disturb|dnd|disturb mat|disturb na|mat disturb)\s*(?:mode\s+)?(?:(on|off|chalu|band)\s*)?(?:{KAR}|{SETV}|mat karo|na karo)?{ZARA}")
def _dnd(m):
    g = (m.group(1) or "").lower()
    return f"turn dnd {'off' if g in ('off', 'band') else 'on'}"


@rule(rf"(?:do not disturb|dnd)\s+(?:mode\s+)?(?:{W('hata do|hatao|khatam karo|khatam kar do|off karo|off kar do|band karo|band kar do')}){ZARA}")
def _dnd_off(m):
    return "turn dnd off"


@rule(rf"(?:(?:mic|microphone|maik|mik)\s+(?:ko\s+)?(?:mute|band|off)\s*(?:{KAR})?|mute\s+(?:my\s+)?(?:mic|microphone))(?:\s+(?!hata))?{ZARA}")
def _micmute(m):
    return "mute my mic"


@rule(rf"(?:(?:mic|microphone|maik|mik)\s+(?:ko\s+)?(?:unmute|on|chalu|shuru)\s*(?:{KAR})?|unmute\s+(?:my\s+)?(?:mic|microphone)\s*(?:{KAR})?|(?:mic|microphone|maik|mik)\s+(?:ko\s+)?(?:mute|band|off)\s+(?:hata|hatao|hata do)){ZARA}")
def _micunmute(m):
    return "unmute my mic"


_RADIO = W("wifi|wi-fi|wi fi|bluetooth|airplane mode|flight mode|airplane")
_ON = W("on|chalu|shuru|enable|start|active")
_OFF = W("off|band|bandh|disable|stop")


def _radio_name(s: str) -> str:
    s = s.lower().replace(" ", "")
    return "bluetooth" if "bluetooth" in s else ("airplane mode" if ("flight" in s or "airplane" in s) else "wifi")


@rule(rf"({_RADIO})(?:\s+ko)?\s+({_ON}|{_OFF})\s*(?:{KAR}|{SETV})?{ZARA}")
def _radio(m):
    on = bool(re.fullmatch(_ON, m.group(2), re.I)) and not re.fullmatch(_OFF, m.group(2), re.I)
    return f"turn {'on' if on else 'off'} {_radio_name(m.group(1))}"


@rule(rf"(?:night light|night mode|blue light)(?:\s+ko)?\s+({_ON}|{_OFF})\s*(?:{KAR}|{SETV})?{ZARA}")
def _night(m):
    on = bool(re.fullmatch(_ON, m.group(1), re.I)) and not re.fullmatch(_OFF, m.group(1), re.I)
    return f"turn {'on' if on else 'off'} night light"


_SHOTV = W("lo|le lo|le|kheencho|khincho|nikalo|nikal do|kar lo|karo|kar do|kar")


@rule(rf"(?:(?:poori\s+|puri\s+)?screen\s+(?:ka|ki)\s+)?(?:screenshot|skrinshot|screen\s*shot)\s*(?:{_SHOTV}){ZARA}")
def _shot(m):
    return "take a screenshot"


@rule(rf"(window|area|region|hissa|selection|ek hissa)\s*(?:{GEN})?\s*(?:screenshot|skrinshot)\s*(?:{_SHOTV}){ZARA}")
def _shot_kind(m):
    return "take a screenshot of the window" if m.group(1).lower() == "window" else "take a screenshot of the area"


# --- system info

@rule(rf"(battery|cpu|ram|memory|disk|storage|gpu|system|computer|pc|laptop)\s*(?:{GEN}\s+)?(?:usage|level|status|space|percent|percentage|charge)?\s*(?:{W('kitna|kitni|kitne|kya|kaisa|kaisi')})\s*(?:{W('bacha|bachi|bache|use ho raha|use ho rahi|hua|chal raha|chal rahi')})?\s*(?:hai)?{ZARA}"
      rf"|(?:{W('kitni|kitna')})\s+(battery|ram|memory|disk space|storage|space)\s+(?:{W('bachi|bacha|bache|hai|khaali|khali|use ho rahi|use ho raha')})(?:\s+hai)?{ZARA}"
      rf"|(battery|cpu|ram|memory|disk|storage|gpu)\s+(?:{W('check karo|check kar do|dikhao|dikha do|batao|bata do|bataiye')}){ZARA}")
def _sys(m):
    g = next(x for x in m.groups() if x).lower()
    return "system" if g in ("laptop", "pc", "computer") else g


@rule(rf"ip(?:\s+address)?\s*(?:kya|kitna)\s*(?:hai|h)?{ZARA}|ip\s+address\s+(?:batao|bata do|dikhao)")
def _ip(m):
    return "ip address"


# --- calculator and units

@fn_rule
def _calc(t: str):
    s = re.sub(rf"\s*(?:{W('kitna|kitne|kya')})\s+(?:{W('hota|hote|hoga|hoge|hua|hue|hai|hain|aata|aayega|banta|banega')})(?:\s+(?:hai|hain))?{ZARA}$", "", t, flags=re.I)
    s = re.sub(rf"\s*{W('kitna|kitne')}(?:\s+(?:hai|hain))?{ZARA}$", "", s, flags=re.I)
    s = re.sub(rf"\s*{W('batao|bata do|bataiye|nikalo|nikal do')}{ZARA}$", "", s, flags=re.I).strip()
    changed = s != t.strip()
    n = r"(\d[\d.,]*)"
    m = re.fullmatch(rf"{n}\s*{GEN}\s*{n}\s*(?:%|percent|pratishat|fisadi)", s, re.I)
    if m and changed:
        return f"{m.group(2)} percent of {m.group(1)}"
    for words, op in ((W("guna|gunaa|into|times"), "times"), (W("plus|jod|jodo|jama"), "plus"),
                      (W("minus|ghata|ghatao"), "minus"), (W("bhag|bhaag|divided by|divide|upon"), "divided by")):
        m = re.fullmatch(rf"{n}\s*{words}\s*{n}", s, re.I)
        if m and (changed or op in ("times", "divided by") and not re.fullmatch(r"(?:into|times)", m.group(0).split()[1] if len(m.group(0).split()) > 1 else "", re.I)):
            return f"{m.group(1)} {op} {m.group(2)}"
    m = re.fullmatch(rf"{n}\s*{GEN}\s+{W('square root|root|vargmool')}", s, re.I)
    if m:
        return f"square root of {m.group(1)}"
    return None


_UNITW = {"rupaye": "rupees", "rupay": "rupees", "rupya": "rupees", "rupee": "rupees", "doller": "dollars", "dollar": "dollars",
          "euro": "euros", "kilometre": "kilometers", "kilometer": "kilometers", "kilo": "kilograms", "mil": "miles",
          "metre": "meters", "meter": "meters", "litre": "liters", "liter": "liters"}


def _unitname(u: str) -> str:
    u = u.strip().lower()
    return _UNITW.get(u, u)


@rule(rf"(\d[\d.,]*)\s*([a-z°$€£₹/ ]+?)\s+(?:ko\s+|ka\s+|ke\s+|ki\s+)?([a-z°$€£₹/ ]+?)\s+(?:mein|me|main|men)\s*(?:{W('badlo|badal do|badal de|convert karo|convert kar do|convert kar|kitne ho|kitna ho|kitne hote|kitna hota|kitne honge|kitna hoga|kitna hai|kitne hain|kitne hue|kitna hua|kya hoga|kya hota|batao|bata do')})(?:\s+(?:hain|hai|honge|hoga))?{ZARA}"
      rf"|(\d[\d.,]*)\s*([a-z°$€£₹/]+)\s+{W('kitne|kitna')}\s+([a-z°$€£₹/ ]+?)\s+{W('hote|hota|hoga|honge|hue|hua|bante|banta')}(?:\s+(?:hain|hai))?{ZARA}")
def _convert(m):
    g = [x for x in m.groups() if x]
    if len(g) < 3:
        return None
    a, b = _unitname(g[1]), _unitname(g[2])
    if not a or not b or a == b or len(a.split()) > 2 or len(b.split()) > 2:
        return None
    return f"convert {g[0]} {a} to {b}"


# --- notes, memory, calendar, clipboard, files

@rule(rf"(?:note|likh)\s*(?:{KAR}|{W('lo|le|lena|lijiye|likho|likh do|likh lo')})\s*(?:ki|:|-)?\s*(.+)$|(?:ek\s+)?note\s+(?:{W('likho|likh do|likh lo|likh dena|banao|bana do|bana lo')})\s*(?:ki|:|-)?\s*(.+)$")
def _note_a(m):
    x = next((g for g in m.groups() if g), "").strip()
    return f"take a note {x}" if x else None


@rule(rf"(.+?)\s+(?:{GEN}\s+)?note\s*(?:{W('kar lo|kar do|kar le|karlo|karo|kar|likh lo|likh do|likh le|likho|bana lo|bana do|le lo|lo')}){ZARA}")
def _note_b(m):
    x = m.group(1).strip()
    if re.fullmatch(r"(?:ek|ye|yeh|isko|ise|iska)", x, re.I) or len(x.split()) > 40:
        return None
    return f"take a note {x}"


@rule(rf"{W('yaad rakho|yaad rakhna|yaad rakh lo|yaad rakh|yaad kar lo|yaad kar')}\s*(?:ki|:|-)?\s+(.+)$|(.+?)\s+{W('yaad rakho|yaad rakhna|yaad rakh lo|yaad rakh')}{ZARA}$")
def _remember(m):
    x = re.sub(r"^(?:ki|ke|ye|yeh)\s+", "", (m.group(1) or m.group(2) or "").strip(), flags=re.I)
    if not x or re.fullmatch(r"(?:ye|yeh|isko|ise|iska|sab|ye baat|yeh baat)", x, re.I):
        return None
    return f"remember that {x}"


@rule(rf"{W('bhool jao|bhul jao|bhool ja|bhoolo|bhulo|forget karo|forget kar do|forget kar')}\s+(?:ki\s+)?(.+)$|(.+?)\s+{W('bhool jao|bhul jao|bhool ja|bhoolo|bhulo|forget karo|forget kar do|forget kar')}{ZARA}$")
def _forget(m):
    x = (m.group(1) or m.group(2) or "").strip()
    return f"forget {x}" if x else None


@rule(rf"(?:notes?)\s*(?:{W('dikhao|dikha do|dikhaiye|padho|padh do|sunao|suna do|kholo|khol do|batao|bata do')}){ZARA}|notes?\s+(?:kya hain|kya hai)")
def _notes(m):
    return "show my notes"


@rule(rf"(?:main|mai|mein)\s+(.+?)\s+(?:mein|me|main|men)\s+(?:rehta|rahta|rehti|rahti)\s+(?:hoon|hun|hu|hoo){ZARA}|(?:shehar|sheher|city|ghar)\s+(.+?)\s+hai{ZARA}")
def _home(m):
    x = (m.group(1) or m.group(2) or "").strip()
    return f"i live in {CITIES.get(x.lower(), x)}" if x and len(x.split()) <= 3 else None


@rule(rf"clipboard\s+(?:mein|me|main|men)\s+(?:kya\s+)?(?:hai|h|likha hai|copy hai){ZARA}|(?:maine|main)\s+(?:abhi\s+)?(?:kya|kya kuch)\s+copy\s+(?:kiya|kia)(?:\s+(?:tha|hai))?{ZARA}|clipboard\s+(?:dikhao|padho|batao|dikha do)")
def _clip(m):
    return "what's in my clipboard"


@rule(rf"(?:last|aakhri|akhri|latest|sabse naya)\s+(?:download|downloaded file)\s*(?:{W('kholo|khol do|open karo|open kar do|dikhao')}){ZARA}")
def _lastdl(m):
    return "open my last download"


_CAL_DAY = r"(?:aa?j|kal|today|tomorrow|(?:is\s+)?hafte|(?:is\s+)?week)"


def _calday(s: str) -> str:
    s = s.lower()
    if s.startswith("kal") or s == "tomorrow":
        return "tomorrow"
    return "this week" if ("hafte" in s or "week" in s) else "today"


@rule(rf"(?:({_CAL_DAY})\s+)?(?:(?:ka|ki|ke)\s+)?(?:(?:meri|mera|mere)\s+)?(?:calendar|schedule|agenda|meetings?|appointments?|events?|plans?|kaam)\s*(?:(?:{W('mein|me|main|men')})\s+)?(?:(?:{W('kya|kaun se|kaunse|konse')})\s+)?(?:({_CAL_DAY})\s+)?(?:{W('hai|hain|h|hain kya|hai kya|dikhao|dikha do|batao|bata do|bataiye|sunao|suna do|padho')})?{ZARA}")
def _agenda(m):
    return f"what's on my calendar {_calday(m.group(1) or m.group(2) or 'today')}"


@rule(rf"(?:agli|agla|next)\s+(?:meeting|event|appointment|call)\s+(?:kab|kitne baje|kis time|kya)\s*(?:hai|h|hain)?{ZARA}|(?:agli|next)\s+(?:meeting|event|appointment|call)\s*(?:{W('batao|bata do|bataiye|dikhao')}){ZARA}")
def _nextmeet(m):
    return "when's my next meeting"


# --- search

@rule(rf"(google|youtube|yt)\s+{PE}\s+(.+?)\s*(?:ke baare mein|ke bare mein|ke bare me|ke baare me|ko)?\s*{W('search karo|search kar do|search kar|search|dhundo|dhoondo|dhundh|khojo|dhundna|find karo|find kar do')}{ZARA}")
def _search_on(m):
    q = m.group(2).strip()
    return f"google {q}" if m.group(1).lower() == "google" else f"search youtube for {q}"


@rule(rf"(.+?)\s+(?:ko\s+)?(?:(youtube|yt)\s+{PE}\s+)?{W('search karo|search kar do|search kar|search|dhundo|dhoondo|dhundh|khojo|dhundna|google karo|google kar do|google kar|google|find karo|find kar do|find kar|dhundh do')}{HAI}{ZARA}")
def _search(m):
    q = re.sub(rf"\s+(?:ke baare mein|ke bare mein|ke bare me|ke baare me|ke baare|ke bare|ke liye|ko|ka|ki|ke)\s*$", "", m.group(1).strip(), flags=re.I)
    q = re.sub(rf"^(?:google|internet|net|web)\s+{PE}\s+", "", q, flags=re.I)
    if not q or len(q.split()) > 10 or re.search(r"\b(?:kya|kaun|kab|kaise|kyun|nahi|mat)\b", q, re.I):
        return None
    if re.match(r"^(?:file|document|pdf)\b", q, re.I):
        return None
    return f"search youtube for {q}" if m.group(2) else f"google {q}"


# --- play something by name (late: "X chalao" is the catch-all for music)

def _clean_query(q: str) -> str:
    q = q.strip().strip(".")
    q = re.sub(rf"\s+(?:{GEN})?\s*{_MEDIA_NOUN}\s*$", "", q, flags=re.I)
    q = re.sub(rf"^{W('wo|woh|wahi|vo')}\s+", "", q, flags=re.I)
    q = re.sub(rf"\s+{W('wala|wali|wale')}\s*$", "", q, flags=re.I)
    q = re.sub(rf"\s+(?:{GEN})\s*$", "", q, flags=re.I)
    return q.strip()


_GENERIC_Q = re.compile(r"^(?:ye|yeh|is|isko|ise|isse|wo|woh|wahi|koi|kuch|kuchh|koi si|ek|(?:ek\s+)?(?:gaana|gana|song|music|gaane|gane|track|video|sangeet))$", re.I)
_NOT_MEDIA = re.compile(r"\b(?:timer|alarm|volume|awaz|brightness|wifi|bluetooth|mic|screen|settings|weather|mausam|tab|window|notes?|night|light|dnd|disturb|lock|sleep|screenshot|calendar|schedule)\b", re.I)


@rule(rf"(?:(youtube|spotify|yt|you tube)\s+{PE}\s+)?(.+?)\s*(?:ko\s+)?(?:(youtube|spotify|yt|you tube)\s+{PE}\s+)?{_PLAYV}{HAI}{ZARA}")
def _play_x(m):
    plat = (m.group(1) or m.group(3) or "").lower().replace(" ", "")
    plat = "youtube" if plat == "yt" else plat
    q = _clean_query(m.group(2))
    if not q or _GENERIC_Q.match(q):
        return "play" + (f" {plat}" if plat else "")
    if re.search(r"\b(?:sab|sabhi|saare|saari|poora|pura|sare)\b", q, re.I):
        return None
    if q.lower() in APPS:  # "YouTube chalao" opens the app
        return f"open {_app(q)}"
    if re.search(r"\b(?:kya|kaun|kab|kaise|kyun|kyu|kitna|kitne|kitni|nahi|mat|hai|hain)\b", q, re.I) or len(q.split()) > 8:
        return None
    if _NOT_MEDIA.search(q):
        return None
    return f"play {q} on {plat}" if plat else f"play {q}"


# --- opening and closing things

_OPENV = W("kholo|kholiye|khol do|khol de|khol dena|khol dijiye|kholdo|kholna|khol lo|khol le|khol|open karo|open kar do|"
           "open kar|open kariye|launch karo|launch kar do|launch kar|launch|khulwao|khulao")
_STARTV = W("chalu karo|chalu kar do|chalu kar|start karo|start kar do|start kar|shuru karo|shuru kar do|shuru kar|on karo|on kar do")


@rule(rf"(.+?)\s+(?:ko\s+)?{_OPENV}{HAI}{ZARA}")
def _open(m):
    x = _app(m.group(1)).strip()
    if not x or len(x.split()) > 4 or re.search(r"\b(?:aur|phir|fir|then|and|kya|kaun|kab|kaise|kyun|nahi|mat)\b", x, re.I):
        return None
    if re.search(rf"\b{W('gaana|gana|song|music|video|podcast|volume|awaz|screen|screenshot')}\b", x, re.I):
        return None
    if re.fullmatch(r"(?:ye|yeh|wo|woh)", x, re.I):
        return None
    x = re.sub(r"^(?:app|application)\s+", "", x, flags=re.I)
    x = re.sub(r"\s+(?:app|application|wala|wali)$", "", x, flags=re.I)
    return "open settings" if re.fullmatch(r"settings?", x, re.I) else f"open {x}"


@rule(rf"(.+?)\s+(?:ko\s+)?{_STARTV}{ZARA}")
def _start(m):
    x = _app(m.group(1)).strip()
    return f"open {x}" if x.lower() in APPS else None


@rule(rf"(.+?)\s+{W('pe|par|per')}\s+{W('jao|chalo|ja|jaiye|le chalo|le jao')}{ZARA}")
def _goto(m):
    x = _app(m.group(1)).strip()
    if x.lower() in APPS or re.fullmatch(r"(?:[\w-]+\.)+(?:com|net|org|io|dev|in|co)", x, re.I):
        return f"open {x}"
    return None


@rule(rf"(.+?)\s+(?:ko\s+)?{W('band|close|bandh')}\s*(?:{KAR}){ZARA}|{W('band')}\s+{KAR}\s+(.+)")
def _close(m):
    x = _app(m.group(1) or m.group(2) or "").strip()
    if not x or len(x.split()) > 3 or re.search(r"\b(?:aur|phir|fir|kya|kaun|nahi|mat)\b", x, re.I):
        return None
    if re.fullmatch(rf"{W('ye|yeh|wo|woh|isko|ise|sab|sabko|is|iss')}", x, re.I):
        return None
    if re.search(rf"\b{W('gaana|gana|song|music|video|podcast|volume|awaz|screen|tab|window|timer|alarm|reminder|wifi|bluetooth|mic|dnd|screenshot|computer|pc|laptop|night|notification|notifications|disturb|sound|light|brightness')}\b", x, re.I):
        return None
    return f"close {x}"


# ---------------------------------------------------------------- driver

_SPLIT = re.compile(rf"\s+{W('aur phir|aur fir|uske baad|uske bad|phir|fir|then|aur')}\s+", re.I)


def _apply(t: str) -> str | None:
    for rx, fn in RULES:
        try:
            if rx is None:
                out = fn(t)
            else:
                m = rx.fullmatch(t)
                out = fn(m) if m else None
        except (ValueError, KeyError, IndexError, StopIteration):
            out = None
        if out:
            return out
    return None


def normalize(text: str) -> Translated | None:
    """The English command for a Hindi/Hinglish one, or None when this is not (a known) Hinglish command."""
    if not text or isinstance(text, Translated) or len(text) > 240 or not looks_hinglish(text):
        return None
    t = _clean(text)
    if not t:
        return None
    out = _apply(t)
    if out:
        return Translated(out)
    parts = [p for p in _SPLIT.split(t) if p.strip()]
    if 1 < len(parts) <= 4:
        got = [_apply(_clean(p)) for p in parts]
        if all(got):
            return Translated(" and then ".join(got))
    return None


# ---------------------------------------------------------------- Devanagari English loanwords (no verb needed)

# Spoken English written in Devanagari ("वॉल्यूम 30", "पॉज", "ओपन यूट्यूब"): the Latin spelling the transliteration
# gives -> the English word.
_EN_LOAN = {
    "poj": "pause", "pauj": "pause", "paaj": "pause", "paus": "pause", "poz": "pause", "pos": "pause", "ple": "play",
    "opan": "open", "opn": "open", "kloj": "close", "klos": "close", "klauj": "close", "klouj": "close",
    "ap": "up", "daun": "down", "daoon": "down", "klik": "click", "baik": "back", "baak": "back", "bak": "back",
    "rijyum": "resume", "rizyum": "resume", "rezyum": "resume", "stap": "stop", "nekst": "next", "priviyas": "previous",
    "privyas": "previous", "phul": "full", "skrin": "screen", "nyu": "new", "myut": "mute", "anmyut": "unmute",
    "tarminal": "terminal", "tyab": "tab", "taib": "tab", "mel": "mail",
    "jimel": "gmail", "phiphti": "fifty", "phifti": "fifty", "tensh": "ten", "sikstee": "sixty", "forti": "forty",
    "tarti": "thirty", "thartee": "thirty", "twenti": "twenty", "hundrad": "hundred", "maiks": "max", "maks": "max",
    "vidiyo": "video", "yutyub": "youtube", "yutub": "youtube", "krom": "chrome", "gugal": "google",
    "skrol": "scroll", "skraul": "scroll", "sarch": "search", "volyum": "volume", "volum": "volume",
    "vaulyum": "volume", "volyam": "volume",
}
# the only English words a Devanagari line may consist of for deva_english to answer: command words and level words
_EN_OK = frozenset("""pause play open close up down click back resume stop next previous full screen new mute unmute
    terminal tab mail zoho gmail volume scroll search video youtube chrome google sound music song fullscreen
    skip forward rewind minimize maximize window the please ten twenty thirty forty fifty sixty seventy
    eighty ninety hundred max one two three four five six seven eight nine""".split())


def deva_english(text: str) -> "Translated | None":
    """English command for a Devanagari line made only of English loanwords and digits ("वॉल्यूम 30" -> "volume 30",
    "ओपन यूट्यूब" -> "open youtube"), or None. Unlike normalize it needs no Hindi verb. Pure, no I/O."""
    if not text or isinstance(text, Translated) or len(text) > 120 or not DEVA.search(text):
        return None
    text = unicodedata.normalize("NFC", text).translate(_DIGITS)
    text = re.sub(r"[\"“”‘’!?।|,;.]+", " ", text)

    def one(m: re.Match) -> str:
        dele, keep = _word_to_latin(m.group(0)), _word_to_latin(m.group(0), False)
        return _EN_LOAN.get(dele) or _EN_LOAN.get(keep) or _LOAN.get(dele) or _LOAN.get(keep) or dele

    out = re.sub(r"[ऀ-ॿ]+", one, text)
    words = out.split()
    if not words or not all(w.isdigit() or w in _EN_OK for w in words):
        return None
    if all(w.isdigit() or w in ("the", "please") for w in words):
        return None
    return Translated(" ".join(words))
