"""Central Gemini client (REST v1beta `generateContent`): model fallback chain, error classification, bounded retries
with exponential backoff + jitter, cooldowns, truncation/blocked detection. Keys come only from the environment."""
from __future__ import annotations

import json
import logging
import random
import threading
import time
from dataclasses import dataclass, field

import requests

from app.core.config import settings

LOG = logging.getLogger("pccoe.llm")
API = "https://generativelanguage.googleapis.com/v1beta/models"
_session = requests.Session()
_cooldown: dict[str, float] = {}
_lock = threading.Lock()

# kind -> (retry the same model?, try the next model?, message shown to users)
ERROR_KINDS = {
    "invalid_key": (False, False, "the AI service rejected the configured API key"),
    "permission": (False, True, "the AI service denied access to the model"),
    "quota_exhausted": (False, True, "the AI service quota is exhausted"),
    "rate_limited": (True, True, "the AI service is rate-limiting requests"),
    "unavailable": (True, True, "the AI service is temporarily overloaded"),
    "network": (True, True, "the AI service could not be reached"),
    "timeout": (False, True, "the AI service timed out"),
    "not_found": (False, True, "the configured AI model is not available"),
    "invalid_request": (False, False, "the AI request was invalid"),
    "context_too_large": (False, False, "the question needed more context than the AI model accepts"),
    "blocked": (False, False, "the AI service declined to answer"),
    "empty": (True, True, "the AI service returned an empty answer"),
    "invalid_json": (True, True, "the AI service returned malformed output"),
    "disabled": (False, False, "AI answer generation is not configured"),
}


