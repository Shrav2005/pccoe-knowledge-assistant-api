"""Gemini text generation behind a small provider interface, with a model fallback chain and cooldowns."""
from __future__ import annotations

import json
import logging
import threading
import time

import requests

from app.core.config import settings

LOG = logging.getLogger("pccoe.llm")
API = "https://generativelanguage.googleapis.com/v1beta/models"
_session = requests.Session()
_cooldown: dict[str, float] = {}
_lock = threading.Lock()


class LLMUnavailable(Exception):
    pass


def enabled() -> bool:
    return settings.llm_enabled


def _text_of(data: dict) -> str:
    cands = data.get("candidates") or []
    if not cands:
        raise LLMUnavailable("no candidates (blocked or empty)")
    parts = (cands[0].get("content") or {}).get("parts") or []
    text = "".join(p.get("text", "") for p in parts if isinstance(p, dict) and not p.get("thought"))
    if not text.strip():
        raise LLMUnavailable(f"empty response ({cands[0].get('finishReason')})")
    return text.strip()


def generate(prompt: str, *, system: str | None = None, models: list[str] | None = None, json_mode: bool = False,
             temperature: float = 0.2, max_tokens: int = 2048, deadline_s: float | None = None) -> tuple[str, str]:
    """Returns (text, model_used). Tries each model in the chain; skips models cooling down after overload."""
    if not enabled():
        raise LLMUnavailable("no LLM provider configured")
    body: dict = {"contents": [{"role": "user", "parts": [{"text": prompt}]}],
                  "generationConfig": {"temperature": temperature, "maxOutputTokens": max_tokens}}
    if system:
        body["systemInstruction"] = {"parts": [{"text": system}]}
    if json_mode:
        body["generationConfig"]["responseMimeType"] = "application/json"
    chain = models or settings.gemini_models
    deadline = time.monotonic() + (deadline_s or settings.llm_deadline_s)
    errors = []
    for i, model in enumerate(chain):
        remaining = deadline - time.monotonic()
        if remaining < 2:
            break
        with _lock:
            if _cooldown.get(model, 0) > time.time() and i < len(chain) - 1:
                errors.append(f"{model}: cooling down")
                continue
        try:
            r = _session.post(f"{API}/{model}:generateContent", headers={"x-goog-api-key": settings.gemini_api_key},
                              json=body, timeout=min(settings.llm_timeout_s, remaining))
        except requests.RequestException as exc:
            with _lock:
                _cooldown[model] = time.time() + 60
            errors.append(f"{model}: {type(exc).__name__}")
            continue
        if r.status_code in (429, 500, 502, 503, 504):
            with _lock:
                _cooldown[model] = time.time() + 120
            errors.append(f"{model}: HTTP {r.status_code}")
            continue
        if r.status_code == 404:
            with _lock:
                _cooldown[model] = time.time() + 3600
            errors.append(f"{model}: not found")
            continue
        if r.status_code in (400, 401, 403) and "API key" in r.text:
            raise LLMUnavailable("Gemini rejected the API key")
        if not r.ok:
            errors.append(f"{model}: HTTP {r.status_code}")
            continue
        try:
            return _text_of(r.json()), model
        except (ValueError, LLMUnavailable) as exc:
            errors.append(f"{model}: {exc}")
    LOG.warning("LLM chain failed: %s", "; ".join(errors))
    raise LLMUnavailable("; ".join(errors) or "no model available")


def generate_json(prompt: str, **kw) -> dict:
    text, _ = generate(prompt, json_mode=True, **kw)
    text = text.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise LLMUnavailable("planner returned invalid JSON") from exc
    if not isinstance(data, dict):
        raise LLMUnavailable("planner returned non-object JSON")
    return data
