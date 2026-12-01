"""Resumable crawl: persistent source inventory as the queue, bounded concurrency, incremental sync, full status tracking."""
from __future__ import annotations

import datetime as dt
import hashlib
import logging
import re
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from urllib.parse import urlparse

from sqlalchemy import func, select, text, update
from sqlalchemy.exc import OperationalError

from app.core.config import settings
from app.crawler import links as linkmod
from app.crawler import urls
from app.crawler.browser import renderer
from app.crawler.fetcher import FetchError, Fetcher
from app.db.models import Document, Source
from app.db.session import session_scope
from app.ingestion import parsers, pipeline
from app.ingestion.parsers.html import html_to_blocks, text_length
from app.jobs import queue

LOG = logging.getLogger("pccoe.crawler")
SPA_MARKERS = re.compile(rb'id="(root|app|__next)"|ng-app|data-reactroot|__NEXT_DATA__|vue', re.I)


def now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


class CrawlStats:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.c = {"processed": 0, "new": 0, "changed": 0, "unchanged": 0, "not_modified": 0, "failed": 0, "retry": 0,
                  "excluded": 0, "robots": 0, "duplicates": 0, "discovered": 0, "rendered": 0, "sitemaps": 0}
        self.current: list[str] = []

    def inc(self, key: str, n: int = 1) -> None:
        with self.lock:
            self.c[key] = self.c.get(key, 0) + n


# ---------------------------------------------------------------- queue operations

def enqueue_urls(items: list[tuple[str, int, str | None, str]]) -> int:
    """items: (url, depth, discovered_from, via). Out-of-scope or excluded URLs are recorded as excluded with a reason."""
    if not items:
        return 0
    # one row per URL, inserted in a fixed (sorted) order so concurrent crawler threads always lock rows in the same order
    best: dict[str, tuple[str, int, str | None, str]] = {}
    for it in items:
        if it[0] not in best or it[1] < best[it[0]][1]:
            best[it[0]] = it
    ordered = [best[u] for u in sorted(best)]
    for attempt in range(4):
        try:
            return _enqueue_sorted(ordered)
        except OperationalError as exc:
            if "deadlock" not in str(exc).lower() or attempt == 3:
                raise
            time.sleep(0.2 * (attempt + 1))
    return 0


def _enqueue_sorted(items: list[tuple[str, int, str | None, str]]) -> int:
    added = 0
    with session_scope() as s:
        for url, depth, parent, via in items:
            reason = urls.exclusion_reason(url)
            if reason == "outside allowed domains":
                continue  # off-site links are not part of the inventory
            status = "excluded" if reason else ("pending" if depth <= settings.crawl_max_depth else "discovered")
            res = s.execute(text(
                "INSERT INTO sources(url, domain, depth, priority, status, discovered_from, discovered_via, exclusion_reason, discovered_at, "
                "crawl_status, extraction_status, indexing_status, attempts, is_dynamic, title, category) "
                "VALUES (:url, :domain, :depth, :prio, :status, :parent, :via, :reason, now(), 'pending', 'pending', 'pending', 0, false, '', 'general') "
                "ON CONFLICT (url) DO UPDATE SET depth = LEAST(sources.depth, EXCLUDED.depth), "
                "status = CASE WHEN sources.status = 'discovered' AND EXCLUDED.status = 'pending' THEN 'pending' ELSE sources.status END "
                # only touch an existing row when something changes (most links point at already-known pages)
                "WHERE sources.depth > EXCLUDED.depth OR (sources.status = 'discovered' AND EXCLUDED.status = 'pending') "
                "RETURNING (xmax = 0) AS inserted"),
                {"url": url, "domain": (urlparse(url).hostname or "").lower(), "depth": depth, "prio": urls.priority(url, depth),
                 "status": status, "parent": parent, "via": via, "reason": reason})
            if res.scalar():
                added += 1
    return added


def seed(resync: bool, job_started: dt.datetime) -> int:
    items = []
    for u in [settings.start_url, *settings.seed_urls]:
        n = urls.normalize(u)
        if n:
            items.append((n, 0, None, "seed"))
    added = enqueue_urls(items)
    with session_scope() as s:
        # seeds are always revisited; on a sync every indexed/failed-transient source is revisited (conditional GET)
        s.execute(update(Source).where(Source.url.in_([i[0] for i in items])).values(status="pending", next_attempt_at=None))
        if resync:
            s.execute(text("UPDATE sources SET status='pending', attempts=0 WHERE status IN ('indexed','parsed','fetched') "
                           "AND (last_fetched_at IS NULL OR last_fetched_at < :t)"), {"t": job_started})
    return added


def claim_batch(n: int) -> list[tuple[int, str, int, str | None, str | None, str | None]]:
    with session_scope() as s:
        rows = s.execute(text(
            "UPDATE sources SET status='fetching' WHERE id IN ("
            " SELECT id FROM sources WHERE status='pending' AND (next_attempt_at IS NULL OR next_attempt_at <= now())"
            " ORDER BY priority, id LIMIT :n FOR UPDATE SKIP LOCKED) "
            "RETURNING id, url, depth, etag, last_modified, content_hash"), {"n": n}).all()
    return [tuple(r) for r in rows]


