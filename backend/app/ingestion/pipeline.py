"""Index a parsed document: storage, Document/Unit rows, boilerplate learning, chunk diffing, metadata, entities, embeddings."""
from __future__ import annotations

import datetime as dt
import hashlib
import logging
import re
import threading
from dataclasses import asdict
from functools import lru_cache
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlparse

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.orm import Session

from app.cache.redis_cache import cache
from app.core.config import settings
from app.db.models import (BoilerplateBlock, Chunk, Department, Document, DocumentUnit, Embedding, Entity, FacultyRole, Programme,
                           Source)
from app.db.session import session_scope
from app.ingestion.chunking import chunk_units
from app.ingestion.types import Block, ParsedDocument, Unit
from app.knowledge import entities, taxonomy

LOG = logging.getLogger("pccoe.ingest")
BOILERPLATE_MIN_DOCS = 8
_embed_lock = threading.Lock()
_dept_cache: dict[str, int] = {}


def now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


# ---------------------------------------------------------------- reference data

def seed_reference_data() -> None:
    with session_scope() as s:
        for name, (slug, aliases, hosts) in taxonomy.DEPARTMENTS.items():
            row = s.scalar(select(Department).where(Department.slug == slug))
            if row is None:
                s.add(Department(name=name, slug=slug, aliases=aliases, hosts=hosts))
            else:
                row.name, row.aliases, row.hosts = name, aliases, hosts
        for name, (level, aliases) in taxonomy.PROGRAMMES.items():
            if s.scalar(select(Programme).where(Programme.name == name)) is None:
                s.add(Programme(name=name, level=level, aliases=aliases))


def department_id(s: Session, name: str | None) -> int | None:
    if not name:
        return None
    if name not in _dept_cache:
        row = s.scalar(select(Department.id).where(Department.name == name))
        if row is None:
            return None
        _dept_cache[name] = row
    return _dept_cache[name]


# ---------------------------------------------------------------- storage

@lru_cache(maxsize=1)
def _object_storage_client():
    if not settings.s3_bucket:
        raise RuntimeError("S3_BUCKET is required when STORAGE_BACKEND=s3.")
    try:
        import boto3
    except ImportError as exc:
        raise RuntimeError("S3 storage requires boto3; install backend requirements.") from exc
    return boto3.client(
        "s3",
        endpoint_url=settings.s3_endpoint_url or None,
        region_name=settings.s3_region or None,
        aws_access_key_id=settings.s3_access_key_id or None,
        aws_secret_access_key=settings.s3_secret_access_key or None,
    )


def _object_key(rel: str) -> str:
    parts = [settings.s3_prefix.strip("/"), rel.replace("\\", "/").strip("/")]
    return str(PurePosixPath(*(part for part in parts if part)))


def store_file(source: Source, data: bytes, ext: str, kind: str = "original") -> str:
    host = re.sub(r"[^a-z0-9.\-]", "_", source.domain or "unknown")
    rel = f"{host}/{source.id}/{kind}.{ext}"
    if settings.storage_backend == "s3":
        _object_storage_client().put_object(Bucket=settings.s3_bucket, Key=_object_key(rel), Body=data)
        return rel
    folder = settings.storage_dir / host / str(source.id)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{kind}.{ext}"
    path.write_bytes(data)
    return rel


def read_file(rel: str) -> bytes:
    if settings.storage_backend == "s3":
        response = _object_storage_client().get_object(Bucket=settings.s3_bucket, Key=_object_key(rel))
        body = response["Body"]
        try:
            return body.read()
        finally:
            body.close()
    return (settings.storage_dir / rel).read_bytes()


# ---------------------------------------------------------------- blocks <-> json

def blocks_to_json(blocks: list[Block]) -> list[dict]:
    return [{k: v for k, v in asdict(b).items() if v not in (None, "", 0, False) or k == "kind"} for b in blocks]


def blocks_from_json(items: list[dict]) -> list[Block]:
    return [Block(**{k: v for k, v in it.items() if k in Block.__dataclass_fields__}) for it in items or []]


def _block_hash(b: Block) -> str:
    return hashlib.sha1(re.sub(r"\s+", " ", b.render()).strip().lower().encode()).hexdigest()


# ---------------------------------------------------------------- boilerplate

