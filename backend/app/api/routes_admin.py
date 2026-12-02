"""Admin dashboard API: statistics, inventory inspection, job controls, logs, evaluation, uploads. All routes require admin."""
from __future__ import annotations

import hashlib
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.cache.redis_cache import cache
from app.core import security as sec
from app.core.config import settings
from app.db.models import Job, JobLog, Source
from app.db.session import get_db
from app.jobs import queue

router = APIRouter(prefix="/api/admin", dependencies=[Depends(sec.require_admin)])


def _q(db: Session, sql: str, **params):
    return db.execute(text(sql), params)


@router.get("/overview")
def overview(db: Session = Depends(get_db)):
    src = dict(_q(db, "SELECT status, count(*) FROM sources GROUP BY status").all())
    docs_by_fmt = dict(_q(db, "SELECT file_format, count(*) FROM documents GROUP BY file_format").all())
    docs_by_status = dict(_q(db, "SELECT processing_status, count(*) FROM documents GROUP BY processing_status").all())
    units = _q(db, "SELECT count(*) total, count(*) FILTER (WHERE status IN ('extracted','low_confidence')) extracted, "
                   "count(*) FILTER (WHERE status='needs_ocr') needs_ocr, count(*) FILTER (WHERE status='failed') failed, "
                   "count(*) FILTER (WHERE status='empty') empty, count(*) FILTER (WHERE extraction_method LIKE '%ocr%') ocr, "
                   "count(*) FILTER (WHERE status='low_confidence') low_confidence FROM document_units").mappings().one()
    missing = _q(db, "SELECT coalesce(sum(jsonb_array_length(missing_units)),0) FROM documents").scalar()
    chunks = _q(db, "SELECT count(*) FILTER (WHERE level='child') eligible, count(*) FILTER (WHERE level='parent') parents, "
                    "count(*) FILTER (WHERE level='child' AND embedding_status='done') embedded, "
                    "count(*) FILTER (WHERE level='child' AND embedding_status='pending') pending, "
                    "count(*) FILTER (WHERE level='child' AND embedding_status='failed') failed, "
                    "count(*) FILTER (WHERE tsv IS NOT NULL) fts FROM chunks").mappings().one()
    vectors = _q(db, "SELECT count(*) total, count(*) FILTER (WHERE model <> :m OR dimensions <> :d) mismatched FROM embeddings",
                 m=_embed_name(), d=settings.embedding_dim).mappings().one()
    q = _q(db, "SELECT count(*) total, count(*) FILTER (WHERE created_at > now() - interval '24 hours') last_24h, "
               "coalesce(avg(total_ms),0)::int avg_ms, coalesce(percentile_cont(0.5) WITHIN GROUP (ORDER BY total_ms),0)::int p50_ms, "
               "coalesce(percentile_cont(0.95) WITHIN GROUP (ORDER BY total_ms),0)::int p95_ms, "
               "count(*) FILTER (WHERE route='abstain') abstained, count(*) FILTER (WHERE cache_hit) cache_hits, "
               "coalesce(sum(citation_failures),0) citation_failures, count(*) FILTER (WHERE grounded) grounded FROM query_logs "
               "WHERE route <> 'small-talk'").mappings().one()
    routes = dict(_q(db, "SELECT route, count(*) FROM query_logs GROUP BY route").all())
    stage = _q(db, "SELECT round(avg((timings->>'retrieval_total_ms')::float)) retrieval, round(avg((timings->>'vector_ms')::float)) vector, "
                   "round(avg((timings->>'fts_ms')::float)) fts, round(avg((timings->>'rerank_ms')::float)) rerank, "
                   "round(avg((timings->>'generation_ms')::float)) generation, round(avg((timings->>'planner_ms')::float)) planner "
                   "FROM query_logs WHERE created_at > now() - interval '7 days'").mappings().one()
    dyn = _q(db, "SELECT count(*) FILTER (WHERE is_dynamic) dynamic, count(*) FILTER (WHERE is_dynamic AND dynamic_verified IS NOT TRUE) unverified FROM sources").mappings().one()
    last_eval = _q(db, "SELECT id, started_at, summary FROM evaluation_runs WHERE finished_at IS NOT NULL ORDER BY id DESC LIMIT 1").mappings().first()
    total_q = q["total"] or 0
    return {
        "discovery": {"total": sum(src.values()), "by_status": src, **dyn},
        "documents": {"by_format": docs_by_fmt, "by_status": docs_by_status, "download_failures": src.get("failed", 0)},
        "extraction": {**units, "missing_pages": missing},
        "indexing": {**chunks, "vectors": vectors["total"], "vector_model_mismatch": vectors["mismatched"], "embedding_model": _embed_name()},
        "retrieval": {**q, "no_answer_rate": round(q["abstained"] / total_q, 3) if total_q else 0,
                      "cache_hit_rate": round(q["cache_hits"] / total_q, 3) if total_q else 0, "routes": routes, "avg_stage_ms": stage},
        "cache": cache.stats(),
        "evaluation": dict(last_eval) if last_eval else None,
        "kb_version": cache.kb_version(),
    }


