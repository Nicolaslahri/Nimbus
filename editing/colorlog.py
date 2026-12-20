"""Log footage and selective colour.

  detect     what colour profile each clip is in (S-Log3, C-Log, V-Log, D-Log, F-Log, Apple Log, LogC, HLG, PQ, or plain
             Rec.709), from the file's own tags and names, and whether a conversion LUT is on it already.
  convert    put log or HDR clips on the Rec.709 look: the camera maker's own LUT from ~/Videos/Nimbus/LUTs when there
             is one, else a conversion LUT we generate from the published log curve (a clean technical starting point).
  balance    white balance per shot: measure each clip, set Lumetri Temperature and Tint so mixed lighting comes out
             neutral (or so every shot matches one reference). Says when a shot is too colourful to judge.
  selective  "make the sky bluer", "desaturate the greens", "warm the skin slightly": a hue-limited 3D LUT built in
             plain Python (soft hue window, saturation gate, optional brightness gate) and set as the Lumetri Look.

Everything that decides something is plain Python and tested without Premiere: profile detection, curves, gamut
matrices, the .cube writer, the hue-window maths, the request parser and the white-balance estimate. The Premiere side is
integrations/premiere/panel/src/host/nimbus/colorlog.jsx (nimbusColorlog*): one call reads, one call writes and reads
every value back. A LUT slot is two Lumetri properties (a hidden path and a dropdown index), set by _nimbusLutSet in
host/nimbus/lut.jsx and read back; when the readback does not name the file the answer says "unverified" (never "done")
and tells the user exactly where the LUT is and which Lumetri control to point at it.
Transfer curves are the published camera formulas (Sony, Panasonic, DJI, Fujifilm, Apple, ARRI, Canon, ITU).
"""
from __future__ import annotations

import colorsys
import hashlib
import json
import math
import os
import re
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from .core import NeedsApproval, SkillError, command, tool, track as parse_track

LIBRARY = Path(os.environ.get("NIMBUS_LUT_DIR") or Path.home() / "Videos" / "Nimbus" / "LUTs")
GEN_FOLDER = "Nimbus Generated"
LUT_SIZE = 33
ASK_OVER = 6            # changing more clips than this asks first
WB_MAX_TEMP = 50.0      # Lumetri sliders are +-100; one auto step never goes past this
WB_MAX_TINT = 40.0
K_TEMP = 120.0          # slider points per unit of ln(red/blue) cast
K_TINT = 110.0          # slider points per unit of ln(green/sqrt(red*blue)) cast
SAMPLE_AT = (0.2, 0.5, 0.8)   # fractions of a clip's used source range that get measured


# ================================================================ colour maths (pure)

def clamp(v, lo=0.0, hi=1.0):
    return lo if v < lo else hi if v > hi else v


def smoothstep(a, b, x):
    if b == a:
        return 1.0 if x >= b else 0.0
    t = clamp((x - a) / (b - a))
    return t * t * (3 - 2 * t)


def mat_inv(m):
    (a, b, c), (d, e, f), (g, h, i) = m
    det = a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)
    return [[(e * i - f * h) / det, (c * h - b * i) / det, (b * f - c * e) / det],
            [(f * g - d * i) / det, (a * i - c * g) / det, (c * d - a * f) / det],
            [(d * h - e * g) / det, (b * g - a * h) / det, (a * e - b * d) / det]]


def mat_mul(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)] for i in range(3)]


def mat_vec(m, v):
    return (m[0][0] * v[0] + m[0][1] * v[1] + m[0][2] * v[2],
            m[1][0] * v[0] + m[1][1] * v[1] + m[1][2] * v[2],
            m[2][0] * v[0] + m[2][1] * v[1] + m[2][2] * v[2])


D65 = (0.3127, 0.3290)
# CIE xy of red, green, blue (and the white point) for each camera gamut.
PRIMARIES = {
    "rec709": ((0.640, 0.330), (0.300, 0.600), (0.150, 0.060), D65),
    "rec2020": ((0.708, 0.292), (0.170, 0.797), (0.131, 0.046), D65),
    "sgamut3cine": ((0.766, 0.275), (0.225, 0.800), (0.089, -0.087), D65),
    "vgamut": ((0.730, 0.280), (0.165, 0.840), (0.100, -0.030), D65),
    "cinemagamut": ((0.740, 0.270), (0.170, 1.140), (0.080, -0.100), D65),
    "dgamut": ((0.710, 0.310), (0.210, 0.880), (0.090, -0.080), D65),
    "awg3": ((0.684, 0.313), (0.221, 0.848), (0.0861, -0.102), D65),
}


def rgb_to_xyz(name: str):
    """3x3 matrix from a gamut's linear RGB to XYZ, built from its primaries and white point."""
    r, g, b, w = PRIMARIES[name]
    cols = [[x / y, 1.0, (1 - x - y) / y] for x, y in (r, g, b)]
    m = [[cols[j][i] for j in range(3)] for i in range(3)]
    wx = (w[0] / w[1], 1.0, (1 - w[0] - w[1]) / w[1])
    s = mat_vec(mat_inv(m), wx)
    return [[m[i][j] * s[j] for j in range(3)] for i in range(3)]


_MATRICES: dict = {}


def gamut_to_709(name: str):
    """Linear RGB in the named gamut -> linear Rec.709."""
    if name not in _MATRICES:
        _MATRICES[name] = mat_mul(mat_inv(rgb_to_xyz("rec709")), rgb_to_xyz(name))
    return _MATRICES[name]


# ---- transfer curves: encoded value 0..1 -> scene-linear (0.18 = mid grey)

def slog3(x):
    if x >= 171.2102946929 / 1023.0:
        return 10 ** ((x * 1023.0 - 420.0) / 261.5) * (0.18 + 0.01) - 0.01
    return (x * 1023.0 - 95.0) * 0.01125 / (171.2102946929 - 95.0)


def vlog(x):
    if x < 0.181:
        return (x - 0.125) / 5.6
    return 10 ** ((x - 0.598206) / 0.241514) - 0.00873


def clog(x):
    """Canon Log (C-Log1)."""
    if x < 0.12512248:
        return -(10 ** ((0.12512248 - x) / 0.45310179) - 1) / 10.1596
    return (10 ** ((x - 0.12512248) / 0.45310179) - 1) / 10.1596


def clog3(x):
    if x < 0.097465473:
        return -(10 ** ((0.12783901 - x) / 0.36726845) - 1) / 14.98325
    if x <= 0.15277891:
        return (x - 0.12512219) / 1.9754798
    return (10 ** ((x - 0.12240537) / 0.36726845) - 1) / 14.98325


def dlog(x):
    if x <= 0.14:
        return (x - 0.0929) / 6.025
    return (10 ** (3.89616 * x - 2.27752) - 0.0108) / 0.9892


def flog(x):
    if x >= 0.100686685370811:
        return (10 ** ((x - 0.790453) / 0.344676) - 0.009468) / 0.555556
    return (x - 0.092864) / 8.52


def applelog(x):
    r0, rt, c, beta, gamma, delta = -0.05641088, 0.01, 47.28711236, 0.00964052, 0.08550479, 0.69336945
    pt = c * (rt - r0) ** 2
    if x >= pt:
        return 2 ** ((x - delta) / gamma) - beta
    return math.sqrt(max(x, 0.0) / c) + r0


def logc3(x):
    cut, a, b, c, d, e, f = 0.010591, 5.555556, 0.052272, 0.247190, 0.385537, 5.367655, 0.092809
    if x > e * cut + f:
        return (10 ** ((x - d) / c) - b) / a
    return (x - f) / e


def hlg(x):
    """BT.2100 HLG inverse OETF (scene light, 1.0 = peak)."""
    a = 0.17883277
    b = 1 - 4 * a
    c = 0.5 - a * math.log(4 * a)
    return x * x / 3 if x <= 0.5 else (math.exp((x - c) / a) + b) / 12


def pq(x):
    """ST 2084 EOTF: display light as a fraction of 10,000 nits."""
    m1, m2 = 2610 / 16384, 2523 / 4096 * 128
    c1, c2, c3 = 3424 / 4096, 2413 / 4096 * 32, 2392 / 4096 * 32
    p = max(x, 0.0) ** (1 / m2)
    return (max(p - c1, 0.0) / (c2 - c3 * p)) ** (1 / m1)


def rec709_oetf(v):
    v = max(v, 0.0)
    return 4.5 * v if v < 0.018 else 1.099 * v ** 0.45 - 0.099


def rec709_inverse(v):
    return v / 4.5 if v < 0.081 else ((v + 0.099) / 1.099) ** (1 / 0.45)


def shoulder(x, knee=0.6):
    """Linear below the knee, then a smooth roll-off that never passes 1."""
    if x <= knee:
        return x
    return knee + (1 - knee) * (1 - math.exp(-(x - knee) / (1 - knee)))


def display(lin, exposure=1.0, contrast=1.08):
    """Scene-linear -> Rec.709 display value: exposure, a mild contrast about mid grey, highlight shoulder, OETF."""
    x = max(lin * exposure, 0.0)
    if x > 0:
        x = 0.18 * (x / 0.18) ** contrast
    return rec709_oetf(shoulder(x))