def learn_boilerplate(s: Session, host: str, doc_id: int, blocks: list[Block]) -> None:
    """Count, per host, how many documents contain each short block (atomic upsert; safe across crawler threads)."""
    seen: dict[str, str] = {}
    for b in blocks:
        rendered = b.render()
        if b.kind == "heading" or len(rendered) > 800 or len(rendered) < 3:
            continue
        seen.setdefault(_block_hash(b), rendered[:300])
    for h, sample in seen.items():
        s.execute(text(
            "INSERT INTO boilerplate_blocks(host, block_hash, sample, doc_count, doc_ids) VALUES (:h, :b, :s, 1, CAST(:ids AS jsonb)) "
            "ON CONFLICT (host, block_hash) DO UPDATE SET "
            "doc_count = boilerplate_blocks.doc_count + CASE WHEN boilerplate_blocks.doc_ids @> CAST(:ids AS jsonb) THEN 0 ELSE 1 END, "
            "doc_ids = CASE WHEN boilerplate_blocks.doc_ids @> CAST(:ids AS jsonb) THEN boilerplate_blocks.doc_ids "
            "ELSE (CASE WHEN jsonb_array_length(boilerplate_blocks.doc_ids) >= 50 THEN boilerplate_blocks.doc_ids - 0 "
            "ELSE boilerplate_blocks.doc_ids END) || CAST(:ids AS jsonb) END"),
            {"h": host, "b": h, "s": sample, "ids": f"[{doc_id}]"})
    s.flush()


def boilerplate_hashes(s: Session, host: str) -> set[str]:
    return set(s.scalars(select(BoilerplateBlock.block_hash).where(BoilerplateBlock.host == host,
                                                                   BoilerplateBlock.doc_count >= BOILERPLATE_MIN_DOCS)))


# ---------------------------------------------------------------- document upsert

def upsert_document(s: Session, source: Source, parsed: ParsedDocument, *, data: bytes, fmt: str, storage_path: str | None,
                    rendered_path: str | None) -> Document:
    checksum = hashlib.sha256(data).hexdigest()
    title = re.sub(r"\s+", " ", parsed.title or "").strip()[:500] or unquote(urlparse(source.url).path.rsplit("/", 1)[-1]) or source.url
    category = taxonomy.infer_category(source.url, title, parsed.text[:3000])
    dept_name = taxonomy.infer_department(source.url, title)
    years = taxonomy.find_academic_years(title + " " + unquote(source.url))
    doc = s.scalar(select(Document).where(Document.source_id == source.id))
    if doc is None:
        doc = Document(source_id=source.id, original_url=source.url, version=1)
        s.add(doc)
    else:
        doc.version = (doc.version or 1) + (1 if doc.checksum != checksum else 0)
    doc.title = title
    doc.download_url = source.url
    doc.filename = unquote(urlparse(source.url).path.rsplit("/", 1)[-1])[:300]
    same_file = bool(doc.checksum) and doc.checksum == checksum  # re-indexing an unchanged original (e.g. reprocess job)
    doc.file_format = fmt
    doc.checksum = checksum
    doc.file_size = len(data)
    doc.storage_path = storage_path
    doc.rendered_path = rendered_path
    doc.academic_year = years[0] if years else None
    doc.department_id = department_id(s, dept_name)
    doc.category = category
    doc.extraction_method = parsed.extraction_method
    doc.expected_units = parsed.expected_units
    doc.error = None
    s.flush()
    # units are updated in place (chunks reference them; deleting would cascade and drop valid embeddings)
    existing = {(u.unit_type, u.unit_number): u for u in s.scalars(select(DocumentUnit).where(DocumentUnit.document_id == doc.id))}
    keep = set()
    for u in parsed.units:
        txt = u.text
        key = (u.unit_type, u.number)
        row = existing.get(key)
        if row is None:
            row = DocumentUnit(document_id=doc.id, unit_type=u.unit_type, unit_number=u.number)
            s.add(row)
        keep.add(key)
        if same_file and u.status == "needs_ocr" and row.extraction_method and "ocr" in row.extraction_method:
            continue  # same bytes, page already OCR'd: keep the OCR text instead of queueing it again
        row.label, row.text, row.blocks, row.char_count = (u.label or "")[:500], txt, blocks_to_json(u.blocks), len(txt)
        row.extraction_method, row.ocr_confidence, row.status = u.method, u.ocr_confidence, u.status
    stale = [r.id for k, r in existing.items() if k not in keep]
    if stale:
        s.execute(delete(DocumentUnit).where(DocumentUnit.id.in_(stale)))
    s.flush()
    refresh_document_stats(s, doc)
    source.title = title
    source.category = category
    source.department_id = doc.department_id
    return doc


