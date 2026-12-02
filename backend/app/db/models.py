"""PostgreSQL schema (SQLAlchemy 2.0). Source → Document → Unit (page/slide/sheet/section) → Chunk → Embedding."""
from __future__ import annotations

import datetime as dt
import uuid

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger, Boolean, Computed, DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint, func, text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from app.core.config import settings

EMBED_DIM = settings.embedding_dim


def now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


class Base(DeclarativeBase):
    pass


TS = DateTime(timezone=True)

# URL lifecycle states (source inventory)
URL_STATES = ("discovered", "pending", "fetching", "fetched", "parsed", "indexed", "failed", "excluded")


class Setting(Base):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[str] = mapped_column(Text)


# ---------------------------------------------------------------- users & chat

class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(64))
    password_hash: Mapped[str] = mapped_column(String(255))
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[dt.datetime] = mapped_column(TS, default=now)
    __table_args__ = (Index("ux_users_username_lower", func.lower(username), unique=True),)


class Conversation(Base):
    __tablename__ = "conversations"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(200), default="New chat")
    created_at: Mapped[dt.datetime] = mapped_column(TS, default=now)
    updated_at: Mapped[dt.datetime] = mapped_column(TS, default=now, index=True)
    messages: Mapped[list["Message"]] = relationship(back_populates="conversation", cascade="all, delete-orphan", order_by="Message.id")


class Message(Base):
    __tablename__ = "messages"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    conversation_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(16))
    content: Mapped[str] = mapped_column(Text)
    citations: Mapped[list] = mapped_column(JSONB, default=list)
    meta: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[dt.datetime] = mapped_column(TS, default=now)
    conversation: Mapped[Conversation] = relationship(back_populates="messages")


# ---------------------------------------------------------------- reference entities

class Department(Base):
    __tablename__ = "departments"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(160), unique=True)
    slug: Mapped[str] = mapped_column(String(80), unique=True)
    aliases: Mapped[list] = mapped_column(JSONB, default=list)
    hosts: Mapped[list] = mapped_column(JSONB, default=list)  # department websites, e.g. computer.pccoepune.com


class Programme(Base):
    __tablename__ = "programmes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(160), unique=True)
    level: Mapped[str] = mapped_column(String(20), default="")  # UG / PG / Doctoral / Diploma
    aliases: Mapped[list] = mapped_column(JSONB, default=list)


# ---------------------------------------------------------------- source inventory

class Source(Base):
    __tablename__ = "sources"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    url: Mapped[str] = mapped_column(Text, unique=True)
    canonical_url: Mapped[str | None] = mapped_column(Text)
    domain: Mapped[str] = mapped_column(String(200), index=True)
    title: Mapped[str] = mapped_column(Text, default="")
    category: Mapped[str] = mapped_column(String(40), default="general", index=True)
    department_id: Mapped[int | None] = mapped_column(ForeignKey("departments.id"))
    depth: Mapped[int] = mapped_column(Integer, default=0)
    priority: Mapped[float] = mapped_column(Float, default=0, index=True)
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    discovered_from: Mapped[str | None] = mapped_column(Text)
    discovered_via: Mapped[str] = mapped_column(String(20), default="link")  # seed | sitemap | link | canonical | dynamic | redirect
    discovered_at: Mapped[dt.datetime] = mapped_column(TS, default=now)
    last_fetched_at: Mapped[dt.datetime | None] = mapped_column(TS)
    last_changed_at: Mapped[dt.datetime | None] = mapped_column(TS)
    content_hash: Mapped[str | None] = mapped_column(String(64))
    http_status: Mapped[int | None] = mapped_column(Integer)
    content_type: Mapped[str | None] = mapped_column(String(160))
    etag: Mapped[str | None] = mapped_column(String(200))
    last_modified: Mapped[str | None] = mapped_column(String(100))
    crawl_status: Mapped[str] = mapped_column(String(20), default="pending")
    extraction_status: Mapped[str] = mapped_column(String(20), default="pending")
    indexing_status: Mapped[str] = mapped_column(String(20), default="pending")
    failure_reason: Mapped[str | None] = mapped_column(Text)
    exclusion_reason: Mapped[str | None] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[dt.datetime | None] = mapped_column(TS)
    is_dynamic: Mapped[bool] = mapped_column(Boolean, default=False)
    dynamic_verified: Mapped[bool | None] = mapped_column(Boolean)
    document: Mapped["Document | None"] = relationship(back_populates="source", uselist=False)
    __table_args__ = (Index("ix_sources_queue", "status", "priority", "id"),)


