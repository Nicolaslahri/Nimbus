"""Image prep and asset export pack: instant commands on a clipboard image or a selected file.

parse(text) -> args or None; run(args) -> {"say", "card", "paths"}. Every result is a NEW file beside the original
(clipboard images land in Pictures). Nothing is ever overwritten or deleted.

Commands (all instant, no AI call):
  remove the background                     rembg
  upscale 2x                                realesrgan-ncnn-vulkan (4x model, then scaled to the asked factor)
  resize to instagram post / youtube thumbnail / og image / 800x600
  convert to webp / png / avif / jpg
  compress under 200 kb
  export these as @1x @2x @3x webp with png fallbacks named hero-card-hover      (also zipped)

Pillow does the pixel work. cwebp and oxipng are used for smaller webp/png when installed, ImageMagick stands in when
Pillow is missing, and a missing tool gives a plain message that says how to install it instead of an error.
"""
from __future__ import annotations

import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import zipfile

WIN = sys.platform.startswith("win")
LINUX = sys.platform.startswith("linux")
HOME = os.path.expanduser("~")

IMAGE_EXT = (".png", ".jpg", ".jpeg", ".webp", ".avif", ".gif", ".bmp", ".tif", ".tiff")
FORMATS = {"png": "png", "webp": "webp", "avif": "avif", "jpg": "jpg", "jpeg": "jpg"}
MIME_EXT = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/avif": ".avif",
            "image/bmp": ".bmp", "image/gif": ".gif"}

PRESETS = {  # name -> (width, height)
    "instagram post": (1080, 1080), "instagram square": (1080, 1080), "instagram portrait": (1080, 1350),
    "instagram story": (1080, 1920), "instagram reel": (1080, 1920),
    "youtube thumbnail": (1280, 720), "og image": (1200, 630), "open graph image": (1200, 630),
    "twitter header": (1500, 500), "twitter post": (1600, 900), "linkedin banner": (1584, 396),
    "facebook cover": (820, 312), "favicon": (512, 512),
}
PRESET_ALIASES = {"insta post": "instagram post", "instagram": "instagram post", "ig post": "instagram post",
                  "thumbnail": "youtube thumbnail", "yt thumbnail": "youtube thumbnail", "youtube": "youtube thumbnail",
                  "og": "og image", "og images": "og image", "open graph": "og image", "social card": "og image",
                  "story": "instagram story", "x header": "twitter header", "x post": "twitter post"}

INSTALL = {
    "pillow": "Image tools need Pillow. Install it with: pip install pillow",
    "rembg": "Background removal needs rembg. Install it with: pipx install 'rembg[cli]'",
    "realesrgan": "Upscaling needs realesrgan-ncnn-vulkan. Download it from "
                  "github.com/xinntao/Real-ESRGAN-ncnn-vulkan/releases and put it on your PATH",
    "avif": "AVIF output needs a Pillow build with AVIF support, or avifenc (libavif-utils / libavif)",
}


class ToolMissing(Exception):
    """A tool this command needs is not installed; the message says how to get it."""


class ImageError(Exception):
    """Something the user can fix (no image copied, file not found, unknown format)."""


def have(tool: str) -> bool:
    return bool(shutil.which(tool))


def _pil():
    try:
        from PIL import Image, ImageOps
    except ImportError:
        raise ToolMissing(INSTALL["pillow"]) from None
    return Image, ImageOps


# ================================================================ the words

PATH_RX = re.compile(r"""["']([^"']+\.(?:png|jpe?g|webp|avif|gif|bmp|tiff?))["']|((?:~|/|[A-Za-z]:\\)[^\s"']*\.(?:png|jpe?g|webp|avif|gif|bmp|tiff?))\b""", re.I)
THIS = r"(?:this|that|it|the|my|these|those|the\s+clipboard|clipboard|selected|the\s+selected)?\s*(?:image|images|picture|pictures|photo|photos|file|files|pic|pics|logo|screenshot)?"
KB = r"(\d+(?:\.\d+)?)\s*(kb|k|kib|mb|m|mib)\b"


