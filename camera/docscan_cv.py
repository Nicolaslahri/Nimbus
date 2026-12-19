"""Geometry and clean-up for scanned pages: find the sheet in a frame, flatten it, remove shadows, boost contrast.

OpenCV is used when it is installed (pip install opencv-python-headless); every step has a numpy-only fallback, so
this works, a little less sharply, without it. Pure functions on BGR uint8 arrays: nothing here touches a camera,
a file or the network.
"""
import numpy as np

MIN_AREA = 0.15      # a sheet smaller than this share of the frame is probably not the page: use the whole frame


def _cv2():
    try:
        import cv2  # noqa: PLC0415
        return cv2
    except ImportError:
        return None


def full_frame_quad(img) -> np.ndarray:
    h, w = img.shape[:2]
    return np.array([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]], np.float32)


def order_corners(pts) -> np.ndarray:
    """Four points -> top-left, top-right, bottom-right, bottom-left."""
    p = np.asarray(pts, np.float32).reshape(4, 2)
    s, d = p.sum(1), p[:, 0] - p[:, 1]
    return np.array([p[np.argmin(s)], p[np.argmax(d)], p[np.argmax(s)], p[np.argmin(d)]], np.float32)


def quad_area(q) -> float:
    x, y = np.asarray(q, np.float64)[:, 0], np.asarray(q, np.float64)[:, 1]
    return float(abs(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))) / 2)


def _gray(img) -> np.ndarray:
    f = img.astype(np.float32)
    return f[:, :, 0] * 0.114 + f[:, :, 1] * 0.587 + f[:, :, 2] * 0.299


def _otsu(g: np.ndarray) -> float:
    hist, _ = np.histogram(g, bins=256, range=(0, 256))
    total, sum_all = g.size, float(np.dot(np.arange(256), hist))
    w0 = s0 = 0.0
    best, thr = -1.0, 127.0
    for t in range(256):
        w0 += hist[t]
        if w0 == 0 or w0 == total:
            continue
        s0 += t * hist[t]
        m0, m1 = s0 / w0, (sum_all - s0) / (total - w0)
        var = w0 * (total - w0) * (m0 - m1) ** 2
        if var > best:
            best, thr = var, t
    return thr


def _largest_blob(mask: np.ndarray) -> np.ndarray:
    """Largest 4-connected region of a boolean mask, found on a coarse grid (<= ~100 cells a side) and expanded back."""
    h, w = mask.shape
    k = max(1, max(h, w) // 100)
    gh, gw = h // k, w // k
    if gh < 2 or gw < 2:
        return mask
    grid = mask[:gh * k, :gw * k].reshape(gh, k, gw, k).mean(axis=(1, 3)) > 0.5
    seen = np.zeros_like(grid)
    best: list = []
    for sy, sx in zip(*np.nonzero(grid)):
        if seen[sy, sx]:
            continue
        seen[sy, sx] = True
        stack, cells = [(sy, sx)], []
        while stack:
            y, x = stack.pop()
            cells.append((y, x))
            for ny, nx in ((y + 1, x), (y - 1, x), (y, x + 1), (y, x - 1)):
                if 0 <= ny < gh and 0 <= nx < gw and grid[ny, nx] and not seen[ny, nx]:
                    seen[ny, nx] = True
                    stack.append((ny, nx))
        if len(cells) > len(best):
            best = cells
    keep = np.zeros_like(grid)
    for y, x in best:
        keep[y, x] = True
    full = np.zeros((h, w), bool)
    full[:gh * k, :gw * k] = np.repeat(np.repeat(keep, k, 0), k, 1)
    return mask & full


def _quad_numpy(img):
    """The brightest large region's four extreme corners. Works for a light sheet on a darker table."""
    g = _gray(img)
    blob = _largest_blob(g > _otsu(g))
    ys, xs = np.nonzero(blob)
    if len(xs) < 50:
        return None
    s, d = xs + ys, xs - ys
    quad = np.array([[xs[np.argmin(s)], ys[np.argmin(s)]], [xs[np.argmax(d)], ys[np.argmax(d)]],
                     [xs[np.argmax(s)], ys[np.argmax(s)]], [xs[np.argmin(d)], ys[np.argmin(d)]]], np.float32)
    area = quad_area(quad)
    if area <= 0 or len(xs) / area < 0.75:      # not a filled quadrilateral (a ragged blob, a diagonal line)
        return None
    return quad


def _quad_cv2(cv2, img):
    h, w = img.shape[:2]
    scale = 640.0 / max(h, w) if max(h, w) > 640 else 1.0
    small = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else img
    gray = cv2.GaussianBlur(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), (5, 5), 0)
    edges = cv2.dilate(cv2.Canny(gray, 50, 150), np.ones((3, 3), np.uint8), iterations=1)
    contours = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)[-2]
    best, best_area = None, 0.0
    for c in sorted(contours, key=cv2.contourArea, reverse=True)[:8]:
        approx = cv2.approxPolyDP(c, 0.02 * cv2.arcLength(c, True), True)
        if len(approx) == 4 and cv2.isContourConvex(approx):
            area = cv2.contourArea(approx)
            if area > best_area:
                best, best_area = approx.reshape(4, 2).astype(np.float32) / scale, area
    return best


