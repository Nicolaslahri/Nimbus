"""Hinglish transcription mode on top of the local faster-whisper call (video.py's worker, reused untouched).

Why: "hinglish" used to be plain whisper auto-detect, so Hindi came out in Devanagari and English words got mangled.
This mode asks whisper for Hindi (language="hi") with a Roman-script Hinglish initial prompt plus the user's own
vocabulary (brand and product names from ~/.nimbus/captions.json), then post-processes the words:

  1. Devanagari that leaked through becomes Roman (pure Python table, no network): common words come from a
     lexicon ("है" -> "hai", "प्रोडक्ट" -> "product"), everything else is transliterated letter by letter with
     schwa deletion ("खरीदना" -> "kharidna");
  2. English words whisper already wrote in Latin stay as they are;
  3. vocabulary words get their exact spelling (case and small misspellings);
  4. prices and numbers are normalised ("499 rupees", "Rs.499", "₹ 499" -> "₹499"; Devanagari digits -> 0-9).

Modes: "en" | "hi" | "hinglish" ("" = plain auto-detect, the old behaviour). Script: "roman" (default) or "devanagari".
Per-clip override: clip["language"], or "clip_languages" in the config (media path or file name -> mode).

Config (~/.nimbus/captions.json, or $NIMBUS_CAPTIONS_CONFIG):
  {"script": "roman", "vocabulary": ["Shopify", "NickFlix"], "price_style": "symbol" | "words",
   "clip_languages": {"interview.mp4": "en"}}

Transcription runs video._transcribe_worker in a child process through a tiny bootstrap that only adds
initial_prompt to faster-whisper's transcribe call; model loading, GPU/CPU fallback and progress are video.py's.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import sys
import tempfile
import unicodedata

MODES = {"": "", "auto": "", "en": "en", "english": "en", "hi": "hi", "hindi": "hi",
         "hinglish": "hinglish", "mixed": "hinglish", "hindi-english": "hinglish"}
SCRIPTS = {"roman": "roman", "latin": "roman", "english": "roman", "hinglish": "roman", "devanagari": "devanagari",
           "hindi": "devanagari", "nagari": "devanagari"}

BASE_PROMPT = ("Haan toh aaj hum dekhenge ki yeh product kaise use karna hai, bilkul simple hai. Pehle aap order "
               "place karo, phir link par click karo, aur payment kar do. Price sirf 499 rupees hai, kya baat hai!")
BASE_PROMPT_DEVANAGARI = ("हाँ तो आज हम देखेंगे कि यह product कैसे use करना है, बिल्कुल simple है। पहले आप order "
                          "place करो, फिर link पर click करो, और payment कर दो। Price सिर्फ़ 499 रुपये है।")
PROMPT_CHARS = 700          # whisper keeps about 224 tokens of the prompt; the vocabulary goes last so it survives trimming


# ================================================================ config

def config_path() -> str:
    return os.environ.get("NIMBUS_CAPTIONS_CONFIG") or os.path.join(os.path.expanduser("~"), ".nimbus", "captions.json")


def load_config(path: str | None = None) -> dict:
    """The caption settings; missing or broken file means defaults (never an error: captions must still work)."""
    p = path or config_path()
    try:
        with open(p, encoding="utf-8-sig") as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    vocab = data.get("vocabulary") or data.get("vocab") or data.get("brands") or []
    if isinstance(vocab, str):
        vocab = re.split(r"[,;\n]", vocab)
    brands = data.get("brands") if "vocabulary" in data else []
    products = data.get("products") or []
    words = [str(x).strip() for x in list(vocab) + list(brands or []) + list(products) if str(x).strip()]
    seen, uniq = set(), []
    for w in words:
        if w.lower() not in seen:
            seen.add(w.lower())
            uniq.append(w)
    return {"script": SCRIPTS.get(str(data.get("script", "roman")).strip().lower(), "roman"),
            "vocabulary": uniq,
            "price_style": "words" if str(data.get("price_style", "")).lower() == "words" else "symbol",
            "clip_languages": {str(k): str(v) for k, v in (data.get("clip_languages") or {}).items()}}


def save_config(cfg: dict, path: str | None = None) -> str:
    p = path or config_path()
    os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
    keep = {}
    try:
        with open(p, encoding="utf-8-sig") as f:
            keep = json.load(f)
    except (OSError, ValueError):
        pass
    keep.update(cfg)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(keep, f, ensure_ascii=False, indent=2)
    os.replace(tmp, p)
    return p


def mode_of(v) -> str:
    """'English' / 'hi' / 'hinglish' / '' -> en | hi | hinglish | ''. Raises ValueError for anything else."""
    key = str(v or "").strip().lower()
    if key not in MODES:
        raise ValueError(f"language {v!r} is not one of en, hi, hinglish or auto")
    return MODES[key]


def script_of(v, cfg: dict | None = None) -> str:
    key = str(v or "").strip().lower()
    if not key:
        return (cfg or load_config())["script"]
    if key not in SCRIPTS:
        raise ValueError(f"script {v!r} is not roman or devanagari")
    return SCRIPTS[key]


def clip_mode(clip: dict, default: str, cfg: dict | None = None) -> str:
    """The language mode for one clip: its own override, else the config's per-file override, else the request's."""
    own = clip.get("language") or clip.get("lang")
    if own:
        try:
            return mode_of(own)
        except ValueError:
            pass
    table = (cfg or load_config())["clip_languages"]
    path = str(clip.get("mediaPath") or "")
    for key in (path, os.path.basename(path.replace("\\", "/"))):
        if key and key in table:
            try:
                return mode_of(table[key])
            except ValueError:
                pass
    return default


# ================================================================ whisper options

def build_prompt(vocabulary=None, script: str = "roman", base: str | None = None, limit: int = PROMPT_CHARS) -> str:
    """The initial_prompt: Hinglish sample text first, then the user's vocabulary. Whisper reads the end of the prompt
    most, so when it must be cut the sample loses words, never the brand names."""
    sample = base if base is not None else (BASE_PROMPT_DEVANAGARI if script == "devanagari" else BASE_PROMPT)
    vocab = [v for v in (vocabulary or []) if v]
    tail = (" " + ", ".join(vocab) + ".") if vocab else ""
    if len(tail) > limit:                       # too much vocabulary: keep whole names from the start
        keep, used = [], 0
        for v in vocab:
            if used + len(v) + 2 > limit - 2:
                break
            keep.append(v)
            used += len(v) + 2
        tail = (" " + ", ".join(keep) + ".") if keep else ""
    room = max(0, limit - len(tail))
    head = sample if len(sample) <= room else sample[len(sample) - room:].split(" ", 1)[-1] if room else ""
    return (head + tail).strip()


def whisper_options(mode: str, script: str = "roman", vocabulary=None) -> dict:
    """{language, initial_prompt} for faster-whisper. mode '' (auto) gives no language and no prompt."""
    mode = mode_of(mode)
    vocab = list(vocabulary or [])
    if mode in ("hinglish", "hi"):
        return {"language": "hi", "initial_prompt": build_prompt(vocab, script)}
    if mode == "en":
        return {"language": "en", "initial_prompt": ("Vocabulary: " + ", ".join(vocab) + ".") if vocab else ""}
    return {"language": "", "initial_prompt": ""}


def uses_custom(mode: str, vocabulary=None) -> bool:
    """True when the plain video.transcribe call is not enough (Hindi/Hinglish, or English with vocabulary)."""
    mode = mode_of(mode)
    return mode in ("hi", "hinglish") or (mode == "en" and bool(vocabulary))


# ================================================================ transliteration (Devanagari -> Roman)

DEV = re.compile(r"[ऀ-ॿ]+")

_CONS = {
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "ng", "च": "ch", "छ": "chh", "ज": "j", "झ": "jh", "ञ": "ny",
    "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n", "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n",
    "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m", "य": "y", "र": "r", "ल": "l", "व": "v", "श": "sh",
    "ष": "sh", "स": "s", "ह": "h", "ळ": "l",
}
_NUKTA_ROMAN = {"क": "q", "ख": "kh", "ग": "g", "ज": "z", "ड": "r", "ढ": "rh", "फ": "f", "य": "y"}
# vowel signs: (medial, word-final)
_MATRA = {"ा": ("aa", "a"), "ि": ("i", "i"), "ी": ("ee", "i"), "ु": ("u", "u"), "ू": ("oo", "u"), "ृ": ("ri", "ri"),
          "े": ("e", "e"), "ै": ("ai", "ai"), "ो": ("o", "o"), "ौ": ("au", "au"), "ॅ": ("e", "e"), "ॉ": ("o", "o"),
          "ॆ": ("e", "e"), "ॊ": ("o", "o")}
_INDEP = {"अ": "a", "आ": "aa", "इ": "i", "ई": "ee", "उ": "u", "ऊ": "oo", "ऋ": "ri", "ए": "e", "ऐ": "ai", "ओ": "o",
          "औ": "au", "ऑ": "o", "ऍ": "e", "ऎ": "e", "ऒ": "o"}
_DIGITS = {ord(d): str(i) for i, d in enumerate("०१२३४५६७८९")}
_HALANT, _NUKTA_C, _ANUSVARA, _CHANDRA, _VISARGA = "्", "़", "ं", "ँ", "ः"
_PUNCT = {"।": ".", "॥": ".", "॰": ".", "ऽ": ""}
_LABIAL = set("पफबभम")

# Whole words whose natural Hinglish spelling differs from the letter-by-letter result (function words, loanwords).
LEXICON = {
    "है": "hai", "हैं": "hain", "था": "tha", "थी": "thi", "थे": "the", "हूँ": "hoon", "हूं": "hoon", "हो": "ho",
    "होगा": "hoga", "होगी": "hogi", "होते": "hote", "होता": "hota", "होती": "hoti", "नहीं": "nahi", "नही": "nahi",
    "क्या": "kya", "कैसे": "kaise", "कैसा": "kaisa", "कब": "kab", "कहाँ": "kahan", "कहां": "kahan", "क्यों": "kyun",
    "क्योंकि": "kyunki", "कौन": "kaun", "कितना": "kitna", "कितने": "kitne", "कितनी": "kitni",
    "यह": "yeh", "ये": "yeh", "वह": "woh", "वो": "woh", "यहाँ": "yahan", "यहां": "yahan", "वहाँ": "wahan", "वहां": "wahan",
    "तो": "toh", "भी": "bhi", "ही": "hi", "और": "aur", "या": "ya", "कि": "ki", "की": "ki", "का": "ka", "के": "ke",
    "को": "ko", "से": "se", "में": "mein", "मे": "mein", "पर": "par", "पे": "pe", "लिए": "liye", "लिये": "liye",
    "साथ": "saath", "बाद": "baad", "पहले": "pehle", "फिर": "phir", "अब": "ab", "जब": "jab", "तब": "tab", "अगर": "agar",
    "लेकिन": "lekin", "मगर": "magar", "बस": "bas", "सिर्फ": "sirf", "सिर्फ़": "sirf", "बहुत": "bahut", "थोड़ा": "thoda",
    "थोड़ी": "thodi", "ज़्यादा": "zyada", "ज्यादा": "zyada", "कम": "kam", "सब": "sab", "सबसे": "sabse", "कुछ": "kuch",
    "हम": "hum", "हमें": "humein", "हमारा": "humara", "हमारी": "humari", "आप": "aap", "आपको": "aapko", "आपका": "aapka",
    "आपकी": "aapki", "तुम": "tum", "मैं": "main", "मै": "main", "मुझे": "mujhe", "मेरा": "mera", "मेरी": "meri",
    "मेरे": "mere", "तुम्हें": "tumhein", "उसे": "use", "इसे": "ise", "इस": "is", "उस": "us", "इसका": "iska",
    "इसकी": "iski", "इसमें": "ismein", "उसमें": "usmein", "अपना": "apna", "अपनी": "apni", "अपने": "apne",
    "आज": "aaj", "कल": "kal", "अभी": "abhi", "हाँ": "haan", "हां": "haan", "ठीक": "theek", "अच्छा": "accha",
    "अच्छी": "acchi", "अच्छे": "acche", "बिल्कुल": "bilkul", "बिलकुल": "bilkul", "ज़रूर": "zaroor", "जरूर": "zaroor",
    "देखेंगे": "dekhenge", "देखो": "dekho", "देखिए": "dekhiye", "देखें": "dekhein", "करना": "karna", "करो": "karo",
    "करें": "karein", "करेंगे": "karenge", "कर": "kar", "करके": "karke", "किया": "kiya", "की": "ki", "करते": "karte",
    "इस्तेमाल": "istemaal", "बताता": "batata", "बताऊंगा": "bataunga", "बताऊँगा": "bataunga", "चलिए": "chaliye",
    "चलो": "chalo", "समझ": "samajh", "समझो": "samjho", "सुनो": "suno", "रुपये": "rupaye", "रुपए": "rupaye",
    "रुपया": "rupaya", "रु": "rs", "रू": "rs", "लाख": "lakh", "करोड़": "crore", "हज़ार": "hazaar", "हजार": "hazaar",
    "सौ": "sau", "एक": "ek", "दो": "do", "तीन": "teen", "चार": "chaar", "पाँच": "paanch", "पांच": "paanch",
    "वाला": "wala", "वाली": "wali", "वाले": "wale", "दोस्तों": "doston", "दोस्त": "dost", "भाई": "bhai", "यार": "yaar",
    "नमस्ते": "namaste", "धन्यवाद": "dhanyavaad", "शुक्रिया": "shukriya", "वीडियो": "video",
    # English words that whisper writes in Devanagari
    "प्रोडक्ट": "product", "प्रोडक्ट्स": "products", "सिंपल": "simple", "सिम्पल": "simple", "ऑर्डर": "order",
    "ऑफर": "offer", "ऑफ़र": "offer", "डिस्काउंट": "discount", "फ्री": "free", "फ़्री": "free", "लिंक": "link",
    "क्लिक": "click", "पेमेंट": "payment", "प्राइस": "price", "प्राईस": "price", "ऑनलाइन": "online", "ऑफलाइन": "offline",
    "यूज़": "use", "यूज": "use", "यूट्यूब": "YouTube", "इंस्टाग्राम": "Instagram", "फेसबुक": "Facebook",
    "व्हाट्सएप": "WhatsApp", "वाट्सएप": "WhatsApp", "वॉट्सऐप": "WhatsApp", "गूगल": "Google", "शॉपिफाई": "Shopify",
    "स्टोर": "store", "वेबसाइट": "website", "ऐप": "app", "एप": "app", "ऐप्लिकेशन": "application", "चैनल": "channel",
    "सब्सक्राइब": "subscribe", "लाइक": "like", "शेयर": "share", "कमेंट": "comment", "रिव्यू": "review",
    "क्वालिटी": "quality", "टाइम": "time", "प्लीज़": "please", "प्लीज": "please", "सॉरी": "sorry", "थैंक्स": "thanks",
    "थैंक्यू": "thank you", "ओके": "okay", "ओके।": "okay", "हेलो": "hello", "हैलो": "hello", "बाय": "bye",
    "मोबाइल": "mobile", "फोन": "phone", "फ़ोन": "phone", "कंप्यूटर": "computer", "लैपटॉप": "laptop", "सेटिंग": "setting",
    "सेटिंग्स": "settings", "फीचर": "feature", "फ़ीचर": "feature", "फीचर्स": "features", "मैसेज": "message",
    "कस्टमर": "customer", "सर्विस": "service", "डिलीवरी": "delivery", "शिपिंग": "shipping", "कार्ट": "cart",
    "बैटरी": "battery", "कैमरा": "camera", "डिज़ाइन": "design", "डिजाइन": "design", "स्टाइल": "style",
}

LEXICON = {unicodedata.normalize("NFC", k): v for k, v in LEXICON.items()}


def _letters(word: str) -> str:
    """One Devanagari word (no lexicon) -> Roman. Syllables, then schwa deletion (Hindi drops the inherent 'a' at the
    end of words and between a vowel-bearing syllable and a following vowel: "karna", "kamal", "samajh")."""
    word = unicodedata.normalize("NFC", word).translate(_DIGITS).replace("ज्ञ", "ग्य")
    syl: list[list] = []          # [onset, vowel (None = inherent 'a', "" = no vowel, else a sign or Roman vowel), coda]
    pend = ""                      # consonants closed by a halant, waiting for the next syllable
    i, n = 0, len(word)
    while i < n:
        ch = word[i]
        i += 1
        if ch in _CONS:
            roman = _CONS[ch]
            if i < n and word[i] == _NUKTA_C:
                roman = _NUKTA_ROMAN.get(ch, roman)
                i += 1
            if i < n and word[i] == _HALANT:
                pend += roman
                i += 1
            else:
                syl.append([pend + roman, None, ""])
                pend = ""
        elif ch in _MATRA and syl and syl[-1][1] is None and not pend:
            syl[-1][1] = ch
        elif ch in _INDEP:
            syl.append([pend, _INDEP[ch], ""])
            pend = ""
        elif ch in (_ANUSVARA, _CHANDRA):
            if syl:
                syl[-1][2] += "m" if (i < n and word[i] in _LABIAL) else "n"
        elif ch == _VISARGA:
            if syl:
                syl[-1][2] += "h"
        elif ch in _PUNCT:
            syl.append([_PUNCT[ch], "", ""])
        elif ch in (_NUKTA_C, _HALANT):
            pass
        else:
            syl.append([ch, "", ""])
    if pend:
        if syl:
            syl[-1][2] += pend
        else:
            syl.append([pend, "", ""])
    last = len(syl) - 1
    for k in range(last, -1, -1):          # schwa deletion, right to left
        if syl[k][1] is not None:
            continue
        if k == last and last > 0:
            syl[k][1] = ""
        elif 0 < k < last and syl[k - 1][1] != "" and syl[k + 1][1] != "":
            syl[k][1] = ""
    out = []
    for k, (onset, v, coda) in enumerate(syl):
        if v is None:
            vow = "a"
        elif v in _MATRA:
            vow = _MATRA[v][1] if (k == last and not coda) else _MATRA[v][0]
        else:
            vow = v
        out.append(onset + vow + coda)
    return "".join(out)


def to_roman(text: str) -> str:
    """Every Devanagari run in text becomes Roman; Latin letters, digits and punctuation pass through."""
    def run(m):
        w = unicodedata.normalize("NFC", m.group(0))
        if w in LEXICON:
            return LEXICON[w]
        return _letters(w)
    return DEV.sub(run, text)


def has_devanagari(text: str) -> bool:
    return bool(DEV.search(text or ""))


# ================================================================ numbers and prices

_NUM = r"\d[\d,]*(?:\.\d+)?"
_RUPEE_WORDS = {"rupees", "rupee", "rupaye", "rupaya", "rupiye", "rupay", "rs", "rs.", "inr", "rupees."}
_CURRENCY_BEFORE = {"rs", "rs.", "₹", "inr", "rupees", "rupaye"}
_TRAIL = re.compile(r"([^\w₹]*)$")


def _split_trail(w: str) -> tuple[str, str]:
    m = _TRAIL.search(w)
    return w[:m.start()], m.group(1)


def _price(amount: str, style: str) -> str:
    return f"₹{amount}" if style == "symbol" else f"{amount} rupees"


def normalize_numbers(words: list[dict], style: str = "symbol") -> list[dict]:
    """Prices in one consistent form. '499 rupees', 'Rs.499', 'Rs 499', '₹ 499', '499/-', '499 रुपये' -> '₹499'
    (style 'words': '499 rupees'). Merged words span both originals' time. Other numbers are left as spoken."""
    out: list[dict] = []
    i, n = 0, len(words)
    while i < n:
        w = dict(words[i])
        text = w["w"]
        core, trail = _split_trail(text)
        m = re.fullmatch(rf"(?i)(?:rs\.?|inr|₹)\s*({_NUM})", core)
        m2 = re.fullmatch(rf"({_NUM})(?:/-|/=)", text)
        if m2:
            out.append({"w": _price(m2.group(1), style), "s": w["s"], "e": w["e"]})
            i += 1
            continue
        m3 = re.fullmatch(rf"(?i)({_NUM})(?:rs\.?|inr|₹)", core)
        if m or m3:
            amount = (m or m3).group(1)
            out.append({"w": _price(amount, style) + trail, "s": w["s"], "e": w["e"]})
            i += 1
            continue
        low = core.lower()
        if low in _CURRENCY_BEFORE and i + 1 < n and re.fullmatch(_NUM, _split_trail(words[i + 1]["w"])[0]):
            amount, trail2 = _split_trail(words[i + 1]["w"])
            out.append({"w": _price(amount, style) + trail2, "s": w["s"], "e": words[i + 1]["e"]})
            i += 2
            continue
        if re.fullmatch(_NUM, core) and i + 1 < n:
            nxt_core, nxt_trail = _split_trail(words[i + 1]["w"])
            if nxt_core.lower() in _RUPEE_WORDS or nxt_core.lower().rstrip(".") in _RUPEE_WORDS or nxt_core == "₹":
                out.append({"w": _price(core, style) + nxt_trail, "s": w["s"], "e": words[i + 1]["e"]})
                i += 2
                continue
        if style == "words" and re.fullmatch(rf"₹({_NUM})", core):
            out.append({"w": _price(core[1:], "words") + trail, "s": w["s"], "e": w["e"]})
            i += 1
            continue
        out.append(w)
        i += 1
    return out


