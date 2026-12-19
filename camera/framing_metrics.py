"""Framing and lighting numbers for one video-call picture. Pure numpy: no OpenCV, no models, no camera, no disk.

Everything takes a BGR uint8 image (H x W x 3) and a face box (x, y, w, h) in pixels, and returns plain numbers and
tip codes. The call-check feature decides what to say; this file only measures and ranks. Nothing here knows who anyone
is: a face is a rectangle.
"""
import numpy as np

# Thresholds (tuned by eye on webcam frames; tests pin the behaviour, not the exact numbers).
SIZE_MIN, SIZE_MAX = 25.0, 45.0      # face height as percent of frame height: the ideal band
OFF_CENTRE_PCT = 15.0                # |horizontal offset| above this is "off centre"
HEADROOM_MIN, HEADROOM_MAX = 3.0, 35.0   # face top to frame top, percent of frame height
BACKLIT_RATIO = 1.6                  # background brightness over face brightness
BACKLIT_MIN_BG = 90.0                # ...and the background has to be properly bright, not just a dark room
DIM_FACE = 70.0                      # mean face luma (0-255) below this is dim
OVEREXPOSED_PCT = 8.0                # percent of face pixels at or above BLOWN
BLOWN = 250
NOISE_LIMIT = 3.5                    # mean high-frequency amplitude in dark areas
DARK_LUMA = 60.0
MIN_DARK_FRACTION = 0.02             # too little dark area and the noise proxy is not trusted

# Tip codes, most important first. The order here is the ranking.
PRIORITY = ("no_face", "backlit", "too_dim", "overexposed", "camera_low", "camera_high", "too_small", "too_big",
            "off_centre", "noisy", "others")
MAX_TIPS = 3

TIP_TEXT = {
    "no_face": "I cannot see your face. Point the camera at yourself and sit in front of it.",
    "backlit": "There is a bright window behind you, turn toward it or close the blinds.",
    "too_dim": "Light on your face is dim, add a lamp in front of you.",
    "overexposed": "Your face is washed out, turn the light down or move it back a little.",
    "camera_low": "Move your camera up a little.",
    "camera_high": "Move your camera down a little.",
    "too_small": "You look small in the picture, move a bit closer to the camera.",
    "too_big": "You are very close to the camera, sit back a little.",
    "off_centre": "Sit nearer the middle of the picture.",
    "noisy": "The picture looks grainy, more light on your face will clean it up.",
    "others": "Someone else is in frame.",
}


def luma(img) -> np.ndarray:
    """BGR uint8 -> float32 brightness 0..255 (Rec. 601 weights)."""
    a = np.asarray(img, dtype=np.float32)
    if a.ndim == 2:
        return a
    return a[..., 0] * 0.114 + a[..., 1] * 0.587 + a[..., 2] * 0.299


def median_frame(frames) -> np.ndarray:
    """Per-pixel median of several frames of the same size (one frame comes back as is). Smooths noise and motion."""
    arr = [np.asarray(f) for f in frames]
    if not arr:
        raise ValueError("no frames")
    if len(arr) == 1:
        return arr[0].copy()
    return np.median(np.stack(arr), axis=0).astype(np.uint8)


def _clip_box(box, w: int, h: int):
    x, y, bw, bh = (int(round(v)) for v in box)
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(w, x + bw), min(h, y + bh)
    return x0, y0, max(x0 + 1, x1), max(y0 + 1, y1)


def _face_core(lum: np.ndarray, box):
    """Middle 60 percent of the face box: skin, without hair, ears or the background corners of the rectangle."""
    h, w = lum.shape
    x0, y0, x1, y1 = _clip_box(box, w, h)
    cw, ch = x1 - x0, y1 - y0
    cx0, cy0 = x0 + int(cw * 0.2), y0 + int(ch * 0.2)
    cx1, cy1 = max(cx0 + 1, x1 - int(cw * 0.2)), max(cy0 + 1, y1 - int(ch * 0.2))
    return lum[cy0:cy1, cx0:cx1]


def centre_offset_pct(box, frame_w: int) -> float:
    """Horizontal distance of the face centre from the frame centre, percent of frame width (signed, + is right)."""
    x, _y, w, _h = box
    return ((x + w / 2.0) - frame_w / 2.0) / float(frame_w) * 100.0


def headroom_pct(box, frame_h: int) -> float:
    """Space between the top of the face box and the top of the frame, percent of frame height."""
    return float(box[1]) / float(frame_h) * 100.0


def face_size_pct(box, frame_h: int) -> float:
    return float(box[3]) / float(frame_h) * 100.0


def brightness(img, box) -> tuple:
    """(face mean luma, background mean luma) on a 0..255 scale. The background is everything outside the box."""
    lum = luma(img)
    face = float(_face_core(lum, box).mean())
    h, w = lum.shape
    x0, y0, x1, y1 = _clip_box(box, w, h)
    mask = np.ones(lum.shape, bool)
    mask[y0:y1, x0:x1] = False
    bg = float(lum[mask].mean()) if mask.any() else face
    return face, bg


