"""OCR for scanned pages and images (RapidOCR, ONNX, CPU). Returns text in reading order plus mean confidence."""
from __future__ import annotations

import io
import logging
import threading

import numpy as np

from app.core.config import settings

LOG = logging.getLogger("pccoe.ocr")
_local = threading.local()  # one engine per thread: OCR runs in parallel without sharing sessions
LOW_CONFIDENCE = 0.75


def _get():
    engine = getattr(_local, "engine", None)
    if engine is None:
        from rapidocr import RapidOCR

        # cap ONNX threads: the default (-1 = every core) oversubscribes the CPU shared with embedding and crawling
        engine = _local.engine = RapidOCR(params={"EngineConfig.onnxruntime.intra_op_num_threads": 2,
                                                  "EngineConfig.onnxruntime.inter_op_num_threads": 1, "Global.log_level": "warning"})
    return engine


def available() -> bool:
    if not settings.ocr_enabled:
        return False
    try:
        _get()
        return True
    except Exception as exc:
        LOG.warning("OCR unavailable: %s", exc)
        return False


def ocr_image(image_bytes: bytes) -> tuple[str, float | None]:
    from PIL import Image

    img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    if max(img.size) > 4000:
        img.thumbnail((4000, 4000))
    arr = np.asarray(img)
    result = _get()(arr)
    boxes = getattr(result, "boxes", None)
    txts = getattr(result, "txts", None)
    scores = getattr(result, "scores", None)
    if boxes is None or txts is None or len(txts) == 0:
        return "", None
    items = sorted(zip(boxes, txts, scores), key=lambda x: (round(float(np.mean([p[1] for p in x[0]])) / 18), float(np.min([p[0] for p in x[0]]))))
    lines: list[list[str]] = []
    last_row = None
    for box, txt, _ in items:
        row = round(float(np.mean([p[1] for p in box])) / 18)
        if last_row is None or row != last_row:
            lines.append([])
            last_row = row
        lines[-1].append(str(txt))
    text = "\n".join(" ".join(l) for l in lines)
    conf = float(np.mean([float(s) for s in scores])) if len(scores) else None
    return text, conf
