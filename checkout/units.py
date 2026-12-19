"""Units, packs, strengths, money, numerals and Hindi/Hinglish product words.

Pure functions, no I/O. Everything numeric is Decimal so money never floats.
Used by product.py, variant.py and cart.py.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Iterable, Mapping, Optional

# --------------------------------------------------------------------------
# numerals
# --------------------------------------------------------------------------

_DIGIT_RANGES = (
    0x0966,  # Devanagari
    0x09E6,  # Bengali
    0x0A66,  # Gurmukhi
    0x0AE6,  # Gujarati
    0x0B66,  # Odia
    0x0BE6,  # Tamil
    0x0C66,  # Telugu
    0x0CE6,  # Kannada
    0x0D66,  # Malayalam
    0x0660,  # Arabic-Indic
    0x06F0,  # Extended Arabic-Indic
    0xFF10,  # fullwidth
)
_DIGIT_MAP = {chr(base + i): str(i) for base in _DIGIT_RANGES for i in range(10)}
_DIGIT_TABLE = str.maketrans(_DIGIT_MAP)


def to_ascii_digits(text: str) -> str:
    """Map Devanagari / Arabic-Indic / other locale digits to ASCII 0-9."""
    return text.translate(_DIGIT_TABLE)


_NUM_BODY = r"\d[\d,.  ]*"


def parse_number(text: str) -> Optional[Decimal]:
    """Parse a localised number: 1,234.50 / 1,50,000 (lakh) / 1.234,50 / 12,5.

    Returns None when the text is not one clean number.
    """
    s = to_ascii_digits(text).strip().replace(" ", "").replace(" ", "")
    s = s.replace(" ", "").replace(" ", "")
    s = s.strip(".,")
    if not s or not re.fullmatch(r"\d[\d,.]*", s):
        return None
    has_c, has_d = "," in s, "." in s
    try:
        if has_c and has_d:
            if s.rfind(",") > s.rfind("."):  # 1.234,56
                s = s.replace(".", "").replace(",", ".")
            else:  # 1,234.56
                s = s.replace(",", "")
        elif has_c:
            parts = s.split(",")
            if len(parts[-1]) == 3 and all(p.isdigit() for p in parts):
                s = "".join(parts)  # 1,234 / 1,50,000 / 12,34,567
            elif len(parts) == 2 and len(parts[1]) <= 2:
                s = parts[0] + "." + parts[1]  # 12,5 decimal comma
            else:
                return None
        elif has_d:
            parts = s.split(".")
            if len(parts) > 2:
                if all(len(p) == 3 for p in parts[1:]):
                    s = "".join(parts)  # 1.234.567
                else:
                    return None
        return Decimal(s)
    except InvalidOperation:
        return None


_MULTIPLIERS = {
    "lakh": Decimal(100000), "lakhs": Decimal(100000), "lac": Decimal(100000), "lacs": Decimal(100000),
    "लाख": Decimal(100000), "crore": Decimal(10000000), "crores": Decimal(10000000), "cr": Decimal(10000000),
    "करोड़": Decimal(10000000), "करोड": Decimal(10000000),
}

# --------------------------------------------------------------------------
# money
# --------------------------------------------------------------------------

_CUR_ALIASES: dict[str, str] = {
    "₹": "INR", "rs": "INR", "rs.": "INR", "inr": "INR", "rupee": "INR", "rupees": "INR",
    "रुपये": "INR", "रुपए": "INR", "रू": "INR", "रु": "INR", "रु.": "INR", "रुपया": "INR", "/-": "INR",
    "$": "USD", "us$": "USD", "usd": "USD", "dollar": "USD", "dollars": "USD",
    "€": "EUR", "eur": "EUR", "euro": "EUR", "euros": "EUR",
    "£": "GBP", "gbp": "GBP",
    "aed": "AED", "dhs": "AED", "sgd": "SGD", "s$": "SGD", "aud": "AUD", "a$": "AUD",
    "cad": "CAD", "c$": "CAD", "jpy": "JPY", "¥": "JPY", "cny": "CNY", "rmb": "CNY",
}
_PREFIX_CUR = r"(?:₹|us\$|s\$|a\$|c\$|\$|€|£|¥|rs\.?|inr|usd|eur|gbp|aed|sgd|aud|cad|jpy|cny|rmb|रुपये|रुपए|रू\.?|रु\.?)"
_SUFFIX_CUR = r"(?:rupees?|रुपये|रुपए|रुपया|inr|rs\.?|/-|usd|dollars?|eur|euros?|gbp|aed|₹)"
_MULT_RE = "|".join(sorted((re.escape(k) for k in _MULTIPLIERS), key=len, reverse=True))
_SIGN = r"[-−–−]"

_MONEY_PREFIX = re.compile(
    rf"(?P<neg1>{_SIGN}\s*)?(?P<cur>{_PREFIX_CUR})\s*(?P<neg2>{_SIGN}\s*)?(?P<num>{_NUM_BODY})(?:\s*(?P<mult>{_MULT_RE})\b)?",
    re.IGNORECASE,
)
_MONEY_SUFFIX = re.compile(
    rf"(?P<neg1>{_SIGN}\s*)?(?P<num>{_NUM_BODY})(?:\s*(?P<mult>{_MULT_RE})\b)?\s*(?P<cur>{_SUFFIX_CUR})(?![a-zA-Z])",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Money:
    amount: Decimal
    currency: str  # ISO-ish code, "" when unknown

    def __neg__(self) -> "Money":
        return Money(-self.amount, self.currency)

    def __str__(self) -> str:
        return f"{self.amount} {self.currency}".strip()


def _cur_code(raw: str) -> str:
    return _CUR_ALIASES.get(raw.lower(), "")


def _tidy_num(raw: str) -> str:
    # stop a number swallowing trailing sentence punctuation: "₹68, 2 items" stays "68"
    return raw.rstrip(".,")


def find_money(text: str) -> list[Money]:
    """All money amounts in a string, in order. Parenthesised/minus-led amounts are negative."""
    t = to_ascii_digits(unicodedata.normalize("NFKC", text))
    found: list[tuple[int, int, Money]] = []
    for rx in (_MONEY_PREFIX, _MONEY_SUFFIX):
        for m in rx.finditer(t):
            num = parse_number(_tidy_num(m.group("num")))
            if num is None:
                continue
            mult = m.group("mult")
            if mult:
                num *= _MULTIPLIERS[mult.lower()] if mult.lower() in _MULTIPLIERS else _MULTIPLIERS[mult]
            neg = bool(m.group("neg1")) or bool(m.groupdict().get("neg2"))
            start, end = m.span()
            if not neg and start > 0 and t[start - 1] == "(" and end < len(t) and t[end:end + 1] == ")":
                neg = True
            if any(s <= start < e or s < end <= e for s, e, _ in found):
                continue
            found.append((start, end, Money(-num if neg else num, _cur_code(m.group("cur")))))
    found.sort(key=lambda x: x[0])
    return [m for _, _, m in found]


def parse_money(text: str, default_currency: str = "") -> Optional[Money]:
    """First money amount in text; bare numbers need default_currency (or yield currency '')."""
    ms = find_money(text)
    if ms:
        m = ms[0]
        return m if m.currency or not default_currency else Money(m.amount, default_currency)
    t = to_ascii_digits(text).strip()
    neg = bool(re.match(rf"^\(?\s*{_SIGN}", t))
    n = parse_number(re.sub(rf"^[\s(]*{_SIGN}?\s*", "", t).rstrip(") "))
    if n is not None:
        return Money(-n if neg else n, default_currency)
    return None


# Indicative rates, units of INR per 1 unit of currency. A stored table, not live;
# callers can pass their own mapping. Unknown currency -> None (ask the user).
DEFAULT_RATES_TO_INR: Mapping[str, Decimal] = {
    "INR": Decimal("1"),
    "USD": Decimal("85"),
    "EUR": Decimal("92"),
    "GBP": Decimal("108"),
    "AED": Decimal("23.1"),
    "SGD": Decimal("63"),
    "AUD": Decimal("55"),
    "CAD": Decimal("62"),
    "JPY": Decimal("0.57"),
    "CNY": Decimal("11.8"),
}


def convert_money(m: Money, to: str, rates: Optional[Mapping[str, Decimal]] = None) -> Optional[Money]:
    """Convert via an INR-pivot rate table. None when either currency is unknown."""
    rates = rates or DEFAULT_RATES_TO_INR
    src, dst = m.currency or "", to
    if not src or not dst:
        return None
    if src == dst:
        return m
    if src not in rates or dst not in rates:
        return None
    inr = m.amount * Decimal(rates[src])
    return Money((inr / Decimal(rates[dst])).quantize(Decimal("0.01")), dst)


def money_close(a: Money, b: Money, tol: Decimal = Decimal("0.01")) -> bool:
    return a.currency == b.currency and abs(a.amount - b.amount) <= tol


# --------------------------------------------------------------------------
# units / quantities
# --------------------------------------------------------------------------

# alias -> (canonical unit, dimension, factor to base). Bases: mass g, volume ml, count pcs.
_UNIT_DEFS: dict[str, tuple[str, str, Decimal]] = {}


def _reg(canon: str, dim: str, factor: str, *aliases: str) -> None:
    for a in (canon, *aliases):
        _UNIT_DEFS[a.lower()] = (canon, dim, Decimal(factor))


_reg("g", "mass", "1", "gm", "gms", "gr", "gram", "grams", "gramme", "grammes", "ग्राम", "ग्रा", "ग्रा.", "ग्राम्स")
_reg("kg", "mass", "1000", "kgs", "kilo", "kilos", "kilogram", "kilograms", "kilogramme", "किलो", "किग्रा", "किलोग्राम", "केजी")
_reg("mg", "mass", "0.001", "milligram", "milligrams", "मिग्रा", "मि.ग्रा")
_reg("ml", "volume", "1", "mls", "millilitre", "milliliter", "millilitres", "milliliters", "मिली", "मि.ली", "मिलीलीटर", "एमएल")
_reg("l", "volume", "1000", "lt", "ltr", "ltrs", "litre", "liter", "litres", "liters", "लीटर", "लिटर", "ली")
_reg("pcs", "count", "1", "pc", "pce", "piece", "pieces", "unit", "units", "nos", "no", "no.", "count", "ct", "pcs.", "पीस", "नग", "अदद", "टुकड़े")
_reg("dozen", "count", "12", "doz", "dz", "dozens", "दर्जन")
_reg("pair", "count", "2", "pairs")

_UNIT_ALT = "|".join(sorted((re.escape(k) for k in _UNIT_DEFS), key=len, reverse=True))
_QTY_RE = re.compile(rf"(?<![\w.])(?P<num>{_NUM_BODY}|\.\d+)\s*(?P<unit>{_UNIT_ALT})(?![A-Za-zऀ-ॿ])", re.IGNORECASE)


@dataclass(frozen=True)
class Quantity:
    value: Decimal
    unit: str   # canonical unit: g kg mg ml l pcs dozen pair
    dim: str    # mass | volume | count
    base: Decimal  # value in base unit (g, ml, pcs)

    def __str__(self) -> str:
        return f"{self.value.normalize():f} {self.unit}"


def normalize_unit(token: str) -> Optional[str]:
    d = _UNIT_DEFS.get(token.strip().lower())
    return d[0] if d else None


def make_quantity(value: Decimal, unit: str) -> Optional[Quantity]:
    d = _UNIT_DEFS.get(unit.strip().lower())
    if not d:
        return None
    canon, dim, factor = d
    return Quantity(value, canon, dim, value * factor)


_SPOKEN: dict[str, Decimal] = {}
for _w, _v in {
    "aadha": "0.5", "adha": "0.5", "aadhaa": "0.5", "half": "0.5", "आधा": "0.5", "आधी": "0.5", "aadhi": "0.5",
    "paav": "0.25", "pav": "0.25", "paao": "0.25", "पाव": "0.25", "quarter": "0.25",
    "sawa": "1.25", "सवा": "1.25", "dedh": "1.5", "derh": "1.5", "डेढ़": "1.5", "डेढ": "1.5",
    "dhai": "2.5", "adhai": "2.5", "ढाई": "2.5", "dhaai": "2.5",
    "ek": "1", "एक": "1", "one": "1", "do": "2", "दो": "2", "two": "2", "teen": "3", "तीन": "3", "three": "3",
    "char": "4", "चार": "4", "four": "4", "paanch": "5", "panch": "5", "पांच": "5", "पाँच": "5", "five": "5",
    "chhe": "6", "chhah": "6", "छह": "6", "six": "6", "saat": "7", "सात": "7", "seven": "7",
    "aath": "8", "आठ": "8", "eight": "8", "nau": "9", "नौ": "9", "nine": "9", "das": "10", "दस": "10", "ten": "10",
}.items():
    _SPOKEN[_w] = Decimal(_v)
_SPOKEN_ALT = "|".join(sorted((re.escape(k) for k in _SPOKEN), key=len, reverse=True))
_SPOKEN_QTY_RE = re.compile(rf"(?<![\w])(?P<w>{_SPOKEN_ALT})\s+(?P<unit>{_UNIT_ALT})(?![A-Za-zऀ-ॿ])", re.IGNORECASE)
_PAV_ALONE = re.compile(r"(?<![\w])(paav|pav|पाव)(?![\wऀ-ॿ])", re.IGNORECASE)


def find_quantities(text: str) -> list[Quantity]:
    t = to_ascii_digits(unicodedata.normalize("NFKC", text))
    out: list[tuple[int, Quantity]] = []
    for m in _QTY_RE.finditer(t):
        raw = m.group("num")
        val = parse_number("0" + raw if raw.startswith(".") else raw)
        if val is None:
            continue
        q = make_quantity(val, m.group("unit"))
        if q:
            out.append((m.start(), q))
    for m in _SPOKEN_QTY_RE.finditer(t):
        q = make_quantity(_SPOKEN[m.group("w").lower()], m.group("unit"))
        if q and not any(abs(p - m.start()) < 3 for p, _ in out):
            out.append((m.start(), q))
    out.sort(key=lambda x: x[0])
    return [q for _, q in out]


def parse_quantity(text: str) -> Optional[Quantity]:
    """First quantity: '500 ml', '1.5L', 'aadha kilo', 'दो लीटर', '2 dozen', 'paav'."""
    qs = find_quantities(text)
    if qs:
        return qs[0]
    if _PAV_ALONE.search(text):
        return make_quantity(Decimal("250"), "g")
    return None


def quantity_equal(a: Optional[Quantity], b: Optional[Quantity]) -> bool:
    if a is None or b is None or a.dim != b.dim:
        return False
    return abs(a.base - b.base) <= Decimal("0.0001")


@dataclass(frozen=True)
class PackSize:
    count: int
    each: Optional[Quantity]
    total: Optional[Quantity]

    def __str__(self) -> str:
        return f"{self.count} x {self.each}" if self.each else f"pack of {self.count}"


_X = r"[x×*✕]"
_PACK_A = re.compile(rf"(?<![\w.])(?P<n>\d{{1,3}})\s*{_X}\s*(?P<q>{_NUM_BODY}\s*(?:{_UNIT_ALT}))(?![A-Za-zऀ-ॿ])", re.IGNORECASE)
_PACK_B = re.compile(rf"(?<![\w.])(?P<q>{_NUM_BODY}\s*(?:{_UNIT_ALT}))\s*{_X}\s*(?P<n>\d{{1,3}})(?![\d\w])", re.IGNORECASE)
_PACK_C = re.compile(
    r"(?:pack\s+of|set\s+of|combo\s+of|box\s+of|case\s+of|bundle\s+of|पैक\s+ऑफ़?)\s*(?P<n1>\d{1,3})|(?<![\w.])(?P<n2>\d{1,3})\s*[- ]?\s*(?:pack|pk|pcs\s+pack|पैक)(?![A-Za-z])|(?<![\w.])(?P<n3>\d{1,3})\s*(?:in\s*1)",
    re.IGNORECASE,
)


def parse_pack(text: str) -> Optional[PackSize]:
    """Pack size: '6x200ml', '6 × 200 ml', '500 g x 2', 'pack of 6', '3-pack'."""
    t = to_ascii_digits(unicodedata.normalize("NFKC", text))
    for rx in (_PACK_A, _PACK_B):
        m = rx.search(t)
        if m:
            q = parse_quantity(m.group("q"))
            n = int(m.group("n"))
            if q and n >= 1:
                return PackSize(n, q, Quantity(q.value * n, q.unit, q.dim, q.base * n))
    m = _PACK_C.search(t)
    if m:
        n = int(m.group("n1") or m.group("n2") or m.group("n3"))
        if n >= 1:
            each = parse_quantity(t)
            total = Quantity(each.value * n, each.unit, each.dim, each.base * n) if each else None
            return PackSize(n, each, total)
    return None


def pack_equal(a: Optional[PackSize], b: Optional[PackSize]) -> bool:
    if a is None or b is None or a.count != b.count:
        return False
    if a.each is None or b.each is None:
        return True
    return quantity_equal(a.each, b.each)


# --------------------------------------------------------------------------
# drug strength
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Strength:
    value: Decimal
    unit: str  # mg | mcg | iu | pct | g

    @property
    def key(self) -> tuple[str, Decimal]:
        """Comparable key: mass strengths in mcg; IU and % separate."""
        if self.unit == "mg":
            return ("mass", self.value * 1000)
        if self.unit == "mcg":
            return ("mass", self.value)
        if self.unit == "g":
            return ("mass", self.value * 1000000)
        return (self.unit, self.value)

    def __str__(self) -> str:
        return f"{self.value.normalize():f} {self.unit}"


_STRENGTH_RE = re.compile(
    r"(?<![\w.])(?P<num>\d+(?:\.\d+)?)\s*(?P<unit>mg|mcg|µg|μg|ug|iu|i\.u\.|%)(?![A-Za-z])",
    re.IGNORECASE,
)


def parse_strengths(text: str) -> list[Strength]:
    """Drug strengths: 500 mg, 650mg, 10 mcg, 1000 IU, 0.1 %. Grams are not strengths here."""
    t = to_ascii_digits(unicodedata.normalize("NFKC", text))
    out = []
    for m in _STRENGTH_RE.finditer(t):
        u = m.group("unit").lower()
        u = {"µg": "mcg", "μg": "mcg", "ug": "mcg", "i.u.": "iu", "%": "pct"}.get(u, u)
        try:
            out.append(Strength(Decimal(m.group("num")), u))
        except InvalidOperation:
            pass
    return out


def strengths_equal(a: Iterable[Strength], b: Iterable[Strength]) -> bool:
    return sorted(s.key for s in a) == sorted(s.key for s in b)


# --------------------------------------------------------------------------
# text normalisation, Hindi / Hinglish product words
# --------------------------------------------------------------------------

# Hinglish and Devanagari product words -> English canonical token.
PRODUCT_WORDS: Mapping[str, str] = {
    "dudh": "milk", "doodh": "milk", "dood": "milk", "दूध": "milk", "दुध": "milk",
    "anda": "egg", "ande": "egg", "anday": "egg", "अंडा": "egg", "अंडे": "egg",
    "aata": "flour", "atta": "flour", "ata": "flour", "आटा": "flour", "maida": "refined", "मैदा": "refined",
    "chawal": "rice", "chaawal": "rice", "चावल": "rice",
    "dahi": "curd", "dahee": "curd", "दही": "curd", "yogurt": "curd", "yoghurt": "curd",
    "paneer": "paneer", "पनीर": "paneer", "makhan": "butter", "makkhan": "butter", "मक्खन": "butter",
    "ghee": "ghee", "घी": "ghee", "tel": "oil", "तेल": "oil",
    "cheeni": "sugar", "chini": "sugar", "चीनी": "sugar", "shakkar": "sugar", "शक्कर": "sugar",
    "namak": "salt", "नमक": "salt", "mirch": "chilli", "mirchi": "chilli", "मिर्च": "chilli", "chili": "chilli", "chilly": "chilli",
    "pyaz": "onion", "pyaaz": "onion", "pyaj": "onion", "प्याज": "onion", "प्याज़": "onion",
    "aloo": "potato", "alu": "potato", "आलू": "potato", "tamatar": "tomato", "टमाटर": "tomato",
    "gobhi": "cauliflower", "gobi": "cauliflower", "गोभी": "cauliflower", "palak": "spinach", "पालक": "spinach",
    "gajar": "carrot", "गाजर": "carrot", "adrak": "ginger", "अदरक": "ginger", "lahsun": "garlic", "lasun": "garlic", "लहसुन": "garlic",
    "nimbu": "lemon", "nimboo": "lemon", "नींबू": "lemon", "kela": "banana", "केला": "banana", "seb": "apple", "सेब": "apple",
    "aam": "mango", "आम": "mango", "santra": "orange", "santara": "orange", "संतरा": "orange",
    "paani": "water", "pani": "water", "पानी": "water", "chai": "tea", "चाय": "tea", "patti": "leaf", "पत्ती": "leaf",
    "coffee": "coffee", "kaafi": "coffee", "कॉफी": "coffee", "kafi": "coffee",
    "daal": "dal", "dal": "dal", "दाल": "dal", "rajma": "rajma", "chana": "chickpea", "चना": "chickpea",
    "murgi": "chicken", "murga": "chicken", "मुर्गा": "chicken", "chicken": "chicken", "चिकन": "chicken",
    "machhli": "fish", "machli": "fish", "मछली": "fish", "mutton": "mutton", "gosht": "mutton", "मटन": "mutton",
    "bread": "bread", "ब्रेड": "bread", "biscuit": "biscuit", "बिस्कुट": "biscuit",
    "sabun": "soap", "साबुन": "soap", "shampoo": "shampoo", "शैंपू": "shampoo", "toothpaste": "toothpaste", "manjan": "toothpaste",
    "dawai": "medicine", "dawa": "medicine", "davai": "medicine", "दवा": "medicine", "दवाई": "medicine", "goli": "tablet", "गोली": "tablet",
    "tablet": "tablet", "tab": "tablet", "tabs": "tablet", "tablets": "tablet", "capsule": "capsule", "cap": "capsule", "caps": "capsule", "capsules": "capsule",
    "syrup": "syrup", "सिरप": "syrup",
    "kapda": "cloth", "कपड़ा": "cloth", "kurta": "kurta", "कुर्ता": "kurta", "jootey": "shoe", "joote": "shoe", "जूते": "shoe",
    "kala": "black", "काला": "black", "safed": "white", "सफेद": "white", "lal": "red", "लाल": "red",
    "neela": "blue", "nila": "blue", "नीला": "blue", "hara": "green", "हरा": "green", "peela": "yellow", "pila": "yellow", "पीला": "yellow",
    "gulabi": "pink", "गुलाबी": "pink", "bhura": "brown", "भूरा": "brown", "narangi": "orange", "नारंगी": "orange", "grey": "gray", "slate": "gray",
    "chota": "small", "chhota": "small", "छोटा": "small", "bada": "large", "बड़ा": "large", "medium": "medium", "madhyam": "medium",
    "taaza": "fresh", "tazaa": "fresh", "ताज़ा": "fresh", "taza": "fresh",
    "mithai": "sweet", "मिठाई": "sweet", "namkeen": "snack", "नमकीन": "snack",
    "shakahari": "veg", "शाकाहारी": "veg", "vegetarian": "veg", "veggie": "veg", "nonveg": "nonveg", "non-veg": "nonveg",
    "mansahari": "nonveg", "मांसाहारी": "nonveg", "nonvegetarian": "nonveg",
}

STOPWORDS = frozenset(
    "a an the of and or with for to in on at by from pack packs pcs pc piece pieces unit units buy order get "
    "me my please want need some add cart ka ki ke ko se aur mujhe chahiye chahie dena do de lo la "
    "ek kuch wala wali vala vali ek ki liye lie hai hain ho of one new best offer".split()
)

_TOKEN_RE = re.compile(r"[\wऀ-ॿ]+", re.UNICODE)


def _singular(tok: str) -> str:
    if len(tok) > 4 and tok.endswith("ies"):
        return tok[:-3] + "y"
    if len(tok) > 4 and tok.endswith("oes"):
        return tok[:-2]
    if len(tok) > 3 and tok.endswith("s") and not tok.endswith(("ss", "us", "is")):
        return tok[:-1]
    return tok


def normalize_text(text: str) -> str:
    t = unicodedata.normalize("NFKC", text).lower()
    return to_ascii_digits(t)


def canonical_tokens(text: str, *, keep_stopwords: bool = False) -> list[str]:
    """Lowercase, map Hindi/Hinglish product words to English, singularise, drop stopwords.

    Units and numbers are kept as plain tokens ('500', 'ml'); callers strip them
    via strip_quantity_text() when comparing names.
    """
    out = []
    norm = re.sub(r"\bnon[\s-]*veg(?:etarian)?\b|\bनॉन[\s-]*वेज\b", "nonveg", normalize_text(text))
    for raw in _TOKEN_RE.findall(norm):
        tok = PRODUCT_WORDS.get(raw) or PRODUCT_WORDS.get(_singular(raw)) or _singular(raw)
        tok = PRODUCT_WORDS.get(tok, tok)
        if not keep_stopwords and tok in STOPWORDS:
            continue
        out.append(tok)
    return out


_STRIP_QTY = re.compile(
    rf"(?:{_NUM_BODY}|\.\d+)\s*(?:{_UNIT_ALT}|mg|mcg|µg|μg|iu|%)(?![A-Za-zऀ-ॿ])|{_X}\s*\d+|\d+\s*{_X}|(?:pack|set|combo)\s+of\s+\d+|\b\d+\s*-?\s*pack\b",
    re.IGNORECASE,
)


def strip_quantity_text(text: str) -> str:
    """Remove quantity / pack / strength fragments so what is left is the product name."""
    t = to_ascii_digits(unicodedata.normalize("NFKC", text))
    return _STRIP_QTY.sub(" ", t)


def name_tokens(text: str) -> frozenset[str]:
    return frozenset(t for t in canonical_tokens(strip_quantity_text(text)) if not t.isdigit())


# --------------------------------------------------------------------------
# node access helpers (FormGraph Node, dict, or any object with the same names)
# --------------------------------------------------------------------------

def nget(node, name: str, default=None):
    """Read a Node field from a dataclass/object/dict without caring which."""
    if isinstance(node, Mapping):
        v = node.get(name, default)
    else:
        v = getattr(node, name, default)
    return default if v is None else v


def node_text(node, limit: int = 200) -> str:
    """Visible text of a node, bounded. text > label > aria > title > placeholder."""
    for f in ("text", "label", "aria", "title", "placeholder"):
        v = nget(node, f, "")
        if isinstance(v, str) and v.strip():
            return " ".join(v.split())[:limit]
    return ""


def path_parts(nid: str) -> list[str]:
    return [p for p in str(nid).split("/") if p]


def parent_path(nid: str) -> str:
    """Parent of a node path 'a/b/c#2' -> 'a/b'. Paths are '/'-joined; a trailing '#n' is a text-run index."""
    s = str(nid).rsplit("#", 1)[0]
    return s.rsplit("/", 1)[0] if "/" in s else ""


def is_under(nid: str, ancestor: str) -> bool:
    return bool(ancestor) and (str(nid).startswith(ancestor + "/") or str(nid).startswith(ancestor + "#"))


def seg_tag(segment: str) -> str:
    """'li[3]' -> 'li'; 'div.item' -> 'div'; '#id' -> ''."""
    m = re.match(r"[A-Za-z][A-Za-z0-9-]*", segment)
    return m.group(0).lower() if m else ""
