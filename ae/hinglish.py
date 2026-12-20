"""Hinglish (and Devanagari) commands -> the canonical English phrases the other After Effects modules match.

  "logo ko bada karo"          -> "make the logo bigger"
  "isko thoda chhota karo"     -> "make it a bit smaller"
  "null se parent karo"        -> "parent these to a null"
  "title ke neeche underline lagao" -> "draw an underline under the title"
  "logo ko 2 second me chhota karo" -> "make the logo smaller over 2 seconds"
  "10 frame aage"              -> "forward 10 frames"
  "premiere me bhej do"        -> "send to premiere"
  "ye comp render kar do"      -> "render this comp"
  "बड़ा करो"                    -> "make it bigger"

ONE rewriter is registered in ae.core.REWRITERS, so no feature module needs Hindi regexes. English input is returned
byte-for-byte unchanged: the rewriter only wakes up when a token from MARKERS (a word that is Hindi and never English)
or any Devanagari is present, and that test is a set lookup (a few microseconds).

How it works (token level, not sentence templates):
  1. Devanagari -> Roman: a word table for command words, then a letter-by-letter fallback.
  2. Spelling variants fold onto one token (karo/kar do/kardo/kr do/kijiye/karna -> karo; thora -> thoda; ...); aux verbs
     after a verb stem (hata do, hatao, hata dijiye) collapse to the stem.
  3. Politeness and filler particles drop (na, yaar, zara, please, bhai ...).
  4. Hindi number words become digits (ek, do, teen ... sau, aadha, dedh, dhai); "do" is 2 only before a unit.
  5. Question and special phrases are matched whole; then postposition phrases are lifted off the end ("2 second me" ->
     "over 2 seconds", "alpha ke saath" -> "with alpha", "reels ke liye" -> "for reels"); the verb is read from the end of
     what is left (Hindi is verb-final) and the object in front of it ("X ko") is rebuilt as an English noun phrase.
  6. Anything it cannot fully place falls back to a word-by-word translation, and the rewriter repeats until the text
     stops changing, so rewriting twice is the same as once.

Public: to_english(text), rewrite(text) (what is registered), looks_hinglish(text), EXAMPLES {command or topic: [phrases]},
MARKERS. The only command here is "hinglish examples".
"""
from __future__ import annotations

import re

from . import core

__all__ = ["to_english", "rewrite", "looks_hinglish", "EXAMPLES", "MARKERS"]

# ================================================================ Devanagari -> Roman

_NUKTA = "़"
_DIGITS = {ord(c): str(i) for i, c in enumerate("०१२३४५६७८९")}
_DEVA = re.compile("[ऀ-ॿ]")

_CONS = {"क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "n", "च": "ch", "छ": "chh", "ज": "j", "झ": "jh", "ञ": "n",
         "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n", "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n",
         "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m", "य": "y", "र": "r", "ल": "l", "व": "v", "श": "sh",
         "ष": "sh", "स": "s", "ह": "h", "ळ": "l"}
_VOWEL = {"अ": "a", "आ": "a", "इ": "i", "ई": "i", "उ": "u", "ऊ": "u", "ऋ": "ri", "ए": "e", "ऐ": "ai", "ओ": "o",
          "औ": "au", "ऑ": "o", "ऍ": "e"}
_MATRA = {"ा": "a", "ि": "i", "ी": "i", "ु": "u", "ू": "u", "ृ": "ri", "े": "e", "ै": "ai", "ो": "o", "ौ": "au",
          "ॉ": "o", "ॅ": "e"}

# Devanagari word (nukta removed) -> the Roman spelling the rest of this module knows. English loanwords included.
_DW = {w.replace(_NUKTA, ""): r for w, r in {
    "करो": "karo", "कर": "kar", "करें": "karo", "करना": "karo", "कीजिए": "kijiye", "कीजिये": "kijiye", "दो": "do",
    "दीजिए": "dijiye", "दे": "de", "दें": "do", "लो": "lo", "ले": "le", "इसको": "isko", "इसे": "ise", "इससे": "isse",
    "इसमें": "isme", "इस": "is", "यह": "ye", "ये": "ye", "वो": "wo", "वह": "wo", "को": "ko", "में": "me", "से": "se",
    "पर": "par", "का": "ka", "की": "ki", "के": "ke", "बड़ा": "bada", "बड़ी": "bada", "बड़े": "bada", "छोटा": "chhota",
    "छोटी": "chhota", "छोटे": "chhota", "थोड़ा": "thoda", "थोड़ी": "thoda", "थोड़े": "thoda", "ज़्यादा": "zyada",
    "ज्यादा": "zyada", "कम": "kam", "और": "aur", "नहीं": "nahi", "नही": "nahi", "हटाओ": "hatao", "हटा": "hata",
    "हटाना": "hata", "निकालो": "nikalo", "निकाल": "nikal", "मिटा": "mita", "मिटाओ": "mita", "लगाओ": "lagao", "लगा": "laga",
    "लगाना": "laga", "डालो": "daalo", "डाल": "daal", "जोड़ो": "jodo", "जोड़": "jod", "बनाओ": "banao", "बना": "bana",
    "दिखाओ": "dikhao", "दिखा": "dikha", "छुपाओ": "chhupao", "छिपाओ": "chhupao", "छुपा": "chhupa", "छिपा": "chhupa",
    "ऊपर": "upar", "नीचे": "neeche", "दायें": "dayen", "दाएं": "dayen", "दाएँ": "dayen", "बायें": "bayen", "बाएं": "bayen",
    "बाएँ": "bayen", "आगे": "aage", "पीछे": "peeche", "घुमाओ": "ghumao", "घुमा": "ghuma", "धीरे": "dheere", "तेज़": "tez",
    "तेज": "tez", "वापस": "wapas", "पहले": "pehle", "जैसा": "jaisa", "फिर": "phir", "दोबारा": "dobara", "एक": "ek",
    "बार": "baar", "अगला": "agla", "अगली": "agla", "अगले": "agla", "पिछला": "pichla", "पिछली": "pichla", "पिछले": "pichla",
    "सब": "sab", "सारे": "saare", "सभी": "sabhi", "भेज": "bhej", "भेजो": "bhejo", "चुनो": "chuno", "चुन": "chun",
    "खोलो": "kholo", "खोल": "khol", "रोको": "roko", "सेकंड": "second", "सेकेंड": "second", "फ्रेम": "frame",
    "डिग्री": "degree", "पिक्सल": "pixel", "प्रतिशत": "percent", "तक": "tak", "लिए": "liye", "साथ": "saath",
    "बिना": "bina", "नाम": "naam", "बोलो": "bolo", "भूल": "bhool", "जाओ": "jao", "जा": "ja", "है": "hai", "हैं": "hain",
    "क्या": "kya", "कौन": "kaun", "कौनसा": "kaunsa", "कौन सा": "kaunsa", "कितना": "kitna", "यार": "yaar", "भाई": "bhai",
    "ज़रा": "zara", "प्लीज़": "please", "प्लीज": "please", "ना": "na", "तो": "toh", "भी": "bhi", "गिनो": "gino",
    "तीन": "teen", "चार": "char", "पाँच": "paanch", "पांच": "paanch", "छह": "chhe", "छः": "chhe", "सात": "saat",
    "आठ": "aath", "नौ": "nau", "दस": "das", "बीस": "bees", "सौ": "sau", "आधा": "aadha", "तीस": "tees", "चालीस": "chalis", "पचास": "pachas", "सत्तर": "sattar", "अस्सी": "assi", "नब्बे": "nabbe", "ग्यारह": "gyarah", "बारह": "barah", "पंद्रह": "pandrah", "पच्चीस": "pachis", "लेयर्स": "layers", "कॉम्प्स": "comps", "कम्प्स": "comps", "टेक्स्ट्स": "texts", "आधे": "aadha", "डेढ़": "dedh",
    "ढाई": "dhai", "नया": "naya", "नई": "naya", "नये": "naya", "नए": "naya", "हज़ार": "hazaar", "हजार": "hazaar",
    "लेयर": "layer", "कॉम्प": "comp", "कंप": "comp", "कम्प": "comp", "टेक्स्ट": "text", "टाइटल": "title", "लोगो": "logo",
    "नल": "null", "प्रीमियर": "premiere", "रेंडर": "render", "ओपेसिटी": "opacity", "ओपैसिटी": "opacity",
    "स्केल": "scale", "रोटेशन": "rotation", "पोज़ीशन": "position", "पोजीशन": "position", "लाइन": "line",
    "सर्कल": "circle", "अंडरलाइन": "underline", "पैरेंट": "parent", "पेरेंट": "parent", "एक्सप्रेशन": "expression",
    "कीफ्रेम": "keyframe", "मास्क": "mask", "इफेक्ट": "effect", "एफेक्ट": "effect", "अनडू": "undo", "रीडू": "redo",
    "ग्लो": "glow", "ब्लर": "blur", "वीडियो": "video", "क्लिप": "clip", "रील्स": "reels", "शॉर्ट्स": "shorts",
    "अल्फा": "alpha", "कॉपी": "copy", "डुप्लीकेट": "duplicate", "सेलेक्ट": "select", "डिलीट": "delete", "ऐड": "add",
    "स्क्वायर": "square", "वर्टिकल": "vertical", "सेफ": "safe", "ज़ोन": "zone", "जोन": "zone", "ज़ोन्स": "zones",
}.items()}