def _paths_in(text: str) -> list[str]:
    out = []
    for m in PATH_RX.finditer(text):
        out.append(os.path.expanduser(m.group(1) or m.group(2)))
    return out


def _strip_paths(text: str) -> str:
    return PATH_RX.sub(" ", text)


def preset_of(text: str) -> tuple[str, tuple[int, int]] | None:
    t = re.sub(r"\s+", " ", text.lower().strip())
    t = re.sub(r"\b(?:an?|the)\b|\b(?:size|sized|format|dimensions?)\b", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    for name in sorted(list(PRESETS) + list(PRESET_ALIASES), key=len, reverse=True):
        if re.search(rf"\b{re.escape(name)}s?\b", t):
            real = PRESET_ALIASES.get(name, name)
            return real, PRESETS[real]
    return None


def size_of_kb(n: str, unit: str) -> int:
    v = float(n)
    return int(v * (1024 * 1024 if unit.lower().startswith("m") else 1024))


def parse(text: str) -> dict | None:
    """Return {"do": "image_prep", "op": ..., ...} when the words are an image command, else None."""
    raw = re.sub(r"\s+", " ", text.strip().rstrip(".!?").strip())
    paths = _paths_in(raw)
    t = _strip_paths(raw).lower()
    t = re.sub(r"\s+", " ", t).strip()
    base = {"do": "image_prep", "paths": paths}

    if re.match(r"^(?:remove|cut out|take out|strip|delete)\s+(?:the\s+)?(?:background|bg)\b|^(?:make|get)\s+(?:the\s+)?(?:background|bg)\s+transparent\b"
                r"|^(?:cut ?out|rembg)\b\s*" + THIS + r"$|^(?:background|bg)\s+remov(?:e|al)\b", t):
        return {**base, "op": "rembg"}

    m = re.match(r"^(?:upscale|up-scale|upsize|enlarge|super[- ]?resolve|(?:make|scale)\s+(?:this|it|the image)?\s*(?:bigger|larger)?\s*(?:up)?)\s*"
                 + THIS + r"\s*(?:by\s+|to\s+|at\s+)?(?:(\d)\s*(?:x|times)|(?:x\s*(\d)))?(?:\s*(?:with\s+ai|using\s+ai))?$", t)
    if m and re.match(r"^(?:upscale|up-scale|upsize|enlarge|super)", t):
        f = int(m.group(1) or m.group(2) or 2)
        return {**base, "op": "upscale", "factor": f if f in (2, 3, 4) else 2}
    m = re.match(r"^(?:upscale|enlarge|upsize)\s+" + THIS + r"\s*(?:by\s+)?(\d)\s*x?$", t)
    if m:
        f = int(m.group(1))
        return {**base, "op": "upscale", "factor": f if f in (2, 3, 4) else 2}

    m = re.match(r"^(?:compress|shrink|reduce|optimi[sz]e|make)\s+(.*?)\s*(?:to\s+|so (?:it'?s |it is )?)?(?:under|below|less than|smaller than|within|to|at most|max(?:imum)?)\s+" + KB + r"\s*$", t)
    if m:
        return {**base, "op": "compress", "limit": size_of_kb(m.group(2), m.group(3))}
    m = re.match(r"^(?:compress|shrink|reduce|optimi[sz]e)\s+" + THIS + r"$", t)
    if m:
        return {**base, "op": "compress", "limit": 0}

    m = re.match(r"^export\s+(.*?)\s+(?:as|in|at|to)\s+(.+)$", t)
    if m:
        spec = m.group(2)
        scales = [int(x) for x in re.findall(r"@?(\d)x\b", spec)]
        fmts = [FORMATS[x] for x in re.findall(r"\b(webp|png|avif|jpe?g)\b", re.split(r"\bwith\b|\bnamed\b|\bcalled\b", spec)[0])]
        if scales or fmts or "fallback" in spec:
            fb = re.search(r"\b(png|jpe?g)\s+fall-?backs?\b|\bfall-?backs?\s+(?:in\s+|as\s+)?(png|jpe?g)\b", spec)
            name = re.search(r"\b(?:named|called|name)\s+([\w.\- @]+?)\s*$", raw[len(raw) - len(spec):], re.I)
            if not name:
                name = re.search(r"\b(?:named|called)\s+([\w.\-]+)", raw, re.I)
            return {**base, "op": "export", "scales": sorted(set(scales)) or [1, 2, 3], "formats": list(dict.fromkeys(fmts)) or ["webp"],
                    "fallback": FORMATS[(fb.group(1) or fb.group(2)).lower()] if fb else ("png" if "fallback" in spec else ""),
                    "name": name.group(1).strip() if name else ""}

    m = re.match(r"^(?:convert|change|turn|save|export|make)\s*(.*?)\s*(?:to|into|as|in)\s+(?:an?\s+)?\.?(webp|png|avif|jpe?g)(?:\s+(?:format|file|image))?$", t)
    if m and not re.search(r"\d", m.group(1).replace("this", "")):
        return {**base, "op": "convert", "format": FORMATS[m.group(2)]}

    m = re.match(r"^(?:resize|scale|crop|fit|make|shrink|format)\s*" + THIS + r"\s*(?:to|for|as|into)?\s*(.+)$", t)
    if m:
        tail = m.group(1)
        p = preset_of(tail)
        if p:
            return {**base, "op": "resize", "preset": p[0], "size": p[1]}
        d = re.match(r"^(\d{2,5})\s*(?:x|by|×)\s*(\d{2,5})(?:\s*px)?$", tail)
        if d:
            return {**base, "op": "resize", "preset": f"{d.group(1)}x{d.group(2)}", "size": (int(d.group(1)), int(d.group(2)))}
        w = re.match(r"^(\d{2,5})\s*(?:px|pixels?)?\s*(?:wide|width)$", tail)
        if w:
            return {**base, "op": "resize", "preset": f"{w.group(1)}w", "size": (int(w.group(1)), 0)}
    return None


# ================================================================ finding the image

def _run(cmd: list[str], timeout: float = 8, binary: bool = False):
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return b"" if binary else ""
    out = r.stdout if r.returncode == 0 else b""
    return out if binary else out.decode("utf-8", "replace").strip()


def _uri_to_path(u: str) -> str:
    u = u.strip()
    if u.startswith("file://"):
        return urllib.parse.unquote(urllib.parse.urlparse(u).path)
    return u


def _is_image_file(p: str) -> bool:
    return os.path.isfile(p) and p.lower().endswith(IMAGE_EXT)


def clipboard_files() -> list[str]:
    """Image files copied in the file manager (or a path copied as text)."""
    found: list[str] = []
    if WIN:
        out = _run(["powershell", "-NoProfile", "-STA", "-Command", "Get-Clipboard -Format FileDropList | ForEach-Object { $_.FullName }"])
        found = out.splitlines()
    elif LINUX:
        if have("wl-paste"):
            out = _run(["wl-paste", "-t", "text/uri-list"]) or _run(["wl-paste", "-n"])
        elif have("xclip"):
            out = _run(["xclip", "-selection", "clipboard", "-t", "text/uri-list", "-o"]) or _run(["xclip", "-selection", "clipboard", "-o"])
        else:
            out = ""
        found = [_uri_to_path(l) for l in out.splitlines() if l.strip() and not l.startswith("#")]
    elif have("pbpaste"):
        found = _run(["pbpaste"]).splitlines()
    return [p for p in (os.path.expanduser(x.strip().strip('"')) for x in found) if _is_image_file(p)]


def clipboard_image() -> tuple[bytes, str] | None:
    """Raw bytes and extension of an image on the clipboard, or None."""
    if WIN:
        tmp = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
        tmp.close()
        ps = ("Add-Type -AssemblyName System.Windows.Forms; $i=[Windows.Forms.Clipboard]::GetImage(); "
              f"if($i){{$i.Save('{tmp.name}',[Drawing.Imaging.ImageFormat]::Png)}}")
        try:
            _run(["powershell", "-NoProfile", "-STA", "-Command", ps], timeout=10)
            data = open(tmp.name, "rb").read()
        finally:
            try:
                os.unlink(tmp.name)
            except OSError:
                pass
        return (data, ".png") if data else None
    if LINUX:
        kinds: list[str] = []
        if have("wl-paste"):
            kinds = _run(["wl-paste", "-l"]).splitlines()
            get = lambda k: _run(["wl-paste", "-t", k], binary=True)
        elif have("xclip"):
            kinds = _run(["xclip", "-selection", "clipboard", "-t", "TARGETS", "-o"]).splitlines()
            get = lambda k: _run(["xclip", "-selection", "clipboard", "-t", k, "-o"], binary=True)
        else:
            return None
        for k in kinds:
            if k.strip() in MIME_EXT:
                data = get(k.strip())
                if data:
                    return data, MIME_EXT[k.strip()]
    return None


def pictures_dir() -> str:
    if WIN:
        try:
            import winsys
            d = winsys.known_folder("pictures")
            if d:
                return d
        except Exception:
            pass
    d = os.path.join(HOME, "Pictures")
    return d if os.path.isdir(d) else HOME


def resolve_sources(args: dict) -> list[str]:
    """Image files to work on: paths in the words, files copied in the file manager, or the clipboard picture."""
    explicit = [p for p in args.get("paths") or []]
    if explicit:
        for p in explicit:
            if not _is_image_file(p):
                raise ImageError(f"I can't find the image {os.path.basename(p)}")
        return explicit
    files = clipboard_files()
    if files:
        return files
    img = clipboard_image()
    if img:
        data, ext = img
        d = pictures_dir()
        os.makedirs(d, exist_ok=True)
        path = unique(os.path.join(d, time.strftime("Clipboard image %Y-%m-%d %H-%M-%S") + ext))
        with open(path, "wb") as f:
            f.write(data)
        return [path]
    raise ImageError("Copy an image or a file first, or say its path")


def unique(path: str) -> str:
    """Never overwrite: add (2), (3) ... when the name is taken."""
    root, ext = os.path.splitext(path)
    n, p = 2, path
    while os.path.exists(p):
        p = f"{root} ({n}){ext}"
        n += 1
    return p


def sibling(src: str, suffix: str, ext: str | None = None) -> str:
    root, e = os.path.splitext(src)
    return unique(f"{root}{suffix}{ext if ext is not None else e}")


# ================================================================ pixels

def open_image(path: str):
    Image, ImageOps = _pil()
    try:
        im = Image.open(path)
        im.load()
    except (OSError, ValueError) as e:
        raise ImageError(f"I can't read {os.path.basename(path)} as an image ({e.__class__.__name__})") from None
    return ImageOps.exif_transpose(im)


def _fmt_of(path: str) -> str:
    e = os.path.splitext(path)[1].lower().lstrip(".")
    return {"jpeg": "jpg", "tif": "tiff"}.get(e, e) or "png"


def _flatten(im):
    Image, _ = _pil()
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        bg = Image.new("RGB", im.size, (255, 255, 255))
        im = im.convert("RGBA")
        bg.paste(im, mask=im.split()[3])
        return bg
    return im.convert("RGB") if im.mode != "RGB" else im


def encode(im, fmt: str, quality: int = 85) -> bytes:
    """Encode in memory with Pillow."""
    Image, _ = _pil()
    buf = io.BytesIO()
    if fmt == "jpg":
        _flatten(im).save(buf, "JPEG", quality=quality, optimize=True, progressive=True)
    elif fmt == "webp":
        (im if im.mode in ("RGB", "RGBA") else im.convert("RGBA" if "A" in im.mode else "RGB")).save(buf, "WEBP", quality=quality, method=6)
    elif fmt == "avif":
        try:
            im.convert("RGBA" if "A" in im.mode else "RGB").save(buf, "AVIF", quality=quality)
        except (KeyError, ValueError, OSError):
            raise ToolMissing(INSTALL["avif"]) from None
    elif fmt == "png":
        (im if im.mode in ("RGB", "RGBA", "L", "LA", "P") else im.convert("RGBA")).save(buf, "PNG", optimize=True)
    else:
        raise ImageError(f"I can't write {fmt} files")
    return buf.getvalue()


def _tool_encode(im, fmt: str, path: str, quality: int) -> bool:
    """Smaller files with cwebp / oxipng / avifenc when the machine has them. False means: use Pillow instead."""
    if fmt == "webp" and have("cwebp"):
        with tempfile.TemporaryDirectory() as td:
            tmp = os.path.join(td, "in.png")
            im.convert("RGBA" if "A" in im.mode else "RGB").save(tmp)
            r = subprocess.run(["cwebp", "-quiet", "-q", str(quality), "-m", "6", tmp, "-o", path], capture_output=True, timeout=120)
        return r.returncode == 0 and os.path.exists(path)
    return False


def save(im, path: str, quality: int = 85) -> str:
    """Write im to path in the format its extension names."""
    fmt = _fmt_of(path)
    if fmt == "avif":
        try:
            data = encode(im, "avif", quality)
        except ToolMissing:
            if not have("avifenc"):
                raise
            with tempfile.TemporaryDirectory() as td:
                tmp = os.path.join(td, "in.png")
                im.convert("RGBA" if "A" in im.mode else "RGB").save(tmp)
                r = subprocess.run(["avifenc", "-q", str(quality), tmp, path], capture_output=True, timeout=180)
            if r.returncode != 0:
                raise ToolMissing(INSTALL["avif"]) from None
            return path
        with open(path, "wb") as f:
            f.write(data)
        return path
    if not _tool_encode(im, fmt, path, quality):
        with open(path, "wb") as f:
            f.write(encode(im, fmt, quality))
    if fmt == "png" and have("oxipng"):
        subprocess.run(["oxipng", "-q", "-o", "3", "--strip", "safe", path], capture_output=True, timeout=120)
    return path


def fit_cover(im, w: int, h: int):
    Image, ImageOps = _pil()
    if h == 0:
        h = max(1, round(im.height * w / im.width))
    return ImageOps.fit(im, (w, h), method=Image.LANCZOS, centering=(0.5, 0.5))


def scale_to_width(im, w: int):
    Image, _ = _pil()
    return im.resize((w, max(1, round(im.height * w / im.width))), Image.LANCZOS)


# ================================================================ the commands

def _need_pillow_or_magick(src: str, out: str, magick_args: list[str]) -> bool:
    """When Pillow is missing, ImageMagick can still resize and convert. True if it did."""
    exe = shutil.which("magick") or shutil.which("convert")
    if not exe:
        return False
    r = subprocess.run([exe, src, *magick_args, out], capture_output=True, timeout=120)
    return r.returncode == 0 and os.path.exists(out)


def remove_background(src: str) -> str:
    exe = shutil.which("rembg")
    if not exe:
        raise ToolMissing(INSTALL["rembg"])
    out = sibling(src, "-nobg", ".png")
    r = subprocess.run([exe, "i", src, out], capture_output=True, timeout=300)
    if r.returncode != 0 or not os.path.exists(out):
        err = (r.stderr or b"").decode("utf-8", "replace").strip().splitlines()[-1:] or ["no output"]
        raise ImageError(f"rembg failed: {err[0][:120]}")
    return out


def upscale(src: str, factor: int = 2) -> str:
    exe = shutil.which("realesrgan-ncnn-vulkan")
    if not exe:
        raise ToolMissing(INSTALL["realesrgan"])
    out = sibling(src, f"-{factor}x", ".png")
    with tempfile.TemporaryDirectory() as td:
        big = os.path.join(td, "x4.png")
        r = subprocess.run([exe, "-i", src, "-o", big, "-n", "realesrgan-x4plus", "-s", "4", "-f", "png"], capture_output=True, timeout=900)
        if r.returncode != 0 or not os.path.exists(big):
            raise ImageError("The upscaler failed; check that a Vulkan GPU driver is installed")
        if factor == 4:
            shutil.copyfile(big, out)
        else:
            Image, _ = _pil()
            orig = open_image(src)
            res = Image.open(big)
            res.load()
            res.resize((orig.width * factor, orig.height * factor), Image.LANCZOS).save(out)
    return out


def resize_preset(src: str, label: str, size: tuple[int, int]) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")
    out = sibling(src, f"-{slug}")
    try:
        im = open_image(src)
    except ToolMissing:
        w, h = size
        if _need_pillow_or_magick(src, out, ["-resize", f"{w}x{h}^" if h else f"{w}x", "-gravity", "center", "-extent", f"{w}x{h}"] if h else ["-resize", f"{w}x"]):
            return out
        raise
    save(fit_cover(im, *size), out, 90)
    return out


def convert(src: str, fmt: str) -> str:
    out = sibling(src, "", "." + fmt)
    if os.path.abspath(out) == os.path.abspath(src):  # same name, same format: still a new file
        out = sibling(src, "-copy", "." + fmt)
    try:
        im = open_image(src)
    except ToolMissing:
        if _need_pillow_or_magick(src, out, []):
            return out
        raise
    save(im, out, 85)
    return out


def compress(src: str, limit: int) -> tuple[str, int]:
    """New file at most `limit` bytes, same format as the source (gif and bmp go to png). Returns (path, bytes)."""
    if limit < 1024:
        raise ImageError("Tell me a size, like: compress under 200 KB")
    fmt = _fmt_of(src)
    fmt = fmt if fmt in ("png", "jpg", "webp", "avif") else "png"
    im = open_image(src)
    out = sibling(src, "-compressed", "." + fmt)
    best: bytes | None = None

    def fits(data: bytes) -> bool:
        return len(data) <= limit

    cur = im
    for step in range(14):
        if fmt == "png":
            cands = [encode(cur, "png")]
            if not fits(cands[0]):
                for colors in (256, 128, 64, 32):
                    q = cur.convert("RGBA").quantize(colors, method=2) if "A" in cur.mode else cur.convert("RGB").quantize(colors)
                    cands.append(encode(q, "png"))
                    if fits(cands[-1]):
                        break
            data = min(cands, key=len)
            if fits(data):
                best = data
                break
            best = data
        else:
            lo, hi, found = 5, 95, None
            while lo <= hi:
                mid = (lo + hi) // 2
                data = encode(cur, fmt, mid)
                if fits(data):
                    found, lo = data, mid + 1
                else:
                    hi = mid - 1
            if found:
                best = found
                break
            best = encode(cur, fmt, 5)
        cur = scale_to_width(cur, max(16, int(cur.width * 0.85)))
    with open(out, "wb") as f:
        f.write(best or b"")
    if fmt == "png" and best and len(best) > limit and have("oxipng"):
        subprocess.run(["oxipng", "-q", "-o", "4", "--strip", "safe", out], capture_output=True, timeout=120)
    size = os.path.getsize(out)
    if size > limit:
        raise ImageError(f"I got it down to {size // 1024} KB but not under {limit // 1024} KB; try a bigger limit")
    return out, size


def slug_name(name: str) -> str:
    return re.sub(r"-{2,}", "-", re.sub(r"[^\w.@-]+", "-", name.strip())).strip("-.") or "image"


def export_pack(sources: list[str], scales: list[int], formats: list[str], fallback: str = "", name: str = "",
                template: str = "{name}@{scale}x") -> tuple[str, list[str]]:
    """Responsive asset set. The source is treated as the largest scale; each smaller scale is scaled down from it.
    Writes <name>-export/ beside the first source plus <name>.zip. Returns (zip path, file paths)."""
    scales = sorted(set(scales)) or [1, 2, 3]
    top = scales[-1]
    exts = list(dict.fromkeys(formats + ([fallback] if fallback and fallback not in formats else [])))
    first = sources[0]
    stem = slug_name(name or os.path.splitext(os.path.basename(first))[0])
    folder = unique(os.path.join(os.path.dirname(first), f"{stem}-export"))
    os.makedirs(folder)
    made: list[str] = []
    for i, src in enumerate(sources, 1):
        im = open_image(src)
        nm = stem if len(sources) == 1 else f"{stem}-{i}" if name else slug_name(os.path.splitext(os.path.basename(src))[0])
        for s in scales:
            w = max(1, round(im.width * s / top))
            scaled = im if w == im.width else scale_to_width(im, w)
            for ext in exts:
                p = unique(os.path.join(folder, template.format(name=nm, scale=s) + "." + ext))
                save(scaled, p, 82 if ext in ("webp", "avif") else 90)
                made.append(p)
    zp = unique(os.path.join(os.path.dirname(first), f"{stem}.zip"))
    with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED) as z:
        for p in made:
            z.write(p, os.path.join(os.path.basename(folder), os.path.basename(p)))
    return zp, made


