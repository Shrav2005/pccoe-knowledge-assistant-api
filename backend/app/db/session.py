"""Engine, pooled sessions and health checks."""
from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings

engine = create_engine(
    settings.sqlalchemy_url,
    pool_size=settings.db_pool_size,
    max_overflow=10,
    pool_pre_ping=True,
    pool_recycle=1800,
    connect_args={"connect_timeout": 10, "options": "-c statement_timeout=120000"},
)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)


@contextmanager
def session_scope() -> Iterator[Session]:
    s = SessionLocal()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def get_db() -> Iterator[Session]:
    """FastAPI dependency."""
    s = SessionLocal()
    try:
        yield s
    finally:
        s.close()


def db_health() -> dict:
    try:
        with engine.connect() as c:
            c.execute(text("SELECT 1"))
            ext = c.execute(text("SELECT extversion FROM pg_extension WHERE extname='vector'")).scalar()
        return {"ok": True, "pgvector": ext}
    except Exception as exc:  # pragma: no cover - reported to health endpoint
        return {"ok": False, "error": type(exc).__name__}
