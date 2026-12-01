"""FastAPI application: auth, conversations, chat, sources, coverage, crawl control and the built frontend."""
from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, File, HTTPException, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from . import auth, config, crawler, db as dbmod, ingest, llm, pipeline
from .db import db

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("pypdf").setLevel(logging.ERROR)
LOG = logging.getLogger("cka")
VERSION = "2.0.0"


def _startup_jobs() -> None:
    try:
        seeded = dbmod.import_seed(config.SEED_DB)
        if seeded:
            LOG.info("imported %d sources from the seed index", seeded)
        migrated = ingest.migrate_legacy_sources()
        if migrated:
            LOG.info("chunked %d legacy sources", migrated)
        ingest.rebuild_fts_if_inconsistent()
        if seeded:
            ingest.INDEX_VERSION["value"] += 1
        with db() as c:
            n_sources = c.execute("SELECT count(*) FROM sources").fetchone()[0]
        if n_sources == 0 and config.CRAWL_ON_EMPTY_START:
            LOG.info("index is empty: starting the initial crawl")
            crawler.start_background("initial")
        else:
            ingest.embed_missing()
    except Exception:
        LOG.exception("startup job failed")


@asynccontextmanager
async def lifespan(_: FastAPI):
    dbmod.init_db()
    crawler.recover_interrupted()
    threading.Thread(target=_startup_jobs, daemon=True, name="startup").start()
    threading.Thread(target=crawler.scheduler_loop, daemon=True, name="scheduler").start()
    yield


app = FastAPI(title=f"{config.COLLEGE_NAME} Knowledge Assistant API", version=VERSION, lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=config.CORS_ORIGINS, allow_credentials=True, allow_methods=["*"], allow_headers=["*"])


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    if request.url.path.startswith("/api"):
        response.headers.setdefault("Cache-Control", "no-store")
    return response


@app.exception_handler(Exception)
async def unhandled(request: Request, exc: Exception):
    LOG.exception("unhandled error on %s", request.url.path)
    return JSONResponse({"detail": "Something went wrong on the server. Please try again."}, status_code=500)


# ---------------------------------------------------------------- models

class Credentials(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=config.MAX_MESSAGE_CHARS)
    conversation_id: str | None = Field(default=None, max_length=64)


class QueryIn(BaseModel):
    question: str = Field(min_length=1, max_length=config.MAX_MESSAGE_CHARS)


class SyncIn(BaseModel):
    max_pages: int | None = Field(default=None, ge=1, le=20000)


class RenameIn(BaseModel):
    title: str = Field(min_length=1, max_length=120)


# ---------------------------------------------------------------- health & stats

@app.get("/api/health")
@app.get("/health", include_in_schema=False)
def health():
    with db() as c:
        sources = c.execute("SELECT count(*) FROM sources").fetchone()[0]
        chunks = c.execute("SELECT count(*) FROM chunks").fetchone()[0]
    return {"ok": True, "version": VERSION, "college": config.COLLEGE_NAME, "sources": sources, "chunks": chunks,
            "provider": llm.provider_name(), "crawl_running": crawler.STATE.running}


@app.get("/api/stats")
@app.get("/stats", include_in_schema=False)
def stats():
    with db() as c:
        row = c.execute("SELECT (SELECT count(*) FROM sources), (SELECT count(*) FROM chunks), (SELECT count(*) FROM chunks WHERE embedding IS NOT NULL),"
                        " (SELECT count(*) FROM users), (SELECT count(*) FROM conversations), (SELECT count(*) FROM chat_messages WHERE role='user'),"
                        " (SELECT max(fetched_at) FROM sources)").fetchone()
        kinds = {r[0]: r[1] for r in c.execute("SELECT kind, count(*) FROM sources GROUP BY kind")}
    return {"sources": row[0], "chunks": row[1], "embedded_chunks": row[2], "users": row[3], "conversations": row[4],
            "questions": row[5], "last_indexed": row[6], "by_kind": kinds, "provider": llm.provider_name(),
            "confidence_threshold": config.CONFIDENCE_THRESHOLD}


# ---------------------------------------------------------------- auth