def _translit_word(w: str) -> str:
    """Letter by letter (rough Hindi pronunciation): used only for Devanagari words the table does not know."""
    toks: list[list] = []                                          # [kind, letters, has inherent a]
    w = w.replace("ज्ञ", "gy").replace(_NUKTA, "")
    for c in w:
        if c in _CONS:
            toks.append(["C", _CONS[c], True])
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
        else:
            toks.append(["X", c, False])
    out = []
    for k, (kind, s, inherent) in enumerate(toks):
        keep = not (k == len(toks) - 1)                            # a word-final schwa is silent
        out.append(s + ("a" if kind == "C" and inherent and keep else ""))
    return "".join(out)


def _devanagari(text: str) -> str:
    text = text.translate(_DIGITS).replace("।", " ").replace("॥", " ")

    def one(m: re.Match) -> str:
        w = m.group(0).replace(_NUKTA, "")
        return _DW.get(w) or _translit_word(w)
    return re.sub(r"[ऀ-ॿ]+", lambda m: " " + one(m) + " ", text)


# ================================================================ token tables

def _words(s: str) -> set[str]:
    return set(s.split())


# Hindi words that are never English: the presence of one wakes the rewriter. (Not "do", "me", "to", "so", "par", "na".)
MARKERS = _words("""
karo kar kro kardo krdo karna kijiye kariye karen karein kare
ko ka ki ke isko ise isse isme ispe iska iski yeh ye wo woh usko unko inko inhe
bada badi bade chhota chhoti chhote chota choti thoda thora thodi zyada jyada kam
hata hatao nikal nikalo mita mitao laga lagao lagana daal daalo dalo jodo jod banao bana dikhao dikha dikhana
chhupa chhupao chhupana chupa gayab ghumao ghuma ghumate ghumta ghumte khol kholo band roko rok bhej bhejo bhejna
lejao chun chuno gino ginti
upar neeche niche oopar dayen daayen bayen baayen aage peeche pichhe
dheere dheera tez tej wapas wapis dobara dubara phir fir baar
sab saare sabhi agla agli agle pichla pichli pichle akhri aakhri naya nayi naye
nahi nahin hai hain kya kaun kaunsa konsa kitna kitni kitne
yaar bhai bhaiya aur lekin saath saathi bina liye tak jaisa pehle pehla
ek teen char chaar paanch panch chhe saat aath nau das bees sau hazaar aadha aadhe dedh dhai
bolo kaho naam bhool bhul jao ghumta ghumata ghumti rakho karke kahan gaya gayi kaisa sabse lao
""")

# the word tables below fold variant spellings onto one token ("" drops the token; spaces split it into several)
_VAR: dict[str, str] = {}


def _var(canon: str, variants: str) -> None:
    for v in variants.split():
        _VAR[v] = canon


