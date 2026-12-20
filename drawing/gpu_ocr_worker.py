"""Read text from screenshots on the GPU, in a process that stays warm.

The daemon runs on the system python, the GPU libraries (onnxruntime-gpu, CUDA) live in a separate venv, so
drawing/gpu_ocr.py starts this file with that venv's python once and keeps it. One JSON request per line on stdin
({"path"}), one JSON answer per line on stdout ({"lines": [[quad, text, conf], ...], "ms"} or {"error"}). The first
line out is {"ready": true, "gpu": bool, "provider": name} once the models are loaded and warmed up.
"""
from __future__ import annotations

import json
import os
import sys
import time

MAX_SIDE = 2600     # rapidocr shrinks anything longer than this; the model's own screenshots are far smaller


def _load():
    import onnxruntime as ort  # noqa: PLC0415
    try:
        ort.preload_dlls()   # onnxruntime-gpu: find the CUDA/cuDNN libraries that came as pip wheels
    except Exception:  # noqa: BLE001
        pass
    avail = ort.get_available_providers()
    cuda = "CUDAExecutionProvider" in avail
    dml = "DmlExecutionProvider" in avail and not cuda
    from rapidocr_onnxruntime import RapidOCR  # noqa: PLC0415
    from rapidocr_onnxruntime.utils import infer_engine  # noqa: PLC0415
    orig = infer_engine.OrtInferSession._get_ep_list

    def ep_list(self):      # the default EXHAUSTIVE cuDNN search re-runs for every new image width: ~0.4 s each
        eps = orig(self)
        for _, opts in eps:
            if isinstance(opts, dict) and "cudnn_conv_algo_search" in opts:
                opts["cudnn_conv_algo_search"] = "HEURISTIC"
        return eps
    infer_engine.OrtInferSession._get_ep_list = ep_list
    kw = dict(max_side_len=MAX_SIDE, text_score=0.5, rec_batch_num=int(os.environ.get("NIMBUS_OCR_BATCH", "16")))
    if cuda:
        kw.update(det_use_cuda=True, cls_use_cuda=True, rec_use_cuda=True)
    elif dml:
        kw.update(det_use_dml=True, cls_use_dml=True, rec_use_dml=True)
    eng = RapidOCR(**kw)
    name = "cuda" if cuda else "directml" if dml else "cpu"
    return eng, name


GAP_FRAC = 0.25     # a gap wider than this share of the line height between two letters is a space


def split_words(chars: list, boxes: list, confs: list, h: float) -> list:
    """RapidOCR's recogniser often drops the spaces of small text ("canalsoopen"), so words are rebuilt from the
    letters' own boxes: split at a space character or at a gap wider than GAP_FRAC of the line height.
    -> [[word, x0, y0, x1, y1, conf], ...] in image pixels."""
    words, cur = [], []

    def flush():
        if cur:
            xs0 = [b[0] for _, b, _ in cur]
            xs1 = [b[2] for _, b, _ in cur]
            ys0 = [b[1] for _, b, _ in cur]
            ys1 = [b[3] for _, b, _ in cur]
            words.append(["".join(c for c, _, _ in cur), min(xs0), min(ys0), max(xs1), max(ys1),
                          sum(c for _, _, c in cur) / len(cur)])
            cur.clear()
    for ch, q, cf in zip(chars, boxes, confs):
        if not str(ch).strip():
            flush()
            continue
        b = [min(p[0] for p in q), min(p[1] for p in q), max(p[0] for p in q), max(p[1] for p in q)]
        if cur and b[0] - cur[-1][1][2] > GAP_FRAC * max(h, 1):
            flush()
        cur.append((str(ch), b, float(cf)))
    flush()
    return words


def main() -> int:
    out = sys.stdout
    sys.stdout = sys.stderr   # anything the libraries print must not break the line protocol
    try:
        eng, provider = _load()
        import numpy as np  # noqa: PLC0415
        import cv2  # noqa: PLC0415
        warm = np.full((1568, 1388, 3), 255, dtype="uint8")     # about the size of the model's screenshot, with text
        for i in range(40):
            cv2.putText(warm, f"Settings File Edit View {i}", (20 + 30 * (i % 5), 30 + 38 * i), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 0), 1)
        for _ in range(3):
            eng(warm, use_det=True, use_cls=False, use_rec=True)
        out.write(json.dumps({"ready": True, "gpu": provider != "cpu", "provider": provider}) + "\n")
        out.flush()
    except Exception as e:  # noqa: BLE001
        out.write(json.dumps({"ready": False, "error": f"{e.__class__.__name__}: {e}"}) + "\n")
        out.flush()
        return 1
    import cv2  # noqa: PLC0415
    for line in sys.stdin:
        try:
            req = json.loads(line)
            t0 = time.perf_counter()
            img = cv2.imread(str(req["path"]))
            if img is None:
                raise ValueError("cannot read image")
            res, _ = eng(img, use_det=True, use_cls=False, use_rec=True, return_word_box=True)
            lines = []
            for r in res or []:
                q, t, c = r[0], str(r[1]), float(r[2])
                ys = [p[1] for p in q]
                words = split_words(r[4], r[3], r[5], max(ys) - min(ys)) if len(r) >= 6 else []
                lines.append([[[float(p[0]), float(p[1])] for p in q], t, c, words])
            ans = {"lines": lines, "ms": round((time.perf_counter() - t0) * 1000)}
        except Exception as e:  # noqa: BLE001
            ans = {"error": f"{e.__class__.__name__}: {e}"}
        out.write(json.dumps(ans) + "\n")
        out.flush()
    return 0


if __name__ == "__main__":
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
    sys.exit(main())