class Document(Base):
    __tablename__ = "documents"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id", ondelete="CASCADE"), unique=True)
    title: Mapped[str] = mapped_column(Text, default="")
    original_url: Mapped[str] = mapped_column(Text)
    download_url: Mapped[str] = mapped_column(Text)
    filename: Mapped[str] = mapped_column(Text, default="")
    file_format: Mapped[str] = mapped_column(String(16), index=True)
    checksum: Mapped[str] = mapped_column(String(64))
    file_size: Mapped[int] = mapped_column(BigInteger, default=0)
    storage_path: Mapped[str | None] = mapped_column(Text)
    rendered_path: Mapped[str | None] = mapped_column(Text)
    publication_date: Mapped[str | None] = mapped_column(String(40))
    academic_year: Mapped[str | None] = mapped_column(String(16), index=True)
    department_id: Mapped[int | None] = mapped_column(ForeignKey("departments.id"), index=True)
    category: Mapped[str] = mapped_column(String(40), default="general", index=True)
    extraction_method: Mapped[str] = mapped_column(String(40), default="")
    extraction_quality: Mapped[float] = mapped_column(Float, default=0)
    ocr_status: Mapped[str] = mapped_column(String(20), default="not_needed")
    processing_status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    expected_units: Mapped[int] = mapped_column(Integer, default=0)
    extracted_units: Mapped[int] = mapped_column(Integer, default=0)
    missing_units: Mapped[list] = mapped_column(JSONB, default=list)
    failed_units: Mapped[list] = mapped_column(JSONB, default=list)
    ocr_units: Mapped[list] = mapped_column(JSONB, default=list)
    error: Mapped[str | None] = mapped_column(Text)
    version: Mapped[int] = mapped_column(Integer, default=1)
    processed_at: Mapped[dt.datetime | None] = mapped_column(TS)
    source: Mapped[Source] = relationship(back_populates="document")
    units: Mapped[list["DocumentUnit"]] = relationship(back_populates="document", cascade="all, delete-orphan")


class DocumentUnit(Base):
    """A page (PDF), slide (PPTX), sheet (XLSX) or section (HTML/DOCX) with its faithful extracted text."""
    __tablename__ = "document_units"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True)
    unit_type: Mapped[str] = mapped_column(String(12))  # page | slide | sheet | section
    unit_number: Mapped[int] = mapped_column(Integer)
    label: Mapped[str] = mapped_column(Text, default="")  # sheet name / slide title / section heading
    text: Mapped[str] = mapped_column(Text, default="")
    blocks: Mapped[list] = mapped_column(JSONB, default=list)  # structured blocks, so chunks can be rebuilt without refetching
    char_count: Mapped[int] = mapped_column(Integer, default=0)
    extraction_method: Mapped[str] = mapped_column(String(20), default="text")  # text | ocr | text+ocr | rendered | empty
    ocr_confidence: Mapped[float | None] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(20), default="extracted")  # extracted | empty | failed | low_confidence | needs_ocr
    error: Mapped[str | None] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    document: Mapped[Document] = relationship(back_populates="units")
    __table_args__ = (UniqueConstraint("document_id", "unit_type", "unit_number"),)