def mark(source_id: int, **values) -> None:
    with session_scope() as s:
        s.execute(update(Source).where(Source.id == source_id).values(**values))


# ---------------------------------------------------------------- per-URL processing

def process(fetcher: Fetcher, stats: CrawlStats, sid: int, url: str, depth: int, etag: str | None, last_mod: str | None) -> None:
    try:
        with session_scope() as s:
            has_doc = s.scalar(select(Document.id).where(Document.source_id == sid)) is not None
        res = fetcher.fetch(url, etag=etag if has_doc else None, last_modified=last_mod if has_doc else None)
    except FetchError as exc:
        reason = str(exc)
        if "robots" in reason:
            stats.inc("robots")
            mark(sid, status="excluded", crawl_status="robots_blocked", exclusion_reason="disallowed by robots.txt", last_fetched_at=now())
        elif exc.permanent:
            stats.inc("failed")
            mark(sid, status="failed", crawl_status="failed", failure_reason=reason, http_status=exc.status, last_fetched_at=now())
        else:
            with session_scope() as s:
                src = s.get(Source, sid)
                src.attempts = (src.attempts or 0) + 1
                src.failure_reason = reason
                src.last_fetched_at = now()
                if src.attempts >= settings.crawl_max_retries:
                    src.status, src.crawl_status = "failed", "failed"
                    stats.inc("failed")
                else:
                    src.status = "pending"
                    src.next_attempt_at = now() + dt.timedelta(minutes=2 ** src.attempts)
                    stats.inc("retry")
        return
    stats.inc("processed")
    if res.not_modified:
        stats.inc("not_modified")
        mark(sid, status="indexed", crawl_status="not_modified", last_fetched_at=now(), http_status=304, failure_reason=None)
        return

    # sitemaps feed the queue and are not documents
    if linkmod.looks_like_sitemap(res.url, res.content_type, res.body):
        pages, nested = linkmod.parse_sitemap(res.body)
        stats.inc("sitemaps")
        items = [(n, 1, url, "sitemap") for n in (urls.normalize(p) for p in pages + nested) if n]
        stats.inc("discovered", enqueue_urls(items))
        mark(sid, status="indexed", crawl_status="sitemap", extraction_status="n/a", indexing_status="n/a", last_fetched_at=now(),
             http_status=res.status, content_type=res.content_type[:160], title="sitemap", category="sitemap")
        return

    fmt = parsers.detect_format(res.url, res.content_type, res.body)
    checksum = hashlib.sha256(res.body).hexdigest()
    base_values = dict(last_fetched_at=now(), http_status=res.status, content_type=res.content_type[:160], etag=res.etag,
                       last_modified=res.last_modified, crawl_status="fetched", failure_reason=None)
    if fmt is None:
        stats.inc("excluded")
        mark(sid, status="excluded", exclusion_reason=f"unsupported content type ({res.content_type[:60] or 'unknown'})", **base_values)
        return

    with session_scope() as s:
        src = s.get(Source, sid)
        if res.url != url and src.canonical_url is None:
            src.canonical_url = res.url
        # identical content already indexed under another URL (http/https, index.php, mirrors)
        dup = s.scalar(select(Source.url).join(Document, Document.source_id == Source.id)
                       .where(Document.checksum == checksum, Source.id != sid).limit(1))
        unchanged = src.content_hash == checksum and s.scalar(select(Document.id).where(Document.source_id == sid)) is not None
        src.content_hash = checksum
        for k, v in base_values.items():
            setattr(src, k, v)
        if not unchanged:
            src.last_changed_at = now()
        src_domain = src.domain

    new_links: list[tuple[str, str]] = []
    rendered_html: str | None = None
    if fmt == "html":
        html = res.body.decode("utf-8", errors="replace")
        new_links = linkmod.extract_links(html, res.url)
        canonical = linkmod.canonical_of(html, res.url)
        if canonical and canonical != url:
            mark(sid, canonical_url=canonical)
        if settings.dynamic_render:
            _, blocks = html_to_blocks(html)
            if text_length(blocks) < 500 or SPA_MARKERS.search(res.body[:50000]):
                try:
                    rendered_html = renderer.render(res.url)
                    stats.inc("rendered")
                    seen = {u for u, _ in new_links}
                    new_links += [(u, "dynamic") for u, _ in linkmod.extract_links(rendered_html, res.url) if u not in seen]
                    mark(sid, is_dynamic=True, dynamic_verified=True)
                except Exception as exc:
                    mark(sid, is_dynamic=True, dynamic_verified=False, failure_reason=f"dynamic render failed: {str(exc)[:200]}")
    if new_links:
        items = [(u, depth + 1, url, via) for u, via in new_links]
        stats.inc("discovered", enqueue_urls(items))

    if dup and not unchanged:
        stats.inc("duplicates")
        mark(sid, status="excluded", exclusion_reason=f"duplicate content of {dup}"[:500], extraction_status="duplicate", indexing_status="duplicate")
        return
    if unchanged:
        stats.inc("unchanged")
        mark(sid, status="indexed")
        return

    try:
        if rendered_html:
            parsed = parsers.parse("html", rendered_html.encode(), res.url)
            static = parsers.parse("html", res.body, res.url)
            if len(static.text) > len(parsed.text):  # keep whichever extraction is richer; never concatenate both
                parsed = static
        else:
            parsed = parsers.parse(fmt, res.body, res.url)
    except Exception as exc:
        stats.inc("failed")
        mark(sid, status="failed", extraction_status="failed", failure_reason=f"extraction failed: {type(exc).__name__}: {str(exc)[:240]}")
        return

    with session_scope() as s:
        src = s.get(Source, sid)
        ext = {"jpeg": "jpg"}.get(fmt, fmt)
        storage = pipeline.store_file(src, res.body, ext)
        rendered_path = pipeline.store_file(src, rendered_html.encode(), "html", "rendered") if rendered_html else None
        had_doc = s.scalar(select(Document.id).where(Document.source_id == sid)) is not None
        doc = pipeline.upsert_document(s, src, parsed, data=res.body, fmt=fmt, storage_path=storage, rendered_path=rendered_path)
        if fmt == "html":
            blocks = [b for u in parsed.units for b in u.blocks]
            pipeline.learn_boilerplate(s, src_domain, doc.id, blocks)
        doc_id = doc.id
        src.status = "parsed"
    stats.inc("changed" if had_doc else "new")
    pipeline.finalize_document(doc_id, embed=False)  # vectors are produced by the background embedder in large batches