_var("kar", "kr kro krdo kardo karde kardijiye karna krna kijiye kijiyega kijie kariye karie karen karein kare karo karao karwa")
_var("hata", "hatao hatado hatana hatayiye hataiye hatau hatana")
_var("nikal", "nikalo nikaal nikalna nikalo nikalde")
_var("mita", "mitao mitana mitado mitaiye")
_var("laga", "lagao lagana lagado lagaiye lagaye lagaa lagado")
_var("daal", "daalo dalo daalna dalna dal daala daaldo daldo")
_var("jod", "jodo jodna joddo jodiye")
_var("banao", "bana banana banado banaiye banaye bnao banaao bnado")
_var("dikha", "dikhao dikhana dikhaiye dikhado dikhaye dikhaa dikhaaiye")
_var("chhupa", "chhupao chupa chupao chhupana chupana chhupaiye chhipa chhipao")
_var("ghuma", "ghumao ghumana ghumaiye ghumado ghumaao")
_var("ghumte", "ghumta ghumata ghumate ghumti")
_var("bhej", "bhejo bhejna bhejiye bhejdo bhijwa")
_var("chun", "chuno chunna chuniye chunlo")
_var("khol", "kholo kholna kholiye")
_var("rok", "roko rokna rokiye")
_var("gino", "gin ginna ginti")
_var("lejao", "lejao lejaao lejaiye lejaana khiskao khiska khisko")
_var("isko", "isku isko")
_var("ise", "ise iseko")
_var("isse", "iss")
_var("ye", "yeh yah yaha yahi ye")
_var("wo", "woh vo voh")
_var("inko", "inhe inhein inhen")
_var("usko", "use")
_var("thoda", "thora thodi thode thoda thodaa")
_var("zyada", "jyada zyaada jyaada zada jada zyda")
_var("nahi", "nahin nai nhi nahee")
_var("chhota", "chota chhoti choti chhote chote chhotaa")
_var("bada", "bara badi bade badaa badhaa bda")
_var("upar", "oopar uper ooper upr")
_var("neeche", "niche nichay neechey")
_var("dheere", "dhire dheera dheeray dheeraj dhima dheema")
_var("tez", "tej teez")
_var("wapas", "wapis vapas vapis wapass")
_var("dobara", "dubara dobaara dobaar")
_var("phir", "fir")
_var("saare", "sare saari sari sabhi")
_var("aadha", "adha aadhe adhe aadhi adhi")
_var("dedh", "derh dedd")
_var("dhai", "dhaai dhayi")
_var("aage", "age aagey")
_var("peeche", "pichhe piche pichey")
_var("dayen", "daayen daen dayein")
_var("bayen", "baayen baen bayein")
_var("agla", "agli agle")
_var("pichla", "pichli pichle")
_var("akhri", "aakhri aakhir")
_var("naya", "nayi naye nayaa")
_var("kaunsa", "konsa kaun kon kaunsi konsi")
_var("kitna", "kitni kitne")
_var("naam", "nam")
_var("bhool", "bhul bhulo bhulna")
_var("saath", "sath")
_var("rupees", "rupaye rupee rupay rupaiye rs")
_var("aur", "or")
# units and common loanword spellings
_var("seconds", "second seconds sec secs sekand sekend sekund")
_var("minutes", "minute minutes min mins minat minit")
_var("frames", "frame frames fram fraym")
_var("pixels", "pixel pixels px pikseel pixal pix")
_var("degrees", "degree degrees digri deg dig")
_var("percent", "percent pratishat prtishat pc pct")

_AUX = _words("do de dena dijiye dijiyega dijie den deejiye diya dein dijiyo lo le lena lijiye")
_STEMS = _words("hata nikal mita laga daal jod banao dikha chhupa ghuma bhej chun khol rok gino lejao kar")
_DROP = _words("na yaar zara jara please plz pls bhai bhaiya bro ji dost bas toh kripya mujhe mujhko arre")
_PRON_OBJ = _words("isko ise isse usko unko inko ye wo")

_NUMW = {"ek": 1, "do": 2, "teen": 3, "tin": 3, "char": 4, "chaar": 4, "paanch": 5, "panch": 5, "chhe": 6, "che": 6,
         "chhah": 6, "saat": 7, "sat": 7, "aath": 8, "ath": 8, "nau": 9, "das": 10, "dus": 10, "gyarah": 11, "barah": 12,
         "terah": 13, "chaudah": 14, "pandrah": 15, "solah": 16, "satrah": 17, "atharah": 18, "unnis": 19, "bees": 20,
         "pachis": 25, "pachees": 25, "tees": 30, "chalis": 40, "pachas": 50, "sattar": 70, "assi": 80, "nabbe": 90, "aadha": 0.5, "dedh": 1.5,
         "dhai": 2.5}
_UNITS = _words("seconds minutes frames pixels degrees percent fps times hours baar")
_UNIT_NEXT = _UNITS | {"sau", "hazaar"}

# ================================================================ helpers

_NOUN_WORD = {"naya": "new", "agla": "next", "pichla": "previous", "pehla": "first", "akhri": "last", "saare": "all",
              "sab": "all", "sabhi": "all", "bhi": ""}
_DET = _words("this these that those all next previous first last the a an every each my your everything")
_DRAWABLE = _words("underline line box circle arrow rectangle highlight outline border shape ellipse")
_REMOVE_NOUNS = _words("expression expressions wiggle loop bounce effect effects fx keyframe keyframes keys mask masks marker "
                       "markers glow blur flicker overshoot name alias")
_NO_ART = _words("layer layers")                                    # "layer 3" takes no article
_QWORDS = _words("kya kaun kaunsa kitna kahan kaise kab")
_STATE = _words("selected select open khula active")


def _num_fmt(v: float) -> str:
    return str(int(v)) if float(v).is_integer() else f"{v:g}"


def _article(noun: str) -> str:
    return "an" if noun[:1] in "aeiou" else "a"


def _np(o: str, pron: str = "this", art: str = "the") -> str:
    """Rebuild the object phrase before 'ko' as English: 'ye layer' -> 'this layer', 'logo' -> 'the logo'."""
    o = re.sub(r"\bke\b", "", o)
    o = re.sub(r"^(?:isme|ispe)\s+", "", o).strip()
    if not o:
        return ""
    if o in _PRON_OBJ or o in ("isme", "ispe", "ise"):
        return pron
    m = re.match(r"^(?P<n>.+?) (?:upar|neeche) wala(?: layer)?$", o)
    if m:
        return f"the layer {'above' if 'upar' in o else 'below'}"
    toks = [t for t in o.split() if t]
    out: list[str] = []
    for i, t in enumerate(toks):
        if i == 0 and t in ("ye", "is"):
            out.append("this")
        elif i == 0 and t in ("wo", "us"):
            out.append("that")
        elif i == 0 and t in ("inko", "in"):
            out.append("these")
        elif t == "sab" and i + 1 < len(toks) and toks[i + 1] == "kuch":
            out.append("everything")
        elif t == "kuch" and i > 0 and toks[i - 1] == "sab":
            continue
        elif t == "sab" and i == 1 and out and out[0] in ("this", "these"):
            out[0] = "these"
        else:
            w = _NOUN_WORD.get(t, t)
            if w:
                out.append(w)
    phrase = " ".join(out)
    if not phrase:
        return ""
    first = out[0]
    if art == "none" or first in _DET or first[0].isdigit() or re.match(r"layer \d", phrase):
        return phrase
    if len(out) >= 2 and out[0] in ("a", "an"):
        return phrase
    if art == "a":
        return f"{_article(phrase)} {phrase}"
    return f"the {phrase}"