# ================================================================ profiles and detection (pure)

@dataclass(frozen=True)
class Profile:
    key: str
    label: str
    kind: str                  # log | hdr | sdr
    maker: str = ""
    curve: object = None       # encoded -> scene linear; None = we have no built-in curve
    gamut: str = "rec709"
    exposure: float = 1.0
    lut_words: tuple = ()      # words an official conversion LUT's file name carries
    confidence: str = ""       # tagged | named | guess | assumed


PROFILES = {
    "slog3": Profile("slog3", "Sony S-Log3", "log", "Sony", slog3, "sgamut3cine", 1.0, ("slog3", "sgamut3", "s-log3")),
    "slog2": Profile("slog2", "Sony S-Log2", "log", "Sony", None, "sgamut3cine", 1.0, ("slog2", "s-log2")),
    "clog3": Profile("clog3", "Canon Log 3", "log", "Canon", clog3, "cinemagamut", 1.0, ("clog3", "canonlog3", "c-log3")),
    "clog": Profile("clog", "Canon Log", "log", "Canon", clog, "cinemagamut", 1.0, ("clog", "canonlog", "c-log")),
    "vlog": Profile("vlog", "Panasonic V-Log", "log", "Panasonic", vlog, "vgamut", 1.0, ("vlog", "v-log", "vgamut")),
    "dlog": Profile("dlog", "DJI D-Log", "log", "DJI", dlog, "dgamut", 1.0, ("dlog", "d-log")),
    "flog": Profile("flog", "Fujifilm F-Log", "log", "Fujifilm", flog, "rec2020", 1.0, ("flog", "f-log")),
    "applelog": Profile("applelog", "Apple Log", "log", "Apple", applelog, "rec2020", 1.0, ("applelog", "apple log")),
    "logc": Profile("logc", "ARRI LogC", "log", "ARRI", logc3, "awg3", 1.0, ("logc", "log-c", "awg")),
    "nlog": Profile("nlog", "Nikon N-Log", "log", "Nikon", None, "rec2020", 1.0, ("nlog", "n-log")),
    "redlog": Profile("redlog", "RED Log3G10", "log", "RED", None, "rec2020", 1.0, ("log3g10", "redlog")),
    "braw": Profile("braw", "Blackmagic Film", "log", "Blackmagic", None, "rec709", 1.0, ("bmdfilm", "blackmagic")),
    "hlg": Profile("hlg", "HLG (HDR)", "hdr", "", hlg, "rec2020", 3.0, ("hlg",)),
    "pq": Profile("pq", "PQ / HDR10", "hdr", "", pq, "rec2020", 0.8 * 10000 / 203, ("st2084", "hdr10", "rec2100pq")),
    "sdr": Profile("sdr", "Rec.709", "sdr", "", None, "rec709", 1.0, ()),
}

# Name hints, strongest first. Bare "vlog"/"clog" are plain words (a vlog is a video diary), so a file name must carry a
# separator or a suffix; the file's own metadata may use the loose spelling.
_STRONG = [
    ("slog3", r"s[-_ ]?log[-_ ]?3|s[-_ ]?gamut[-_ ]?3"),
    ("slog2", r"s[-_ ]?log[-_ ]?2"),
    ("clog3", r"c[-_ ]?log[-_ ]?3|canon[-_ ]?log[-_ ]?3"),
    ("clog", r"c[-_]log(?:[-_ ]?[12])?|canon[-_ ]?log(?![-_ ]?3)"),
    ("vlog", r"v[-_]log(?:[-_ ]?l)?|v[-_ ]?gamut|vlog[-_ ]?l"),
    ("dlog", r"d[-_ ]?log(?:[-_ ]?m)?|d[-_ ]?gamut"),
    ("flog", r"f[-_ ]?log(?:[-_ ]?2)?|f[-_ ]?gamut"),
    ("applelog", r"apple[-_ ]?log"),
    ("logc", r"log[-_ ]?c(?:3|4)?(?![a-z])|arri[-_ ]?wide[-_ ]?gamut"),
    ("nlog", r"n[-_]log|nikon[-_ ]?log"),
    ("redlog", r"log3g10|red[-_ ]?wide[-_ ]?gamut"),
    ("braw", r"bmd[-_ ]?film|blackmagic[-_ ]?film"),
]
_LOOSE = [("vlog", r"v-?log"), ("clog", r"c-?log"), ("nlog", r"n-?log")]   # only in a file's metadata
_HLG = re.compile(r"arib-std-b67|(?<![a-z])hlg(?![a-z])", re.I)
_PQ = re.compile(r"smpte2084|(?<![a-z])st[ -]?2084|hdr10(?![0-9])", re.I)
_CAMERA = [("applelog", r"iphone\s*(?:1[5-9]|[2-9]\d)\s*pro")]


def detect_profile(blob: str = "", name: str = "") -> Profile:
    """The colour profile a clip is in. blob: the file's ffmpeg/ffprobe report (tags and stream line); name: its path.
    Tags beat names; a name only counts when it spells a profile out."""
    blob = "\n".join(l for l in str(blob).splitlines() if not l.startswith("Input #"))   # that line quotes the file name
    name = str(name).replace("\\", "/")
    text = f"{blob}\n{name}".lower()
    if _PQ.search(blob):
        return _with(PROFILES["pq"], "tagged")
    if _HLG.search(blob):
        return _with(PROFILES["hlg"], "tagged")
    for key, rx in _STRONG + _LOOSE:
        if re.search(r"(?<![a-z])(?:" + rx + r")", blob.lower()):
            return _with(PROFILES[key], "tagged")
    base = os.path.basename(str(name)).lower()
    folder = str(name).lower()
    for key, rx in _STRONG:
        if re.search(r"(?<![a-z])(?:" + rx + r")(?![a-z0-9]{3})", base) or re.search(r"/(?:" + rx + r")/", folder):
            return _with(PROFILES[key], "named")
    if _PQ.search(base) or _HLG.search(base):
        return _with(PROFILES["pq" if _PQ.search(base) else "hlg"], "named")
    # an iPhone Pro movie in BT.2020 with no transfer tag is how Apple Log is written
    if re.search(_CAMERA[0][1], text) and "bt2020" in text:
        return _with(PROFILES["applelog"], "guess")
    return _with(PROFILES["sdr"], "assumed")


def _with(p: Profile, confidence: str) -> Profile:
    return Profile(**{**p.__dict__, "confidence": confidence})


def profile_by_name(text: str) -> Profile | None:
    """'slog3', 'S-Log3', 'v log', 'hlg', 'apple log', 'rec709' -> Profile."""
    t = re.sub(r"[^a-z0-9]", "", str(text or "").lower())
    if t in ("", "auto"):
        return None
    if t in ("rec709", "sdr", "709"):
        return PROFILES["sdr"]
    aliases = {"slog": "slog3", "clog1": "clog", "canonlog": "clog", "canonlog3": "clog3", "logc3": "logc", "arri": "logc",
               "hdr": "hlg", "hdr10": "pq", "st2084": "pq", "djilog": "dlog", "dlogm": "dlog", "vlogl": "vlog"}
    t = aliases.get(t, t)
    return PROFILES.get(t)


# ================================================================ LUT files (pure)