def overexposed_pct(img, box) -> float:
    """Percent of face pixels that are blown out to (nearly) pure white."""
    core = _face_core(luma(img), box)
    return float((core >= BLOWN).mean() * 100.0)


def noise_level(img) -> float:
    """High-frequency energy in the dark parts of the picture: mean |pixel - 3x3 average| where the local brightness is
    low. 0.0 when there is no dark area to judge. Grain shows up there first, in cheap sensors and dim rooms."""
    lum = luma(img)
    if lum.shape[0] < 3 or lum.shape[1] < 3:
        return 0.0
    p = np.pad(lum, 1, mode="edge")
    h, w = lum.shape
    blur = sum(p[dy:dy + h, dx:dx + w] for dy in range(3) for dx in range(3)) / 9.0
    dark = blur < DARK_LUMA
    if dark.mean() < MIN_DARK_FRACTION:
        return 0.0
    return float(np.abs(lum - blur)[dark].mean())


def analyse(img, boxes) -> dict:
    """All the numbers for one picture. boxes is the list of face boxes found (x, y, w, h); the biggest is "you"."""
    h, w = np.asarray(img).shape[:2]
    boxes = [tuple(b) for b in boxes]
    out = {"faces": len(boxes), "frame": (w, h), "noise": noise_level(img)}
    if not boxes:
        return out
    box = max(boxes, key=lambda b: b[2] * b[3])
    face_l, bg_l = brightness(img, box)
    out.update(box=box, offset_pct=centre_offset_pct(box, w), headroom_pct=headroom_pct(box, h),
               size_pct=face_size_pct(box, h), face_luma=face_l, bg_luma=bg_l,
               bg_ratio=bg_l / max(face_l, 1.0), over_pct=overexposed_pct(img, box))
    return out


def tip_codes(m: dict) -> list:
    """The problems found in analyse() output, as tip codes, most important first, at most MAX_TIPS."""
    if not m.get("faces"):
        return ["no_face"]
    found = set()
    backlit = m["bg_ratio"] > BACKLIT_RATIO and m["bg_luma"] >= BACKLIT_MIN_BG
    dim = m["face_luma"] < DIM_FACE
    if backlit:
        found.add("backlit")
    elif dim:
        found.add("too_dim")
    if m["over_pct"] > OVEREXPOSED_PCT:
        found.add("overexposed")
    if m["headroom_pct"] < HEADROOM_MIN:
        found.add("camera_low")
    elif m["headroom_pct"] > HEADROOM_MAX:
        found.add("camera_high")
    if m["size_pct"] < SIZE_MIN:
        found.add("too_small")
    elif m["size_pct"] > SIZE_MAX:
        found.add("too_big")
    if abs(m["offset_pct"]) > OFF_CENTRE_PCT:
        found.add("off_centre")
    if m["noise"] > NOISE_LIMIT and not (backlit or dim):   # the lamp that fixes dim also fixes grain: one tip, not two
        found.add("noisy")
    if m["faces"] > 1:
        found.add("others")
    return [c for c in PRIORITY if c in found][:MAX_TIPS]


def status_rows(m: dict) -> list:
    """One row per metric for the result card: {id, label, value, ok}. Plain words; nothing identifies anyone."""
    if not m.get("faces"):
        return [{"id": "face", "label": "Your face", "value": "Not found", "ok": False}]
    backlit = m["bg_ratio"] > BACKLIT_RATIO and m["bg_luma"] >= BACKLIT_MIN_BG
    dim = m["face_luma"] < DIM_FACE
    light = "Backlit" if backlit else "Dim" if dim else "Even"
    off = abs(m["offset_pct"])
    return [
        {"id": "centre", "label": "Centred", "value": f"{round(off)}% off centre" if off >= 1 else "In the middle",
         "ok": off <= OFF_CENTRE_PCT},
        {"id": "headroom", "label": "Headroom", "value": f"{round(m['headroom_pct'])}% of the frame",
         "ok": HEADROOM_MIN <= m["headroom_pct"] <= HEADROOM_MAX},
        {"id": "size", "label": "Face size", "value": f"{round(m['size_pct'])}% of the frame height",
         "ok": SIZE_MIN <= m["size_pct"] <= SIZE_MAX},
        {"id": "light", "label": "Light on your face", "value": light, "ok": light == "Even"},
        {"id": "exposure", "label": "Overexposure", "value": f"{round(m['over_pct'])}%", "ok": m["over_pct"] <= OVEREXPOSED_PCT},
        {"id": "noise", "label": "Picture grain", "value": "Low" if m["noise"] <= NOISE_LIMIT else "Grainy",
         "ok": m["noise"] <= NOISE_LIMIT},
        {"id": "people", "label": "People in frame", "value": str(m["faces"]), "ok": m["faces"] <= 1},
    ]