# ================================================================ vocabulary

def _key(w: str) -> str:
    return re.sub(r"[^\w]+", "", w.lower())


def apply_vocabulary(words: list[dict], vocabulary) -> list[dict]:
    """Brand and product names get the user's exact spelling: case ('shopify' -> 'Shopify') and one-or-two-letter
    misspellings ('Shopyfy'). Names of several words are matched across neighbouring words."""
    vocab = [v.strip() for v in (vocabulary or []) if v and v.strip()]
    if not vocab:
        return words
    single = {_key(v): v for v in vocab if " " not in v and _key(v)}
    multi = [(v.split(), v) for v in vocab if " " in v]
    out = [dict(w) for w in words]
    for pieces, _ in multi:
        k = len(pieces)
        for i in range(len(out) - k + 1):
            if all(_key(out[i + j]["w"]) == _key(pieces[j]) for j in range(k)):
                for j in range(k):
                    core, trail = _split_trail(out[i + j]["w"])
                    out[i + j]["w"] = pieces[j] + (trail if j == k - 1 else "")
    for w in out:
        core, trail = _split_trail(w["w"])
        lead = re.match(r"^[^\w]*", core).group(0)
        core = core[len(lead):]
        k = _key(core)
        if not k:
            continue
        if k in single:
            w["w"] = lead + single[k] + trail
            continue
        if len(k) >= 5:
            best = [c for c in difflib.get_close_matches(k, list(single), n=1, cutoff=0.84)
                    if c[0] == k[0] and abs(len(c) - len(k)) <= 2]
            if best:
                w["w"] = lead + single[best[0]] + trail
    return out