def _embed_name() -> str:
    return settings.embedding_model if settings.embedding_provider == "local" else f"gemini/{settings.gemini_embedding_model}"


@router.get("/coverage")
def coverage(db: Session = Depends(get_db)):
    by_host = [dict(r) for r in _q(db, "SELECT domain, count(*) total, count(*) FILTER (WHERE status='indexed') indexed, "
                                       "count(*) FILTER (WHERE status IN ('pending','discovered','fetching')) pending, "
                                       "count(*) FILTER (WHERE status='failed') failed, count(*) FILTER (WHERE status='excluded') excluded "
                                       "FROM sources GROUP BY domain ORDER BY total DESC").mappings()]
    by_category = [dict(r) for r in _q(db, "SELECT d.category, count(*) documents, count(*) FILTER (WHERE d.file_format='pdf') pdfs, "
                                           "sum((SELECT count(*) FROM chunks c WHERE c.document_id=d.id AND c.level='child')) chunks "
                                           "FROM documents d GROUP BY d.category ORDER BY documents DESC").mappings()]
    exclusions = [dict(r) for r in _q(db, "SELECT coalesce(exclusion_reason, crawl_status) reason, count(*) n FROM sources WHERE status='excluded' "
                                          "GROUP BY 1 ORDER BY n DESC LIMIT 20").mappings()]
    failures = [dict(r) for r in _q(db, "SELECT left(failure_reason, 60) reason, count(*) n FROM sources WHERE status='failed' "
                                        "GROUP BY 1 ORDER BY n DESC LIMIT 20").mappings()]
    by_dept = [dict(r) for r in _q(db, "SELECT dep.name, count(d.id) documents FROM departments dep LEFT JOIN documents d ON d.department_id=dep.id "
                                       "GROUP BY dep.name ORDER BY documents DESC").mappings()]
    return {"by_host": by_host, "by_category": by_category, "exclusions": exclusions, "failures": failures, "by_department": by_dept}