def refresh_document_stats(s: Session, doc: Document) -> None:
    units = s.execute(select(DocumentUnit.unit_number, DocumentUnit.status, DocumentUnit.extraction_method, DocumentUnit.char_count)
                      .where(DocumentUnit.document_id == doc.id).order_by(DocumentUnit.unit_number)).all()
    numbers = {u.unit_number for u in units}
    expected = doc.expected_units or len(units)
    doc.missing_units = [n for n in range(1, expected + 1) if n not in numbers]
    doc.failed_units = [u.unit_number for u in units if u.status == "failed"]
    doc.ocr_units = [u.unit_number for u in units if "ocr" in (u.extraction_method or "")]
    pending_ocr = [u.unit_number for u in units if u.status == "needs_ocr"]
    extracted = [u for u in units if u.status in ("extracted", "low_confidence")]
    doc.extracted_units = len(extracted)
    content_units = [u for u in units if u.status != "empty"]
    doc.extraction_quality = round(len(extracted) / max(1, len(content_units)), 3) if content_units else 0.0
    if pending_ocr:
        doc.ocr_status = "pending"
    elif doc.ocr_units:
        low = any(u.status == "low_confidence" for u in units)
        doc.ocr_status = "done_low_confidence" if low else "done"
    else:
        doc.ocr_status = "not_needed"
    if doc.failed_units or doc.missing_units:
        doc.processing_status = "partial"
    elif pending_ocr:
        doc.processing_status = "awaiting_ocr"
    elif not extracted:
        doc.processing_status = "empty"
    else:
        doc.processing_status = "extracted"


# ---------------------------------------------------------------- chunks

def rebuild_chunks(s: Session, doc: Document) -> dict:
    """Diff chunks against the document's current units. Unchanged chunks keep their embeddings."""
    source = s.get(Source, doc.source_id)
    host = (source.domain if source else "") or ""
    skip = boilerplate_hashes(s, host) if doc.file_format == "html" else set()
    rows = s.scalars(select(DocumentUnit).where(DocumentUnit.document_id == doc.id).order_by(DocumentUnit.unit_number)).all()
    units = []
    for r in rows:
        if r.status in ("failed", "needs_ocr", "empty"):
            continue
        blocks = [b for b in blocks_from_json(r.blocks) if b.kind == "heading" or _block_hash(b) not in skip]
        units.append(Unit(r.unit_type, r.unit_number, r.label, blocks, r.extraction_method, r.ocr_confidence, r.status))
    drafts = chunk_units(units)
    dept_name = s.scalar(select(Department.name).where(Department.id == doc.department_id)) if doc.department_id else None
    unit_ids = {(r.unit_type, r.unit_number): r.id for r in rows}
    low_conf = {r.unit_number for r in rows if r.status == "low_confidence"}

    existing = {(c.content_hash, c.unit_number, c.level): c for c in s.scalars(select(Chunk).where(Chunk.document_id == doc.id))}
    s.execute(update(Chunk).where(Chunk.document_id == doc.id).values(chunk_index=-Chunk.id))
    s.flush()
    keep: set[int] = set()
    created = 0
    draft_rows: list[Chunk] = []
    for i, d in enumerate(drafts):
        key = (d.content_hash, d.unit_number, d.level)
        row = existing.get(key)
        content_for_meta = f"{doc.title}\n{d.heading}\n{d.content}"
        depts = taxonomy.find_departments(d.heading + " " + d.content)
        if dept_name and dept_name not in depts:
            depts = [dept_name] + depts
        years = taxonomy.find_academic_years(content_for_meta)
        if doc.academic_year and doc.academic_year not in years:
            years.append(doc.academic_year)
        sems = taxonomy.find_semesters(d.heading + " " + d.content)
        meta = dict(d.meta or {})
        if d.unit_number in low_conf:
            meta["low_confidence"] = True
        values = dict(chunk_index=i, level=d.level, unit_type=d.unit_type, unit_number=d.unit_number, title=doc.title,
                      heading=d.heading[:500], section_ref=(d.section_ref or "")[:80], url=doc.original_url, category=doc.category,
                      departments=[x[:80] for x in depts[:6]], academic_years=years[:6], semesters=sems[:8], meta=meta,
                      unit_id=unit_ids.get((d.unit_type, d.unit_number)))
        if row is not None and row.id not in keep:
            for k, v in values.items():
                setattr(row, k, v)
            keep.add(row.id)
            draft_rows.append(row)
        else:
            row = Chunk(document_id=doc.id, content=d.content, content_hash=d.content_hash, token_count=d.token_count,
                        embedding_status="excluded" if d.level == "parent" else "pending", **values)
            s.add(row)
            draft_rows.append(row)
            created += 1
    s.flush()
    # parent links
    for d, row in zip(drafts, draft_rows):
        row.parent_id = draft_rows[d.parent_key].id if d.parent_key is not None else None
    stale = [c.id for c in existing.values() if c.id not in keep]
    if stale:
        s.execute(delete(Chunk).where(Chunk.id.in_(stale)))
    s.flush()
    return {"chunks": len(drafts), "created": created, "removed": len(stale)}


