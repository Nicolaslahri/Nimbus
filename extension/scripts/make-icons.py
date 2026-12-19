#!/usr/bin/env python3
"""Render the Nimbus Hands icons (16/32/48/128) with Pillow.

Design: dark navy glass rounded tile, 1px white hairline, and a soft cloud mark
filled with the Nimbus cyan (#83e4fa) to violet (#bdaaff) diagonal gradient.
Usage: python3 make-icons.py [out_dir]   (default: ../icons)
"""
import os
import sys
from PIL import Image, ImageDraw, ImageFilter

SS = 8  # supersampling factor
SIZES = (16, 32, 48, 128)
CYAN = (0x83, 0xE4, 0xFA)
VIOLET = (0xBD, 0xAA, 0xFF)
NAVY_TOP = (0x27, 0x29, 0x40)
NAVY_BOT = (0x16, 0x17, 0x25)


def lerp(a, b, t):
    return tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(3))


def gradient(size, c0, c1, diagonal):
    img = Image.new("RGB", (size, size))
    px = img.load()
    for y in range(size):
        for x in range(size):
            t = ((x + y) / (2 * (size - 1))) if diagonal else (y / (size - 1))
            px[x, y] = lerp(c0, c1, t)
    return img


def render(size):
    n = size * SS
    base = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    radius = int(n * 0.24)
    tile_mask = Image.new("L", (n, n), 0)
    ImageDraw.Draw(tile_mask).rounded_rectangle((0, 0, n - 1, n - 1), radius, fill=255)
    tile = gradient(n, NAVY_TOP, NAVY_BOT, diagonal=False).convert("RGBA")
    base.paste(tile, (0, 0), tile_mask)

    # cloud mark: three circles plus a flat-bottomed rounded body
    cloud = Image.new("L", (n, n), 0)
    d = ImageDraw.Draw(cloud)
    cx, cy = n / 2, n * 0.54
    w = n * 0.64
    left, right = cx - w / 2, cx + w / 2
    bottom = cy + n * 0.14
    body_h = n * 0.26
    d.rounded_rectangle((left, bottom - body_h, right, bottom), body_h / 2, fill=255)
    r1, r2 = n * 0.15, n * 0.20
    d.ellipse((cx - n * 0.17 - r1, bottom - body_h - r1 * 0.55,
               cx - n * 0.17 + r1, bottom - body_h + r1 * 1.45), fill=255)
    d.ellipse((cx + n * 0.06 - r2, bottom - body_h - r2 * 1.05,
               cx + n * 0.06 + r2, bottom - body_h + r2 * 0.95), fill=255)
    fill = gradient(n, CYAN, VIOLET, diagonal=True).convert("RGBA")
    if size >= 32:  # soft glow behind the mark
        glow = cloud.filter(ImageFilter.GaussianBlur(n * 0.04)).point(lambda v: int(v * 0.35))
        glow_img = Image.new("RGBA", (n, n), CYAN + (0,))
        glow_img.putalpha(glow)
        base = Image.alpha_composite(base, glow_img)
    base.paste(fill, (0, 0), cloud)

    # 1px hairline (white at ~14%), scaled with size but never below 1px
    line = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    lw = max(SS, int(n * 0.012))
    ImageDraw.Draw(line).rounded_rectangle((0, 0, n - 1, n - 1), radius,
                                           outline=(255, 255, 255, 36), width=lw)
    base = Image.alpha_composite(base, line)
    # re-clip to the tile so nothing leaks outside the rounded corners
    base.putalpha(Image.composite(base.getchannel("A"), Image.new("L", (n, n), 0), tile_mask))
    return base.resize((size, size), Image.LANCZOS)


def main():
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "icons")
    os.makedirs(out, exist_ok=True)
    for s in SIZES:
        render(s).save(os.path.join(out, f"icon{s}.png"), optimize=True)
    print("wrote", ", ".join(f"icon{s}.png" for s in SIZES), "to", os.path.abspath(out))


if __name__ == "__main__":
    main()