@app.get("/api/auth/me")
def me(request: Request):
    try:
        user = auth.current_user(request)
    except HTTPException:
        return {"user": None, "registration_open": config.ALLOW_REGISTRATION, "college": config.COLLEGE_NAME}
    return {"user": user, "registration_open": config.ALLOW_REGISTRATION, "college": config.COLLEGE_NAME}


@app.post("/api/auth/register")
def register(data: Credentials, request: Request, response: Response):
    if not config.ALLOW_REGISTRATION:
        raise HTTPException(403, "Registration is closed on this deployment.")
    user = auth.create_user(data.username.strip(), data.password)
    auth.set_session_cookie(response, request, auth.issue_token(user["id"], user["username"]))
    return {"user": {**user, "is_admin": auth.is_admin(user)}}


@app.post("/api/auth/login")
def login(data: Credentials, request: Request, response: Response):
    username = data.username.strip()
    auth.check_throttle(request, username)
    user = auth.authenticate(username, data.password)
    if not user:
        auth.record_failure(request, username)
        raise HTTPException(401, "Username or password is incorrect.")
    auth.clear_failures(request, username)
    auth.set_session_cookie(response, request, auth.issue_token(user["id"], user["username"]))
    return {"user": {**user, "is_admin": auth.is_admin(user)}}


@app.post("/api/auth/logout")
def logout(response: Response):
    auth.clear_session_cookie(response)
    return {"ok": True}


# ---------------------------------------------------------------- conversations

def _own_conversation(c, conversation_id: str, user_id: int):
    row = c.execute("SELECT id,title,created_at,updated_at FROM conversations WHERE id=? AND user_id=?", (conversation_id, user_id)).fetchone()
    if not row:
        raise HTTPException(404, "Conversation not found.")
    return row


@app.get("/api/conversations")
def list_conversations(user: dict = Depends(auth.current_user)):
    with db() as c:
        rows = c.execute("SELECT id,title,created_at,updated_at FROM conversations WHERE user_id=? ORDER BY updated_at DESC LIMIT 200", (user["id"],)).fetchall()
    return [dict(r) for r in rows]


@app.get("/api/conversations/{conversation_id}")
def get_conversation(conversation_id: str, user: dict = Depends(auth.current_user)):
    with db() as c:
        conv = _own_conversation(c, conversation_id, user["id"])
        rows = c.execute("SELECT role,content,citations,meta,created_at FROM chat_messages WHERE conversation_id=? ORDER BY id", (conversation_id,)).fetchall()
    messages = [{"role": r["role"], "content": r["content"], "citations": json.loads(r["citations"]), "meta": json.loads(r["meta"]),
                 "created_at": r["created_at"]} for r in rows]
    return {**dict(conv), "messages": messages}


@app.patch("/api/conversations/{conversation_id}")
def rename_conversation(conversation_id: str, data: RenameIn, user: dict = Depends(auth.current_user)):
    with db() as c:
        _own_conversation(c, conversation_id, user["id"])
        c.execute("UPDATE conversations SET title=? WHERE id=?", (data.title.strip(), conversation_id))
    return {"ok": True}


@app.delete("/api/conversations/{conversation_id}")
def delete_conversation(conversation_id: str, user: dict = Depends(auth.current_user)):
    with db() as c:
        _own_conversation(c, conversation_id, user["id"])
        c.execute("DELETE FROM chat_messages WHERE conversation_id=?", (conversation_id,))
        c.execute("DELETE FROM conversations WHERE id=?", (conversation_id,))
    return {"ok": True}


def _user_history(c, conversation_id: str) -> list[str]:
    rows = c.execute("SELECT content FROM chat_messages WHERE conversation_id=? AND role='user' ORDER BY id DESC LIMIT ?",
                     (conversation_id, config.MAX_CONTEXT_MESSAGES)).fetchall()
    history, budget = [], 6000
    for r in rows:
        budget -= len(r[0])
        if budget < 0:
            break
        history.append(r[0])
    return list(reversed(history))


_user_rate: dict[int, list[float]] = {}
_rate_lock = threading.Lock()


