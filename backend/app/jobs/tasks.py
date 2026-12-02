"""Background tasks other than crawling: OCR, embedding repair, reprocessing from stored originals."""
from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import select, text

from app.core.config import settings
from app.db.models import Document, DocumentUnit
from app.db.session import session_scope
from app.ingestion import ocr, parsers, pipeline
from app.ingestion.parsers.pdf import render_page_png
from app.ingestion.types import Block
from app.jobs import queue

LOG = logging.getLogger("pccoe.tasks")


def _ocr_blocks(text_: str) -> list[Block]:
    lines = [l.strip() for l in text_.splitlines() if l.strip()]
    return [Block("text", "\n".join(lines[i:i + 8])) for i in range(0, len(lines), 8)]


def _ocr_unit(data: bytes, fmt: str, unit_number: int) -> tuple[str, float | None]:
    png = render_page_png(data, unit_number, dpi=150) if fmt == "pdf" else data
    return ocr.ocr_image(png)


def ocr_document(doc_id: int) -> dict:
    with session_scope() as s:
        doc = s.get(Document, doc_id)
        if doc is None or not doc.storage_path:
            return {"pages": 0}
        fmt, path = doc.file_format, doc.storage_path
        todo = s.execute(select(DocumentUnit.id, DocumentUnit.unit_number, DocumentUnit.char_count)
                         .where(DocumentUnit.document_id == doc_id, DocumentUnit.status == "needs_ocr")
                         .order_by(DocumentUnit.unit_number)).all()
    try:
        data = pipeline.read_file(path)
    except OSError as exc:
        with session_scope() as s:
            s.get(Document, doc_id).error = f"original file missing for OCR: {exc}"
        return {"pages": 0}
    budget = todo[: settings.ocr_max_pages_per_doc]
    done = 0
    for uid, number, chars in budget:
        error = None
        for attempt in range(2):  # one retry for transient failures; then the page is marked failed (never retried endlessly)
            try:
                txt, conf = _ocr_unit(data, fmt, number)
                status = "extracted" if txt.strip() and (conf or 0) >= ocr.LOW_CONFIDENCE else ("low_confidence" if txt.strip() else "empty")
                error = None
                break
            except Exception as exc:
                txt, conf, status = "", None, "failed"
                error = f"{type(exc).__name__}: {str(exc)[:300]}"
                LOG.warning("OCR failed doc=%s page=%s attempt=%s: %s", doc_id, number, attempt + 1, error)
        with session_scope() as s:
            u = s.get(DocumentUnit, uid)
            u.attempts = (u.attempts or 0) + 1
            u.error = error
            if txt.strip():
                existing = pipeline.blocks_from_json(u.blocks) if chars else []
                u.blocks = pipeline.blocks_to_json(existing + _ocr_blocks(txt))
                u.text = (u.text + "\n\n" + txt).strip() if chars else txt
                u.char_count = len(u.text)
            u.extraction_method = "text+ocr" if chars else "ocr"
            u.ocr_confidence = conf
            u.status = status
        done += 1
    with session_scope() as s:
        doc = s.get(Document, doc_id)
        if len(todo) > len(budget):
            doc.error = f"OCR budget reached: {len(todo) - len(budget)} pages still need OCR (raise OCR_MAX_PAGES_PER_DOC)"
            for uid, _, _ in todo[len(budget):]:
                s.get(DocumentUnit, uid).status = "failed"
        pipeline.refresh_document_stats(s, doc)
    pipeline.finalize_document(doc_id, embed=False)  # vectors come from the embedder thread (avoids lock starvation)
    return {"pages": done}


OCR_PRIORITY_SQL = (
    "SELECT d.id FROM documents d WHERE d.id = ANY(:ids) ORDER BY "
    "CASE WHEN d.category IN ('notices','calendar','exams','rules','fees','admissions','syllabus','scholarship','faculty','hostel') THEN 0 "
    "WHEN d.category IN ('finance','accreditation') OR d.original_url ~* '(balance|audit|magazine|newsletter|brochure)' THEN 2 ELSE 1 END, "
    "d.expected_units, d.id")


def _prioritise(ids: list[int]) -> list[int]:
    """Small, student-relevant scans (timetables, notices, rules, fees) first; large archives last."""
    if not ids:
        return []
    with session_scope() as s:
        return list(s.scalars(text(OCR_PRIORITY_SQL), {"ids": list(ids)}).all())