def extract_entities(s: Session, doc: Document) -> int:
    s.execute(delete(FacultyRole).where(FacultyRole.document_id == doc.id))
    s.execute(delete(Entity).where(Entity.document_id == doc.id))
    dept_name = s.scalar(select(Department.name).where(Department.id == doc.department_id)) if doc.department_id else None
    n = 0
    seen = set()
    for unit in s.scalars(select(DocumentUnit).where(DocumentUnit.document_id == doc.id, DocumentUnit.char_count > 0)):
        for r in entities.extract_roles(unit.text, dept_name):
            key = (r["label"], r["role"], r["person"])
            if key in seen:
                continue
            seen.add(key)
            chunk_id = s.scalar(select(Chunk.id).where(Chunk.document_id == doc.id, Chunk.unit_number == unit.unit_number,
                                                       Chunk.content.contains(r["person"][-12:])).limit(1))
            s.add(FacultyRole(department_id=department_id(s, r["department"]), department_label=r["label"][:200], person=r["person"][:200],
                              role=r["role"][:60], academic_period=r["period"], evidence=r["evidence"], document_id=doc.id,
                              chunk_id=chunk_id, unit_number=unit.unit_number))
            n += 1
    whole = " ".join(s.scalars(select(DocumentUnit.text).where(DocumentUnit.document_id == doc.id)).all())[:200000]
    ents = [("programme", p) for p in taxonomy.find_programmes(whole)]
    ents += [("academic_year", y) for y in taxonomy.find_academic_years(doc.title + " " + whole[:20000])[:10]]
    if doc.category in ("notices", "rules", "calendar", "exams", "fees"):
        ents.append(({"notices": "notice", "rules": "regulation", "calendar": "schedule", "exams": "examination", "fees": "fee_document"}[doc.category], doc.title))
    for etype, name in ents:
        normalized = taxonomy.norm(name)[:300]
        if (etype, normalized) in seen:
            continue
        seen.add((etype, normalized))
        s.add(Entity(entity_type=etype, name=name[:500], normalized=normalized, department_id=doc.department_id, document_id=doc.id))
    s.flush()
    return n


# ---------------------------------------------------------------- embeddings