# ================================================================ the post-pass

def postprocess(words: list[dict], script: str = "roman", vocabulary=None, price_style: str = "symbol") -> list[dict]:
    """Raw whisper words -> caption words for the chosen script. Pure Python, no network."""
    out = []
    for x in words or []:
        t = str(x.get("w", "")).strip()
        if not t:
            continue
        if script == "roman" and has_devanagari(t):
            t = to_roman(t).strip()
        else:
            t = t.translate(_DIGITS)
        if t:
            out.append({"w": t, "s": float(x["s"]), "e": float(x["e"])})
    out = _split_phrases(normalize_numbers(out, price_style))
    return apply_vocabulary(out, vocabulary)


def _split_phrases(words: list[dict]) -> list[dict]:
    """A caption word is one word: a lexicon entry like "thank you" or a price like "499 rupees" is split in two,
    each part with its share of the time."""
    out = []
    for w in words:
        parts = w["w"].split(" ")
        if len(parts) == 1:
            out.append(w)
            continue
        span = (w["e"] - w["s"]) / len(parts)
        for i, p in enumerate(parts):
            out.append({"w": p, "s": round(w["s"] + i * span, 3), "e": round(w["s"] + (i + 1) * span, 3)})
    return out


# ================================================================ transcribing (child process around video's worker)

