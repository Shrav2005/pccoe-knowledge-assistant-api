"""FastAPI application: API routers, request IDs, security headers, error handling, model warm-up and the built frontend."""
from __future__ import annotations

import logging
import threading
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

from app.api import routes_admin, routes_public
from app.core.config import BACKEND_ROOT, PROJECT_ROOT, settings
from app.core.logging import request_id_var, setup_logging

setup_logging()
LOG = logging.getLogger("pccoe.api")
VERSION = "3.0.0"


def _warmup() -> None:
    try:
        from app.ingestion.pipeline import seed_reference_data
        from app.providers import reranker
        from app.providers.embeddings import get_embedder

        seed_reference_data()
        from app.cache.redis_cache import cache

        # the authoritative KB version lives in PostgreSQL (migrations may bump it); drop Redis' copy so it is re-read
        cache._call(lambda c: c.delete("pccoe:kb_version"))
        get_embedder().embed_query("warm up")
        reranker.warmup()
        LOG.info("models warmed up")
    except Exception:
        LOG.exception("warm-up failed (the API still serves requests)")


@asynccontextmanager
async def lifespan(_: FastAPI):
    threading.Thread(target=_warmup, daemon=True, name="warmup").start()
    yield


app = FastAPI(title=f"{settings.college_name} AI Knowledge Assistant", version=VERSION, lifespan=lifespan,
              docs_url="/api/docs", openapi_url="/api/openapi.json")
app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins, allow_credentials=True,
                   allow_methods=["GET", "POST", "PATCH", "DELETE"], allow_headers=["Content-Type", "Authorization", "X-Admin-Token"])


@app.middleware("http")
async def request_context(request: Request, call_next):
    rid = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
    token = request_id_var.set(rid)
    start = time.perf_counter()
    try:
        response = await call_next(request)
    finally:
        request_id_var.reset(token)
    ms = round((time.perf_counter() - start) * 1000, 1)
    response.headers["X-Request-ID"] = rid
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    if request.url.path.startswith("/api"):
        response.headers.setdefault("Cache-Control", "no-store")
        if not request.url.path.startswith("/api/health"):
            LOG.info("%s %s %s %sms", request.method, request.url.path, response.status_code, ms)
    return response


@app.exception_handler(Exception)
async def unhandled(request: Request, exc: Exception):
    LOG.exception("unhandled error on %s", request.url.path)
    return JSONResponse({"detail": "Something went wrong on the server. Please try again."}, status_code=500)


app.include_router(routes_public.router)
app.include_router(routes_admin.router)


def _frontend_dir() -> Path | None:
    for p in (BACKEND_ROOT / "frontend" / "dist", PROJECT_ROOT / "frontend" / "dist", Path("/app/frontend/dist")):
        if (p / "index.html").exists():
            return p
    return None


WEB = _frontend_dir()


@app.get("/{path:path}", include_in_schema=False)
def spa(path: str):
    if path.startswith("api/"):
        raise HTTPException(404, "Not found")
    if WEB is None:
        return JSONResponse({"detail": "Frontend not built. Run `npm run build` in frontend/."}, status_code=404)
    candidate = (WEB / path).resolve()
    if path and candidate.is_relative_to(WEB.resolve()) and candidate.is_file():
        headers = {"Cache-Control": "public, max-age=31536000, immutable"} if path.startswith("assets/") else {}
        return FileResponse(candidate, headers=headers)
    return FileResponse(WEB / "index.html", headers={"Cache-Control": "no-cache"})
