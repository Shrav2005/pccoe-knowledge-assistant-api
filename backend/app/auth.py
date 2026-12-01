"""Accounts: PBKDF2-SHA256 password hashing, HS256 JWT session cookies and login throttling."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import threading
import time

from fastapi import HTTPException, Request, Response

from . import config
from .db import db, get_setting, set_setting

PBKDF2_ITERATIONS = 600_000
COOKIE_NAME = "cka_session"
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.@-]{3,64}$")

_throttle: dict[str, list[float]] = {}
_throttle_lock = threading.Lock()
MAX_FAILURES = 5
FAILURE_WINDOW = 15 * 60


def hash_password(password: str, salt: bytes | None = None, iterations: int = PBKDF2_ITERATIONS) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    return f"pbkdf2_sha256${iterations}${salt.hex()}${digest.hex()}"


def verify_password(password: str, saved: str) -> bool:
    try:
        if saved.startswith("pbkdf2_sha256$"):
            _, iterations, salt_hex, digest = saved.split("$", 3)
            check = hash_password(password, bytes.fromhex(salt_hex), int(iterations)).rsplit("$", 1)[1]
            return hmac.compare_digest(check, digest)
        if saved.startswith("scrypt$"):  # account migrated from the prototype
            salt_hex, digest = saved.removeprefix("scrypt$").split(":", 1)
            check = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt_hex), n=2**14, r=8, p=1).hex()
            return hmac.compare_digest(check, digest)
    except (ValueError, TypeError):
        return False
    return False


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def _secret() -> bytes:
    if config.JWT_SECRET:
        return config.JWT_SECRET.encode()
    saved = get_setting("jwt_secret")
    if not saved:
        saved = secrets.token_urlsafe(48)
        set_setting("jwt_secret", saved)
    return saved.encode()


def issue_token(user_id: int, username: str) -> str:
    header = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    now = int(time.time())
    payload = _b64(json.dumps({"sub": str(user_id), "name": username, "iat": now, "exp": now + config.JWT_LIFETIME_MINUTES * 60}, separators=(",", ":")).encode())
    signature = _b64(hmac.new(_secret(), f"{header}.{payload}".encode(), hashlib.sha256).digest())
    return f"{header}.{payload}.{signature}"


def decode_token(token: str) -> dict | None:
    try:
        header, payload, signature = token.split(".")
        expected = _b64(hmac.new(_secret(), f"{header}.{payload}".encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(expected, signature):
            return None
        if json.loads(_unb64(header)).get("alg") != "HS256":
            return None
        data = json.loads(_unb64(payload))
        if int(data.get("exp", 0)) < time.time():
            return None
        return data
    except (ValueError, TypeError, json.JSONDecodeError):
        return None


def _secure(request: Request) -> bool:
    if config.COOKIE_SECURE in ("true", "1", "yes"):
        return True
    if config.COOKIE_SECURE in ("false", "0", "no"):
        return False
    return request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "").split(",")[0].strip() == "https"


def set_session_cookie(response: Response, request: Request, token: str) -> None:
    response.set_cookie(
        COOKIE_NAME, token, max_age=config.JWT_LIFETIME_MINUTES * 60, httponly=True,
        samesite="lax", secure=_secure(request), path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(COOKIE_NAME, path="/")


def _throttle_key(request: Request, username: str) -> str:
    ip = request.headers.get("x-forwarded-for", "").split(",")[0].strip() or (request.client.host if request.client else "?")
    return f"{ip}|{username.lower()}"


def check_throttle(request: Request, username: str) -> None:
    key = _throttle_key(request, username)
    now = time.time()
    with _throttle_lock:
        attempts = [t for t in _throttle.get(key, []) if now - t < FAILURE_WINDOW]
        _throttle[key] = attempts
        if len(attempts) >= MAX_FAILURES:
            wait = int(FAILURE_WINDOW - (now - attempts[0])) // 60 + 1
            raise HTTPException(429, f"Too many failed sign-in attempts. Try again in about {wait} minute(s).")


def record_failure(request: Request, username: str) -> None:
    with _throttle_lock:
        _throttle.setdefault(_throttle_key(request, username), []).append(time.time())


def clear_failures(request: Request, username: str) -> None:
    with _throttle_lock:
        _throttle.pop(_throttle_key(request, username), None)


def validate_new_credentials(username: str, password: str) -> None:
    if not USERNAME_RE.match(username):
        raise HTTPException(422, "Username must be 3–64 characters: letters, numbers, dot, underscore, @ or hyphen.")
    if len(password) < 8:
        raise HTTPException(422, "Password must be at least 8 characters.")
    if len(password) > 256:
        raise HTTPException(422, "Password is too long.")


def create_user(username: str, password: str) -> dict:
    validate_new_credentials(username, password)
    with db() as c:
        if c.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
            raise HTTPException(409, "That username is already taken.")
        cur = c.execute("INSERT INTO users(username,password_hash) VALUES(?,?)", (username, hash_password(password)))
        return {"id": cur.lastrowid, "username": username}


def authenticate(username: str, password: str) -> dict | None:
    with db() as c:
        row = c.execute("SELECT id,username,password_hash FROM users WHERE username=?", (username,)).fetchone()
    if not row:
        hash_password(password, b"\0" * 16, 1000)  # keep timing roughly similar for unknown users
        return None
    if not verify_password(password, row["password_hash"]):
        return None
    if row["password_hash"].startswith("scrypt$"):
        with db() as c:
            c.execute("UPDATE users SET password_hash=? WHERE id=?", (hash_password(password), row["id"]))
    return {"id": row["id"], "username": row["username"]}


def is_admin(user: dict | None) -> bool:
    return bool(user and user["username"].lower() in config.ADMIN_USERS)


def current_user(request: Request) -> dict:
    token = request.cookies.get(COOKIE_NAME) or ""
    auth_header = request.headers.get("authorization", "")
    if not token and auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
    data = decode_token(token) if token else None
    if not data:
        raise HTTPException(401, "Please sign in to continue.")
    with db() as c:
        row = c.execute("SELECT id,username FROM users WHERE id=?", (int(data["sub"]),)).fetchone()
    if not row:
        raise HTTPException(401, "Please sign in to continue.")
    user = {"id": row["id"], "username": row["username"]}
    user["is_admin"] = is_admin(user)
    return user


def require_admin(request: Request) -> dict:
    """Admin routes accept the private ADMIN_TOKEN header or a signed-in user listed in ADMIN_USERS."""
    header = request.headers.get("x-admin-token", "")
    if config.ADMIN_TOKEN and header and hmac.compare_digest(header, config.ADMIN_TOKEN):
        return {"id": 0, "username": "admin-token", "is_admin": True}
    user = current_user(request)
    if not user["is_admin"]:
        raise HTTPException(403, "Administrator access is required.")
    return user