def _unit_fix(s: str) -> str:
    s = re.sub(r"(?<![\d.])1 (seconds|frames|pixels|degrees|minutes)\b", lambda m: "1 " + m.group(1)[:-1], s)
    return re.sub(r"\s+", " ", s).strip()


# ================================================================ token passes

_TOKEN = re.compile(r"[^\s,;!?\"“”]+")


def _tokens(s: str) -> list[str]:
    s = s.lower().replace("’", "'")
    s = re.sub(r"(\d+(?:\.\d+)?)\s*%", r"\1 percent", s)
    s = re.sub(r"(\d)(?=(?:seconds?|secs?|frames?|pixels?|px|degrees?|deg|percent|fps|minutes?|mins?)\b)", r"\1 ", s)
    toks = [t.rstrip(".") if not re.search(r"\d\.\d", t) else t for t in _TOKEN.findall(s)]
    return [t for t in toks if t]


def _canon(toks: list[str]) -> list[str]:
    out: list[str] = []
    i, n = 0, len(toks)
    while i < n:
        t = _VAR.get(toks[i], toks[i])
        nxt = toks[i + 1] if i + 1 < n else ""
        nxt = _VAR.get(nxt, nxt)
        if t == "is" and nxt in ("ko", "se", "me", "mein", "par", "pe", "ka", "ki") and (i + 2 < n or True):
            out.append({"ko": "isko", "se": "isse", "me": "isme", "mein": "isme", "par": "ispe", "pe": "ispe",
                        "ka": "iska", "ki": "iski"}[nxt])
            i += 2
            continue
        if t == "kar":
            out.append("karo")
            i += 2 if nxt in _AUX else 1
            continue
        if t == "le" and nxt in ("jao", "ja", "chalo", "jaiye", "jaana", "jana"):
            out.append("lejao")
            i += 2
            continue
        if t in _STEMS and t != "kar" and nxt in _AUX:
            out.append(t)
            i += 2
            continue
        if t in ("mein", "men", "mai", "me"):
            out.append("me")
        elif t in ("pe", "par", "per"):
            out.append("par")
        elif t in ("sa", "si") and out and out[-1] == "thoda":
            pass
        elif t in _DROP:
            pass
        else:
            out.append(t)
        i += 1
    return out


def _numval(t: str) -> float | None:
    if re.fullmatch(r"\d+(?:\.\d+)?", t):
        return float(t)
    return _NUMW.get(t)


def _numbers(toks: list[str]) -> list[str]:
    out: list[str] = []
    i, n = 0, len(toks)
    while i < n:
        t = toks[i]
        nxt = toks[i + 1] if i + 1 < n else ""
        if t in ("sau", "hazaar") and not (out and re.fullmatch(r"[\d.]+", out[-1])):
            out.append("100" if t == "sau" else "1000")          # bare "sau" = 100
            i += 1
            continue
        v = _numval(t)
        if v is None:
            out.append(t)
            i += 1
            continue
        word = not re.fullmatch(r"\d+(?:\.\d+)?", t)
        if t == "do" and not (nxt in _UNIT_NEXT):
            out.append(t)                                       # "do" = give, unless a unit follows
            i += 1
            continue
        if t == "ek" and nxt not in _UNIT_NEXT:
            out.append("a")
            i += 1
            continue
        if word and t in ("chhe", "che", "sat", "ath") and nxt not in _UNIT_NEXT:
            out.append(t)
            i += 1
            continue
        total, cur, j = 0.0, v, i + 1
        while j < n and toks[j] in ("sau", "hazaar"):
            if toks[j] == "sau":
                cur *= 100
            else:
                total += cur * 1000
                cur = 0
            j += 1
            nv = _numval(toks[j]) if j < n else None
            if nv is not None and toks[j] not in ("do", "ek") and nv >= 1 and (j + 1 >= n or True):
                if cur or total:
                    cur += nv
                    j += 1
                    if j < n and toks[j] in ("sau", "hazaar"):
                        continue
                break
        total += cur
        out.append(_num_fmt(total))
        i = j
    return out


# ================================================================ whole-phrase rules (questions and special forms)

def _rx(p: str) -> re.Pattern:
    return re.compile("^(?:" + p + ")$")


def _name_rule(m):
    return f"call this {_np(m['n'], art='the')}"


_PLACES = {"premiere": "premiere", "premiere pro": "premiere", "after effects": "after effects", "ae": "after effects",
           "media encoder": "media encoder", "ame": "media encoder"}
_DEST = "|".join(sorted(map(re.escape, _PLACES), key=len, reverse=True))
_FMT = r"prores 4444|prores 422|prores|png sequence|png seq|mp4|h\.?264|alpha"
_DRAWP = {"neeche": "under", "upar": "above", "andar": "inside", "bahar": "outside", "aage": "in front of",
          "peeche": "behind", "paas": "next to", "bagal": "next to", "saamne": "in front of"}


def _count_rule(m):
    s = f"count from {m['a']} to {m['b']}"
    if m["d"]:
        s += f" in {m['d']} seconds"
    if m["r"]:
        s += " in rupees"
    return s


def _parent(m):
    o = m["o"]
    t = m["t"].strip()
    pm = re.match(r"^(isko|inko|ise) (.+)$", t)
    if pm:
        o, t = pm[1], pm[2]
    tgt = _np(t, art="a") if t in ("null", "naya null", "new null") else _np(t, art="the")
    tgt = tgt.replace("a naya ", "a new ")
    if o and o not in ("ye sab", "inko", "sab", "in sab"):
        return f"parent {_np(o, 'this')} to {tgt}"
    return f"parent these to {tgt}"


def _pos(m):
    a, b, p = m["a"], m["b"], _DRAWP.get(m["p"], m["p"])
    b = re.sub(r"^(?:ek|a) ", "", b).strip()
    verb = "draw" if b.split()[-1] in _DRAWABLE else "add"
    noun = f"{_article(b)} {b}" if verb == "draw" else b
    return f"{verb} {noun} {p} {_np(a)}"


def _dest(d: str) -> str:
    return _PLACES.get(d, d)


def _send(m):
    o = _np(m["o"] or "", "this") if m.groupdict().get("o") else ""
    s = "send " + (o + " " if o else "") + "to " + _dest(m["d"])
    return s


