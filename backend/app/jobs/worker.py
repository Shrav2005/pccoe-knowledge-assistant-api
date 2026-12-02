"""Worker process: runs crawl/ingestion jobs (lane 'crawl') and OCR/embedding/evaluation jobs (lane 'background').

Start with:  python -m app.jobs.worker
"""
from __future__ import annotations

import datetime as dt
import logging
import signal
import threading
import time
import traceback

from sqlalchemy import text

from app.core.config import settings
from app.core.logging import setup_logging
from app.db.session import session_scope
from app.jobs import queue

LOG = logging.getLogger("pccoe.worker")
STOP = threading.Event()


def dispatch(job) -> dict:
    from app.crawler import engine
    from app.jobs import tasks

    params = dict(job.params or {})
    params["_started"] = job.started_at
    if job.job_type == "crawl":
        return engine.run_crawl(job.id, params)
    if job.job_type == "retry_failed":
        return engine.retry_failed(job.id, params)
    if job.job_type == "reprocess":
        return tasks.run_reprocess(job.id, params)
    if job.job_type == "ocr":
        return tasks.run_ocr(job.id, params)
    if job.job_type == "embed":
        return tasks.run_embed(job.id, params)
    if job.job_type == "evaluate":
        from app.evaluation.runner import run_evaluation_job

        return run_evaluation_job(job.id, params)
    raise ValueError(f"unknown job type {job.job_type}")


def after(job, result: dict) -> None:
    """Follow-up jobs after a successful crawl: retry transient failures, then re-index HTML with the site-wide
    boilerplate learned during the crawl; OCR runs in the background lane. (Embedding is done by the embedder thread.)"""
    if result.get("status") != "succeeded" or job.job_type not in ("crawl", "retry_failed", "reprocess"):
        return
    with session_scope() as s:
        needs_ocr = s.scalar(text("SELECT count(*) FROM document_units WHERE status='needs_ocr'")) or 0
        failed = s.scalar(text("SELECT count(*) FROM sources WHERE status='failed' AND coalesce(failure_reason,'') NOT LIKE 'HTTP 4%'")) or 0
    if needs_ocr and settings.ocr_enabled:
        queue.enqueue("ocr", {"workers": 2}, trigger="auto")
    if job.job_type == "crawl":
        if failed:
            queue.enqueue("retry_failed", {}, trigger="auto")
        else:
            queue.enqueue("reprocess", {"format": "html"}, trigger="auto")
    elif job.job_type == "retry_failed":
        queue.enqueue("reprocess", {"format": "html"}, trigger="auto")


def embed_loop() -> None:
    """Dedicated embedder: continuously turns new chunks into vectors, independent of whichever jobs are running."""
    from app.cache.redis_cache import cache
    from app.ingestion.pipeline import embed_pending

    # New vectors only add a search path to text that is already keyword-searchable, so cached answers are refreshed at
    # most every 15 minutes (and once when the backlog drains) instead of after every batch, which would keep the answer
    # cache permanently empty during a large backlog. New or changed documents still invalidate immediately (pipeline).
    unflushed, last_bump = 0, time.monotonic()
    while not STOP.is_set():
        try:
            r = embed_pending(limit=512, batch=64)
            if r["embedded"]:
                unflushed += r["embedded"]
                LOG.info("embedded %d chunks", r["embedded"])
                if time.monotonic() - last_bump >= 900:
                    cache.bump_kb_version()
                    unflushed, last_bump = 0, time.monotonic()
                continue
            if unflushed:
                cache.bump_kb_version()
                unflushed, last_bump = 0, time.monotonic()
        except Exception:
            LOG.exception("embedding loop error")
        STOP.wait(5)


def lane_loop(lane: str) -> None:
    while not STOP.is_set():
        job = None
        try:
            job = queue.claim(lane)
            if job is None:
                STOP.wait(3)
                continue
            LOG.info("starting job %s (%s)", job.id, job.job_type)
            beat = threading.Event()

            def keepalive(jid=job.id):
                while not beat.wait(30):
                    queue.heartbeat(jid)

            threading.Thread(target=keepalive, daemon=True).start()
            try:
                result = dispatch(job)
            finally:
                beat.set()
            status = result.get("status", "succeeded")
            queue.finish(job.id, status, progress=result.get("progress"))
            after(job, result)
            LOG.info("job %s finished: %s", job.id, status)
        except Exception as exc:
            LOG.exception("job crashed")
            if job is not None:
                queue.log(job.id, "job crashed: " + "".join(traceback.format_exception_only(type(exc), exc))[:1500], "error")
                queue.finish(job.id, "failed", error=f"{type(exc).__name__}: {exc}"[:1000])
            STOP.wait(5)


def scheduler_loop() -> None:
    """Every 5 minutes: queue OCR whenever scanned pages are waiting (no manual trigger or restart needed), refresh the
    corpus vocabulary used for spelling correction, and queue the periodic incremental sync (never on startup)."""
    last_lexicon = 0.0
    while not STOP.wait(300):
        try:
            with session_scope() as s:
                waiting = s.scalar(text("SELECT count(*) FROM document_units WHERE status='needs_ocr'")) or 0
            if waiting and settings.ocr_enabled:
                jid, created = queue.enqueue("ocr", {"workers": 1}, trigger="scheduled")
                if created:
                    LOG.info("%d scanned pages waiting: OCR job %s queued", waiting, jid)
            if time.time() - last_lexicon > 3600:
                from app.retrieval.lexicon import refresh_lexicon

                n = refresh_lexicon()
                last_lexicon = time.time()
                LOG.info("corpus lexicon refreshed (%d words)", n)
            if settings.crawl_interval_hours > 0:
                with session_scope() as s:
                    last = s.scalar(text("SELECT max(finished_at) FROM jobs WHERE job_type='crawl' AND status='succeeded'"))
                if last and dt.datetime.now(dt.timezone.utc) - last > dt.timedelta(hours=settings.crawl_interval_hours):
                    jid, created = queue.enqueue("crawl", {"resync": True}, trigger="scheduled")
                    if created:
                        LOG.info("scheduled incremental sync queued as job %s", jid)
        except Exception:
            LOG.exception("scheduler error")


def main() -> None:
    setup_logging()
    import faulthandler

    if hasattr(signal, "SIGUSR1"):  # `docker kill -s USR1 <worker>` dumps every thread's stack to the log (diagnostics)
        faulthandler.register(signal.SIGUSR1, all_threads=True)
    from app.ingestion.pipeline import seed_reference_data

    seed_reference_data()
    n = queue.recover_stale(minutes=0)
    with session_scope() as s:
        s.execute(text("UPDATE sources SET status='pending' WHERE status='fetching'"))
    LOG.info("worker started (recovered %d interrupted jobs)", n)
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, lambda *_: STOP.set())
        except ValueError:
            pass
    threads = [threading.Thread(target=lane_loop, args=("crawl",), name="lane-crawl", daemon=True),
               threading.Thread(target=lane_loop, args=("background",), name="lane-background", daemon=True),
               threading.Thread(target=scheduler_loop, name="scheduler", daemon=True),
               threading.Thread(target=embed_loop, name="embedder", daemon=True)]
    for t in threads:
        t.start()
    while not STOP.wait(1):
        pass
    LOG.info("worker stopping; in-flight jobs will resume on next start")
    from app.crawler.browser import renderer

    renderer.close()


if __name__ == "__main__":
    main()