def embed_pending(document_id: int | None = None, limit: int = 100000, batch: int = 128) -> dict:
    """Embed child chunks without a valid vector (resumable; never re-embeds valid vectors)."""
    from app.providers.embeddings import get_embedder

    emb = get_embedder()
    done = failed = 0
    while done + failed < limit:
        with session_scope() as s:
            q = select(Chunk.id, Chunk.title, Chunk.heading, Chunk.content).where(Chunk.embedding_status.in_(("pending", "failed")),
                                                                                  Chunk.level == "child")
            if document_id is not None:
                q = q.where(Chunk.document_id == document_id)
            # student-facing material first; large archives (finance, accreditation reports, magazines) last
            priority = text("CASE WHEN chunks.category IN ('fees','rules','exams','calendar','admissions','syllabus','notices','scholarship',"
                            "'faculty','hostel','contact','placements','programs','about') THEN 0 "
                            "WHEN chunks.category IN ('finance','accreditation','research','events') THEN 2 ELSE 1 END")
            rows = s.execute(q.order_by(priority, Chunk.id).limit(batch)).all()
        if not rows:
            break
        texts = [f"{r.title}\n{r.heading}\n{r.content}"[:4000] for r in rows]
        try:
            with _embed_lock:
                vecs = emb.embed_documents(texts)
        except Exception as exc:
            LOG.warning("embedding batch failed: %s", exc)
            with session_scope() as s:
                s.execute(update(Chunk).where(Chunk.id.in_([r.id for r in rows])).values(embedding_status="failed"))
            failed += len(rows)
            if document_id is None:
                break
            continue
        with session_scope() as s:
            for r, v in zip(rows, vecs):
                stmt = text("INSERT INTO embeddings(chunk_id, vector, model, dimensions, status, created_at) "
                            "VALUES (:id, :v, :m, :d, 'valid', now()) ON CONFLICT (chunk_id) DO UPDATE SET vector=EXCLUDED.vector, "
                            "model=EXCLUDED.model, dimensions=EXCLUDED.dimensions, status='valid', created_at=now()")
                s.execute(stmt, {"id": r.id, "v": "[" + ",".join(f"{x:.6f}" for x in v) + "]", "m": emb.name, "d": emb.dim})
            s.execute(update(Chunk).where(Chunk.id.in_([r.id for r in rows])).values(embedding_status="done"))
        done += len(rows)
    return {"embedded": done, "failed": failed}


def invalidate_model_mismatch() -> int:
    """Mark chunks whose vector came from another model/dimension for re-embedding."""
    from app.providers.embeddings import get_embedder

    emb = get_embedder()
    with session_scope() as s:
        ids = s.scalars(select(Embedding.chunk_id).where((Embedding.model != emb.name) | (Embedding.dimensions != emb.dim))).all()
        if ids:
            s.execute(update(Chunk).where(Chunk.id.in_(ids)).values(embedding_status="pending"))
        return len(ids)


# ---------------------------------------------------------------- entry points

def verify_searchable(document_id: int) -> bool:
    """Retrieval check: a distinctive phrase from the document must be found by full-text search. Marks the source verified."""
    with session_scope() as s:
        row = s.execute(text("SELECT c.content FROM chunks c WHERE c.document_id=:d AND c.level='child' AND length(c.content) > 80 "
                             "ORDER BY c.chunk_index LIMIT 1"), {"d": document_id}).first()
        if not row:
            return False
        words = re.findall(r"[A-Za-z]{5,}", row[0])[:6]
        if len(words) < 2:
            return False
        found = s.scalar(text("SELECT count(*) FROM chunks c WHERE c.document_id=:d AND c.tsv @@ plainto_tsquery('english', :q)"),
                         {"d": document_id, "q": " ".join(words)}) or 0
        s.execute(text("UPDATE sources SET indexing_status=:st WHERE id=(SELECT source_id FROM documents WHERE id=:d)"),
                  {"st": "verified" if found else "verify_failed", "d": document_id})
        return bool(found)


def finalize_document(document_id: int, embed: bool = True) -> dict:
    """Rebuild chunks + entities for a document, embed new chunks, update statuses and bump the KB version."""
    with session_scope() as s:
        doc = s.get(Document, document_id)
        if doc is None:
            return {}
        stats = rebuild_chunks(s, doc)
        extract_entities(s, doc)
        source = s.get(Source, doc.source_id)
        n_chunks = s.scalar(select(func.count()).select_from(Chunk).where(Chunk.document_id == doc.id)) or 0
        if doc.processing_status in ("extracted", "partial") and n_chunks:
            doc.processing_status = "indexed" if doc.processing_status == "extracted" else "partial"
        doc.processed_at = now()
        if source:
            source.extraction_status = {"indexed": "ok", "extracted": "ok", "partial": "partial", "awaiting_ocr": "awaiting_ocr",
                                        "empty": "empty"}.get(doc.processing_status, doc.processing_status)
            source.indexing_status = "indexed" if n_chunks else ("awaiting_ocr" if doc.processing_status == "awaiting_ocr" else "no_text")
            source.status = "indexed" if n_chunks else "parsed"
    stats["verified"] = verify_searchable(document_id)
    if embed:
        stats.update(embed_pending(document_id=document_id))
    if stats.get("created") or stats.get("removed"):
        cache.bump_kb_version()
    return stats
