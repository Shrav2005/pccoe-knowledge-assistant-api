"""Health, auth, chat and conversation endpoints."""
from __future__ import annotations

import threading
import time
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session

from app.answer import service
from app.cache.redis_cache import cache
from app.core import security as sec
from app.core.config import settings
from app.db.models import Chunk, Conversation, Document, Message, User
from app.db.session import db_health, get_db
from app.providers import llm

router = APIRouter(prefix="/api")


# ---------------------------------------------------------------- health

@router.get("/health/live")
def live():
    return {"ok": True}


@router.get("/health")
@router.get("/health/ready")
def ready(db: Session = Depends(get_db)):
    dbh = db_health()
    counts = {}
    if dbh["ok"]:
        counts = dict(db.execute(text("SELECT (SELECT count(*) FROM documents) AS documents, (SELECT count(*) FROM chunks WHERE level='child') AS chunks, "
                                      "(SELECT count(*) FROM embeddings) AS embeddings")).mappings().one())
    redis = cache.health()
    ok = dbh["ok"]
    return Response(
        content=__import__("json").dumps({"ok": ok, "database": dbh, "redis": redis, "llm": {"enabled": llm.enabled()},
                                          "embedding_model": settings.embedding_model, "college": settings.college_name, **counts}),
        media_type="application/json", status_code=200 if ok else 503)


# ---------------------------------------------------------------- auth

class Credentials(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=1, max_length=256)


def _user_out(u: User) -> dict:
    return {"id": u.id, "username": u.username, "is_admin": sec.is_admin(u)}


@router.get("/auth/me")
def me(request: Request, db: Session = Depends(get_db)):
    try:
        user = sec.current_user(request, db)
    except HTTPException:
        user = None
    return {"user": _user_out(user) if user else None, "registration_open": settings.allow_registration,
            "college": settings.college_name, "college_full_name": settings.college_full_name}


@router.post("/auth/register")
def register(data: Credentials, request: Request, response: Response, db: Session = Depends(get_db)):
    if not settings.allow_registration:
        raise HTTPException(403, "Registration is closed.")
    username = data.username.strip()
    if not sec.USERNAME_RE.match(username):
        raise HTTPException(422, "Username: 3–64 characters using letters, numbers, dot, underscore, @ or hyphen.")
    if len(data.password) < 8:
        raise HTTPException(422, "Password must be at least 8 characters.")
    if sec.find_user(db, username):
        raise HTTPException(409, "That username is already taken.")
    user = User(username=username, password_hash=sec.hash_password(data.password))
    db.add(user)
    db.commit()
    sec.set_cookie(response, request, sec.issue_token(user))
    return {"user": _user_out(user)}


@router.post("/auth/login")
def login(data: Credentials, request: Request, response: Response, db: Session = Depends(get_db)):
    username = data.username.strip()
    sec.check_throttle(request, username)
    user = sec.find_user(db, username)
    if user is None or not sec.verify_password(data.password, user.password_hash):
        if user is None:
            sec.hash_password(data.password, b"\0" * 16, 1000)
        sec.record_failure(request, username)
        raise HTTPException(401, "Username or password is incorrect.")
    if user.password_hash.startswith("scrypt$"):
        user.password_hash = sec.hash_password(data.password)
        db.commit()
    sec.clear_failures(request, username)
    sec.set_cookie(response, request, sec.issue_token(user))
    return {"user": _user_out(user)}


@router.post("/auth/logout")
def logout(response: Response):
    sec.clear_cookie(response)
    return {"ok": True}


# ---------------------------------------------------------------- chat

class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=settings.max_message_chars)
    conversation_id: uuid.UUID | None = None


_rate: dict[int, list[float]] = {}
_rlock = threading.Lock()


def _rate_limit(uid: int) -> None:
    now = time.time()
    with _rlock:
        recent = [t for t in _rate.get(uid, []) if now - t < 60]
        if len(recent) >= settings.chat_rate_per_minute:
            raise HTTPException(429, "You're sending messages too quickly — please wait a moment.")
        recent.append(now)
        _rate[uid] = recent


def _own(db: Session, cid: uuid.UUID, user: User) -> Conversation:
    conv = db.get(Conversation, cid)
    if conv is None or conv.user_id != user.id:
        raise HTTPException(404, "Conversation not found.")
    return conv