_PHRASES: list[tuple[re.Pattern, object]] = [
    # --- question forms
    (_rx(r"(?:kaunsa )?(?P<n>layers?) (?:selected|select)(?: hai)?"), lambda m: f"which {m['n']} is selected"),
    (_rx(r"kaunsa layers? hai"), lambda m: "which layer is selected"),
    (_rx(r"(?:abhi )?kya (?:selected|select)(?: hai)?"), lambda m: "what is selected"),
    (_rx(r"ye (?:kaunsa|kya) comp(?:osition)? hai"), lambda m: "what comp is this"),
    (_rx(r"kaunsa comp(?:osition)? (?:khula|open|active)(?: hai)?"), lambda m: "which comp is open"),
    (_rx(r"(?:ye |is )?comp(?:osition)? (?:kitna|kitni) (?:lamba|lambi|bada|badi|der ka)(?: hai)?"), lambda m: "how long is this comp"),
    (_rx(r"(?:abhi )?kaunsa (?:time|waqt|samay)(?: hai)?"), lambda m: "what time am i at"),
    (_rx(r"(?:abhi )?kaunsa frames?(?: hai)?"), lambda m: "what frame am i on"),
    (_rx(r"(?:koi )?expressions? errors? (?:hai|hain)(?: kya)?"), lambda m: "any expression errors"),
    (_rx(r"(?:kya )?expressions? (?:me|mein)? ?errors? (?:hai|hain)(?: kya)?"), lambda m: "any expression errors"),
    (_rx(r"render kaisa chal raha hai"), lambda m: "how is the render going"),
    (_rx(r"render ho gaya(?: kya)?"), lambda m: "is the render done"),
    (_rx(r"render kahan (?:gaya|hai|save hua|gayi)(?: hai)?"), lambda m: "where did the render go"),
    (_rx(r"(?:abhi )?render (?:ka )?status(?: batao| dikha| karo)?"), lambda m: "render status"),
    # --- undo / again / more / less
    (_rx(r"(?:(?:ye|wo|isko|usko|pichla|purana|abhi ka|last) )*(?:wapas|pehle jaisa|purana jaisa)(?: (?:le|le lo|lo|lao|karo|jao|kar))*(?: (?:ye|wo))?"),
     lambda m: "undo"),
    (_rx(r"(?:(?:wahi|same|ye|wo|isko) )*(?:dobara|phir se)(?: (?:karo|chalao|ek baar))*"), lambda m: "again"),
    (_rx(r"(?:thoda (?:aur|zyada)|aur thoda|thoda aur zyada)(?: karo)?"), lambda m: "a bit more"),
    (_rx(r"(?:thoda kam|kam thoda)(?: karo)?"), lambda m: "a bit less"),
    # --- naming
    (_rx(r"(?:isko|ise|isse|usko) (?P<n>[a-z0-9' ]+?) (?:bolo|kaho|bulao|naam do|naam rakho|naam rakh)(?: do)?"), _name_rule),
    (_rx(r"(?:iska|iski) naam (?P<n>[a-z0-9' ]+?) (?:rakho|rakh|karo|hai|rakh do|do)"), _name_rule),
    (_rx(r"(?:ye|is) (?:layer )?(?P<n>(?!kya|kaun|kaunsa|selected|open)[a-z0-9]+) hai"), lambda m: f"this is {_np(m['n'])}"),
    (_rx(r"(?P<n>[a-z0-9' ]+?) (?:ka |ki )?(?:naam|name) (?:bhool|bhul)(?: jao| ja)?"), lambda m: f"forget the name {m['n']}"),
    # --- parent / position phrases
    (_rx(r"(?:(?P<o>[a-z0-9 ]+?) ko )?(?P<t>[a-z0-9 ]+?) (?:se|ko) parent(?: karo| banao| jod| karna)?"), _parent),
    (_rx(r"(?:(?P<o>ye sab|inko|sab|in sab|[a-z0-9 ]+?) )?(?P<t>[a-z0-9 ]+?) se (?:jod|link karo|jod karo)"), _parent),
    (_rx(r"(?P<a>[a-z0-9' ]+?) ke (?P<p>neeche|upar|andar|bahar|aage|peeche|paas|bagal me|saamne|bagal)(?: me)? (?P<b>[a-z0-9' ]+?)(?: (?:banao|laga|daal|add karo|draw karo|kheencho|karo))?"),
     lambda m: _pos(m)),
    # --- time moves ("10 frame aage" -> "forward 10 frames")
    (_rx(r"(?P<n>[\d.]+) (?P<u>frames|seconds) (?P<d>aage|peeche)(?: jao| chalo| karo| lejao)?"),
     lambda m: f"{'forward' if m['d'] == 'aage' else 'back'} {m['n']} {m['u']}"),
    # --- counter / comp settings
    (_rx(r"(?P<a>\d+) se (?P<b>\d+) tak(?: (?P<d>[\d.]+) seconds me)?(?P<r> rupees me)? (?:count|gino|ginti)(?: karo)?"), _count_rule),
    (_rx(r"comp(?:osition)? (?:ko )?(?P<n>[\d.]+) seconds? (?:ka|ki|lamba|lambi|tak)(?: karo| banao)?"),
     lambda m: f"make the comp {m['n']} seconds"),
    (_rx(r"comp(?:osition)? (?:ko )?(?P<n>\d+(?:\.\d+)?) fps (?:par |ka |ki )?(?:set )?(?:karo|kar)?"),
     lambda m: f"set comp to {m['n']} fps"),
    (_rx(r"comp(?:osition)? (?:ko )?work ?area (?:tak |me )?(?:trim|kaat|kaato|cut)(?: karo)?"), lambda m: "trim comp to work area"),
    (_rx(r"(?:work ?area (?:ko )?)?comp(?:osition)? (?:ko )?work ?area (?:tak|me|par) (?:chhota|chota)(?: karo)?"), lambda m: "trim comp to work area"),
    # --- new comp: "reels size ka comp banao" -> "new reels size comp"
    (_rx(r"(?:ek )?(?:naya )?(?P<x>[a-z0-9:.x ]+?) (?:ka|ki|wala|wali) comp(?:osition)?(?: banao| karo)?"), lambda m: f"new {m['x']} comp"),
    (_rx(r"(?:ek )?naya (?P<x>[a-z0-9:.x ]+?) comp(?:osition)?(?: banao)?"), lambda m: f"new {m['x']} comp"),
    # --- send / import to another Adobe app
    (_rx(r"(?:(?P<o>[a-z0-9 ]+?) )?(?P<w>alpha) ke (?:saath|sath) (?P<d>%s) (?:me|par|ko) bhej(?: karo)?" % _DEST),
     lambda m: _send(m) + " with alpha"),
    (_rx(r"(?:(?P<o>[a-z0-9 ]+?) )?(?:alpha ke bina|bina alpha) (?P<d>%s) (?:me|par|ko) bhej(?: karo)?" % _DEST),
     lambda m: _send(m) + " without alpha"),
    (_rx(r"(?:(?P<o>(?!alpha )[a-z0-9 ]+?) )?(?:(?P<w>alpha) ke saath )?(?P<d>%s) (?:me|par|ko) bhej(?: karo)?" % _DEST),
     lambda m: _send(m) + (" with alpha" if m["w"] else "")),
    (_rx(r"(?P<o>[a-z0-9 ]+?) (?P<d>premiere|premiere pro) (?:me|par|ko) import(?: karo)?"),
     lambda m: f"import {_np(m['o'])} into premiere"),
    (_rx(r"(?P<d>premiere|premiere pro) render (?:ko )?update(?: karo)?"), lambda m: "update the premiere render"),
    (_rx(r"(?P<d>%s) (?:ko )?bhej(?: karo)?" % _DEST), lambda m: f"send to {_dest(m['d'])}"),
    # --- render with a format: "prores me render karo" / "alpha ke saath render karo"
    (_rx(r"(?:(?P<o>[a-z0-9 ]+?) )?(?P<f>%s) (?:me|format me|mein) render(?: karo)?" % _FMT),
     lambda m: ("render " + (_np(m["o"]) + " " if m["o"] else "this comp ") + f"as {m['f']}").replace("as alpha", "with alpha")),
    (_rx(r"(?:(?P<o>[a-z0-9 ]+?) )?(?:(?P<f>alpha) ke saath) render(?: karo)?"),
     lambda m: "render " + (_np(m["o"]) + " " if m["o"] else "this comp ") + "with alpha"),
    (_rx(r"render (?:folder|output) (?:kholo|khol|open)(?: karo)?"), lambda m: "open the render folder"),
    (_rx(r"(?:ye )?(?:comp(?:osition)? )?render(?: karo)?"), lambda m: "render this comp"),
    (_rx(r"(?P<o>sab|saare|all) comps? render(?: karo)?"), lambda m: "render all comps"),
    # --- spin forever
    (_rx(r"(?:(?:isko|ise|ye) )?(?:ghuma|ghumte)(?: ghuma)? (?:rakho|raho|rahe)"), lambda m: "keep rotating"),
]