@router.get("/sources")
def sources(status: str = "", domain: str = "", fmt: str = "", q: str = "", limit: int = 50, offset: int = 0, db: Session = Depends(get_db)):
    limit = max(1, min(limit, 200))
    where, params = ["1=1"], {"limit": limit, "offset": offset}
    if status:
        where.append("s.status = :status")
        params["status"] = status
    if domain:
        where.append("s.domain = :domain")
        params["domain"] = domain
    if fmt:
        where.append("d.file_format = :fmt")
        params["fmt"] = fmt
    if q:
        where.append("(s.url ILIKE :q OR s.title ILIKE :q)")
        params["q"] = f"%{q}%"
    w = " AND ".join(where)
    total = _q(db, f"SELECT count(*) FROM sources s LEFT JOIN documents d ON d.source_id=s.id WHERE {w}", **params).scalar()
    rows = _q(db, f"SELECT s.id, s.url, s.title, s.domain, s.status, s.category, s.depth, s.http_status, s.crawl_status, s.extraction_status, "
                  f"s.indexing_status, s.failure_reason, s.exclusion_reason, s.last_fetched_at, s.is_dynamic, d.id AS document_id, d.file_format, "
                  f"d.expected_units, d.extracted_units, d.ocr_status, d.processing_status, "
                  f"(SELECT count(*) FROM chunks c WHERE c.document_id=d.id AND c.level='child') AS chunks "
                  f"FROM sources s LEFT JOIN documents d ON d.source_id=s.id WHERE {w} ORDER BY s.last_fetched_at DESC NULLS LAST, s.id "
                  f"LIMIT :limit OFFSET :offset", **params).mappings().all()
    return {"total": total, "items": [dict(r) for r in rows]}


@router.get("/sources/{source_id}")
def source_detail(source_id: int, db: Session = Depends(get_db)):
    src = _q(db, "SELECT * FROM sources WHERE id=:i", i=source_id).mappings().first()
    if not src:
        raise HTTPException(404, "Source not found")
    doc = _q(db, "SELECT id, title, file_format, checksum, file_size, academic_year, category, extraction_method, extraction_quality, "
                 "ocr_status, processing_status, expected_units, extracted_units, missing_units, failed_units, ocr_units, error, version, "
                 "processed_at FROM documents WHERE source_id=:i", i=source_id).mappings().first()
    units, chunks = [], []
    if doc:
        units = [dict(r) for r in _q(db, "SELECT unit_type, unit_number, label, char_count, extraction_method, ocr_confidence, status, "
                                         "left(text, 300) AS preview FROM document_units WHERE document_id=:d ORDER BY unit_number LIMIT 500", d=doc["id"]).mappings()]
        chunks = [dict(r) for r in _q(db, "SELECT id, chunk_index, level, unit_number, heading, section_ref, token_count, embedding_status, "
                                          "departments, academic_years, semesters, left(content, 400) AS content FROM chunks WHERE document_id=:d "
                                          "ORDER BY chunk_index LIMIT 200", d=doc["id"]).mappings()]
    return {"source": dict(src), "document": dict(doc) if doc else None, "units": units, "chunks": chunks}


# ---------------------------------------------------------------- jobs

class JobIn(BaseModel):
    job_type: str = Field(pattern="^(crawl|retry_failed|reprocess|ocr|embed|evaluate)$")
    params: dict = Field(default_factory=dict)


@router.get("/jobs")
def jobs(db: Session = Depends(get_db)):
    rows = _q(db, "SELECT id, job_type, status, trigger, params, progress, error, created_at, started_at, finished_at, heartbeat_at "
                  "FROM jobs ORDER BY id DESC LIMIT 50").mappings().all()
    return [dict(r) for r in rows]


@router.post("/jobs")
def create_job(data: JobIn):
    params = {k: v for k, v in data.params.items() if k in ("max_pages", "resync", "format", "reparse", "workers", "cases")}
    job_id, created = queue.enqueue(data.job_type, params, trigger="admin")
    if not created:
        raise HTTPException(409, f"A {data.job_type} job is already queued or running (job {job_id}).")
    return {"job_id": job_id}


@router.post("/jobs/{job_id}/{action}")
def control_job(job_id: int, action: str):
    if action not in ("pause", "resume", "cancel"):
        raise HTTPException(400, "action must be pause, resume or cancel")
    state = queue.request(job_id, action)
    if state == "missing":
        raise HTTPException(404, "Job not found")
    return {"status": state}