class Chunk(Base):
    __tablename__ = "chunks"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True)
    unit_id: Mapped[int | None] = mapped_column(ForeignKey("document_units.id", ondelete="CASCADE"), index=True)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("chunks.id", ondelete="CASCADE"))
    chunk_index: Mapped[int] = mapped_column(Integer)
    level: Mapped[str] = mapped_column(String(10), default="child")  # parent | child
    unit_type: Mapped[str] = mapped_column(String(12), default="section")
    unit_number: Mapped[int | None] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(Text, default="")
    heading: Mapped[str] = mapped_column(Text, default="")
    section_ref: Mapped[str] = mapped_column(String(80), default="")  # clause / section number
    content: Mapped[str] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(String(64))
    token_count: Mapped[int] = mapped_column(Integer, default=0)
    url: Mapped[str] = mapped_column(Text)
    category: Mapped[str] = mapped_column(String(40), default="general", index=True)
    departments: Mapped[list[str]] = mapped_column(ARRAY(String(80)), default=list)
    academic_years: Mapped[list[str]] = mapped_column(ARRAY(String(16)), default=list)
    semesters: Mapped[list[int]] = mapped_column(ARRAY(Integer), default=list)
    meta: Mapped[dict] = mapped_column(JSONB, default=dict)
    embedding_status: Mapped[str] = mapped_column(String(12), default="pending", index=True)  # pending | done | failed | excluded
    tsv: Mapped[str] = mapped_column(TSVECTOR, Computed(
        "setweight(to_tsvector('english', coalesce(title,'')), 'A') || "
        "setweight(to_tsvector('english', coalesce(heading,'')), 'A') || "
        "setweight(to_tsvector('english', coalesce(content,'')), 'B') || "
        "setweight(to_tsvector('simple', coalesce(content,'')), 'C')", persisted=True))
    created_at: Mapped[dt.datetime] = mapped_column(TS, default=now)
    __table_args__ = (
        UniqueConstraint("document_id", "chunk_index"),
        Index("ix_chunks_tsv", "tsv", postgresql_using="gin"),
        Index("ix_chunks_departments", "departments", postgresql_using="gin"),
        Index("ix_chunks_semesters", "semesters", postgresql_using="gin"),
        Index("ix_chunks_content_trgm", "content", postgresql_using="gin", postgresql_ops={"content": "gin_trgm_ops"}),
    )


class Embedding(Base):
    __tablename__ = "embeddings"
    chunk_id: Mapped[int] = mapped_column(ForeignKey("chunks.id", ondelete="CASCADE"), primary_key=True)
    vector: Mapped[list[float]] = mapped_column(Vector(EMBED_DIM))
    model: Mapped[str] = mapped_column(String(120))
    dimensions: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(12), default="valid")
    created_at: Mapped[dt.datetime] = mapped_column(TS, default=now)
    __table_args__ = (
        Index("ix_embeddings_hnsw", "vector", postgresql_using="hnsw", postgresql_with={"m": 16, "ef_construction": 64},
              postgresql_ops={"vector": "vector_cosine_ops"}),
    )


class BoilerplateBlock(Base):
    """Short blocks repeated across many pages of one host (menus, top bars). Skipped when chunking."""
    __tablename__ = "boilerplate_blocks"
    host: Mapped[str] = mapped_column(String(200), primary_key=True)
    block_hash: Mapped[str] = mapped_column(String(40), primary_key=True)
    sample: Mapped[str] = mapped_column(Text, default="")
    doc_count: Mapped[int] = mapped_column(Integer, default=0)
    doc_ids: Mapped[list] = mapped_column(JSONB, default=list)


class LexiconWord(Base):
    """Vocabulary learned from the indexed corpus; used for corpus-aware spelling correction."""
    __tablename__ = "lexicon"
    word: Mapped[str] = mapped_column(String(80), primary_key=True)
    ndoc: Mapped[int] = mapped_column(Integer, default=0)


class FacultyRole(Base):
    __tablename__ = "faculty_roles"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    department_id: Mapped[int | None] = mapped_column(ForeignKey("departments.id"))
    department_label: Mapped[str] = mapped_column(Text)
    person: Mapped[str] = mapped_column(Text)
    role: Mapped[str] = mapped_column(String(60))
    academic_period: Mapped[str | None] = mapped_column(Text)
    evidence: Mapped[str] = mapped_column(Text)
    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True)
    chunk_id: Mapped[int | None] = mapped_column(ForeignKey("chunks.id", ondelete="SET NULL"))
    unit_number: Mapped[int | None] = mapped_column(Integer)
    __table_args__ = (UniqueConstraint("document_id", "department_label", "role", "person"),)


