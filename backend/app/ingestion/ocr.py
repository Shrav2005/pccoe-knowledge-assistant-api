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
                                                  "EngineConfig.onnxruntime.inter_op_num_threads": 1, "Global.log_level": "warning",
                                                  "Global.use_cls": False, "Global.max_side_len": 2000})  # upright official scans: skip the angle classifier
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
    # Rebuild the layout: boxes on the same row form a line; a large horizontal gap between boxes is a table column
    # boundary and becomes " | ", so scanned tables (fee structures, timetables) keep row/column relationships.
    rows_ = []
    for box, txt in zip(boxes, txts):
        xs, ys = [p[0] for p in box], [p[1] for p in box]
        rows_.append((float(np.mean(ys)), float(min(xs)), float(max(xs)), float(max(ys) - min(ys)), str(txt)))
    rows_.sort(key=lambda r: (r[0], r[1]))
    median_h = float(np.median([r[3] for r in rows_])) or 12.0
    lines: list[list[tuple[float, float, str]]] = []
    current_y = None
    for y, x0, x1, _h, txt in rows_:
        if current_y is None or abs(y - current_y) > median_h * 0.6:
            lines.append([])
            current_y = y
        lines[-1].append((x0, x1, txt))
    out_lines = []
    for ln in lines:
        ln.sort()
        parts, prev_end = [], None
        for x0, x1, txt in ln:
            if prev_end is not None:
                parts.append(" | " if x0 - prev_end > median_h * 2.5 else " ")
            parts.append(txt)
            prev_end = x1
        out_lines.append("".join(parts))
    text = "\n".join(out_lines)
    conf = float(np.mean([float(s) for s in scores])) if len(scores) else None
    return text, conf