@router.get("/jobs/{job_id}/logs")
def job_logs(job_id: int, db: Session = Depends(get_db)):
    rows = _q(db, "SELECT ts, level, message FROM job_logs WHERE job_id=:j ORDER BY id DESC LIMIT 300", j=job_id).mappings().all()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------- evaluation & queries

@router.get("/evaluations")
def evaluations(db: Session = Depends(get_db)):
    runs = [dict(r) for r in _q(db, "SELECT id, started_at, finished_at, summary FROM evaluation_runs ORDER BY id DESC LIMIT 10").mappings()]
    latest = []
    if runs:
        latest = [dict(r) for r in _q(db, "SELECT case_id, query, route, passed, checks, latency_ms, citations, left(answer, 600) AS answer "
                                          "FROM evaluation_results WHERE run_id=:r ORDER BY id", r=runs[0]["id"]).mappings()]
    return {"runs": runs, "latest_results": latest}


@router.get("/queries")
def recent_queries(db: Session = Depends(get_db)):
    rows = _q(db, "SELECT id, question, route, grounded, cache_hit, citation_count, citation_failures, total_ms, created_at, "
                  "trace->>'evidence_status' AS evidence_status FROM query_logs ORDER BY id DESC LIMIT 100").mappings().all()
    return [dict(r) for r in rows]


@router.get("/queries/{query_id}")
def query_trace(query_id: int, db: Session = Depends(get_db)):
    """Full per-question diagnostics: interpretation, generated queries, retrieval per sub-question, LLM attempts, validation."""
    row = _q(db, "SELECT id, question, route, total_ms, timings, trace, created_at FROM query_logs WHERE id=:i", i=query_id).mappings().first()
    if not row:
        raise HTTPException(404, "Query not found")
    return dict(row)


STAGE_SQL = """
CASE
  WHEN d.id IS NULL THEN 'not_downloaded'
  WHEN EXISTS (SELECT 1 FROM document_units u WHERE u.document_id=d.id AND u.status='needs_ocr') THEN
       CASE WHEN EXISTS (SELECT 1 FROM jobs j WHERE j.job_type='ocr' AND j.status='running') THEN 'ocr_processing' ELSE 'ocr_queued' END
  WHEN d.processing_status IN ('empty') THEN 'no_text'
  WHEN EXISTS (SELECT 1 FROM document_units u WHERE u.document_id=d.id AND u.status='failed') AND d.processing_status <> 'indexed' THEN 'extraction_failed'
  WHEN NOT EXISTS (SELECT 1 FROM chunks c WHERE c.document_id=d.id) THEN 'chunking_pending'
  WHEN EXISTS (SELECT 1 FROM chunks c WHERE c.document_id=d.id AND c.level='child' AND c.embedding_status<>'done') THEN 'indexing_pending'
  WHEN EXISTS (SELECT 1 FROM document_units u WHERE u.document_id=d.id AND u.status='low_confidence') THEN 'review_required'
  WHEN s.indexing_status = 'verified' THEN 'verified'
  ELSE 'indexed'
END"""