# property set: "opacity 50 karo" -> "set opacity to 50 percent"
_PROP = _rx(r"(?:(?P<o>[a-z0-9 ]+?) ka |(?P<o2>isk[ao]) )?(?P<p>opacity|scale|rotation|position|size|speed|volume|font size|anchor point)"
            r"(?: ko)? (?P<n>-?[\d.]+)(?: (?P<u>percent|degrees|pixels|seconds))?(?: (?:par|me))?(?: (?:set )?karo| rakho)")


# ================================================================ verb rules (Hindi is verb-final)

_AMT = {"zyada": "much", "thoda": "a bit", "bahut": "much", "kaafi": "a lot", "ekdum": "much", "kuch": "a bit"}
_ADJ = {"bada": "bigger", "chhota": "smaller", "tez": "faster", "dheere": "slower"}
_DIR = {"upar": "up", "neeche": "down", "left": "left", "right": "right", "dayen": "right", "bayen": "left",
        "aage": "forward", "peeche": "back"}
_QTY = re.compile(r"(?P<n>-?\d+(?:\.\d+)?) (?P<u>percent|pixels|degrees|frames|seconds|times)\b")

_VERB = re.compile(
    r"(?:^| )(?:(?P<amt>thoda|bahut|kaafi|ekdum|kuch|zyada)(?: aur)? )?"
    r"(?:(?P<adj>bada|chhota|tez|dheere)(?: (?:karo|banao))?"
    r"|(?P<cmp>kam|zyada)(?: karo)?"
    r"|(?P<dir>upar|neeche|left|right|dayen|bayen|aage|peeche)(?: (?:lejao|karo|jao|chalo))?"
    r"|(?P<v>hata|nikal|mita|laga|daal|jod|banao|dikha|chhupa|ghuma|khol|rok|chun|gino|bhej|band|gayab)(?: karo)?"
    r"|(?P<g>[a-z][a-z0-9\-]*) karo)$")

_HINDI_ONLY = MARKERS | _words("is me par ke ka ki ko se ye wo isme ispe iska")


def _verb_english(v: str, o: str, rest: str, amt: str, qty: str, with_: str) -> str:
    """One verb + object + modifiers -> the English sentence."""
    sfx = (" " + qty if qty else "") + (" " + with_ if with_ else "")
    if v in ("hata", "nikal", "mita"):
        first = (o.split()[-1] if o else "")
        remove = (first.rstrip("s") in _REMOVE_NOUNS) or any(w in _REMOVE_NOUNS for w in o.split())
        obj = _np(o, 'this')
        if obj == "this":                                           # bare "isko hata do": the selected layer (ae_layers_delete)
            obj = "this layer"
        return f"{'remove' if remove else 'delete'} {obj}".strip() + sfx
    if v in ("laga", "daal", "jod"):
        o = re.sub(r"^(?:isko|ise|inko|isme|ispe)\s+(?=\S)", "", o)
        return f"add {_np(o, 'this', 'none') if o and o not in _PRON_OBJ else ''}".strip() + sfx
    if v == "banao":
        return f"make {_np(o, 'it', 'a') if o else ''}".strip() + sfx
    if v == "dikha":
        return f"show {_np(o, 'this', 'none')}".strip() + sfx
    if v in ("chhupa", "gayab"):
        return f"hide {_np(o, 'this', 'none')}".strip() + sfx
    if v == "ghuma":
        return f"rotate {_np(o, 'it')}".strip() + sfx
    if v == "khol":
        return f"open {_np(o)}".strip() + sfx
    if v == "rok":
        return f"stop {_np(o)}".strip() + sfx
    if v == "chun":
        return f"select {_np(o)}".strip() + sfx
    if v == "gino":
        return f"count {_np(o, 'this', 'none')}".strip() + sfx
    if v == "band":
        return f"turn off {_np(o, 'this')}".strip() + sfx
    if v == "bhej":
        return f"send {_np(o)}".strip() + sfx
    return f"{v} {_np(o)}".strip() + sfx