def run_ocr(job_id: int, params: dict) -> dict:
    if not ocr.available():
        queue.log(job_id, "OCR engine unavailable; scanned pages remain marked 'needs_ocr'", "warning")
        return {"status": "failed", "progress": {"error": "ocr unavailable"}}
    with session_scope() as s:
        doc_ids = s.scalars(text("SELECT DISTINCT d.id FROM documents d JOIN document_units u ON u.document_id=d.id "
                                 "WHERE u.status='needs_ocr'")).all()
    total_pages = 0
    stats = {"documents": len(doc_ids), "done_documents": 0, "pages": 0}
    queue.log(job_id, f"OCR queued for {len(doc_ids)} documents")
    workers = max(1, int(params.get("workers", 2)))
    seen: set[int] = set()

    def next_batch() -> list[int]:
        """Documents still needing OCR (re-checked, so scans added by a concurrent crawl are picked up too)."""
        with session_scope() as s:
            ids = s.scalars(text("SELECT DISTINCT d.id FROM documents d JOIN document_units u ON u.document_id=d.id "
                                 "WHERE u.status='needs_ocr'")).all()
        fresh = _prioritise([i for i in ids if i not in seen])
        stats["documents"] = len(seen) + len(fresh)
        return fresh

    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="ocr") as pool:
        futures = {}
        pending = _prioritise(list(doc_ids))
        while pending or futures:
            while pending and len(futures) < workers:
                d = pending.pop(0)
                seen.add(d)
                futures[pool.submit(ocr_document, d)] = d
            for f in list(futures):
                if f.done():
                    did = futures.pop(f)
                    try:
                        total_pages += f.result().get("pages", 0)
                    except Exception as exc:
                        queue.log(job_id, f"OCR document {did} failed: {exc}", "warning")
                    stats["done_documents"] += 1
                    stats["pages"] = total_pages
                    state = queue.heartbeat(job_id, stats)
                    if state in ("pausing", "cancelling"):
                        for g in futures:
                            g.result()
                        return {"status": "paused" if state == "pausing" else "cancelled", "progress": stats}
            if not pending and len(futures) < workers:
                pending = next_batch()
            time.sleep(0.5)
    queue.log(job_id, f"OCR finished: {stats}")
    return {"status": "succeeded", "progress": stats}


def run_embed(job_id: int, params: dict) -> dict:
    mismatched = pipeline.invalidate_model_mismatch()
    with session_scope() as s:
        # chunks marked done without a vector (e.g. interrupted run) are repaired
        repaired = s.execute(text("UPDATE chunks c SET embedding_status='pending' WHERE embedding_status='done' AND level='child' "
                                  "AND NOT EXISTS (SELECT 1 FROM embeddings e WHERE e.chunk_id=c.id)")).rowcount
    queue.log(job_id, f"re-embedding {mismatched} model-mismatched and {repaired} missing vectors")
    total = {"embedded": 0, "failed": 0}
    while True:
        r = pipeline.embed_pending(limit=2048)
        total["embedded"] += r["embedded"]
        total["failed"] += r["failed"]
        if queue.heartbeat(job_id, total) in ("pausing", "cancelling") or r["embedded"] == 0:
            break
    return {"status": "succeeded", "progress": total}


def run_reprocess(job_id: int, params: dict) -> dict:
    """Re-parse stored originals (no network) and rebuild chunks; used after parser or boilerplate improvements."""
    scope = params.get("format")
    with session_scope() as s:
        q = select(Document.id, Document.file_format, Document.storage_path, Document.rendered_path, Document.original_url)
        if scope:
            q = q.where(Document.file_format == scope)
        docs = s.execute(q.order_by(Document.id)).all()
    stats = {"documents": len(docs), "done": 0, "failed": 0}
    for d in docs:
        try:
            if params.get("reparse", True) and d.storage_path:
                raw = pipeline.read_file(d.rendered_path or d.storage_path)
                fmt = "html" if d.rendered_path else d.file_format
                parsed = parsers.parse(fmt, raw, d.original_url)
                with session_scope() as s:
                    doc = s.get(Document, d.id)
                    src = doc.source
                    original = pipeline.read_file(d.storage_path)
                    pipeline.upsert_document(s, src, parsed, data=original, fmt=d.file_format, storage_path=d.storage_path,
                                             rendered_path=d.rendered_path)
            pipeline.finalize_document(d.id)
            stats["done"] += 1
        except Exception as exc:
            stats["failed"] += 1
            queue.log(job_id, f"reprocess failed for document {d.id}: {exc}", "warning")
        if stats["done"] % 25 == 0 and queue.heartbeat(job_id, stats) in ("pausing", "cancelling"):
            return {"status": "paused", "progress": stats}
    return {"status": "succeeded", "progress": stats}