def _rate_limit(user_id: int) -> None:
    now = time.time()
    with _rate_lock:
        recent = [t for t in _user_rate.get(user_id, []) if now - t < 60]
        if len(recent) >= 20:
            raise HTTPException(429, "You're sending messages too quickly. Please wait a moment.")
        recent.append(now)
        _user_rate[user_id] = recent


@app.post("/api/chat")
def chat(data: ChatIn, user: dict = Depends(auth.current_user)):
    message = data.message.strip()
    if not message:
        raise HTTPException(422, "Message is empty.")
    _rate_limit(user["id"])
    with db() as c:
        if data.conversation_id:
            _own_conversation(c, data.conversation_id, user["id"])
            conversation_id = data.conversation_id
        else:
            conversation_id = uuid.uuid4().hex
            title = message if len(message) <= 60 else message[:57].rsplit(" ", 1)[0] + "…"
            c.execute("INSERT INTO conversations(id,user_id,title) VALUES(?,?,?)", (conversation_id, user["id"], title))
        history = _user_history(c, conversation_id)
    result = pipeline.answer(message, history)
    with db() as c:
        c.execute("INSERT INTO chat_messages(conversation_id,role,content) VALUES(?,?,?)", (conversation_id, "user", message))
        c.execute("INSERT INTO chat_messages(conversation_id,role,content,citations,meta) VALUES(?,?,?,?,?)",
                  (conversation_id, "assistant", result["answer"], json.dumps(result["citations"]), json.dumps(result["meta"], default=str)))
        c.execute("UPDATE conversations SET updated_at=CURRENT_TIMESTAMP WHERE id=?", (conversation_id,))
        c.execute("DELETE FROM chat_messages WHERE conversation_id=? AND id NOT IN (SELECT id FROM chat_messages WHERE conversation_id=? ORDER BY id DESC LIMIT ?)",
                  (conversation_id, conversation_id, config.MAX_STORED_MESSAGES))
    return {"conversation_id": conversation_id, **result}


@app.post("/api/query")
@app.post("/query", include_in_schema=False)
def direct_query(data: QueryIn, user: dict = Depends(auth.current_user)):
    _rate_limit(user["id"])
    return pipeline.answer(data.question.strip(), [])


# ---------------------------------------------------------------- sources, coverage, crawl

@app.get("/api/sources")
def sources(q: str = "", category: str = "", limit: int = 200, offset: int = 0, user: dict = Depends(auth.current_user)):
    limit = max(1, min(limit, 500))
    where, args = ["1=1"], []
    if q:
        where.append("(title LIKE ? OR url LIKE ?)")
        args += [f"%{q}%", f"%{q}%"]
    if category:
        where.append("category=?")
        args.append(category)
    w = " AND ".join(where)
    with db() as c:
        total = c.execute(f"SELECT count(*) FROM sources WHERE {w}", args).fetchone()[0]
        rows = c.execute(f"SELECT s.id,s.title,s.url,s.kind,s.fetched_at,s.status,s.pages,s.extraction_quality,s.category,s.department,s.year,s.origin,"
                         f"(SELECT count(*) FROM chunks WHERE source_id=s.id) chunks FROM sources s WHERE {w} ORDER BY s.fetched_at DESC LIMIT ? OFFSET ?",
                         [*args, limit, offset]).fetchall()
    return {"total": total, "items": [dict(r) for r in rows]}


@app.get("/api/coverage")
def coverage(user: dict = Depends(auth.current_user)):
    with db() as c:
        by_category = [dict(r) for r in c.execute("SELECT category, count(*) sources, sum(kind='PDF') pdfs FROM sources GROUP BY category ORDER BY sources DESC")]
        by_host = [dict(r) for r in c.execute(
            "SELECT substr(url, instr(url,'//')+2, instr(substr(url, instr(url,'//')+2), '/')-1) host, count(*) sources FROM sources GROUP BY host ORDER BY sources DESC")]
        queue = {r[0]: r[1] for r in c.execute("SELECT status, count(*) FROM crawl_queue GROUP BY status")}
        low_quality = c.execute("SELECT count(*) FROM sources WHERE extraction_quality='low'").fetchone()[0]
        departments = [dict(r) for r in c.execute("SELECT department, count(*) sources FROM sources WHERE department!='' GROUP BY department ORDER BY sources DESC")]
    return {"by_category": by_category, "by_host": by_host, "queue": queue, "low_quality_sources": low_quality, "departments": departments}