def _split_mods(s: str) -> tuple[str, list[str]]:
    """Lift postposition phrases off the sentence: returns (rest, [english suffix phrases in order])."""
    sfx: list[str] = []

    def take(rx: str, fmt):
        nonlocal s
        while True:
            m = re.search(rx, s)
            if not m:
                return
            sfx.append(fmt(m))
            s = (s[:m.start()] + " " + s[m.end():]).strip()

    take(r"(?:^| )(\d+(?:\.\d+)?) (seconds|frames|minutes) (?:me|ke andar)(?= |$)", lambda m: f"over {m[1]} {m[2]}")
    take(r"(?:^| )(\d+(?:\.\d+)?) (seconds|frames|minutes) (?:baad|ke baad)(?= |$)", lambda m: f"after {m[1]} {m[2]}")
    take(r"(?:^| )(\d+(?:\.\d+)?) (seconds|frames|minutes) (?:tak|ke liye)(?= |$)", lambda m: f"for {m[1]} {m[2]}")
    take(r"(?:^| )(\S+(?: \S+)?) ke (?:saath|sath)(?= |$)", lambda m: f"with {m[1]}")
    take(r"(?:^| )(\S+(?: \S+)?) ke bina(?= |$)", lambda m: f"without {m[1]}")
    take(r"(?:^| )(\S+(?: \S+)?) ke liye(?= |$)", lambda m: f"for {m[1]}")
    take(r"(?:^| )(\S+) tak(?= |$)", lambda m: f"to {m[1]}")
    return re.sub(r"\s+", " ", s).strip(), sfx


def _again(s: str) -> tuple[str, bool]:
    n = re.sub(r"(?:^| )(?:dobara|phir se)(?= |$)", " ", s)
    return re.sub(r"\s+", " ", n).strip(), n != s


def _translate(s: str) -> str:
    """s: canonical tokens joined by single spaces. Returns the English phrase."""
    for rx, fn in _PHRASES:
        m = rx.match(s)
        if m:
            return fn(m)
    m = _PROP.match(s)
    if m:
        o = m["o"] or ""
        u = f" {m['u']}" if m["u"] else ""
        sub = f" on {_np(o)}" if o and o not in _PRON_OBJ else ""
        return f"set {m['p']} to {m['n']}{u}{sub}"
    # "again" modifier on a longer sentence: "phir se render karo" -> "render this comp again"
    s2, had_again = _again(s)
    if had_again:
        return (_translate(s2) if s2 not in ("", "karo") else "do it") + " again" if s2 not in ("", "karo") else "again"
    rest, sfx = _split_mods(s)
    m = re.match(r"^(?:(?P<o>.*?) )?(?:ko )?sabse (?P<d>upar|neeche)(?: lejao| karo| lao)?$", rest)
    if m:
        return f"move {_np(m['o'] or '', 'it') or 'it'} to the {'top' if m['d'] == 'upar' else 'bottom'}"
    m = _VERB.search(rest)
    if m:
        pre = rest[:m.start()].strip()
        pre = re.sub(r"(?: ko)$", "", pre).strip()
        qm = _QTY.search(pre)
        qty = ""
        if qm:
            qty = f"{qm['n']} {qm['u']}"
            pre = (pre[:qm.start()] + " " + pre[qm.end():]).strip()
            pre = re.sub(r"(?: ko| se)$", "", pre).strip()
        amt = _AMT.get(m["amt"] or "", "")
        extra = (" " + " ".join(sfx)) if sfx else ""
        if m["adj"]:
            obj = _np(pre, "it") or "it"
            mid = (qty + " " if qty and not amt else "") + (amt + " " if amt else "")
            return f"make {obj} {mid}{_ADJ[m['adj']]}{extra}".replace("  ", " ")
        if m["cmp"]:
            if not pre:
                return f"{amt + ' ' if amt else ''}{'less' if m['cmp'] == 'kam' else 'more'}{extra}".strip()
            verb = "reduce" if m["cmp"] == "kam" else "increase"
            return f"{verb} {_np(pre)}{' ' + amt if amt else ''}{extra}"
        if m["dir"]:
            d = _DIR[m["dir"]]
            if not pre and not qty and not amt and m["dir"] in ("aage", "peeche"):
                return rest
            if d in ("forward", "back") and not (qty or amt):
                return f"move {_np(pre, 'it') or 'it'} {d}{extra}"
            # a plain "move it up" is layer order in ae.layers; an amount means a nudge of position (ae.quick)
            verb = "nudge" if (amt and not qty) else "move"
            tail = (" " + qty if qty else "")
            return f"{verb} {_np(pre, 'it') or 'it'} {d}{tail}{extra}"
        if m["v"]:
            v = m["v"]
            if v == "ghuma" and qty:
                return f"rotate {_np(pre, 'it') or 'it'} {qty}{extra}"
            if v == "bhej":
                pre2 = re.sub(r" (?:me|par|ko)$", "", pre)
                dm = re.search(r"(%s)$" % _DEST, pre2)
                if dm:
                    o2 = pre2[:dm.start()].strip()
                    return f"send {_np(o2, 'this') + ' ' if o2 else ''}to {_dest(dm[1])}{extra}"
            return _verb_english(v, pre, rest, amt, qty, "") + extra
        g = m["g"]
        if g and g not in _HINDI_ONLY:                              # "<english verb> karo": expressions check karo
            obj = _np(pre, "this")
            if g == "render" and not obj:
                obj = "this comp"
            if g in ("delete", "remove") and obj == "this":
                obj = "this layer"
            if g == "render":
                fm = re.search(r"\b(%s)(?: (?:me|format me))?$" % _FMT, pre)
                if fm:
                    o2 = _np(pre[:fm.start()].strip(), "this") or "this comp"
                    return (f"render {o2} " + ("with alpha" if fm[1] == "alpha" else f"as {fm[1]}")) + extra
            if g in ("add", "show", "hide"):
                obj = _np(pre, "this", "none")
            return f"{g} {obj}".strip() + (" " + qty if qty else "") + extra
    return (_fallback(rest) + (" " + " ".join(sfx) if sfx else "")).strip()


