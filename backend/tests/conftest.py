"""Test configuration: an isolated `<db>_test` PostgreSQL database (migrated with Alembic) and Redis DB 15.
The live database is never touched."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# Must be set before any `app` import so the engine binds to the test database.
from dotenv import dotenv_values  # noqa: E402

env = {**dotenv_values(ROOT.parent / ".env"), **os.environ}
user, pw = env.get("POSTGRES_USER", "pccoe"), env.get("POSTGRES_PASSWORD", "")
host, port = env.get("TEST_DB_HOST", "127.0.0.1"), env.get("DB_PORT", "55432")
TEST_DB = env.get("POSTGRES_DB", "pccoe") + "_test"
os.environ["DATABASE_URL"] = f"postgresql+psycopg://{user}:{pw}@{host}:{port}/{TEST_DB}"
os.environ["REDIS_URL"] = f"redis://127.0.0.1:{env.get('REDIS_PORT', '56379')}/15"
os.environ["LLM_PROVIDER"] = "none"            # tests never call Gemini unless they mock it
os.environ["STORAGE_DIR"] = str(ROOT / ".pytest_storage")
os.environ["DYNAMIC_RENDER"] = "false"
os.environ["ADMIN_USERS"] = "admin"
os.environ["JWT_SECRET"] = "test-secret-" + "x" * 32
os.environ["CHAT_RATE_PER_MINUTE"] = "1000"


def _ensure_database() -> None:
    import psycopg

    with psycopg.connect(f"host={host} port={port} user={user} password={pw} dbname=postgres", autocommit=True) as c:
        if not c.execute("SELECT 1 FROM pg_database WHERE datname=%s", (TEST_DB,)).fetchone():
            c.execute(f'CREATE DATABASE "{TEST_DB}"')


def _migrate() -> None:
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "alembic"))
    command.upgrade(cfg, "head")


@pytest.fixture(scope="session", autouse=True)
def database():
    _ensure_database()
    _migrate()
    from app.ingestion.pipeline import seed_reference_data

    seed_reference_data()
    yield


@pytest.fixture()
def clean_db(database):
    from sqlalchemy import text

    from app.cache.redis_cache import cache
    from app.db.session import engine

    with engine.begin() as c:
        c.execute(text("TRUNCATE sources, documents, document_units, chunks, embeddings, faculty_roles, entities, boilerplate_blocks, "
                       "jobs, job_logs, query_logs, messages, conversations, users, evaluation_results, evaluation_runs RESTART IDENTITY CASCADE"))
        c.execute(text("DELETE FROM settings WHERE key='kb_version'"))
    cache._call(lambda r: r.flushdb())
    cache._kb_version_local = {"v": 0, "checked": 0.0}
    yield