class Entity(Base):
    """Named things mentioned in the corpus (programmes, semesters, academic years, notices, regulations...)."""
    __tablename__ = "entities"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    entity_type: Mapped[str] = mapped_column(String(30), index=True)
    name: Mapped[str] = mapped_column(Text)
    normalized: Mapped[str] = mapped_column(Text)
    department_id: Mapped[int | None] = mapped_column(ForeignKey("departments.id"))
    document_id: Mapped[int | None] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True)
    meta: Mapped[dict] = mapped_column(JSONB, default=dict)
    __table_args__ = (UniqueConstraint("entity_type", "normalized", "document_id"),)


# ---------------------------------------------------------------- jobs, logs, metrics, evaluation

class Job(Base):
    __tablename__ = "jobs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_type: Mapped[str] = mapped_column(String(30), index=True)  # crawl | reprocess | embed | retry_failed | evaluate
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)  # queued | running | pausing | paused | succeeded | failed | cancelled
    params: Mapped[dict] = mapped_column(JSONB, default=dict)
    progress: Mapped[dict] = mapped_column(JSONB, default=dict)
    trigger: Mapped[str] = mapped_column(String(20), default="manual")
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[dt.datetime] = mapped_column(TS, default=now)
    started_at: Mapped[dt.datetime | None] = mapped_column(TS)
    finished_at: Mapped[dt.datetime | None] = mapped_column(TS)
    heartbeat_at: Mapped[dt.datetime | None] = mapped_column(TS)


class JobLog(Base):
    __tablename__ = "job_logs"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    ts: Mapped[dt.datetime] = mapped_column(TS, default=now)
    level: Mapped[str] = mapped_column(String(10), default="info")
    message: Mapped[str] = mapped_column(Text)


class QueryLog(Base):
    __tablename__ = "query_logs"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    question: Mapped[str] = mapped_column(Text)
    route: Mapped[str] = mapped_column(String(30))
    grounded: Mapped[bool] = mapped_column(Boolean, default=False)
    cache_hit: Mapped[bool] = mapped_column(Boolean, default=False)
    citation_count: Mapped[int] = mapped_column(Integer, default=0)
    citation_failures: Mapped[int] = mapped_column(Integer, default=0)
    timings: Mapped[dict] = mapped_column(JSONB, default=dict)
    total_ms: Mapped[int] = mapped_column(Integer, default=0)
    trace: Mapped[dict] = mapped_column(JSONB, default=dict)  # per-question diagnostics (admin only)
    created_at: Mapped[dt.datetime] = mapped_column(TS, default=now, index=True)


class EvaluationRun(Base):
    __tablename__ = "evaluation_runs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    started_at: Mapped[dt.datetime] = mapped_column(TS, default=now)
    finished_at: Mapped[dt.datetime | None] = mapped_column(TS)
    summary: Mapped[dict] = mapped_column(JSONB, default=dict)
    config: Mapped[dict] = mapped_column(JSONB, default=dict)


class EvaluationResult(Base):
    __tablename__ = "evaluation_results"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("evaluation_runs.id", ondelete="CASCADE"), index=True)
    case_id: Mapped[str] = mapped_column(String(60))
    query: Mapped[str] = mapped_column(Text)
    route: Mapped[str] = mapped_column(String(30))
    answer: Mapped[str] = mapped_column(Text)
    retrieved: Mapped[list] = mapped_column(JSONB, default=list)
    citations: Mapped[list] = mapped_column(JSONB, default=list)
    checks: Mapped[dict] = mapped_column(JSONB, default=dict)
    passed: Mapped[bool] = mapped_column(Boolean, default=False)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)


EXTENSIONS_SQL = [text("CREATE EXTENSION IF NOT EXISTS vector"), text("CREATE EXTENSION IF NOT EXISTS pg_trgm")]
