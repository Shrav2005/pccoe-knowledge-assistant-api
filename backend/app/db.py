"""SQLite storage: users, conversations, sources, chunks, FTS5 index and crawl state."""
from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager

from . import config

_local = threading.local()
_init_lock = threading.Lock()
DB_PATH = config.DB_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY,
  username TEXT NOT NULL UNIQUE COLLATE NOCASE,
  password_hash TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS conversations (
  id TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  title TEXT NOT NULL DEFAULT 'New chat',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS conversations_user ON conversations(user_id, updated_at);

CREATE TABLE IF NOT EXISTS chat_messages (
  id INTEGER PRIMARY KEY,
  conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
  role TEXT NOT NULL,
  content TEXT NOT NULL,
  citations TEXT NOT NULL DEFAULT '[]',
  meta TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS chat_messages_conv ON chat_messages(conversation_id, id);

CREATE TABLE IF NOT EXISTS sources (
  id INTEGER PRIMARY KEY,
  url TEXT UNIQUE NOT NULL,
  title TEXT NOT NULL,
  kind TEXT NOT NULL,
  content TEXT NOT NULL,
  content_hash TEXT NOT NULL,
  fetched_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  status TEXT NOT NULL DEFAULT 'indexed',
  file_path TEXT,
  pages INTEGER NOT NULL DEFAULT 0,
  extraction_quality TEXT NOT NULL DEFAULT 'unknown'
);

CREATE TABLE IF NOT EXISTS chunks (
  id TEXT PRIMARY KEY,
  source_id INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
  idx INTEGER NOT NULL,
  text TEXT NOT NULL,
  hash TEXT NOT NULL,
  page INTEGER,
  title TEXT NOT NULL,
  url TEXT NOT NULL,
  category TEXT NOT NULL DEFAULT 'general',
  department TEXT NOT NULL DEFAULT '',
  year TEXT NOT NULL DEFAULT '',
  doc_type TEXT NOT NULL DEFAULT '',
  embedding BLOB,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS chunks_source ON chunks(source_id, idx);

CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
  body, title, category, department, url, year,
  tokenize = 'porter unicode61 remove_diacritics 2'
);

CREATE TABLE IF NOT EXISTS faculty_roles (
  id INTEGER PRIMARY KEY,
  source_id INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
  department TEXT NOT NULL, person TEXT NOT NULL, role TEXT NOT NULL,
  evidence TEXT NOT NULL, academic_period TEXT, source_hash TEXT NOT NULL,
  UNIQUE(source_id, department, role)
);

CREATE TABLE IF NOT EXISTS crawl_queue (
  url TEXT PRIMARY KEY,
  depth INTEGER NOT NULL DEFAULT 0,
  priority REAL NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'pending',
  detail TEXT NOT NULL DEFAULT '',
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS crawl_queue_status ON crawl_queue(status, priority);

CREATE TABLE IF NOT EXISTS crawl_runs (
  id INTEGER PRIMARY KEY,
  started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  finished_at TEXT,
  trigger TEXT NOT NULL DEFAULT 'manual',
  processed INTEGER NOT NULL DEFAULT 0,
  saved INTEGER NOT NULL DEFAULT 0,
  unchanged INTEGER NOT NULL DEFAULT 0,
  failed INTEGER NOT NULL DEFAULT 0,
  skipped INTEGER NOT NULL DEFAULT 0,
  robots_blocked INTEGER NOT NULL DEFAULT 0,
  message TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS runtime_source_cache (
  url TEXT PRIMARY KEY,
  fetched_at REAL NOT NULL,
  title TEXT NOT NULL,
  kind TEXT NOT NULL,
  content TEXT NOT NULL,
  size INTEGER NOT NULL
);
"""


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


@contextmanager
def db():
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _columns(c: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in c.execute(f"PRAGMA table_info({table})")}


def init_db() -> None:
    """Create the schema and migrate databases created by the earlier prototype."""
    with _init_lock:
        conn = connect()
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            # Prototype stored chat by bearer token and kept a document-level FTS table.
            if "messages" in tables and "session" in _columns(conn, "messages"):
                conn.execute("DROP TABLE messages")
            if "source_fts" in tables:
                conn.execute("DROP TABLE source_fts")
            conn.executescript(SCHEMA)
            cols = _columns(conn, "sources")
            for col, ddl in {
                "category": "TEXT NOT NULL DEFAULT 'general'",
                "department": "TEXT NOT NULL DEFAULT ''",
                "year": "TEXT NOT NULL DEFAULT ''",
                "origin": "TEXT NOT NULL DEFAULT 'crawl'",
                "error": "TEXT NOT NULL DEFAULT ''",
            }.items():
                if col not in cols:
                    conn.execute(f"ALTER TABLE sources ADD COLUMN {col} {ddl}")
            # Migrate the prototype's single account into the users table.
            legacy = dict(conn.execute("SELECT key,value FROM settings WHERE key IN ('username','password_hash')").fetchall())
            if legacy.get("username") and legacy.get("password_hash"):
                conn.execute(
                    "INSERT OR IGNORE INTO users(username,password_hash) VALUES(?,?)",
                    (legacy["username"], "scrypt$" + legacy["password_hash"]),
                )
                conn.execute("DELETE FROM settings WHERE key IN ('username','password_hash')")
            conn.commit()
        finally:
            conn.close()


SEED_TABLES = ("sources", "chunks", "faculty_roles", "crawl_queue")


def import_seed(seed_path) -> int:
    """Copy a knowledge-only seed index (no users or chats) into an empty database. Returns sources imported."""
    from pathlib import Path

    seed = Path(seed_path)
    if not seed.exists():
        return 0
    conn = connect()
    try:
        if conn.execute("SELECT count(*) FROM sources").fetchone()[0]:
            return 0
        conn.execute("ATTACH DATABASE ? AS seed", (str(seed),))
        for table in SEED_TABLES:
            cols = [r[1] for r in conn.execute(f"PRAGMA seed.table_info({table})")]
            mine = {r[1] for r in conn.execute(f"PRAGMA main.table_info({table})")}
            shared = [c for c in cols if c in mine]
            if shared:
                names = ",".join(shared)
                conn.execute(f"INSERT OR IGNORE INTO main.{table}(rowid,{names}) SELECT rowid,{names} FROM seed.{table}")
        conn.execute("UPDATE crawl_queue SET status='pending' WHERE status='working'")
        conn.commit()
        conn.execute("DETACH DATABASE seed")
        return conn.execute("SELECT count(*) FROM sources").fetchone()[0]
    finally:
        conn.close()


def export_seed(out_path) -> None:
    """Write the knowledge tables (never users, chats or secrets) to a standalone seed database."""
    from pathlib import Path

    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        out.unlink()
    conn = connect()
    try:
        conn.execute("ATTACH DATABASE ? AS seed", (str(out),))
        for table in SEED_TABLES:
            ddl = conn.execute("SELECT sql FROM main.sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()[0]
            conn.execute(ddl.replace(f"CREATE TABLE {table}", f"CREATE TABLE seed.{table}", 1).replace(f"CREATE TABLE IF NOT EXISTS {table}", f"CREATE TABLE seed.{table}", 1))
            cols = ",".join(r[1] for r in conn.execute(f"PRAGMA main.table_info({table})"))
            conn.execute(f"INSERT INTO seed.{table}(rowid,{cols}) SELECT rowid,{cols} FROM main.{table}")
        conn.execute("UPDATE seed.sources SET file_path=NULL")
        conn.commit()
        conn.execute("DETACH DATABASE seed")
    finally:
        conn.close()
    c2 = sqlite3.connect(out)
    c2.execute("VACUUM")
    c2.close()


def get_setting(key: str) -> str | None:
    with db() as c:
        row = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row[0] if row else None


def set_setting(key: str, value: str) -> None:
    with db() as c:
        c.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