@router.post("/chat")
async def chat(data: ChatIn, user: User = Depends(sec.current_user), db: Session = Depends(get_db)):
    msg = data.message.strip()
    if not msg:
        raise HTTPException(422, "Message is empty.")
    _rate_limit(user.id)
    if data.conversation_id:
        conv = _own(db, data.conversation_id, user)
    else:
        conv = Conversation(user_id=user.id, title=msg if len(msg) <= 60 else msg[:57].rsplit(" ", 1)[0] + "…")
        db.add(conv)
        db.commit()
    history = [m for (m,) in db.execute(select(Message.content).where(Message.conversation_id == conv.id, Message.role == "user")
                                        .order_by(Message.id.desc()).limit(6)).all()][::-1]
    result = await run_in_threadpool(service.answer, msg, history, user.id)
    trace = result.pop("trace", None)
    db.add(Message(conversation_id=conv.id, role="user", content=msg, citations=[], meta={}))
    db.add(Message(conversation_id=conv.id, role="assistant", content=result["answer"], citations=result["citations"], meta=result["meta"]))
    conv.updated_at = func.now()
    db.commit()
    # retain at most 300 messages per conversation
    db.execute(text("DELETE FROM messages WHERE conversation_id=:c AND id NOT IN (SELECT id FROM messages WHERE conversation_id=:c ORDER BY id DESC LIMIT 300)"),
               {"c": conv.id})
    db.commit()
    response = {"conversation_id": str(conv.id), **result, "sources": result["citations"],
                "evidence_status": result["meta"].get("evidence_status")}
    if sec.is_admin(user):  # diagnostics are for administrators only
        response["trace"] = trace
    return response


@router.get("/conversations")
def conversations(user: User = Depends(sec.current_user), db: Session = Depends(get_db)):
    rows = db.scalars(select(Conversation).where(Conversation.user_id == user.id).order_by(Conversation.updated_at.desc()).limit(200)).all()
    return [{"id": str(c.id), "title": c.title, "created_at": c.created_at, "updated_at": c.updated_at} for c in rows]


@router.get("/conversations/{cid}")
def conversation(cid: uuid.UUID, user: User = Depends(sec.current_user), db: Session = Depends(get_db)):
    conv = _own(db, cid, user)
    msgs = db.scalars(select(Message).where(Message.conversation_id == conv.id).order_by(Message.id)).all()
    return {"id": str(conv.id), "title": conv.title, "messages": [
        {"role": m.role, "content": m.content, "citations": m.citations, "meta": m.meta, "created_at": m.created_at} for m in msgs]}


class Rename(BaseModel):
    title: str = Field(min_length=1, max_length=120)


@router.patch("/conversations/{cid}")
def rename(cid: uuid.UUID, data: Rename, user: User = Depends(sec.current_user), db: Session = Depends(get_db)):
    conv = _own(db, cid, user)
    conv.title = data.title.strip()
    db.commit()
    return {"ok": True}


@router.delete("/conversations/{cid}")
def delete_conversation(cid: uuid.UUID, user: User = Depends(sec.current_user), db: Session = Depends(get_db)):
    conv = _own(db, cid, user)
    db.execute(delete(Message).where(Message.conversation_id == conv.id))
    db.delete(conv)
    db.commit()
    return {"ok": True}


@router.get("/suggestions")
def suggestions(db: Session = Depends(get_db)):
    """Generate suggestions from indexed document titles and headings, never a topic-specific fixed pool."""
    rows = db.execute(text(
        "SELECT title, heading FROM ("
        "SELECT title, '' AS heading, count(*) AS n FROM chunks WHERE level='child' GROUP BY title "
        "UNION ALL "
        "SELECT title, heading, count(*) AS n FROM chunks WHERE level='child' AND coalesce(heading,'')<>'' GROUP BY title, heading"
        ") x ORDER BY n DESC, title LIMIT 24")).all()
    out = []
    seen = set()
    for title, heading in rows:
        label = heading.strip() or title.strip()
        if not label:
            continue
        variants = (
            f"What does the official source say about {label}?",
            f"Summarize the key information about {label}.",
            f"Which details are published under {label}?",
        )
        for q in variants:
            key = q.casefold()
            if key not in seen:
                seen.add(key)
                out.append(q)
            if len(out) >= 6:
                return out
    return out or ["What official information is available in the indexed college sources?"]