# ---------------------------------------------------------------- job runner

def run_crawl(job_id: int, params: dict) -> dict:
    started = params.get("_started") or now()  # a resumed job keeps its start time, so finished pages are not refetched
    resync = bool(params.get("resync", True))
    max_pages = int(params.get("max_pages") or settings.crawl_max_pages)
    added = seed(resync, started)
    queue.log(job_id, f"crawl started (resync={resync}, max_pages={max_pages}, seeds added={added})")
    fetcher = Fetcher()
    stats = CrawlStats()
    last_beat = 0.0
    final = "succeeded"
    with ThreadPoolExecutor(max_workers=settings.crawl_concurrency, thread_name_prefix="crawl") as pool:
        inflight = {}
        while True:
            if time.monotonic() - last_beat > 3:
                last_beat = time.monotonic()
                with session_scope() as s:
                    counts = dict(s.execute(text("SELECT status, count(*) FROM sources GROUP BY status")).all())
                state = queue.heartbeat(job_id, {**stats.c, "queue": counts, "inflight": len(inflight)})
                if state in ("pausing", "cancelling"):
                    final = "paused" if state == "pausing" else "cancelled"
                    break
            if stats.c["processed"] + stats.c["failed"] + len(inflight) >= max_pages:
                if not inflight:
                    break
            else:
                free = settings.crawl_concurrency * 2 - len(inflight)
                if free > 0:
                    for sid, url, depth, etag, lm, _ in claim_batch(free):
                        inflight[pool.submit(process, fetcher, stats, sid, url, depth, etag, lm)] = sid
            if not inflight:
                with session_scope() as s:
                    waiting = s.scalar(text("SELECT count(*) FROM sources WHERE status='pending' AND next_attempt_at > now()"))
                if waiting:
                    time.sleep(5)
                    continue
                break
            done, _ = wait(list(inflight), timeout=2, return_when=FIRST_COMPLETED)
            for f in done:
                sid = inflight.pop(f)
                exc = f.exception()
                if exc is not None:
                    LOG.exception("unexpected error processing source %s", sid, exc_info=exc)
                    mark(sid, status="failed", failure_reason=f"internal error: {type(exc).__name__}: {str(exc)[:200]}")
        for f in list(inflight):  # let in-flight pages finish cleanly on pause/cancel
            f.result()
    with session_scope() as s:
        s.execute(text("UPDATE sources SET status='pending' WHERE status='fetching'"))
        counts = dict(s.execute(text("SELECT status, count(*) FROM sources GROUP BY status")).all())
    progress = {**stats.c, "queue": counts}
    queue.log(job_id, f"crawl {final}: {stats.c}")
    if final == "succeeded" and counts.get("pending"):
        queue.log(job_id, f"{counts['pending']} URLs remain pending (page cap reached); the next run resumes them")
    return {"status": final, "progress": progress}


def retry_failed(job_id: int, params: dict) -> dict:
    with session_scope() as s:
        n = s.execute(text("UPDATE sources SET status='pending', attempts=0, next_attempt_at=NULL WHERE status='failed' "
                           "AND coalesce(failure_reason,'') NOT LIKE 'HTTP 404%' AND coalesce(failure_reason,'') NOT LIKE 'HTTP 410%'")).rowcount
    queue.log(job_id, f"re-queued {n} failed URLs")
    return run_crawl(job_id, {"resync": False, **params})
