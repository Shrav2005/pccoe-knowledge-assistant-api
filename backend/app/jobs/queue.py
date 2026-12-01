"""PostgreSQL-backed job queue with heartbeats, pause/cancel controls, progress and logs."""
from __future__ import annotations

import datetime as dt
import logging

from sqlalchemy import select, text, update

from app.db.models import Job, JobLog
from app.db.session import session_scope

LOG = logging.getLogger("pccoe.jobs")
LANES = {"crawl": "crawl", "reprocess": "crawl", "retry_failed": "crawl", "ocr": "background", "embed": "background",
         "evaluate": "background"}


def now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def enqueue(job_type: str, params: dict | None = None, trigger: str = "manual") -> tuple[int, bool]:
    """Create a job unless one of the same type is already queued/running. Returns (job_id, created)."""
    with session_scope() as s:
        existing = s.scalar(select(Job.id).where(Job.job_type == job_type, Job.status.in_(("queued", "running", "pausing", "paused"))))
        if existing:
            return existing, False
        job = Job(job_type=job_type, params=params or {}, trigger=trigger, status="queued", progress={})
        s.add(job)
        s.flush()
        return job.id, True


def claim(lane: str) -> Job | None:
    types = [t for t, l in LANES.items() if l == lane]
    with session_scope() as s:
        job = s.scalar(select(Job).where(Job.status == "queued", Job.job_type.in_(types)).order_by(Job.id)
                       .with_for_update(skip_locked=True).limit(1))
        if job is None:
            return None
        job.status = "running"
        job.started_at = job.started_at or now()
        job.heartbeat_at = now()
        s.flush()
        s.expunge(job)
        return job


def control_state(job_id: int) -> str:
    with session_scope() as s:
        return s.scalar(select(Job.status).where(Job.id == job_id)) or "cancelled"


def heartbeat(job_id: int, progress: dict | None = None) -> str:
    """Store progress and return the current control status (running / pausing / cancelled)."""
    with session_scope() as s:
        values = {"heartbeat_at": now()}
        if progress is not None:
            values["progress"] = progress
        s.execute(update(Job).where(Job.id == job_id).values(**values))
        return s.scalar(select(Job.status).where(Job.id == job_id)) or "cancelled"


def finish(job_id: int, status: str, error: str | None = None, progress: dict | None = None) -> None:
    with session_scope() as s:
        values = {"status": status, "finished_at": now() if status in ("succeeded", "failed", "cancelled") else None, "error": error}
        if progress is not None:
            values["progress"] = progress
        s.execute(update(Job).where(Job.id == job_id).values(**values))


def log(job_id: int, message: str, level: str = "info") -> None:
    getattr(LOG, "warning" if level == "warning" else "error" if level == "error" else "info")("job %s: %s", job_id, message)
    try:
        with session_scope() as s:
            s.add(JobLog(job_id=job_id, message=message[:2000], level=level))
    except Exception:
        pass


def request(job_id: int, action: str) -> str:
    """Admin control: pause | resume | cancel."""
    with session_scope() as s:
        job = s.get(Job, job_id)
        if job is None:
            return "missing"
        if action == "pause" and job.status in ("running", "queued"):
            job.status = "pausing" if job.status == "running" else "paused"
        elif action == "resume" and job.status in ("paused", "pausing"):
            job.status = "queued"
        elif action == "cancel" and job.status in ("queued", "running", "pausing", "paused"):
            job.status = "cancelled" if job.status in ("queued", "paused") else "cancelling"
            if job.status == "cancelled":
                job.finished_at = now()
        return job.status


def recover_stale(minutes: int = 10) -> int:
    """Jobs whose worker died (no heartbeat) go back to the queue; their work is resumable."""
    with session_scope() as s:
        res = s.execute(text("UPDATE jobs SET status='queued' WHERE status IN ('running','pausing','cancelling') "
                             "AND (heartbeat_at IS NULL OR heartbeat_at < now() - make_interval(mins => :m))"), {"m": minutes})
        s.execute(text("UPDATE sources SET status='pending' WHERE status='fetching' AND (last_fetched_at IS NULL OR last_fetched_at < now() - interval '30 minutes')"))
        return res.rowcount or 0
