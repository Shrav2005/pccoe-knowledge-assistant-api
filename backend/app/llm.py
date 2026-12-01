"""Gemini provider: text generation with a model fallback chain, JSON planning and embeddings.

The provider is never an evidence source. It plans retrieval, composes answers from supplied
passages and embeds text. When it is unavailable the rest of the pipeline keeps working.
"""
from __future__ import annotations

import json
import logging
import threading
import time

import numpy as np
import requests

from . import config

LOG = logging.getLogger("cka.llm")
API = "https://generativelanguage.googleapis.com/v1beta/models"
_session = requests.Session()
_cooldown: dict[str, float] = {}  # model -> time until which it is skipped after overload
_cooldown_lock = threading.Lock()
_embed_blocked_until = {"t": 0.0}  # set when the embedding quota is exhausted


class ProviderUnavailable(Exception):
    pass


def enabled() -> bool:
    if config.LLM_PROVIDER == "mock":
        return False
    return bool(config.GEMINI_API_KEY)


def provider_name() -> str:
    return "gemini" if enabled() else "extractive (no model configured)"


def _extract_text(data: dict) -> str:
    candidates = data.get("candidates") or []
    if not candidates:
        raise ProviderUnavailable("no candidates")
    parts = (candidates[0].get("content") or {}).get("parts") or []
    text = "".join(p.get("text", "") for p in parts if isinstance(p, dict) and not p.get("thought"))
    if not text.strip():
        raise ProviderUnavailable("empty response (finish reason: %s)" % candidates[0].get("finishReason"))
    return text.strip()


def generate(prompt: str, *, system: str | None = None, models: list[str] | None = None, json_mode: bool = False,
             temperature: float = 0.2, max_tokens: int = 2048, deadline_s: float = 35.0) -> str:
    if not enabled():
        raise ProviderUnavailable("no provider configured")
    body: dict = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": temperature, "maxOutputTokens": max_tokens},
    }
    if system:
        body["systemInstruction"] = {"parts": [{"text": system}]}
    if json_mode:
        body["generationConfig"]["responseMimeType"] = "application/json"
    started = time.monotonic()
    errors = []
    chain = models or config.GEMINI_MODELS
    for model in chain:
        remaining = deadline_s - (time.monotonic() - started)
        if remaining < 3:
            break
        with _cooldown_lock:
            if _cooldown.get(model, 0) > time.time() and model != chain[-1]:
                errors.append(f"{model}: cooling down")
                continue
        try:
            r = _session.post(f"{API}/{model}:generateContent", headers={"x-goog-api-key": config.GEMINI_API_KEY},
                              json=body, timeout=min(15.0, remaining))
        except requests.RequestException as exc:
            with _cooldown_lock:
                _cooldown[model] = time.time() + 60
            errors.append(f"{model}: {type(exc).__name__}")
            continue
        if r.status_code in (429, 500, 502, 503, 504):
            with _cooldown_lock:
                _cooldown[model] = time.time() + 120
            errors.append(f"{model}: HTTP {r.status_code}")
            continue
        if r.status_code == 404:
            with _cooldown_lock:
                _cooldown[model] = time.time() + 3600
            errors.append(f"{model}: not found")
            continue
        if r.status_code in (401, 403):
            raise ProviderUnavailable("Gemini rejected the API key (HTTP %d)" % r.status_code)
        if not r.ok:
            errors.append(f"{model}: HTTP {r.status_code}")
            continue
        try:
            return _extract_text(r.json())
        except (ValueError, ProviderUnavailable) as exc:
            errors.append(f"{model}: {exc}")
            continue
    LOG.warning("generation failed: %s", "; ".join(errors))
    raise ProviderUnavailable("; ".join(errors) or "no model available")


def generate_json(prompt: str, **kwargs) -> dict:
    text = generate(prompt, json_mode=True, **kwargs)
    text = text.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ProviderUnavailable("invalid JSON from planner") from exc
    if not isinstance(data, dict):
        raise ProviderUnavailable("planner returned non-object JSON")
    return data


def embed(texts: list[str], task: str = "RETRIEVAL_DOCUMENT", titles: list[str] | None = None) -> np.ndarray | None:
    """Return an (n, EMBED_DIM) float32 matrix of L2-normalised embeddings, or None on failure."""
    if not enabled() or not texts or time.time() < _embed_blocked_until["t"]:
        return None
    out = []
    for start in range(0, len(texts), 100):
        batch = texts[start:start + 100]
        requests_ = []
        for i, text in enumerate(batch):
            item = {"model": f"models/{config.GEMINI_EMBED_MODEL}", "content": {"parts": [{"text": text[:6000]}]},
                    "taskType": task, "outputDimensionality": config.EMBED_DIM}
            if titles and task == "RETRIEVAL_DOCUMENT":
                item["title"] = (titles[start + i] or "")[:200]
            requests_.append(item)
        interactive = task == "RETRIEVAL_QUERY"  # a user is waiting: one quick attempt, then fall back to lexical
        for attempt in range(1 if interactive else 4):
            try:
                r = _session.post(f"{API}/{config.GEMINI_EMBED_MODEL}:batchEmbedContents",
                                  headers={"x-goog-api-key": config.GEMINI_API_KEY}, json={"requests": requests_},
                                  timeout=6 if interactive else 60)
            except requests.RequestException:
                r = None
            if r is not None and r.ok:
                try:
                    out.extend(e["values"] for e in r.json()["embeddings"])
                except (ValueError, KeyError, TypeError):
                    return None
                break
            if r is not None and r.status_code == 429 and "quota" in r.text.lower():
                _embed_blocked_until["t"] = time.time() + 3600
                LOG.warning("embedding quota exhausted; dense vectors paused for 1 hour (lexical retrieval continues)")
                return None
            if r is not None and r.status_code not in (429, 500, 502, 503, 504):
                LOG.warning("embedding failed: HTTP %s %s", r.status_code, r.text[:200])
                return None
            if not interactive:
                time.sleep(2 ** attempt * 2)
        else:
            return None
    matrix = np.asarray(out, dtype=np.float32)
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms[norms == 0] = 1
    return matrix / norms