@app.get("/api/scraper/status")
def scraper_status(user: dict = Depends(auth.current_user)):
    with db() as c:
        queue = {r[0]: r[1] for r in c.execute("SELECT status, count(*) FROM crawl_queue GROUP BY status")}
    return {**crawler.STATE.snapshot(), "queue": queue, "interval_hours": config.CRAWL_INTERVAL_HOURS, "max_pages": config.MAX_CRAWL_PAGES}


@app.get("/api/scraper/history")
def scraper_history(user: dict = Depends(auth.current_user)):
    with db() as c:
        rows = c.execute("SELECT * FROM crawl_runs ORDER BY id DESC LIMIT 20").fetchall()
    return [dict(r) for r in rows]


@app.post("/api/scraper/sync")
def scraper_sync(data: SyncIn | None = None, admin: dict = Depends(auth.require_admin)):
    if not crawler.start_background("manual", max_pages=(data.max_pages if data else None)):
        raise HTTPException(409, "A crawl is already running.")
    return {"started": True}


@app.post("/api/scraper/stop")
def scraper_stop(admin: dict = Depends(auth.require_admin)):
    crawler.STATE.stop_requested = True
    return {"stopping": crawler.STATE.running}


ALLOWED_UPLOADS = {".pdf", ".docx", ".pptx", ".xlsx", ".csv", ".txt", ".md", ".html", ".htm"}


@app.post("/api/ingest")
@app.post("/ingest", include_in_schema=False)
async def ingest_file(file: UploadFile = File(...), admin: dict = Depends(auth.require_admin)):
    name = Path(file.filename or "upload").name
    ext = Path(name).suffix.lower()
    if ext not in ALLOWED_UPLOADS:
        raise HTTPException(415, f"Unsupported file type. Allowed: {', '.join(sorted(ALLOWED_UPLOADS))}")
    data = await file.read(config.MAX_DOWNLOAD_BYTES + 1)
    if len(data) > config.MAX_DOWNLOAD_BYTES:
        raise HTTPException(413, "File is too large.")
    url = f"upload://{uuid.uuid4().hex[:12]}/{name}"
    parsed = ingest.parse_document(name, file.content_type or "", data)
    if parsed is None:
        raise HTTPException(415, "Could not read that file.")
    parsed.title = parsed.title if parsed.title and parsed.title != name else Path(name).stem
    path = config.UPLOADS_DIR / (uuid.uuid4().hex[:12] + ext)
    path.write_bytes(data)
    status = ingest.upsert_source(url, parsed, file_path=str(path), origin="upload")
    if status == "empty":
        raise HTTPException(422, "No readable text was found in that file (scanned documents need OCR, which is not enabled).")
    return {"status": status, "url": url, "title": parsed.title}


# ---------------------------------------------------------------- frontend

def _find_frontend() -> Path | None:
    for candidate in (config.BACKEND_ROOT / "frontend" / "dist", config.BACKEND_ROOT.parent / "frontend" / "dist"):
        if (candidate / "index.html").exists():
            return candidate
    return None


WEB = _find_frontend()


@app.get("/{path:path}", include_in_schema=False)
def frontend(path: str):
    if path.startswith("api/"):
        raise HTTPException(404, "Not found")
    if WEB is None:
        return JSONResponse({"detail": "Frontend not built. Run `npm run build` in frontend/."}, status_code=404)
    candidate = (WEB / path).resolve()
    if path and candidate.is_relative_to(WEB.resolve()) and candidate.is_file():
        headers = {"Cache-Control": "public, max-age=31536000, immutable"} if path.startswith("assets/") else {}
        return FileResponse(candidate, headers=headers)
    return FileResponse(WEB / "index.html", headers={"Cache-Control": "no-cache"})