class LLMUnavailable(Exception):
    def __init__(self, message: str, kind: str = "unavailable", attempts: list | None = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.attempts = attempts or []

    @property
    def user_message(self) -> str:
        return ERROR_KINDS.get(self.kind, ERROR_KINDS["unavailable"])[2]


@dataclass
class Generation:
    text: str
    model: str
    finish_reason: str = "STOP"
    truncated: bool = False
    attempts: list = field(default_factory=list)
    usage: dict = field(default_factory=dict)


def enabled() -> bool:
    return settings.llm_enabled


def classify(status: int, body: str) -> str:
    b = body.lower()
    if status in (401,) or (status in (400, 403) and ("api key" in b or "api_key" in b)):
        return "invalid_key"
    if status == 403:
        return "permission"
    if status == 404:
        return "not_found"
    if status == 429:
        return "quota_exhausted" if ("quota" in b and ("exceeded" in b or "exhausted" in b)) and "per minute" not in b else "rate_limited"
    if status == 400 and ("token" in b and ("exceed" in b or "too long" in b or "limit" in b)):
        return "context_too_large"
    if status == 400:
        return "invalid_request"
    if status in (500, 502, 503, 504):
        return "unavailable"
    return "unavailable"


def _parse(data: dict) -> tuple[str, str]:
    if (data.get("promptFeedback") or {}).get("blockReason"):
        raise LLMUnavailable("prompt blocked: " + str(data["promptFeedback"]["blockReason"]), "blocked")
    cands = data.get("candidates") or []
    if not cands:
        raise LLMUnavailable("no candidates returned", "empty")
    finish = cands[0].get("finishReason", "STOP")
    if finish in ("SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII"):
        raise LLMUnavailable(f"response blocked ({finish})", "blocked")
    parts = (cands[0].get("content") or {}).get("parts") or []
    text_ = "".join(p.get("text", "") for p in parts if isinstance(p, dict) and not p.get("thought"))
    if not text_.strip():
        raise LLMUnavailable(f"empty response (finish={finish})", "empty")
    return text_.strip(), finish


def generate_full(prompt: str, *, system: str | None = None, models: list[str] | None = None, json_mode: bool = False,
                  temperature: float = 0.2, max_tokens: int = 2048, deadline_s: float | None = None) -> Generation:
    """Try each model in the chain; retry transient errors on the same model with backoff + jitter."""
    if not enabled():
        raise LLMUnavailable("no LLM provider configured", "disabled")
    body: dict = {"contents": [{"role": "user", "parts": [{"text": prompt}]}],
                  "generationConfig": {"temperature": temperature, "maxOutputTokens": max_tokens}}
    if system:
        body["systemInstruction"] = {"parts": [{"text": system}]}
    if json_mode:
        body["generationConfig"]["responseMimeType"] = "application/json"
    chain = models or settings.gemini_models
    deadline = time.monotonic() + (deadline_s or settings.llm_deadline_s)
    attempts: list[dict] = []
    last_kind = "unavailable"
    # Pass 1 respects cooldowns; if every model failed transiently and time remains, pass 2 retries the whole chain
    # (Gemini 503 "overloaded" spikes usually clear within seconds, so one bad moment must not fail the question).
    plan = [(0, i, m) for i, m in enumerate(chain)] + [(1, i, m) for i, m in enumerate(chain)]
    for pass_, i, model in plan:
        if pass_ == 1:
            if last_kind not in ("unavailable", "rate_limited", "timeout", "network", "empty", "invalid_json") \
                    or deadline - time.monotonic() < 8:
                break
            if i == 0:
                time.sleep(1.0 + random.uniform(0, 0.5))
        with _lock:
            if pass_ == 0 and _cooldown.get(model, 0) > time.time() and i < len(chain) - 1:
                attempts.append({"model": model, "kind": "cooldown"})
                continue
        for attempt in range(2):
            remaining = deadline - time.monotonic()
            if remaining < 2:
                raise LLMUnavailable("deadline exceeded: " + "; ".join(f"{a['model']}:{a['kind']}" for a in attempts), "timeout", attempts)
            t0 = time.perf_counter()
            try:
                r = _session.post(f"{API}/{model}:generateContent", headers={"x-goog-api-key": settings.gemini_api_key},
                                  json=body, timeout=(5, min(settings.llm_timeout_s, remaining)))
            except requests.Timeout:
                kind = "timeout"
            except requests.RequestException:
                kind = "network"
            else:
                if r.ok:
                    try:
                        text_, finish = _parse(r.json())
                        usage = r.json().get("usageMetadata", {})
                        attempts.append({"model": model, "kind": "ok", "ms": round((time.perf_counter() - t0) * 1000)})
                        return Generation(text_, model, finish, finish == "MAX_TOKENS", attempts, usage)
                    except ValueError:
                        kind = "invalid_json"
                    except LLMUnavailable as exc:
                        kind = exc.kind
                else:
                    kind = classify(r.status_code, r.text[:2000])
            attempts.append({"model": model, "kind": kind, "ms": round((time.perf_counter() - t0) * 1000)})
            last_kind = kind
            retry_same, try_next, _ = ERROR_KINDS.get(kind, (False, True, ""))
            if kind in ("invalid_key", "invalid_request", "context_too_large", "blocked"):
                raise LLMUnavailable(f"{model}: {kind}", kind, attempts)
            if kind in ("unavailable", "rate_limited", "quota_exhausted", "timeout", "not_found"):
                with _lock:
                    _cooldown[model] = time.time() + {"not_found": 3600, "quota_exhausted": 900}.get(kind, 20)
            if kind in ("not_found", "quota_exhausted", "permission"):
                break
            if retry_same and attempt == 0 and pass_ == 0 and kind in ("unavailable", "rate_limited", "network", "empty", "invalid_json"):
                time.sleep(min(4.0, 0.8 + random.uniform(0, 0.6)))  # short backoff + jitter, then the same model once more
                continue
            break
    LOG.warning("LLM chain failed: %s", "; ".join(f"{a['model']}:{a['kind']}" for a in attempts))
    raise LLMUnavailable("all models failed", last_kind, attempts)


def generate(prompt: str, **kw) -> tuple[str, str]:
    g = generate_full(prompt, **kw)
    return g.text, g.model


def generate_json(prompt: str, **kw) -> dict:
    g = generate_full(prompt, json_mode=True, **kw)
    raw = g.text.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise LLMUnavailable("planner returned invalid JSON", "invalid_json", g.attempts) from exc
    if not isinstance(data, dict):
        raise LLMUnavailable("planner returned non-object JSON", "invalid_json", g.attempts)
    return data