_BOOT = '''import json, os, sys
repo, src, out, lang, pfile = sys.argv[1:6]
sys.path.insert(0, repo)
with open(pfile, encoding="utf-8") as f:
    prompt = f.read()
import faster_whisper
_orig = faster_whisper.WhisperModel.transcribe
def _transcribe(self, *a, **k):
    if prompt:
        k.setdefault("initial_prompt", prompt)
    return _orig(self, *a, **k)
faster_whisper.WhisperModel.transcribe = _transcribe
import video
video._transcribe_worker(src, out, lang)
'''


def _video():
    import video
    return video


def cache_key(path: str, mode: str, prompt: str) -> str:
    st = os.stat(path)
    raw = f"{os.path.abspath(path)}|{st.st_size}|{int(st.st_mtime)}|{mode}|{prompt}"
    return "hl-" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def transcribe_raw(path: str, mode: str, script: str = "roman", vocabulary=None, progress=None, stopped=None) -> list[dict]:
    """Raw whisper words {w, s, e} of one file in its own time, with the Hinglish prompt. Cached by file, mode and prompt
    (the script is applied afterwards, so switching script never re-listens)."""
    video = _video()
    opts = whisper_options(mode, script, vocabulary)
    cache = os.path.join(video._cache_dir(), cache_key(path, mode, opts["initial_prompt"]) + ".json")
    if os.path.isfile(cache):
        with open(cache, encoding="utf-8") as f:
            return json.load(f)["words"]
    if not video.probe(path)["has_audio"]:
        raise video.VideoError("this file has no sound to transcribe")
    if progress:
        progress("Listening to the recording…")
    folder_root = video._cache_dir()
    with tempfile.TemporaryDirectory(dir=folder_root) as folder:
        tmp = os.path.join(folder, "words.json")
        pfile = os.path.join(folder, "prompt.txt")
        boot = os.path.join(folder, "boot.py")
        with open(pfile, "w", encoding="utf-8") as f:
            f.write(opts["initial_prompt"])
        with open(boot, "w", encoding="utf-8") as f:
            f.write(_BOOT)
        repo = os.path.dirname(os.path.abspath(video.__file__))
        cmd = [video.venv_python(), boot, repo, path, tmp, opts["language"], pfile]
        with video._child(cmd, stopped) as (p, err):
            for line in p.stdout:
                if line.startswith("progress ") and progress:
                    progress("Listening to the recording… " + line.split()[1] + "%")
            p.wait()
            if stopped and stopped():
                raise video.VideoError("stopped")
            if p.returncode == 42:
                if not hasattr(progress, "install_model"):
                    raise video.VideoError("Install whisper-small in Nimbus before transcribing")
                progress.install_model()
                return transcribe_raw(path, mode, script, vocabulary, progress, stopped)
            if p.returncode != 0 or not os.path.isfile(tmp):
                err.seek(0)
                lines = err.read().strip().splitlines()
                raise video.VideoError("transcription failed: " + (lines[-1] if lines else f"exit {p.returncode}"))
        os.replace(tmp, cache)
    with open(cache, encoding="utf-8") as f:
        return json.load(f)["words"]


def transcribe(path: str, mode: str, script: str | None = None, progress=None, stopped=None, cfg: dict | None = None,
               raw=None) -> list[dict]:
    """Caption-ready words of one file. raw: a replacement for transcribe_raw (tests, other engines)."""
    cfg = cfg or load_config()
    mode = mode_of(mode)
    sc = script_of(script, cfg)
    vocab = cfg["vocabulary"]
    words = (raw or transcribe_raw)(path, mode, sc, vocab, progress, stopped)
    if mode in ("hi", "hinglish"):
        return postprocess(words, sc, vocab, cfg["price_style"])
    return apply_vocabulary(_split_phrases(normalize_numbers([dict(w) for w in words], cfg["price_style"])), vocab)