def find_document_quad(img):
    """(quad, found). quad is 4x2 float32 in tl, tr, br, bl order. Falls back to the whole frame (found False)."""
    cv2 = _cv2()
    quad = None
    try:
        quad = _quad_cv2(cv2, img) if cv2 is not None else _quad_numpy(img)
        if quad is None and cv2 is not None:
            quad = _quad_numpy(img)
    except Exception:  # noqa: BLE001  (a bad frame must never break a scan)
        quad = None
    if quad is not None:
        h, w = img.shape[:2]
        if quad_area(quad) >= MIN_AREA * h * w:
            return order_corners(quad), True
    return full_frame_quad(img), False


def _homography(src, dst) -> np.ndarray:
    a, b = [], []
    for (x, y), (u, v) in zip(src, dst):
        a.append([x, y, 1, 0, 0, 0, -u * x, -u * y])
        a.append([0, 0, 0, x, y, 1, -v * x, -v * y])
        b += [u, v]
    return np.append(np.linalg.solve(np.array(a, np.float64), np.array(b, np.float64)), 1.0).reshape(3, 3)


def _warp_numpy(img, quad, w: int, h: int):
    dst = np.array([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]], np.float64)
    inv = np.linalg.inv(_homography(quad.astype(np.float64), dst))
    gy, gx = np.mgrid[0:h, 0:w]
    pts = inv @ np.stack([gx.ravel(), gy.ravel(), np.ones(gx.size)])
    sx, sy = pts[0] / pts[2], pts[1] / pts[2]
    ih, iw = img.shape[:2]
    sx, sy = np.clip(sx, 0, iw - 1.001), np.clip(sy, 0, ih - 1.001)
    x0, y0 = sx.astype(int), sy.astype(int)
    fx, fy = (sx - x0)[:, None], (sy - y0)[:, None]
    f = img.astype(np.float32)
    out = (f[y0, x0] * (1 - fx) * (1 - fy) + f[y0, x0 + 1] * fx * (1 - fy)
           + f[y0 + 1, x0] * (1 - fx) * fy + f[y0 + 1, x0 + 1] * fx * fy)
    return np.clip(out, 0, 255).astype(np.uint8).reshape(h, w, -1)


def output_size(quad, max_edge: int = 1600):
    q = np.asarray(quad, np.float64)
    w = max(np.linalg.norm(q[1] - q[0]), np.linalg.norm(q[2] - q[3]))
    h = max(np.linalg.norm(q[3] - q[0]), np.linalg.norm(q[2] - q[1]))
    k = min(1.0, max_edge / max(w, h, 1.0))
    return max(8, int(np.ceil(w * k)) + 1), max(8, int(np.ceil(h * k)) + 1)


def warp_to_rect(img, quad):
    """Flatten the sheet inside quad (tl, tr, br, bl) into an upright rectangle."""
    quad = np.asarray(quad, np.float32)
    w, h = output_size(quad)
    cv2 = _cv2()
    if cv2 is not None:
        dst = np.array([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]], np.float32)
        return cv2.warpPerspective(img, cv2.getPerspectiveTransform(quad, dst), (w, h), flags=cv2.INTER_LINEAR)
    return _warp_numpy(img, quad, w, h)


def _box_blur(ch: np.ndarray, k: int) -> np.ndarray:
    """Mean over a (2k+1) square window with edge padding, by integral image."""
    p = np.pad(ch, k + 1, mode="edge").astype(np.float64)
    c = p.cumsum(0).cumsum(1)
    n = 2 * k + 1
    s = c[n:, n:] - c[:-n, n:] - c[n:, :-n] + c[:-n, :-n]
    h, w = ch.shape
    return (s[:h, :w] / (n * n)).astype(np.float32)


def remove_shadow(img):
    """Divide by a heavily blurred copy of the page (its lighting) so shadows and uneven light drop out."""
    f = img.astype(np.float32)
    h, w = f.shape[:2]
    k = max(7, min(h, w) // 12)
    cv2 = _cv2()
    out = np.empty_like(f)
    for c in range(f.shape[2]):
        ch = f[:, :, c]
        if cv2 is not None:
            bg = cv2.GaussianBlur(cv2.dilate(ch, np.ones((7, 7), np.uint8)), (0, 0), k / 2.0)
        else:
            bg = _box_blur(ch, k)
        out[:, :, c] = np.clip(ch / np.maximum(bg, 1.0) * 255.0, 0, 255)
    return out.astype(np.uint8)


def boost_contrast(img, low_pct: float = 2.0, high_pct: float = 99.0):
    """Stretch so the page paper goes to white and the ink to dark."""
    f = img.astype(np.float32)
    lo, hi = np.percentile(f, low_pct), np.percentile(f, high_pct)
    if hi - lo < 1:
        return img
    return (np.clip((f - lo) / (hi - lo), 0, 1) * 255).astype(np.uint8)


def clean_page(img):
    """The corrected, shadow-free, high-contrast image."""
    return boost_contrast(remove_shadow(img))


def scan(img):
    """frame -> (clean upright image, quad, found)."""
    quad, found = find_document_quad(img)
    return clean_page(warp_to_rect(img, quad)), quad, found
