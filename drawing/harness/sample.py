"""A synthetic app window to draw over (so scenes render without a real desktop) and the boxes inside it."""
from __future__ import annotations

W, H = 1920, 1080

# name -> (box x, y, w, h, kind)
ELEMENTS = {
    "m1": ("Save", (1340, 900, 150, 52, "primary")),
    "m2": ("Cancel", (1160, 900, 150, 52, "button")),
    "m3": ("Search", (520, 150, 760, 52, "field")),
    "m4": ("Settings", (60, 330, 300, 48, "nav")),
    "m5": ("Project name", (520, 280, 560, 52, "field")),
    "m6": ("Password", (520, 380, 560, 52, "field")),
    "m7": ("Export", (1560, 150, 220, 52, "button")),
    "m8": ("Notifications", (520, 520, 400, 44, "toggle")),
    "m9": ("Account", (60, 270, 300, 48, "nav")),
}


def image(w: int = W, h: int = H):
    from PIL import Image, ImageDraw, ImageFont
    im = Image.new("RGB", (w, h), "#e9ebf0")
    d = ImageDraw.Draw(im)
    try:
        f = ImageFont.truetype("DejaVuSans.ttf", 22)
        fb = ImageFont.truetype("DejaVuSans-Bold.ttf", 30)
    except OSError:
        f = fb = ImageFont.load_default()
    d.rectangle((0, 0, w, 60), fill="#252a3a")
    d.text((24, 16), "Acme Studio  -  Project settings", fill="#f0f2f8", font=f)
    d.rectangle((0, 60, 400, h), fill="#f6f7fa")
    d.line((400, 60, 400, h), fill="#d3d6e0", width=2)
    d.text((520, 90), "Project settings", fill="#1d2130", font=fb)
    for key, (name, (x, y, bw, bh, kind)) in ELEMENTS.items():
        if kind == "primary":
            d.rounded_rectangle((x, y, x + bw, y + bh), 10, fill="#3b6df0")
            d.text((x + bw / 2, y + bh / 2), name, fill="white", font=f, anchor="mm")
        elif kind == "button":
            d.rounded_rectangle((x, y, x + bw, y + bh), 10, fill="#ffffff", outline="#c3c8d6", width=2)
            d.text((x + bw / 2, y + bh / 2), name, fill="#1d2130", font=f, anchor="mm")
        elif kind == "field":
            d.text((x, y - 28), name, fill="#5b6075", font=f)
            d.rounded_rectangle((x, y, x + bw, y + bh), 8, fill="#ffffff", outline="#c3c8d6", width=2)
            d.text((x + 14, y + bh / 2), "hunter2-real-secret" if name == "Password" else "Quarterly report" if "name" in name else "", fill="#2a2f42", font=f, anchor="lm")
        elif kind == "nav":
            d.text((x + 16, y + bh / 2), name, fill="#2a2f42", font=f, anchor="lm")
        elif kind == "toggle":
            d.text((x, y + bh / 2), name, fill="#2a2f42", font=f, anchor="lm")
            d.rounded_rectangle((x + 300, y + 6, x + 360, y + 38), 16, fill="#3b6df0")
            d.ellipse((x + 332, y + 9, x + 358, y + 35), fill="white")
    return im


def marks(w: int = W, h: int = H) -> list[dict]:
    return [{"id": k, "name": n, "box": [b[0], b[1], b[2], b[3]]} for k, (n, b) in ELEMENTS.items()]