def write_cube(path, fn, size: int = LUT_SIZE, title: str = "Nimbus") -> str:
    """Write a 3D .cube (red changes fastest). fn(r, g, b) -> (r, g, b), all 0..1."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    top = size - 1
    lines = [f'TITLE "{title}"', f"LUT_3D_SIZE {size}", "DOMAIN_MIN 0.0 0.0 0.0", "DOMAIN_MAX 1.0 1.0 1.0"]
    for bi in range(size):
        for gi in range(size):
            for ri in range(size):
                o = fn(ri / top, gi / top, bi / top)
                lines.append("%.6f %.6f %.6f" % tuple(clamp(c) for c in o))
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="ascii")
    os.replace(tmp, path)
    return str(path)


def read_cube(path) -> tuple[int, list]:
    size, rows = 0, []
    for line in Path(path).read_text(encoding="ascii", errors="replace").splitlines():
        p = line.split()
        if not p or p[0].startswith("#"):
            continue
        if p[0] == "LUT_3D_SIZE":
            size = int(p[1])
        elif len(p) == 3 and re.match(r"-?[\d.]", p[0]):
            rows.append(tuple(float(x) for x in p))
    if not size or len(rows) != size ** 3:
        raise SkillError(f"{os.path.basename(str(path))} is not a valid 3D .cube LUT")
    return size, rows


def lookup(lut: tuple[int, list], rgb) -> tuple:
    """Trilinear lookup into a read_cube() result (used to check LUTs without a renderer)."""
    n, rows = lut
    pos = [clamp(c) * (n - 1) for c in rgb]
    i0 = [min(int(p), n - 2) for p in pos]
    f = [p - i for p, i in zip(pos, i0)]
    out = [0.0, 0.0, 0.0]
    for db in (0, 1):
        for dg in (0, 1):
            for dr in (0, 1):
                w = (f[0] if dr else 1 - f[0]) * (f[1] if dg else 1 - f[1]) * (f[2] if db else 1 - f[2])
                row = rows[(i0[2] + db) * n * n + (i0[1] + dg) * n + i0[0] + dr]
                for k in range(3):
                    out[k] += w * row[k]
    return tuple(out)


def convert_fn(profile: Profile, size: int = LUT_SIZE):
    """A function (r,g,b)->(r,g,b) taking this profile's encoded footage to Rec.709 display. Per-channel decoding
    is tabulated once per grid point, which keeps a 33-point LUT well under a second."""
    if profile.curve is None:
        raise SkillError(f"{profile.label} has no built-in curve; put the official conversion LUT in {LIBRARY}")
    top = size - 1
    table = {}
    m = gamut_to_709(profile.gamut)

    def conv(r, g, b):
        v = []
        for c in (r, g, b):
            k = round(c * top)
            if abs(c * top - k) < 1e-6:
                if k not in table:
                    table[k] = profile.curve(k / top)
                v.append(table[k])
            else:
                v.append(profile.curve(c))
        lin = mat_vec(m, v)
        return tuple(display(x, profile.exposure) for x in lin)
    return conv


def pixel_to_display(profile: Profile, rgb) -> tuple:
    """One encoded pixel -> Rec.709 display value (identity for SDR)."""
    if profile.kind == "sdr" or profile.curve is None:
        return tuple(rgb)
    return convert_fn(profile)(*rgb)


# ---- selective colour

# hue (degrees, 0 = red, 120 = green, 240 = blue), full-weight half width, feather, saturation gate, brightness gate
RANGES = {
    "red": dict(hue=0, half=14, feather=26, sat=(0.10, 0.25)),
    "orange": dict(hue=30, half=10, feather=22, sat=(0.10, 0.25)),
    "yellow": dict(hue=58, half=12, feather=24, sat=(0.10, 0.25)),
    "green": dict(hue=125, half=28, feather=30, sat=(0.08, 0.22)),
    "foliage": dict(hue=95, half=30, feather=28, sat=(0.08, 0.22)),
    "aqua": dict(hue=180, half=14, feather=26, sat=(0.08, 0.22)),
    "water": dict(hue=195, half=16, feather=26, sat=(0.08, 0.22), lum=(0.10, 0.3)),
    "blue": dict(hue=228, half=18, feather=30, sat=(0.10, 0.25)),
    "sky": dict(hue=210, half=20, feather=28, sat=(0.08, 0.2), lum=(0.30, 0.50)),
    "purple": dict(hue=275, half=14, feather=26, sat=(0.10, 0.25)),
    "magenta": dict(hue=318, half=16, feather=28, sat=(0.10, 0.25)),
    # skin sits in a narrow orange band at moderate saturation and mid-to-light brightness
    "skin": dict(hue=24, half=9, feather=16, sat=(0.12, 0.26), sat_top=(0.62, 0.85), lum=(0.22, 0.38)),
}
COLOR_HUES = {"red": 0, "orange": 30, "yellow": 58, "green": 125, "aqua": 180, "cyan": 180, "teal": 185, "blue": 235,
              "purple": 275, "magenta": 318, "pink": 335}
RANGE_WORDS = [  # spoken word -> range (longest phrases first)
    ("skin tones", "skin"), ("skin tone", "skin"), ("skintones", "skin"), ("skin", "skin"), ("faces", "skin"), ("face", "skin"),
    ("complexion", "skin"), ("skies", "sky"), ("sky", "sky"),
    ("foliage", "foliage"), ("grass", "foliage"), ("trees", "foliage"), ("leaves", "foliage"), ("plants", "foliage"),
    ("vegetation", "foliage"), ("greens", "green"), ("green", "green"), ("ocean", "water"), ("water", "water"), ("sea", "water"),
    ("blues", "blue"), ("blue", "blue"), ("reds", "red"), ("red", "red"), ("oranges", "orange"), ("orange", "orange"),
    ("yellows", "yellow"), ("yellow", "yellow"), ("purples", "purple"), ("purple", "purple"), ("magentas", "magenta"),
    ("magenta", "magenta"), ("cyans", "aqua"), ("cyan", "aqua"), ("aquas", "aqua"), ("aqua", "aqua"), ("teals", "aqua"),
    ("teal", "aqua"),
]
TARGET_ALT = "|".join(re.escape(w) for w, _ in RANGE_WORDS)


def hue_distance(a: float, b: float) -> float:
    d = abs(a - b) % 360
    return 360 - d if d > 180 else d


def hue_toward(frm: float, to: float) -> float:
    """Signed shortest turn from one hue to another, in degrees."""
    return (to - frm + 540) % 360 - 180


def range_weight(name: str, r: float, g: float, b: float) -> float:
    """0..1: how much this pixel belongs to the named colour range. Greys always give 0."""
    spec = RANGES[name]
    mx, mn = max(r, g, b), min(r, g, b)
    if mx <= 1e-6:
        return 0.0
    sat = (mx - mn) / mx
    h, _s, v = colorsys.rgb_to_hsv(r, g, b)
    d = hue_distance(h * 360, spec["hue"])
    w = 1.0 if d <= spec["half"] else 0.5 + 0.5 * math.cos(math.pi * min(1.0, (d - spec["half"]) / spec["feather"]))
    w *= smoothstep(*spec["sat"], sat)
    if "sat_top" in spec:
        w *= 1 - smoothstep(*spec["sat_top"], sat)
    if "lum" in spec:
        w *= smoothstep(*spec["lum"], v)
    return w


@dataclass
class Adjust:
    target: str
    hue: float = 0.0      # degrees, positive = toward blue (red -> yellow -> green -> blue)
    sat: float = 0.0      # -1..+1 added to saturation (-0.5 = half as colourful)
    lum: float = 0.0      # -1..+1 brightness change
    label: str = ""

    def describe(self) -> str:
        bits = []
        if abs(self.hue) >= 0.5:
            bits.append(f"hue {self.hue:+.0f} deg")
        if abs(self.sat) >= 0.01:
            bits.append(f"saturation {self.sat * 100:+.0f}%")
        if abs(self.lum) >= 0.01:
            bits.append(f"brightness {self.lum * 100:+.0f}%")
        return f"{self.target}: " + (", ".join(bits) or "no change")


def _rotate_hue(r, g, b, deg):
    """Turn a colour about the grey axis (keeps brightness) by deg degrees."""
    a = math.radians(deg)
    c, s = math.cos(a), math.sin(a)
    k = 1 / 3
    q = math.sqrt(k)
    return (r * (c + (1 - c) * k) + g * ((1 - c) * k - q * s) + b * ((1 - c) * k + q * s),
            r * ((1 - c) * k + q * s) + g * (c + (1 - c) * k) + b * ((1 - c) * k - q * s),
            r * ((1 - c) * k - q * s) + g * ((1 - c) * k + q * s) + b * (c + (1 - c) * k))


def _luma(r, g, b):
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def selective_fn(adjusts: list[Adjust], amount: float = 1.0):
    """(r,g,b) -> (r,g,b) applying each adjustment inside its colour range only."""
    def fn(r, g, b):
        out = (r, g, b)
        for a in adjusts:
            w = range_weight(a.target, r, g, b) * amount     # judged on the original pixel
            if w <= 0.0005:
                continue
            o = out
            y0 = _luma(*o)
            if a.hue:
                o = _rotate_hue(*o, a.hue * w)
                o = tuple(c + (y0 - _luma(*o)) for c in o)
            if a.sat:
                y = _luma(*o)
                f = max(0.0, 1 + a.sat * w)
                o = tuple(y + (c - y) * f for c in o)
            if a.lum:
                f = 1 + a.lum * w
                o = tuple(c * f for c in o)
            out = tuple(clamp(c) for c in o)
        return out
    return fn


# ---- the spoken request -> adjustments

_STRENGTH = [(r"\b(?:slightly|a (?:little|bit|touch|tad)|little bit|subtly|gently|just a|barely|tiny bit|lightly)\b", 0.4),
             (r"\b(?:a lot|much|heavily|strongly|really|very|way|super|dramatically|hard)\b", 1.7),
             (r"\b(?:somewhat|moderately|fairly)\b", 0.7)]
_DESAT = r"\b(?:desaturate|desaturated|mute|muted|tone (?:it |them )?down|dull|drain|less saturated|reduce (?:the )?saturation|pull (?:all )?(?:the )?colou?r|remove (?:all )?(?:the )?colou?r|take (?:all )?(?:the )?colou?r|less colou?r)\b"
_SAT = r"\b(?:saturate|boost|pop|enrich|punch|richer|more saturated|intensify|vibrant|more colou?r|increase (?:the )?saturation)\b"
_BRIGHT = r"\b(?:brighten|lighten|brighter|lighter|lift)\b"
_DARK = r"\b(?:darken|darker|deepen|deeper|dim)\b"
_WARM = r"\b(?:warm|warmer|warmen)\b"
_COOL = r"\b(?:cool|cooler|cooled)\b"
_COMPARATIVE = {"redder": "red", "greener": "green", "bluer": "blue", "yellower": "yellow", "oranger": "orange",
                "purpler": "purple", "pinker": "pink", "tealer": "teal", "cyaner": "cyan"}
_FULL = r"\b(?:completely|fully|totally|entirely|all)\b"


def parse_request(text: str) -> list[Adjust]:
    """'make the sky bluer and desaturate the greens' -> [Adjust(sky...), Adjust(green...)]. Raises SkillError when a
    part of the request cannot be turned into a colour move."""
    t = re.sub(r"\s+", " ", str(text or "").lower().strip()).rstrip(".!?")
    if not t:
        raise SkillError("say what to change, for example: make the sky bluer")
    parts = [p.strip() for p in re.split(r"\s*(?:,|;|\band then\b|\bthen\b|\band\b|\bbut\b)\s*(?=\S)", t) if p.strip()]
    # "and" can sit inside a target ("skin and sky"): clauses with no verb inherit the previous clause's action
    out: list[Adjust] = []
    prev_target = None
    prev_clause = ""
    for p in parts:
        tm = re.search(r"\b(" + TARGET_ALT + r")\b", p)
        has_action = bool(re.search(_DESAT + "|" + _SAT + "|" + _BRIGHT + "|" + _DARK + "|" + _WARM + "|" + _COOL
                                    + r"|\b(?:more|less|toward|towards)\b|\b(?:" + "|".join(_COMPARATIVE) + r")\b", p))
        if tm and not has_action and prev_clause:
            p = prev_clause.split(" ", 1)[0] + " the " + p       # "desaturate the greens and blues"
        adj = _parse_clause(p, prev_target)
        out.append(adj)
        prev_target = adj.target
        prev_clause = p if has_action else prev_clause
    return out


def _range_for(word: str) -> str:
    for w, key in RANGE_WORDS:
        if w == word:
            return key
    return word


def _parse_clause(c: str, prev_target: str | None) -> Adjust:
    tm = re.search(r"\b(" + TARGET_ALT + r")\b", c)
    target = _range_for(tm.group(1)) if tm else prev_target
    if not target:
        raise SkillError(f'I could not tell which colours "{c}" means; say sky, skin, greens, blues, reds ...')
    k = 1.0
    for rx, val in _STRENGTH:
        if re.search(rx, c):
            k = val
            break
    pct = re.search(r"(\d+(?:\.\d+)?)\s*(?:%|percent)", c)
    if pct:
        k = clamp(float(pct.group(1)) / 50.0, 0.05, 2.0)
    cap = 5.0 if target == "skin" else 12.0          # biggest hue turn, degrees
    center = RANGES[target]["hue"]
    adj = Adjust(target)
    if re.search(_DESAT, c):
        adj.sat = -(1.0 if re.search(_FULL, c) or re.search(r"\b(?:drain|remove|pull|take)\b", c) else 0.5) * min(k, 1.9)
        adj.label = "desaturate"
    elif re.search(_SAT, c):
        adj.sat = 0.4 * k
        adj.label = "boost"
    elif re.search(_BRIGHT, c):
        adj.lum = 0.15 * k
        adj.label = "brighten"
    elif re.search(_DARK, c):
        adj.lum = -0.15 * k
        adj.sat = 0.1 * k if re.search(r"\b(?:deepen|deeper)\b", c) else 0.0
        adj.label = "darken"
    elif re.search(_WARM, c):
        turn = hue_toward(center, 40)
        adj.hue = math.copysign(min(cap, abs(turn)), turn) * min(k, 1.5)
        adj.sat = 0.08 * k
        adj.label = "warm"
    elif re.search(_COOL, c):
        turn = hue_toward(center, 215)
        adj.hue = math.copysign(min(cap, abs(turn)), turn) * min(k, 1.5)
        adj.sat = -0.05 * k
        adj.label = "cool"
    else:
        want = None
        for w, key in _COMPARATIVE.items():
            if re.search(r"\b" + w + r"\b", c):
                want = key
                break
        m = re.search(r"\b(?:more|less|toward|towards|into|to)\s+(red|orange|yellow|green|aqua|cyan|teal|blue|purple|magenta|pink)\b", c)
        if m and not want:
            want = m.group(1)
        if not want:      # "make the sky blue"
            m2 = re.search(r"\bmake (?:the |those )?(?:" + TARGET_ALT + r") (?:look |more )?(red|orange|yellow|green|aqua|cyan|teal|blue|purple|magenta|pink)\b", c)
            want = m2.group(1) if m2 else None
        if not want:
            raise SkillError(f'I did not understand what to do to the {target}: try desaturate, boost, brighten, warm, cool or "bluer"')
        away = bool(re.search(r"\bless\b", c))
        to = COLOR_HUES[want]
        turn = hue_toward(center, to)
        if hue_distance(center, to) < 12:                  # already that colour: richen it instead of moving it
            adj.sat = (-0.3 if away else 0.25) * k
            adj.hue = math.copysign(min(cap, abs(turn)), turn) * 0.5 * min(k, 1.5) if abs(turn) >= 2 else 0.0
            if away:
                adj.hue = -adj.hue
        else:
            step = math.copysign(min(cap, abs(turn)), turn) * min(k, 1.5)
            adj.hue = -step if away else step
            adj.sat = (-0.1 if away else 0.2) * k
        adj.label = ("less " if away else "more ") + want
    adj.hue = round(adj.hue, 2)
    adj.sat = round(adj.sat, 3)
    adj.lum = round(adj.lum, 3)
    return adj


def selective_name(adjusts: list[Adjust]) -> str:
    """A stable, readable file name: the same request always lands in the same file."""
    key = json.dumps([[a.target, a.hue, a.sat, a.lum] for a in adjusts])
    slug = "-".join(f"{a.target}-{a.label or 'adj'}".replace(" ", "") for a in adjusts)[:48]
    return f"Nimbus selective {slug} {hashlib.sha1(key.encode()).hexdigest()[:6]}.cube"


# ================================================================ white balance (pure)

def estimate_cast(pixels, clip_hi: float = 0.97, floor: float = 0.06) -> dict | None:
    """Colour cast of a frame from display-referred pixels (0..1): a grey-world average that trusts nearly neutral
    pixels most, blended with the brightest tenth (the 'white patch'). Returns warm = ln(red/blue), tint =
    ln(green/sqrt(red*blue)) (both 0 for neutral), the frame's colourfulness and how many pixels counted."""
    acc, wsum, chroma_sum, items = [0.0, 0.0, 0.0], 0.0, 0.0, []
    for r, g, b in pixels:
        mx, mn = max(r, g, b), min(r, g, b)
        if mx > clip_hi or mx < floor:
            continue
        chroma = (mx - mn) / mx
        w = math.exp(-(chroma / 0.3) ** 2)
        lin = (r ** 2.2, g ** 2.2, b ** 2.2)
        for k in range(3):
            acc[k] += w * lin[k]
        wsum += w
        chroma_sum += chroma
        items.append((_luma(*lin), lin))
    if len(items) < 20 or wsum <= 1e-9:
        return None
    gw = [a / wsum for a in acc]
    items.sort(key=lambda x: -x[0])
    top = items[:max(5, len(items) // 10)]
    wp = [sum(it[1][k] for it in top) / len(top) for k in range(3)]

    def cast(v):
        v = [max(c, 1e-6) for c in v]
        return math.log(v[0] / v[2]), math.log(v[1] / math.sqrt(v[0] * v[2]))
    (w1, t1), (w2, t2) = cast(gw), cast(wp)
    return {"warm": (w1 + w2) / 2, "tint": (t1 + t2) / 2, "chroma": chroma_sum / len(items), "pixels": len(items)}


def merge_casts(casts: list[dict]) -> dict | None:
    """One cast for a clip from several frames, plus how much the frames disagree (lighting changing inside the clip)."""
    casts = [c for c in casts if c]
    if not casts:
        return None
    n = len(casts)
    warms = [c["warm"] for c in casts]
    return {"warm": sum(warms) / n, "tint": sum(c["tint"] for c in casts) / n, "chroma": sum(c["chroma"] for c in casts) / n,
            "spread": max(warms) - min(warms), "frames": n}


def _slider(v: float, k: float, limit: float) -> float:
    return round(clamp(v * k, -limit, limit), 1)


def plan_balance(casts: dict, mode: str = "neutral", strength: float = 0.85, reference=None, force: bool = False) -> dict:
    """casts: {key: merged cast or None}. Returns {key: {"temperature", "tint", "skip": reason or ""}}.
    neutral: each shot is pulled to neutral. match: each shot is moved to the reference's cast (default: the median
    shot), keeping the overall look but removing the lighting jumps between shots."""
    good = {k: c for k, c in casts.items() if c}
    if mode == "match" and good:
        if reference in good:
            tw, tt = good[reference]["warm"], good[reference]["tint"]
        else:
            ws = sorted(c["warm"] for c in good.values())
            ts = sorted(c["tint"] for c in good.values())
            tw, tt = ws[len(ws) // 2], ts[len(ts) // 2]
    else:
        tw = tt = 0.0
    out = {}
    for key, c in casts.items():
        if not c:
            out[key] = {"temperature": 0.0, "tint": 0.0, "skip": "could not read a frame"}
            continue
        warm, tint = c["warm"] - tw, c["tint"] - tt
        temp = -_slider(warm, K_TEMP * strength, WB_MAX_TEMP)
        tnt = _slider(tint, K_TINT * strength, WB_MAX_TINT)
        skip = ""
        if mode != "match" and not force and (c["chroma"] > 0.42 or abs(c["warm"]) > 0.75):
            skip = "too colourful to judge (one colour dominates)"
        elif abs(temp) < 2 and abs(tnt) < 2:
            skip = "already neutral"
        out[key] = {"temperature": temp, "tint": tnt, "skip": skip}
    return out


def describe_cast(c: dict) -> str:
    bits = []
    if abs(c["warm"]) >= 0.05:
        bits.append("warm" if c["warm"] > 0 else "cool")
    if abs(c["tint"]) >= 0.05:
        bits.append("green" if c["tint"] > 0 else "magenta")
    return "/".join(bits) or "neutral"


# ================================================================ media probing and LUT discovery

_TAG_CACHE: dict = {}
_TAG_LOCK = threading.Lock()


def read_media_tags(path: str) -> str:
    """ffmpeg's report for a file (stream line with colour tags, plus metadata), cached by path and size."""
    try:
        st = os.stat(path)
        key = (path, st.st_size, int(st.st_mtime))
    except OSError:
        return ""
    with _TAG_LOCK:
        if key in _TAG_CACHE:
            return _TAG_CACHE[key]
    import video
    try:
        r = video._run([video.ffmpeg_path(), "-hide_banner", "-i", path], 20)
        text = r.stderr or ""
    except Exception:  # noqa: BLE001 - an unreadable file is simply "assumed Rec.709"
        text = ""
    with _TAG_LOCK:
        _TAG_CACHE[key] = text
    return text


def profiles_for(paths: list[str]) -> dict[str, Profile]:
    unique = sorted(set(p for p in paths if p))
    if not unique:
        return {}
    with ThreadPoolExecutor(max_workers=min(4, len(unique))) as ex:
        tags = list(ex.map(read_media_tags, unique))
    return {p: detect_profile(t, p) for p, t in zip(unique, tags)}


def lut_folders() -> list[Path]:
    extra = [Path(p) for p in os.environ.get("NIMBUS_EXTRA_LUT_DIRS", "").split(os.pathsep) if p]
    return [LIBRARY] + extra


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def find_official_lut(profile: Profile, folders: list[Path] | None = None) -> str | None:
    """Best conversion LUT in the user's folders for this profile: file name carries the profile and a Rec.709 hint."""
    words = [_norm(w) for w in profile.lut_words]
    best, best_score = None, 0
    seen = 0
    for folder in folders or lut_folders():
        if not folder.is_dir():
            continue
        for root, dirs, files in os.walk(folder):
            dirs[:] = [d for d in dirs if d != GEN_FOLDER]
            for f in files:
                if not f.lower().endswith((".cube", ".3dl")):
                    continue
                seen += 1
                if seen > 3000:
                    return best
                n = _norm(f)
                if not any(w and w in n for w in words):
                    continue
                if profile.key == "clog" and ("clog3" in n or "clog2" in n):
                    continue
                score = 1
                if re.search(r"709|rec709|sdr|to709", n):
                    score += 3
                if re.search(r"creative|look|film|print|teal|warm|cool", n):
                    score -= 2
                if score > best_score:
                    best, best_score = os.path.join(root, f), score
    return best


def generated_convert_path(profile: Profile) -> Path:
    return LIBRARY / GEN_FOLDER / f"Nimbus {profile.label} to Rec709.cube".replace("/", "-")


def ensure_conversion_lut(profile: Profile, explicit: str = "") -> tuple[str, str]:
    """(path, 'given' | 'official' | 'generated'). Generates (and reuses) our approximate LUT when no official one exists."""
    if explicit:
        return validate_lut_file(explicit), "given"
    official = find_official_lut(profile)
    if official:
        return official, "official"
    target = generated_convert_path(profile)
    if not target.is_file():
        write_cube(target, convert_fn(profile), LUT_SIZE, f"Nimbus {profile.label} to Rec709")
    return str(target), "generated"


LUT_EXTS = (".cube", ".look", ".3dl")


def validate_lut_file(path: str) -> str:
    """The expanded path of a LUT file Premiere can load, or SkillError (checked before anything is changed)."""
    p = os.path.expanduser(str(path or "").strip())
    if not p:
        raise SkillError("which LUT? give a file name or path")
    if not p.lower().endswith(LUT_EXTS):
        raise SkillError(f"{os.path.basename(p)} is not a LUT file (need .cube, .look or .3dl)")
    if not os.path.isfile(p):
        raise SkillError(f"no such LUT file: {path}")
    return p


def list_luts(folders: list[Path] | None = None, limit: int = 3000) -> list[str]:
    """Every LUT file in the library (and extra folders), newest folder order, capped."""
    out: list[str] = []
    for folder in folders or lut_folders():
        if not folder.is_dir():
            continue
        for root, _dirs, files in os.walk(folder):
            for f in sorted(files):
                if f.lower().endswith(LUT_EXTS):
                    out.append(os.path.join(root, f))
                    if len(out) >= limit:
                        return out
    return out


def resolve_lut(name: str, folders: list[Path] | None = None) -> str:
    """'warm film' -> the LUT in Videos/Nimbus/LUTs (or NIMBUS_EXTRA_LUT_DIRS) it names. A real path is used as given.
    Best match: exact name, then name starts with it, then contains it; ties go to the shorter name."""
    text = str(name or "").strip().strip("\"'")
    if not text:
        raise SkillError("which LUT? give a name from " + str(LIBRARY))
    if os.sep in text or "/" in text or "\\" in text or text.lower().endswith(LUT_EXTS):
        direct = os.path.expanduser(text)
        if os.path.isfile(direct):
            return validate_lut_file(direct)
        if os.sep not in text and "/" not in text and "\\" not in text:
            text = os.path.splitext(text)[0]      # "Moody.cube" not at a path: look it up by name
        else:
            raise SkillError(f"no such LUT file: {text}")
    want = _norm(re.sub(r"\.(?:cube|look|3dl)$", "", text, flags=re.I))
    ranked = []
    for f in list_luts(folders):
        stem = _norm(os.path.splitext(os.path.basename(f))[0])
        if stem == want:
            ranked.append((0, len(stem), f))
        elif want and stem.startswith(want):
            ranked.append((1, len(stem), f))
        elif want and want in stem:
            ranked.append((2, len(stem), f))
    if not ranked:
        have = [os.path.splitext(os.path.basename(f))[0] for f in list_luts(folders)[:8]]
        hint = ("; try " + ", ".join(have)) if have else f"; put LUT files in {LIBRARY}"
        raise SkillError(f"no LUT called {name!r} in {LIBRARY}{hint}")
    ranked.sort()
    return ranked[0][2]


# ================================================================ frames (ffmpeg)

def sample_frames(path: str, times: list[float], w: int = 64, h: int = 36) -> list[list[tuple]]:
    """Small RGB frames from a file at the given source times. Frames ffmpeg cannot read are left out."""
    import video
    exe = video.ffmpeg_path()
    out = []
    for t in times:
        try:
            p = subprocess.run([exe, "-loglevel", "error", "-nostdin", "-ss", f"{max(0.0, t):.3f}", "-i", path,
                                "-frames:v", "1", "-vf", f"scale={w}:{h}:flags=area,format=rgb24", "-f", "rawvideo", "-"],
                               capture_output=True, timeout=30)
        except (OSError, subprocess.SubprocessError):
            continue
        d = p.stdout
        if p.returncode or len(d) < w * h * 3:
            continue
        out.append([(d[i] / 255.0, d[i + 1] / 255.0, d[i + 2] / 255.0) for i in range(0, w * h * 3, 3)])
    return out


def source_times(c: dict) -> list[float]:
    a, b = float(c.get("inPoint", 0)), float(c.get("outPoint", 0))
    if b <= a:
        b = a + max(0.1, float(c["end"]) - float(c["start"]))
    return [a + (b - a) * f for f in SAMPLE_AT]


# ================================================================ Premiere side

def clip_ref(c: dict) -> dict:
    return {"t": c["track"], "c": c["index"], "name": c["name"], "start": c["start"]}


def label(c: dict) -> str:
    return f'{c["name"]} (V{c["track"] + 1})'


def count_phrase(n: int, word: str = "clip") -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def _empty_slot(v) -> bool:
    return str(v or "").strip().lower() in ("", "0", "none", "null", "no lut", "off")


def _scope_clips(ctx, scope: str = "this", track_text: str = "") -> tuple[list[dict], int]:
    """(clips, skipped_on_locked_tracks). this = selected or under the playhead."""
    scope = (scope or "this").lower()
    if scope in ("this", "selected", "it"):
        clips = ctx.selected("video") if scope == "selected" else ctx.targets("video")
        if scope == "selected" and not clips:
            raise SkillError("select some clips first")
    elif scope in ("all", "track"):
        tl = ctx.timeline()
        want = parse_track(track_text) if (track_text or scope == "track") else None
        if scope == "track" and not want:
            raise SkillError('say which track, like "V1"')
        clips = []
        for t in tl["tracks"]["video"]:
            if want and (want[0] != "video" or want[1] != t["index"]):
                continue
            clips += [dict(c, track=t["index"], trackType="video") for c in t["clips"]]
    else:
        raise SkillError('scope must be this, selected, all or track')
    tl = ctx.timeline()
    locked = {t["index"] for t in tl["tracks"]["video"] if t.get("locked")}
    live = [c for c in clips if c["track"] not in locked and c.get("mediaPath")]
    if not live:
        raise SkillError("no clips with media to work on" + (" (those tracks are locked)" if clips else ""))
    return live, len([c for c in clips if c["track"] in locked])


def _read_state(ctx, clips: list[dict]) -> dict:
    r = ctx.pp("nimbusColorlogRead", {"clipsJson": json.dumps([clip_ref(c) for c in clips])}, timeout=60)
    return {(x["t"], x["c"]): x for x in r.get("results", [])}


def _apply(ctx, ops: list[dict]) -> list[dict]:
    r = ctx.pp("nimbusColorlogApply", {"opsJson": json.dumps(ops)}, timeout=90)
    rows = r.get("results", [])
    ctx.steps += sum(int(x.get("steps", 0)) for x in rows)
    ctx.stale()
    return rows


def _miss_text(miss: list[dict], paths: str, control: str) -> str:
    """What to say about clips whose LUT could not be confirmed: 'unverified' when Premiere took the writes but the readback does
    not name the file, 'not set' when a write or check failed."""
    unv = [r for r in miss if r.get("lutState") == "unverified"]
    bad = [r for r in miss if r not in unv]
    out = []
    if unv:
        why = next((r.get("lutError") for r in unv if r.get("lutError")), "") or "the readback does not name the file"
        out.append(f"{count_phrase(len(unv))} unverified, Premiere may not hold it ({why}). Check Lumetri Color {control}; "
                   f"the LUT is at {paths}")
    if bad:
        first = next((r for r in bad if r.get("lutError")), None)
        reason = (first or {}).get("lutError") or next((r.get("error") for r in bad if r.get("error")), "") or "Premiere did not confirm it"
        out.append(f"{count_phrase(len(bad))} not set ({reason}). The LUT is at {paths}: in Lumetri Color open {control} > Browse and pick it")
    return "; ".join(out)


def _approve(ctx, summary: str, items: list[dict]):
    if not ctx.approved:
        raise NeedsApproval(summary, [label(c) for c in items[:12]])


# ---- detect

def detect(ctx, scope: str = "this", track_text: str = "") -> str:
    clips, locked = _scope_clips(ctx, scope, track_text)
    profs = profiles_for([c["mediaPath"] for c in clips])
    state = _read_state(ctx, clips)
    groups: dict[str, list[dict]] = {}
    for c in clips:
        groups.setdefault(profs[c["mediaPath"]].key, []).append(c)
    parts = []
    for key, items in sorted(groups.items(), key=lambda kv: (kv[0] == "sdr", -len(kv[1]))):
        p = profs[items[0]["mediaPath"]]
        how = {"tagged": "from its tags", "named": "from its file name", "guess": "a guess from the camera"}.get(p.confidence, "")
        if p.kind == "sdr":
            parts.append(f"{count_phrase(len(items))} look like plain Rec.709")
        else:
            names = ", ".join(c["name"] for c in items[:3]) + (" and more" if len(items) > 3 else "")
            parts.append(f"{count_phrase(len(items))} {'is' if len(items) == 1 else 'are'} {p.label}{' (' + how + ')' if how else ''}: {names}")
    notes = []
    log_clips = [c for c in clips if profs[c["mediaPath"]].kind != "sdr"]
    if log_clips:
        covered = [c for c in log_clips if not _empty_slot((state.get((c["track"], c["index"])) or {}).get("inputLut"))]
        if covered:
            notes.append(f"{count_phrase(len(covered))} already carry an Input LUT")
        todo = len(log_clips) - len(covered)
        if todo:
            keys = sorted({profs[c["mediaPath"]].key for c in log_clips})
            src = []
            for k in keys:
                p = PROFILES[k]
                off = find_official_lut(p)
                src.append(f"{p.label}: " + (f"your LUT {os.path.basename(off)}" if off else
                                              ("built-in conversion" if p.curve else f"no built-in curve, add the official LUT to {LIBRARY}")))
            notes.append(f"{count_phrase(todo)} still need converting ({'; '.join(src)}). Say \"convert the log footage\"")
    if locked:
        notes.append(f"{count_phrase(locked)} on locked tracks skipped")
    return "; ".join(parts) + "." + ((" " + ". ".join(notes) + ".") if notes else "")


# ---- convert

def convert_log(ctx, scope: str = "this", track_text: str = "", profile: str = "", lut: str = "", replace: bool = False,
                apply: bool = True) -> str:
    forced = profile_by_name(profile) if profile else None
    if profile and not forced:
        raise SkillError(f"I do not know the profile {profile!r}; try S-Log3, C-Log, V-Log, D-Log, F-Log, Apple Log, LogC, HLG or PQ")
    clips, locked = _scope_clips(ctx, scope, track_text)
    profs = profiles_for([c["mediaPath"] for c in clips]) if not forced else {c["mediaPath"]: forced for c in clips}
    todo = [c for c in clips if profs[c["mediaPath"]].kind != "sdr"]
    if not todo:
        extra = " (name the profile if you know it, like \"convert this from S-Log3\")" if not forced else ""
        raise SkillError(f"{count_phrase(len(clips))} checked, none look like log or HDR footage{extra}")
    state = _read_state(ctx, todo)
    covered = [c for c in todo if not _empty_slot((state.get((c["track"], c["index"])) or {}).get("inputLut"))]
    if covered and not replace:
        todo = [c for c in todo if c not in covered]
    kinds = sorted({profs[c["mediaPath"]].key for c in todo})
    # resolve every LUT first: this writes files only, so nothing in the timeline changes if a profile has no curve
    luts = {}
    for k in kinds:
        luts[k] = ensure_conversion_lut(PROFILES[k], lut if len(kinds) == 1 else "")
    if not apply:
        return "LUT ready, nothing changed in the timeline: " + "; ".join(f"{PROFILES[k].label}: {luts[k][0]}" for k in kinds)
    if not todo:
        return f"{count_phrase(len(covered))} already carry an Input LUT; say \"replace\" to swap it"
    if (scope == "all" or len(todo) > ASK_OVER) and not ctx.approved:
        raise NeedsApproval(f"Convert {count_phrase(len(todo))} of log/HDR footage to Rec.709 with an Input LUT?", [label(c) for c in todo[:12]])
    with ctx.group("Convert log footage"):
        ctx.progress(f"Setting the conversion LUT on {count_phrase(len(todo))}")
        ops = [dict(clip_ref(c), lut={"slot": "input", "path": luts[profs[c["mediaPath"]].key][0]}) for c in todo]
        rows = _apply(ctx, ops)
    return _convert_summary(todo, rows, profs, luts, covered if not replace else [], locked)


def _convert_summary(todo, rows, profs, luts, covered, locked) -> str:
    done = [r for r in rows if r.get("lutVerified")]
    miss = [r for r in rows if not r.get("lutVerified")]
    names = sorted({PROFILES[profs[c["mediaPath"]].key].label for c in todo})
    kinds = sorted({luts[profs[c["mediaPath"]].key][1] for c in todo})
    how = {"official": "your own LUT", "generated": "a LUT built from the published curve (technical starting point; an official LUT in "
           f"{LIBRARY} would be used instead)", "given": "the LUT you gave"}
    msg = []
    if done:
        msg.append(f"Set the Input LUT on {count_phrase(len(done))} ({' and '.join(names)} to Rec.709, {how[kinds[0]] if len(kinds) == 1 else 'mixed LUT sources'}), verified in Premiere")
    if miss:
        msg.append(_miss_text(miss, "; ".join(sorted({v[0] for v in luts.values()})), "Basic Correction > Input LUT"))
    if covered:
        msg.append(f"skipped {count_phrase(len(covered))} that already have an Input LUT")
    if locked:
        msg.append(f"skipped {count_phrase(locked)} on locked tracks")
    return "; ".join(msg) + "."


# ---- apply a named LUT

def apply_lut(ctx, name: str, scope: str = "this", track_text: str = "", slot: str = "look") -> str:
    """Put a LUT from the library (or a full path) on the clips. Creative > Look by default; slot="input" for Input LUT."""
    slot = "input" if str(slot or "").lower() in ("input", "in", "basic") else "look"
    path = resolve_lut(name)
    clips, locked = _scope_clips(ctx, scope, track_text)
    control = "Basic Correction > Input LUT" if slot == "input" else "Creative > Look"
    with ctx.group("Apply LUT"):
        rows = _apply(ctx, [dict(clip_ref(c), lut={"slot": slot, "path": path}) for c in clips])
    done = [r for r in rows if r.get("lutVerified")]
    miss = [r for r in rows if not r.get("lutVerified")]
    msg = []
    if done:
        msg.append(f"Set {os.path.basename(path)} as the {control.split(' > ')[-1]} on {count_phrase(len(done))}, verified in Premiere")
    if miss:
        msg.append(_miss_text(miss, path, control))
    if locked:
        msg.append(f"skipped {count_phrase(locked)} on locked tracks")
    return "; ".join(msg) + "."


# ---- white balance

def balance_white(ctx, scope: str = "this", track_text: str = "", mode: str = "neutral", strength: float = 0.85,
                  reference: str = "", force: bool = False) -> str:
    mode = (mode or "neutral").lower()
    if mode not in ("neutral", "match"):
        raise SkillError('mode must be "neutral" or "match"')
    strength = clamp(float(strength), 0.2, 1.0)
    clips, locked = _scope_clips(ctx, scope, track_text)
    if mode == "match" and len(clips) < 2:
        raise SkillError("matching white balance needs at least two clips: select them or say \"across all clips\"")
    profs = profiles_for([c["mediaPath"] for c in clips])
    ctx.progress(f"Measuring {count_phrase(len(clips), 'shot')}")

    def measure(c):
        p = profs[c["mediaPath"]]
        if p.kind != "sdr" and p.curve is None:
            return None            # log with no built-in curve: raw values would give a wrong cast
        frames = sample_frames(c["mediaPath"], source_times(c))
        fn = (lambda r, g, b: (r, g, b)) if p.kind == "sdr" else convert_fn(p)
        return merge_casts([estimate_cast([fn(*px) for px in f]) for f in frames])
    with ThreadPoolExecutor(max_workers=min(3, len(clips))) as ex:
        measured = list(ex.map(measure, clips))
    keys = [(c["track"], c["index"]) for c in clips]
    casts = dict(zip(keys, measured))
    ref_key = None
    if reference:
        ref_c = next((c for c in clips if reference.lower() in c["name"].lower()), None)
        if not ref_c:
            raise SkillError(f"no clip called {reference!r} in this selection")
        ref_key = (ref_c["track"], ref_c["index"])
    plan = plan_balance(casts, mode, strength, ref_key, force)
    for c, key in zip(clips, keys):
        p = profs[c["mediaPath"]]
        if p.kind != "sdr" and p.curve is None:
            plan[key]["skip"] = f"{p.label} needs its official LUT first (no built-in curve), then balance"
    ops, skipped, unreadable = [], [], 0
    for c, key in zip(clips, keys):
        p = plan[key]
        if p["skip"]:
            if p["skip"].startswith("could not"):
                unreadable += 1
            skipped.append((c, p["skip"]))
            continue
        ops.append(dict(clip_ref(c), temperature=p["temperature"], tint=p["tint"]))
    if not ops:
        why = "; ".join(sorted({f"{s}" for _, s in skipped}))
        raise SkillError(f"nothing changed: {why}")
    chosen = [c for c in clips if any(o["c"] == c["index"] and o["t"] == c["track"] for o in ops)]
    if (scope == "all" or len(ops) > ASK_OVER) and not ctx.approved:
        raise NeedsApproval(f"Set white balance on {count_phrase(len(ops))} (replaces any Temperature and Tint already there)?",
                            [f'{label(c)}: {describe_cast(casts[(c["track"], c["index"])])}' for c in chosen[:12]])
    with ctx.group("Balance white"):
        rows = _apply(ctx, ops)
    return _balance_summary(clips, keys, casts, ops, rows, skipped, mode, locked)


def _balance_summary(clips, keys, casts, ops, rows, skipped, mode, locked) -> str:
    byk = {(r["t"], r["c"]): r for r in rows}
    ok = [o for o in ops if byk.get((o["t"], o["c"]), {}).get("tempVerified") and byk[(o["t"], o["c"])].get("tintVerified")]
    bad = [o for o in ops if o not in ok]
    msg = []
    if ok:
        detail = ", ".join(f'{next(c["name"] for c in clips if c["track"] == o["t"] and c["index"] == o["c"])} {o["temperature"]:+g}/{o["tint"]:+g}'
                           for o in ok[:4]) + (" ..." if len(ok) > 4 else "")
        msg.append(("Matched" if mode == "match" else "Balanced") + f" white on {count_phrase(len(ok), 'shot')} "
                   f"(temperature/tint: {detail}), verified in Premiere")
    if bad:
        err = next((byk.get((o["t"], o["c"]), {}).get("error") or byk.get((o["t"], o["c"]), {}).get("tempError") for o in bad), "") or "Premiere kept other values"
        msg.append(f"{count_phrase(len(bad), 'shot')} not set ({err})")
    for c, why in skipped:
        msg.append(f'{c["name"]}: {why}')
    mixed = [c["name"] for c, k in zip(clips, keys) if casts[k] and casts[k].get("spread", 0) > 0.25]
    if mixed:
        msg.append(f"lighting changes inside {', '.join(mixed[:3])}: one setting cannot fix both halves, consider cutting it there")
    if locked:
        msg.append(f"skipped {count_phrase(locked)} on locked tracks")
    return "; ".join(msg) + "."


# ---- selective colour

def selective(ctx, request: str, scope: str = "this", track_text: str = "", amount: float = 1.0, replace: bool = False,
              apply: bool = True) -> str:
    adjusts = parse_request(request)
    amount = clamp(float(amount), 0.1, 1.5)
    what = "; ".join(a.describe() for a in adjusts)
    path = _selective_file(adjusts, amount)
    if not apply:
        return f"Made a LUT ({what}), nothing changed in the timeline: {path}"
    clips, locked = _scope_clips(ctx, scope, track_text)
    state = _read_state(ctx, clips)
    has_look = [c for c in clips if not _empty_slot((state.get((c["track"], c["index"])) or {}).get("look"))]
    if has_look and not replace and not ctx.approved:
        raise NeedsApproval(f"{count_phrase(len(has_look))} already use a Creative Look. Replace it with this colour move ({what})?",
                            [label(c) for c in has_look[:12]])
    if (scope == "all" or len(clips) > ASK_OVER) and not ctx.approved:
        raise NeedsApproval(f"Apply the colour move ({what}) to {count_phrase(len(clips))}?", [label(c) for c in clips[:12]])
    with ctx.group("Selective colour"):
        rows = _apply(ctx, [dict(clip_ref(c), lut={"slot": "look", "path": str(path)}) for c in clips])
    done = [r for r in rows if r.get("lutVerified")]
    miss = [r for r in rows if not r.get("lutVerified")]
    msg = []
    if done:
        msg.append(f"{what} set as the Creative Look on {count_phrase(len(done))}, verified in Premiere")
    if miss:
        msg.append(_miss_text(miss, str(path), "Creative > Look"))
    if locked:
        msg.append(f"skipped {count_phrase(locked)} on locked tracks")
    return "; ".join(msg) + "."


def _selective_file(adjusts: list[Adjust], amount: float = 1.0) -> Path:
    """The LUT file for a colour move at a strength; the same request reuses the same file."""
    if amount != 1.0:
        adjusts = [Adjust(a.target, round(a.hue * amount, 2), round(a.sat * amount, 3), round(a.lum * amount, 3), a.label) for a in adjusts]
    p = LIBRARY / GEN_FOLDER / selective_name(adjusts)
    if not p.is_file():
        write_cube(p, selective_fn(adjusts), LUT_SIZE, p.name[:-5])
    return p


def selective_preview(request: str) -> str:
    """What a request means, without touching anything."""
    return "; ".join(a.describe() for a in parse_request(request))


# ================================================================ commands (instant, no AI)

_SCOPE_RX = r"(?: (?:on|for|across|in) (?P<scope>all(?: of)?(?: the)?(?: clips| shots| footage)?|every (?:clip|shot)|the (?:whole )?(?:timeline|sequence)|(?:the )?selected(?: clips| shots)?|these(?: clips| shots)?))?"


def _scope_word(text: str | None) -> str:
    t = str(text or "").lower()
    if re.search(r"all|every|whole|timeline|sequence", t):
        return "all"
    if "select" in t or "these" in t:
        return "selected"
    return "this"


@command("colorlog_detect",
         r"(?:what|which) (?:log|colou?r) (?:profile|space|format|gamma|curve) (?:is|are) (?:this|these|the selected)(?: clips?| footage| shot)?(?: in)?",
         r"is (?:this|the selected)(?: clip| footage| shot)? (?:log|hdr|flat)",
         examples=["what log profile is this", "is this clip log", "is the selected footage hdr"])
def detect_cmd(ctx):
    return detect(ctx, "this")


@command("colorlog_detect_all",
         r"(?:check|scan|detect|find)(?: (?:the|my|all))?(?: timeline| footage| clips)? for (?:any )?(?:log|hdr|flat)(?: footage| clips)?",
         r"(?:which|what) clips (?:are|look) (?:log|hdr|flat)",
         examples=["check the timeline for log footage", "scan for hdr footage", "which clips are log"])
def detect_all_cmd(ctx):
    return detect(ctx, "all")


@command("colorlog_convert",
         r"(?:convert|fix|correct|transform|normali[sz]e) (?:the |this |these |(?P<alls>all (?:the |of the )?))?"
         r"(?:log|flat|hdr|hlg|s-?log ?3?|c-?log ?3?|v-?log|d-?log|f-?log|apple log)"
         r"(?: footage| clips?| shots?| video)?(?: (?:to|into|for) (?:rec\.? ?709|sdr|standard|normal))?",
         r"(?:convert|transform|put) (?:this|these|the selected|(?P<alls>all(?: the)?))(?: clips?| footage| shots?)? (?:from log )?(?:to|into|in) (?:rec\.? ?709|sdr)",
         r"apply (?:the |a )?(?:log|conversion|camera) lut(?: to (?:this|these|the selected|(?P<alls>all))(?: clips?| footage)?)?",
         r"apply (?:this|the) lut",
         r"make (?:it|this|these|the selected|(?P<alls>all(?: the)?))(?: clips?| footage| shots?)? (?:rec\.? ?709|sdr)",
         examples=["convert the log footage to rec 709", "fix this log clip", "convert all log footage", "apply the log lut",
                   "convert this to rec709", "apply this lut", "make it rec709"])
def convert_cmd(ctx, alls=None):
    return convert_log(ctx, "all" if alls else "this")


@command("colorlog_balance",
         r"(?:auto(?:matic)?(?:ally)? )?(?:fix|correct|balance|set|neutrali[sz]e)(?: the)? (?:white balance|colou?r cast)(?: on (?:this|the selected|these)(?: clips?| shot| shots)?)?",
         r"auto white balance(?: (?:this|these|the selected)(?: clips?| shot)?)?",
         r"white balance (?:this|these|the selected)(?: clips?| shot| shots)?",
         examples=["fix the white balance", "auto white balance this", "neutralize the color cast", "balance the white balance on the selected clips"])
def balance_cmd(ctx):
    return balance_white(ctx, "this")


@command("colorlog_balance_all",
         r"(?:(?P<m>match|even out) )?(?:the )?(?:fix |correct |balance |set )?(?:the )?white balance (?:on|of|across|between|for) (?:all|every|each|the whole)(?: of the| the)?(?: clips?| shots?| timeline| sequence)?",
         r"(?P<m>match|even out) (?:the )?white balance (?:across|between) (?:all |the |these |selected )?(?:clips|shots)",
         r"(?:fix|even out) (?:the )?mixed lighting(?: (?:on|across) (?:all|every)(?: the)?(?: clips| shots)?)?",
         examples=["balance the white balance on all clips", "match white balance across the clips", "fix the mixed lighting",
                   "even out the white balance between shots"])
def balance_all_cmd(ctx, m=None):
    return balance_white(ctx, "all", mode="match" if m else "neutral")


_LUT_SCOPE_RX = _SCOPE_RX.replace("(?:on|for|across|in)", "(?:on|for|across|in|to)")


@command("colorlog_apply_lut",
         r"apply (?:the |a |my )?lut (?:named |called )?(?P<name>.+?)" + _LUT_SCOPE_RX,
         r"(?:use|put|set) (?:the |a |my )?lut (?:named |called )?(?P<name>.+?)" + _LUT_SCOPE_RX,
         examples=["apply lut Moody", "apply the lut warm film", "use lut teal orange on all clips"])
def apply_lut_cmd(ctx, name, scope=None):
    return apply_lut(ctx, name, _scope_word(scope))


_VERBS = (r"make|turn|get|desaturate|saturate|brighten|darken|boost|warm|cool|mute|deepen|enrich|lighten|punch|pop|tone|reduce|"
          r"increase|pull|push|shift|drain|remove|dull|dim|richen")


_CUE = ("(?:" + "|".join([_DESAT, _SAT, _BRIGHT, _DARK, _WARM, _COOL, r"\b(?:" + "|".join(_COMPARATIVE) + r")\b",
                          r"\b(?:more|less|toward|towards) (?:red|orange|yellow|green|aqua|cyan|teal|blue|purple|magenta|pink)\b",
                          r"\bmake (?:the |those )?(?:" + TARGET_ALT + r") (?:look |more )?(?:red|orange|yellow|green|aqua|cyan|teal|blue|purple|magenta|pink)\b"]) + ")")


@command("colorlog_selective",
         rf"(?=.*\b(?:{TARGET_ALT})\b)(?=.*{_CUE})(?P<req>(?:{_VERBS}) .+?)" + _SCOPE_RX,
         examples=["make the sky bluer", "desaturate the greens", "warm the skin slightly", "darken the sky and boost the reds on all clips",
                   "pull the color out of the greens"])
def selective_cmd(ctx, req, scope=None):
    return selective(ctx, req, _scope_word(scope))


# ================================================================ tools (the AI calls these)

_SCOPE_DOC = "this (selected clips, else the clip under the playhead) | selected | all | track"


@tool("colorlog_detect", "Find out which colour profile clips are in (S-Log3, C-Log, V-Log, D-Log, F-Log, Apple Log, LogC, HLG, PQ "
      "or plain Rec.709) and whether a conversion LUT is already set. Read only.",
      {"scope": _SCOPE_DOC, "track": "video track like V1 (scope=track)"},
      keywords=["log", "slog", "clog", "vlog", "hdr", "hlg", "profile", "camera", "color space", "flat footage"])
def colorlog_detect(ctx, scope="this", track=""):
    return detect(ctx, scope, track)


@tool("colorlog_convert", "Convert log or HDR footage to Rec.709 by setting the Lumetri Input LUT: uses the camera maker's LUT from "
      "~/Videos/Nimbus/LUTs when present, else builds a conversion LUT from the published log curve. Verifies in Premiere.",
      {"scope": _SCOPE_DOC, "track": "video track like V1 (scope=track)",
       "profile": "force the source profile: slog3|clog|clog3|vlog|dlog|flog|applelog|logc|hlg|pq (default: detect)",
       "lut": "path of a specific .cube/.3dl LUT to use instead", "replace": "true to replace an Input LUT already set",
       "apply": "false to only write the LUT file and leave the timeline alone"},
      keywords=["log", "convert", "rec709", "lut", "slog3", "clog", "vlog", "dlog", "hdr", "hlg", "flat", "camera lut", "color space transform"])
def colorlog_convert(ctx, scope="this", track="", profile="", lut="", replace=False, apply=True):
    return convert_log(ctx, scope, track, profile, lut, bool(replace), apply is not False)


@tool("colorlog_apply_lut", "Put a LUT file on clips as the Lumetri Creative Look (or Input LUT): a name from ~/Videos/Nimbus/LUTs or a "
      "full path to a .cube/.look/.3dl. Verified by reading Lumetri back; says 'unverified' when Premiere does not confirm it.",
      {"name": "LUT name (matched against the LUT library) or full file path", "scope": _SCOPE_DOC,
       "track": "video track like V1 (scope=track)", "slot": "look (Creative > Look, default) | input (Basic Correction > Input LUT)"},
      keywords=["lut", "look", "cube", "creative look", "grade", "apply lut", "color grade", "input lut"])
def colorlog_apply_lut(ctx, name="", scope="this", track="", slot="look"):
    return apply_lut(ctx, name, scope, track, slot)


@tool("colorlog_balance", "White balance per shot: measure each clip and set Lumetri Temperature and Tint so mixed lighting comes out "
      "neutral, or (mode=match) so every shot matches one reference shot. Skips shots dominated by one colour.",
      {"scope": _SCOPE_DOC, "track": "video track like V1 (scope=track)", "mode": "neutral | match",
       "strength": "0.2-1, how much of the measured cast to remove (default 0.85)",
       "reference": "clip name to match to (mode=match; default the median shot)",
       "force": "true to correct even very colourful shots"},
      keywords=["white balance", "temperature", "tint", "color cast", "mixed lighting", "neutral", "match shots", "wb", "kelvin"])
def colorlog_balance(ctx, scope="this", track="", mode="neutral", strength=0.85, reference="", force=False):
    return balance_white(ctx, scope, track, mode, strength, reference, bool(force))


@tool("colorlog_selective", "Selective colour from plain words: 'make the sky bluer', 'desaturate the greens', 'warm the skin slightly'. "
      "Builds a hue-limited 3D LUT (only that colour moves, greys stay put) and sets it as the Lumetri Creative Look.",
      {"request": "what to change, e.g. 'make the sky bluer and desaturate the greens'; ranges: skin, sky, greens, foliage, water, "
                  "blues, reds, oranges, yellows, aqua, purples, magentas",
       "scope": _SCOPE_DOC, "track": "video track like V1 (scope=track)", "amount": "0.1-1.5 overall strength (default 1)",
       "replace": "true to replace a Creative Look already set",
       "apply": "false to only write the LUT file and leave the timeline alone"},
      keywords=["selective", "hue", "sky", "skin", "greens", "desaturate", "saturate", "color", "colour", "lut", "tint the", "secondary"])
def colorlog_selective(ctx, request="", scope="this", track="", amount=1.0, replace=False, apply=True):
    return selective(ctx, request, scope, track, amount, bool(replace), apply is not False)