@router.get("/pipeline")
def pipeline_status(stage: str = "", fmt: str = "", limit: int = 50, db: Session = Depends(get_db)):
    """Document-processing pipeline: how many documents are at each stage, and which ones (with reasons)."""
    base = f"SELECT d.id AS document_id, s.id AS source_id, s.url, d.file_format, d.title, {STAGE_SQL} AS stage, d.expected_units, "            f"d.extracted_units, d.ocr_status, d.error, s.failure_reason, greatest(d.processed_at, s.last_fetched_at) AS updated_at "            f"FROM sources s LEFT JOIN documents d ON d.source_id = s.id WHERE s.status NOT IN ('excluded','pending','discovered','fetching')"
    counts = dict(_q(db, f"SELECT stage, count(*) FROM ({base}) t GROUP BY stage").all())
    where, params = ["1=1"], {"limit": max(1, min(limit, 200))}
    if stage:
        where.append("stage = :stage")
        params["stage"] = stage
    if fmt:
        where.append("file_format = :fmt")
        params["fmt"] = fmt
    docs = [dict(r) for r in _q(db, f"SELECT * FROM ({base}) t WHERE {' AND '.join(where)} ORDER BY updated_at DESC NULLS LAST LIMIT :limit",
                                **params).mappings()]
    ocr = _q(db, "SELECT count(*) FILTER (WHERE status='needs_ocr') queued, count(*) FILTER (WHERE extraction_method LIKE '%ocr%') done, "
                 "count(*) FILTER (WHERE status='failed' AND extraction_method LIKE '%ocr%') failed, "
                 "count(*) FILTER (WHERE status='low_confidence') low_confidence FROM document_units").mappings().one()
    last_ocr = _q(db, "SELECT id, status, started_at, finished_at, heartbeat_at, progress FROM jobs WHERE job_type='ocr' ORDER BY id DESC LIMIT 1").mappings().first()
    last_worker = _q(db, "SELECT max(heartbeat_at) FROM jobs").scalar()
    failures = [dict(r) for r in _q(db, "SELECT u.document_id, u.unit_number, left(u.error, 200) AS error, u.attempts FROM document_units u "
                                        "WHERE u.status='failed' AND u.error IS NOT NULL ORDER BY u.id DESC LIMIT 20").mappings()]
    pdfs = _q(db, "SELECT count(*) total, count(*) FILTER (WHERE EXISTS (SELECT 1 FROM document_units u WHERE u.document_id=d.id "
                  "AND u.extraction_method LIKE '%ocr%' OR u.document_id=d.id AND u.status='needs_ocr')) scanned FROM documents d "
                  "WHERE d.file_format='pdf'").mappings().one()
    return {"stages": counts, "ocr_pages": dict(ocr), "pdfs": dict(pdfs), "last_ocr_job": dict(last_ocr) if last_ocr else None,
            "last_worker_heartbeat": last_worker, "recent_failures": failures, "documents": docs}


# ---------------------------------------------------------------- upload

ALLOWED_UPLOADS = {".pdf", ".docx", ".doc", ".pptx", ".ppt", ".xlsx", ".xls", ".csv", ".txt", ".md", ".rtf", ".html", ".htm", ".png", ".jpg", ".jpeg"}


@router.post("/upload")
async def upload(file: UploadFile = File(...), db: Session = Depends(get_db)):
    from app.ingestion import parsers, pipeline

    name = Path(file.filename or "upload").name
    ext = Path(name).suffix.lower()
    if ext not in ALLOWED_UPLOADS:
        raise HTTPException(415, f"Unsupported file type {ext}")
    data = await file.read(settings.max_download_mb * 1024 * 1024 + 1)
    if len(data) > settings.max_download_mb * 1024 * 1024:
        raise HTTPException(413, "File too large")
    fmt = parsers.detect_format(name, file.content_type or "", data) or ext.lstrip(".")
    url = f"upload://{hashlib.sha256(data).hexdigest()[:16]}/{name}"

    def work():
        from app.db.session import session_scope

        parsed = parsers.parse(fmt, data, url)
        with session_scope() as s:
            src = s.query(Source).filter_by(url=url).one_or_none()
            if src is None:
                src = Source(url=url, domain="upload", status="parsed", discovered_via="upload", title=name)
                s.add(src)
                s.flush()
            doc = pipeline.upsert_document(s, src, parsed, data=data, fmt=fmt, storage_path=pipeline.store_file(src, data, ext.lstrip(".")),
                                           rendered_path=None)
            doc_id = doc.id
        return pipeline.finalize_document(doc_id)

    try:
        stats = await run_in_threadpool(work)
    except Exception as exc:
        raise HTTPException(422, f"Could not process the file: {exc}") from exc
    return {"url": url, **stats}
