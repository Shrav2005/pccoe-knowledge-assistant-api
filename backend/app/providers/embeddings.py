"""Embedding providers behind one interface. Default: local open-source model (no API quota, runs on CPU)."""
from __future__ import annotations

import logging
import threading
import time

import numpy as np
import requests

from app.cache.redis_cache import cache, key_for
from app.core.config import settings

LOG = logging.getLogger("pccoe.embeddings")


class EmbeddingProvider:
    name: str
    dim: int

    def embed_documents(self, texts: list[str]) -> np.ndarray: ...
    def embed_query(self, text: str) -> np.ndarray: ...


class LocalEmbeddings(EmbeddingProvider):
    """fastembed ONNX model (default BAAI/bge-small-en-v1.5, 384 dims)."""

    def __init__(self, model: str, dim: int) -> None:
        self.name = model
        self.dim = dim
        self._model = None
        self._lock = threading.Lock()

    def _load(self):
        if self._model is None:
            with self._lock:
                if self._model is None:
                    from fastembed import TextEmbedding

                    t = time.perf_counter()
                    self._model = TextEmbedding(self.name, cache_dir=str(settings.model_cache_dir), threads=settings.model_threads)
                    LOG.info("loaded embedding model %s in %.1fs", self.name, time.perf_counter() - t)
        return self._model

    def embed_documents(self, texts: list[str]) -> np.ndarray:
        model = self._load()
        vecs = np.asarray(list(model.passage_embed([t[:1200] for t in texts], batch_size=16)), dtype=np.float32)
        return _validate(vecs, self.dim)

    def embed_query(self, text: str) -> np.ndarray:
        model = self._load()
        return _validate(np.asarray(list(model.query_embed([text])), dtype=np.float32), self.dim)[0]


class GeminiEmbeddings(EmbeddingProvider):
    def __init__(self, model: str, dim: int) -> None:
        self.name = f"gemini/{model}"
        self.model = model
        self.dim = dim

    def _call(self, texts: list[str], task: str) -> np.ndarray:
        out = []
        for i in range(0, len(texts), 100):
            reqs = [{"model": f"models/{self.model}", "content": {"parts": [{"text": t[:8000]}]}, "taskType": task,
                     "outputDimensionality": self.dim} for t in texts[i:i + 100]]
            for attempt in range(3):
                r = requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:batchEmbedContents",
                                  headers={"x-goog-api-key": settings.gemini_api_key}, json={"requests": reqs}, timeout=60)
                if r.ok:
                    out.extend(e["values"] for e in r.json()["embeddings"])
                    break
                if r.status_code not in (429, 500, 503) or attempt == 2:
                    raise RuntimeError(f"Gemini embedding failed: HTTP {r.status_code}")
                time.sleep(2 * (attempt + 1))
        return _validate(np.asarray(out, dtype=np.float32), self.dim)

    def embed_documents(self, texts: list[str]) -> np.ndarray:
        return self._call(texts, "RETRIEVAL_DOCUMENT")

    def embed_query(self, text: str) -> np.ndarray:
        return self._call([text], "RETRIEVAL_QUERY")[0]


def _validate(vecs: np.ndarray, dim: int) -> np.ndarray:
    if vecs.ndim != 2 or vecs.shape[1] != dim:
        raise ValueError(f"embedding dimension mismatch: got {vecs.shape}, expected (*, {dim})")
    if not np.all(np.isfinite(vecs)):
        raise ValueError("embedding contains NaN/inf")
    norms = np.linalg.norm(vecs, axis=1, keepdims=True)
    norms[norms == 0] = 1
    return vecs / norms


_provider: EmbeddingProvider | None = None


def get_embedder() -> EmbeddingProvider:
    global _provider
    if _provider is None:
        if settings.embedding_provider == "gemini":
            _provider = GeminiEmbeddings(settings.gemini_embedding_model, settings.embedding_dim)
        else:
            _provider = LocalEmbeddings(settings.embedding_model, settings.embedding_dim)
    return _provider


def embed_query_cached(text: str) -> np.ndarray:
    emb = get_embedder()
    key = key_for(emb.name, text.strip().casefold())
    hit = cache.get_json("qemb", key)
    if hit is not None and len(hit) == emb.dim:
        return np.asarray(hit, dtype=np.float32)
    vec = emb.embed_query(text)
    cache.set_json("qemb", key, [round(float(x), 6) for x in vec], settings.cache_embedding_ttl_s)
    return vec
