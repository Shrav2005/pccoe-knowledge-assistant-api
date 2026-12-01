"""Local cross-encoder reranker (fastembed ONNX). Scores (query, passage) pairs; returns probabilities in [0, 1]."""
from __future__ import annotations

import logging
import math
import threading
import time

from app.core.config import settings

LOG = logging.getLogger("pccoe.reranker")
_model = None
_lock = threading.Lock()


def _load():
    global _model
    if _model is None:
        with _lock:
            if _model is None:
                from fastembed.rerank.cross_encoder import TextCrossEncoder

                t = time.perf_counter()
                _model = TextCrossEncoder(settings.reranker_model, cache_dir=str(settings.model_cache_dir), threads=settings.model_threads)
                LOG.info("loaded reranker %s in %.1fs", settings.reranker_model, time.perf_counter() - t)
    return _model


def rerank(query: str, passages: list[str]) -> list[float] | None:
    if not settings.reranker_enabled or not passages:
        return None
    try:
        logits = list(_load().rerank(query, [p[:700] for p in passages], batch_size=8))  # bounded memory: attention cost grows with batch x length^2
    except Exception as exc:
        LOG.warning("reranker unavailable: %s", exc)
        return None
    return [1.0 / (1.0 + math.exp(-float(x))) for x in logits]


def warmup() -> None:
    if settings.reranker_enabled:
        rerank("warm up", ["warm up passage"])
