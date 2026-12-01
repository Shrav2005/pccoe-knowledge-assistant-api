"""Password hashing (PBKDF2-SHA256), HS256 JWT session cookies, login throttling and admin checks."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import threading
import time

from fastapi import Depends, HTTPException, Request, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.models import Setting, User
from app.db.session import get_db, session_scope

ITERATIONS = 600_000
COOKIE = "pccoe_session"
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.@-]{3,64}$")
_failures: dict[str, list[float]] = {}
_flock = threading.Lock()
_secret_cache: dict[str, bytes] = {}


def hash_password(password: str, salt: bytes | None = None, iterations: int = ITERATIONS) -> str:
    salt = salt or secrets.token_bytes(16)
    return f"pbkdf2_sha256${iterations}${salt.hex()}${hashlib.pbkdf2_hmac('sha256', password.encode(), salt, iterations).hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        if stored.startswith("pbkdf2_sha256$"):
            _, it, salt, digest = stored.split("$", 3)
            return hmac.compare_digest(hash_password(password, bytes.fromhex(salt), int(it)).rsplit("$", 1)[1], digest)
        if stored.startswith("scrypt$"):  # accounts migrated from the earlier prototype
            salt, digest = stored.removeprefix("scrypt$").split(":", 1)
            return hmac.compare_digest(hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1).hex(), digest)
    except (ValueError, TypeError):
        return False
    return False


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _secret() -> bytes:
    if settings.jwt_secret:
        return settings.jwt_secret.encode()
    if "k" not in _secret_cache:
        with session_scope() as s:
            row = s.get(Setting, "jwt_secret")
            if row is None:
                row = Setting(key="jwt_secret", value=secrets.token_urlsafe(48))
                s.add(row)
            _secret_cache["k"] = row.value.encode()
    return _secret_cache["k"]


def issue_token(user: User) -> str:
    now = int(time.time())
    header = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    payload = _b64(json.dumps({"sub": str(user.id), "name": user.username, "iat": now,
                               "exp": now + settings.jwt_lifetime_minutes * 60}, separators=(",", ":")).encode())
    sig = _b64(hmac.new(_secret(), f"{header}.{payload}".encode(), hashlib.sha256).digest())
    return f"{header}.{payload}.{sig}"


def decode_token(token: str) -> dict | None:
    try:
        header, payload, sig = token.split(".")
        if not hmac.compare_digest(_b64(hmac.new(_secret(), f"{header}.{payload}".encode(), hashlib.sha256).digest()), sig):
            return None
        if json.loads(_unb64(header)).get("alg") != "HS256":
            return None
        data = json.loads(_unb64(payload))
        return data if int(data.get("exp", 0)) > time.time() else None
    except (ValueError, TypeError, json.JSONDecodeError):
        return None


def _secure(request: Request) -> bool:
    if settings.cookie_secure in ("true", "1", "yes"):
        return True
    if settings.cookie_secure in ("false", "0", "no"):
        return False
    return request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "").split(",")[0].strip() == "https"


def set_cookie(response: Response, request: Request, token: str) -> None:
    response.set_cookie(COOKIE, token, max_age=settings.jwt_lifetime_minutes * 60, httponly=True, samesite="lax",
                        secure=_secure(request), path="/")


def clear_cookie(response: Response) -> None:
    response.delete_cookie(COOKIE, path="/")


def client_ip(request: Request) -> str:
    return request.headers.get("x-forwarded-for", "").split(",")[0].strip() or (request.client.host if request.client else "?")


def check_throttle(request: Request, username: str) -> None:
    key = f"{client_ip(request)}|{username.lower()}"
    now = time.time()
    with _flock:
        recent = [t for t in _failures.get(key, []) if now - t < 900]
        _failures[key] = recent
        if len(recent) >= 5:
            raise HTTPException(429, f"Too many failed sign-in attempts. Try again in about {int(900 - (now - recent[0])) // 60 + 1} minutes.")


def record_failure(request: Request, username: str) -> None:
    with _flock:
        _failures.setdefault(f"{client_ip(request)}|{username.lower()}", []).append(time.time())


def clear_failures(request: Request, username: str) -> None:
    with _flock:
        _failures.pop(f"{client_ip(request)}|{username.lower()}", None)


def is_admin(user: User) -> bool:
    return bool(user.is_admin or user.username.lower() in {u.lower() for u in settings.admin_users})


def find_user(db: Session, username: str) -> User | None:
    return db.scalar(select(User).where(func.lower(User.username) == username.lower()))


def current_user(request: Request, db: Session = Depends(get_db)) -> User:
    token = request.cookies.get(COOKIE) or ""
    auth = request.headers.get("authorization", "")
    if not token and auth.lower().startswith("bearer "):
        token = auth[7:].strip()
    data = decode_token(token) if token else None
    user = db.get(User, int(data["sub"])) if data else None
    if user is None:
        raise HTTPException(401, "Please sign in to continue.")
    return user


def require_admin(request: Request, db: Session = Depends(get_db)) -> User | None:
    header = request.headers.get("x-admin-token", "")
    if settings.admin_token and header and hmac.compare_digest(header, settings.admin_token):
        return None
    user = current_user(request, db)
    if not is_admin(user):
        raise HTTPException(403, "Administrator access is required.")
    return user
