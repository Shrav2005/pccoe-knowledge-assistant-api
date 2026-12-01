"""Optional Redis cache. PostgreSQL stays the source of truth; every call degrades to a no-op if Redis is down.

Freshness: keys for retrieval results and answers embed the knowledge-base version (`kb_version`), which is
bumped whenever chunks change. Old entries therefore become unreachable immediately and expire via TTL.
"""
from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from typing import Any

from app.core.config import settings

LOG = logging.getLogger("pccoe.cache")
_PREFIX = "pccoe:"


class Cache:
    def __init__(self) -> None:
        self._client = None
        self._down_until = 0.0
        self._lock = threading.Lock()
        self.local_stats = {"hits": 0, "misses": 0, "errors": 0}
        self._kb_version_local = {"v": 0, "checked": 0.0}

    def _get_client(self):
        if not settings.cache_enabled or time.time() < self._down_until:
            return None
        if self._client is None:
            with self._lock:
                if self._client is None:
                    try:
                        import redis

                        self._client = redis.Redis.from_url(settings.effective_redis_url, socket_timeout=0.5,
                                                            socket_connect_timeout=0.5, decode_responses=True)
                    except Exception:
                        self._mark_down()
                        return None
        return self._client

    def _mark_down(self) -> None:
        self._down_until = time.time() + 30  # retry connection after 30 s
        self.local_stats["errors"] += 1

    def _call(self, fn, default=None):
        client = self._get_client()
        if client is None:
            return default
        try:
            return fn(client)
        except Exception as exc:
            LOG.warning("redis unavailable: %s", type(exc).__name__)
            self._mark_down()
            return default

    # ---------------------------------------------------------- basic ops
    def get_json(self, namespace: str, key: str) -> Any | None:
        raw = self._call(lambda c: c.get(_PREFIX + namespace + ":" + key))
        hit = raw is not None
        self.local_stats["hits" if hit else "misses"] += 1
        self._call(lambda c: c.hincrby(_PREFIX + "stats", f"{namespace}:{'hit' if hit else 'miss'}", 1))
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except ValueError:
            return None

    def set_json(self, namespace: str, key: str, value: Any, ttl: int) -> None:
        payload = json.dumps(value, ensure_ascii=False, default=str)
        if len(payload) > 512_000:  # do not cache huge values
            return
        self._call(lambda c: c.set(_PREFIX + namespace + ":" + key, payload, ex=ttl))

    # ---------------------------------------------------------- versioning
    def kb_version(self) -> int:
        """Cached locally for 2 s so hot paths do not hit Redis for every lookup."""
        now = time.time()
        if now - self._kb_version_local["checked"] < 2:
            return self._kb_version_local["v"]
        v = self._call(lambda c: c.get(_PREFIX + "kb_version"))
        if v is None:
            from app.db.session import session_scope
            from sqlalchemy import text

            try:
                with session_scope() as s:
                    v = s.execute(text("SELECT value FROM settings WHERE key='kb_version'")).scalar() or 0
            except Exception:
                v = 0
            self._call(lambda c: c.set(_PREFIX + "kb_version", int(v)))
        self._kb_version_local = {"v": int(v), "checked": now}
        return int(v)

    def bump_kb_version(self) -> int:
        """Called after any index change; persisted in PostgreSQL so it survives a Redis flush."""
        from app.db.session import session_scope
        from sqlalchemy import text

        with session_scope() as s:
            v = s.execute(text(
                "INSERT INTO settings(key,value) VALUES('kb_version','1') "
                "ON CONFLICT (key) DO UPDATE SET value=(settings.value::int + 1)::text RETURNING value")).scalar()
        self._call(lambda c: c.set(_PREFIX + "kb_version", int(v)))
        self._kb_version_local = {"v": int(v), "checked": time.time()}
        return int(v)

    # ---------------------------------------------------------- health / stats
    def health(self) -> dict:
        if not settings.cache_enabled:
            return {"ok": False, "enabled": False}
        t = time.perf_counter()
        ok = self._call(lambda c: c.ping(), default=False)
        return {"ok": bool(ok), "enabled": True, "latency_ms": round((time.perf_counter() - t) * 1000, 2)}

    def stats(self) -> dict:
        raw = self._call(lambda c: c.hgetall(_PREFIX + "stats"), default={}) or {}
        out: dict[str, dict[str, int]] = {}
        for k, v in raw.items():
            ns, kind = k.rsplit(":", 1)
            out.setdefault(ns, {"hit": 0, "miss": 0})[kind] = int(v)
        for ns, d in out.items():
            total = d["hit"] + d["miss"]
            d["hit_rate"] = round(d["hit"] / total, 3) if total else 0.0
        info = self._call(lambda c: c.info("memory"), default={}) or {}
        return {"namespaces": out, "used_memory": info.get("used_memory_human"), "available": bool(raw) or self.health()["ok"]}


def key_for(*parts: Any) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()[:40]


cache = Cache()