_FB = {"ko": "", "ka": "of", "ki": "of", "ke": "of", "se": "from", "me": "in", "par": "on", "isko": "this", "ise": "this",
       "isse": "this", "isme": "in this", "ispe": "on this", "iska": "its", "iski": "its", "ye": "this", "wo": "that",
       "aur": "and", "hai": "is", "hain": "are", "nahi": "not", "kya": "what", "kaunsa": "which", "kitna": "how much",
       "sab": "all", "saare": "all", "naya": "new", "agla": "next", "pichla": "previous", "akhri": "last",
       "bada": "bigger", "chhota": "smaller", "tez": "faster", "dheere": "slower", "kam": "less", "zyada": "more",
       "upar": "up", "neeche": "down", "dayen": "right", "bayen": "left", "wapas": "back", "dobara": "again",
       "karo": "", "thoda": "a bit", "bahut": "very", "lejao": "move", "hata": "remove", "laga": "add", "banao": "make",
       "dikha": "show", "chhupa": "hide", "ghuma": "rotate", "bhej": "send", "chun": "select", "khol": "open",
       "rok": "stop", "gino": "count", "mita": "delete", "nikal": "remove", "daal": "add", "jod": "join"}


def _fallback(s: str) -> str:
    """Word-by-word, for what no rule placed. Verbs move to the front (Hindi puts them last)."""
    toks = [_FB.get(t, t) for t in s.split()]
    return re.sub(r"\s+", " ", " ".join(t for t in toks if t)).strip()


# ================================================================ entry points

_ASCII_WORD = re.compile(r"[a-z']+")
_TIME_ME = re.compile(r"(?:\d|\bdo)\s*(?:seconds?|secs?|frames?|minutes?)\s+(?:me|mein)\b", re.I)   # "2 second me": Hinglish, no marker word


def looks_hinglish(text: str) -> bool:
    """True when the text has Devanagari or a word from MARKERS (a set lookup, microseconds)."""
    if not text.isascii():
        if _DEVA.search(text):
            return True
    words = _ASCII_WORD.findall(text.lower())
    if not MARKERS.isdisjoint(words):
        return True
    return ("me" in words or "mein" in words) and _TIME_ME.search(text) is not None


def to_english(text: str) -> str:
    """Hinglish/Devanagari command -> canonical English. Text with no Hinglish marker is returned unchanged."""
    if not looks_hinglish(text):
        return text
    s = text
    if _DEVA.search(s):
        s = _devanagari(s)
    j = " ".join(_canon(_tokens(s)))
    j = re.sub(r"\bek baar aur\b|\bek aur baar\b|\bphir se\b|\bwapas se\b|\bek baar phir\b", "dobara", j)
    j = re.sub(r"\bthoda aur\b(?= (?:bada|chhota|tez|dheere|upar|neeche))", "thoda", j)
    j = " ".join(_numbers(j.split()))
    j = re.sub(r"\bbaar\b", "times", j)
    out = _translate(j.strip())
    return _unit_fix(out)


def _native(text: str) -> bool:
    """A module already has its own pattern for this exact Hinglish phrase: leave it alone."""
    for c in core.COMMANDS:
        if c.module.endswith("hinglish"):
            continue
        for rx in c.patterns:
            if rx.match(text):
                return True
    return False


def rewrite(text: str) -> str:
    """The registered rewriter: English passes through untouched; Hinglish is translated until the text is stable."""
    if not looks_hinglish(text):
        return text
    if _native(text):
        return text
    cur = text
    for _ in range(3):
        nxt = to_english(cur)
        if nxt == cur:
            break
        cur = nxt
        if not looks_hinglish(cur):
            break
    return cur


_REG = getattr(core, "REWRITERS", None)
if _REG is not None and rewrite not in _REG:
    _REG.append(rewrite)


# ================================================================ examples (for docs and the model GUIDE)

EXAMPLES: dict[str, list[str]] = {
    "ae_render": ["ye comp render kar do", "prores me render karo", "alpha ke saath render karo", "mp4 me render karo"],
    "ae_render_all": ["sab comps render karo"],
    "ae_send_to_premiere": ["premiere me bhej do", "ye comp premiere me bhej do"],
    "ae_send_ame": ["media encoder me bhej do"],
    "ae_import_comp_to_premiere": ["ye comp premiere me import karo"],
    "ae_new_comp": ["reels size ka comp banao", "square comp banao"],
    "ae_safe_zones_show": ["reels ke liye safe zones dikhao", "safe zones dikhao"],
    "ae_safe_zones_hide": ["safe zones chhupa do"],
    "ae_comp_settings_cmd": ["comp ko 15 second ka karo", "comp 60 fps kar do", "comp work area tak trim karo"],
    "ae_expr_wiggle": ["isme wiggle laga do"],
    "ae_expr_loop": ["isme loop laga do"],
    "ae_expr_spin": ["isko ghumte raho"],
    "ae_expr_counter": ["0 se 499 tak count karo", "0 se 1500 tak 3 second me count karo"],
    "ae_expr_remove": ["expression hata do"],
    "ae_alias_set": ["isko logo bolo"],
    "ae_which_layer": ["kaunsa layer selected hai"],
    "ae_what_comp": ["ye kaunsa comp hai"],
    "ae_select_layers": ["logo select karo", "saare text layers select karo", "layer 3 select karo"],
    "ae_list_layers": ["layers dikhao"],
    "ae_render_status": ["render ka status batao"],
    "ae_render_cancel": ["render rok do"],
    "layer.scale": ["logo ko bada karo", "isko thoda chhota karo", "logo ko 2 second me chhota karo"],
    "layer.move": ["isko upar le jao", "logo ko thoda neeche karo", "title ko 20 pixel left le jao"],
    "layer.rotate": ["isko 90 degree ghumao"],
    "layer.delete": ["ye layer hata do", "isko nikal do", "sab layers delete karo"],
    "layer.add": ["isme glow laga do", "title ke neeche underline lagao"],
    "layer.parent": ["null se parent karo"],
    "layer.timing": ["isko 10 frame aage karo", "10 frame aage", "2 second me"],
    "history": ["wapas", "pehle jaisa kar do", "ek baar aur", "dobara karo"],
    "amount": ["thoda aur", "thoda kam"],
    "nav": ["agla layer select karo", "pichla layer select karo"],
    "devanagari": ["लोगो को बड़ा करो", "इसको थोड़ा छोटा करो", "वापस"],
}


# ================================================================ the one command

@core.command("hinglish_examples", r"hinglish examples?", r"hindi examples?", r"hinglish me kya bol sakta hu",
              r"hinglish (?:help|commands?)", examples=["hinglish examples"], priority=-10)
def hinglish_examples(ctx):
    picks = [EXAMPLES[k][0] for k in ("layer.scale", "layer.move", "layer.delete", "ae_render", "ae_send_to_premiere",
                                      "history", "layer.parent") if k in EXAMPLES]
    return "Hinglish works: " + "; ".join(f'"{p}"' for p in picks) + "."