def _kb(n: int) -> str:
    return f"{n / 1024:.0f} KB" if n >= 10240 else f"{n / 1024:.1f} KB"


def _card(title: str, text: str, path: str = "") -> dict:
    return {"type": "info", "icon": "image", "title": title, "text": text, **({"path": path} if path else {})}


def run(a: dict, emit=None) -> dict:
    """Do an image command. Never raises for the problems a user can fix; those come back as a message."""
    op = a["op"]
    try:
        srcs = resolve_sources(a)
        if op == "export":
            zp, files = export_pack(srcs, a.get("scales") or [1, 2, 3], a.get("formats") or ["webp"], a.get("fallback", ""), a.get("name", ""))
            where = os.path.dirname(zp).replace(HOME, "~")
            msg = f"Exported {len(files)} files and a zip: {os.path.basename(zp)}"
            return {"say": msg, "card": _card(os.path.basename(zp), f"{len(files)} files · {_kb(os.path.getsize(zp))} zip · in {where}", zp),
                    "paths": [zp, *files]}
        outs: list[str] = []
        notes: list[str] = []
        for src in srcs:
            if op == "rembg":
                outs.append(remove_background(src))
            elif op == "upscale":
                outs.append(upscale(src, a.get("factor", 2)))
            elif op == "resize":
                outs.append(resize_preset(src, a["preset"], tuple(a["size"])))
            elif op == "convert":
                outs.append(convert(src, a["format"]))
            elif op == "compress":
                lim = a.get("limit") or 0
                if lim and os.path.getsize(src) <= lim:
                    notes.append(f"{os.path.basename(src)} is already under {_kb(lim)}")
                    continue
                o, size = compress(src, lim)
                outs.append(o)
                notes.append(f"{_kb(os.path.getsize(src))} to {_kb(size)}")
            else:
                raise ImageError(f"unknown image command {op}")
        if not outs:
            return {"say": notes[0].capitalize() if notes else "Nothing to do", "card": _card("Image", "; ".join(notes)), "paths": []}
        verb = {"rembg": "Background removed", "upscale": f"Upscaled {a.get('factor', 2)}x", "resize": f"Resized for {a.get('preset')}",
                "convert": f"Converted to {a.get('format')}", "compress": "Compressed"}[op]
        title = os.path.basename(outs[0]) if len(outs) == 1 else f"{len(outs)} images"
        extra = (" · " + notes[0]) if notes and len(outs) == 1 else ""
        return {"say": f"{verb}: saved {title} beside the original", "card": _card(title, f"{verb}{extra} · {os.path.dirname(outs[0]).replace(HOME, '~')}", outs[0]),
                "paths": outs}
    except (ToolMissing, ImageError) as e:
        return {"say": str(e), "card": {"type": "info", "icon": "image_not_supported", "title": "Image prep", "text": str(e)}, "paths": []}
    except subprocess.TimeoutExpired:
        msg = "That took too long and was stopped"
        return {"say": msg, "card": {"type": "info", "icon": "image_not_supported", "title": "Image prep", "text": msg}, "paths": []}
