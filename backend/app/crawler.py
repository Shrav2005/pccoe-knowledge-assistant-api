"""Domain-scoped crawler with a persistent priority queue, robots.txt, SSRF checks and run history."""
from __future__ import annotations

import hashlib
import ipaddress
import logging
import re
import socket
import threading
import time
import urllib.robotparser
import xml.etree.ElementTree as ET
from urllib.parse import unquote, urldefrag, urljoin, urlparse

import requests

from . import config, ingest
from .db import db

LOG = logging.getLogger("cka.crawler")
SKIP_EXT = re.compile(r"\.(jpe?g|png|gif|webp|bmp|svg|ico|zip|rar|7z|mp4|mp3|avi|mov|wmv|css|js|woff2?|ttf|eot|exe|apk|doc|xls|ppt)(\?|$)", re.I)
LOW_VALUE = re.compile(r"balance|audit|magazine|gallery|photo|newsletter|brochure|annual-report|/bs/|mom-|minutes|tender|quotation", re.I)
HIGH_VALUE = re.compile(r"fee|fra|syllabus|curriculum|calendar|timetable|time-table|notice|circular|placement|hostel|admission|scholar|"
                        r"rule|regulation|exam|result|hod|faculty|academic|contact|club|transport|policy|eligib|intake|department", re.I)
OLD_YEAR = re.compile(r"20(0\d|1\d|2[0-2])")


class CrawlState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.running = False
        self.stop_requested = False
        self.run_id: int | None = None
        self.counts = {"processed": 0, "saved": 0, "unchanged": 0, "failed": 0, "skipped": 0, "robots_blocked": 0}
        self.message = "Idle"
        self.current_url = ""
        self.started_at: float | None = None

    def snapshot(self) -> dict:
        with self.lock:
            return {"running": self.running, "run_id": self.run_id, "message": self.message, "current_url": self.current_url,
                    "started_at": self.started_at, **self.counts}


STATE = CrawlState()


# ---------------------------------------------------------------- URL safety

def norm_url(url: str) -> str:
    url = urldefrag(url.strip())[0]
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        return url
    host = p.hostname.lower()
    netloc = host + (f":{p.port}" if p.port and p.port not in (80, 443) else "")
    path = p.path or "/"
    path = re.sub(r"/{2,}", "/", path)
    return p._replace(scheme="https" if p.scheme == "https" or host.endswith(tuple(config.ALLOWED_DOMAINS)) else p.scheme,
                      netloc=netloc, path=path, fragment="").geturl()


def allowed(url: str) -> bool:
    p = urlparse(url)
    host = (p.hostname or "").lower()
    if p.scheme not in ("http", "https") or not host or p.username or p.password:
        return False
    return any(host == d or host.endswith("." + d) for d in config.ALLOWED_DOMAINS)


def resolves_public(host: str) -> bool:
    """SSRF guard: every address the host resolves to must be public."""
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
            return False
    return True


def url_priority(url: str, depth: int) -> float:
    """Lower is fetched first: HTML before documents, useful topics before finance archives and old years."""
    path = unquote(urlparse(url).path)
    score = depth * 1.0
    if re.search(r"\.(pdf|docx|pptx|xlsx|csv)$", path, re.I):
        score += 2.0
    if HIGH_VALUE.search(path):
        score -= 1.5
    if LOW_VALUE.search(path):
        score += 4.0
    years = OLD_YEAR.findall(path)
    if years:
        score += 2.5
    return score


class Fetcher:
    def __init__(self) -> None:
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": config.USER_AGENT, "Accept-Language": "en-IN,en;q=0.8"})
        self.robots: dict[str, urllib.robotparser.RobotFileParser | None] = {}
        self.sitemaps: dict[str, list[str]] = {}

    def robots_for(self, url: str) -> urllib.robotparser.RobotFileParser | None:
        p = urlparse(url)
        origin = f"{p.scheme}://{p.netloc}"
        if origin not in self.robots:
            rp = urllib.robotparser.RobotFileParser()
            try:
                r = self.session.get(origin + "/robots.txt", timeout=12, allow_redirects=False)
                if r.ok:
                    lines = r.text.splitlines()
                    rp.parse(lines)
                    self.sitemaps[origin] = [l.split(":", 1)[1].strip() for l in lines if l.lower().startswith("sitemap:")]
                    self.robots[origin] = rp
                else:
                    self.robots[origin] = None  # no robots.txt: everything allowed
            except requests.RequestException:
                self.robots[origin] = None
        return self.robots[origin]

    def can_fetch(self, url: str) -> bool:
        rp = self.robots_for(url)
        return rp is None or rp.can_fetch(config.USER_AGENT, url) and rp.can_fetch("*", url)

    def fetch(self, url: str, max_bytes: int = config.MAX_DOWNLOAD_BYTES, timeout: float = 25) -> tuple[str, str, bytes]:
        """Fetch with manual, re-validated redirects. Returns (final_url, content_type, body)."""
        current = url
        for _ in range(4):
            if not allowed(current):
                raise PermissionError("outside allowed domains")
            if not resolves_public(urlparse(current).hostname or ""):
                raise PermissionError("host does not resolve to a public address")
            r = self.session.get(current, timeout=timeout, allow_redirects=False, stream=True)
            if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
                r.close()
                current = norm_url(urljoin(current, r.headers["location"]))
                continue
            if r.status_code >= 400:
                r.close()
                raise requests.HTTPError(f"HTTP {r.status_code}")
            length = int(r.headers.get("content-length") or 0)
            if length and length > max_bytes:
                r.close()
                raise ValueError("file too large")
            body = bytearray()
            for block in r.iter_content(65536):
                body.extend(block)
                if len(body) > max_bytes:
                    r.close()
                    raise ValueError("file too large")
            return current, r.headers.get("content-type", ""), bytes(body)
        raise requests.TooManyRedirects("too many redirects")


def save_original(url: str, data: bytes, fmt: str) -> str | None:
    if fmt == "html":
        return None
    path = config.DOCUMENTS_DIR / (hashlib.sha256(url.encode()).hexdigest()[:20] + "." + fmt)
    try:
        path.write_bytes(data)
        return str(path)
    except OSError:
        return None


def fetch_and_index(fetcher: Fetcher, url: str, origin: str = "crawl") -> tuple[str, list[str]]:
    final_url, ctype, data = fetcher.fetch(url)
    fmt = ingest.detect_format(final_url, ctype, data)
    if fmt is None:
        return "skipped", []
    parsed = ingest.parse_document(final_url, ctype, data)
    if parsed is None:
        return "skipped", []
    status = ingest.upsert_source(final_url, parsed, file_path=save_original(final_url, data, fmt), origin=origin)
    links = [norm_url(urljoin(final_url, href)) for href in parsed.links] if fmt == "html" else []
    return status, links


# ---------------------------------------------------------------- queue

def enqueue(c, url: str, depth: int, force: bool = False) -> None:
    url = norm_url(url)
    if not allowed(url) or SKIP_EXT.search(urlparse(url).path):
        return
    pr = url_priority(url, depth)
    if force:
        c.execute("INSERT INTO crawl_queue(url,depth,priority,status) VALUES(?,?,?,'pending') "
                  "ON CONFLICT(url) DO UPDATE SET status='pending', depth=min(depth,excluded.depth), priority=excluded.priority, updated_at=CURRENT_TIMESTAMP",
                  (url, depth, pr))
    else:
        c.execute("INSERT OR IGNORE INTO crawl_queue(url,depth,priority) VALUES(?,?,?)", (url, depth, pr))


def _sitemap_urls(fetcher: Fetcher, origin_url: str) -> list[str]:
    fetcher.robots_for(origin_url)
    p = urlparse(origin_url)
    origin = f"{p.scheme}://{p.netloc}"
    candidates = fetcher.sitemaps.get(origin) or [origin + "/sitemap.xml"]
    urls: list[str] = []
    for sm in candidates[:3]:
        sm = norm_url(sm)
        try:
            _, _, data = fetcher.fetch(sm, max_bytes=10_000_000)
            root = ET.fromstring(data)
            for el in root.iter():
                if el.tag.rsplit("}", 1)[-1] == "loc" and el.text:
                    urls.append(norm_url(el.text.strip()))
        except Exception:
            continue
    return urls[:5000]


def start_run(trigger: str, resync: bool) -> int:
    with db() as c:
        cur = c.execute("INSERT INTO crawl_runs(trigger,message) VALUES(?,?)", (trigger, "Starting"))
        run_id = cur.lastrowid
        if resync:
            # A sync revisits everything: seeds, known sources and the sitemap.
            c.execute("UPDATE crawl_queue SET status='pending' WHERE status IN ('done','failed','skipped')")
        for seed in [config.START_URL, *config.SEED_URLS]:
            enqueue(c, seed, 0, force=True)
    return run_id


def crawl(trigger: str = "manual", max_pages: int | None = None, resync: bool = True) -> None:
    with STATE.lock:
        if STATE.running:
            return
        STATE.running = True
        STATE.stop_requested = False
        STATE.counts = dict.fromkeys(STATE.counts, 0)
        STATE.message = "Discovering official pages"
        STATE.started_at = time.time()
    max_pages = max_pages or config.MAX_CRAWL_PAGES
    fetcher = Fetcher()
    run_id = start_run(trigger, resync)
    STATE.run_id = run_id
    try:
        with db() as c:
            for sm_url in _sitemap_urls(fetcher, config.START_URL):
                enqueue(c, sm_url, 1)
        while STATE.counts["processed"] < max_pages and not STATE.stop_requested:
            with db() as c:
                row = c.execute("SELECT url,depth FROM crawl_queue WHERE status='pending' ORDER BY priority, rowid LIMIT 1").fetchone()
                if not row:
                    break
                c.execute("UPDATE crawl_queue SET status='working', updated_at=CURRENT_TIMESTAMP WHERE url=?", (row["url"],))
            url, depth = row["url"], row["depth"]
            STATE.current_url = url
            if not fetcher.can_fetch(url):
                _finish(url, "robots", "disallowed by robots.txt")
                STATE.counts["robots_blocked"] += 1
                continue
            STATE.counts["processed"] += 1
            STATE.message = f"Indexing ({STATE.counts['processed']}/{max_pages})"
            try:
                status, links = fetch_and_index(fetcher, url)
                if status in ("new", "changed"):
                    STATE.counts["saved"] += 1
                elif status == "unchanged":
                    STATE.counts["unchanged"] += 1
                else:
                    STATE.counts["skipped"] += 1
                if links and depth < config.MAX_CRAWL_DEPTH:
                    with db() as c:
                        for link in links:
                            enqueue(c, link, depth + 1)
                _finish(url, "done", status)
            except Exception as exc:  # one bad page must not stop the crawl
                STATE.counts["failed"] += 1
                _finish(url, "failed", f"{type(exc).__name__}: {str(exc)[:200]}")
                with db() as c:
                    c.execute("UPDATE sources SET error=? WHERE url=?", (f"{type(exc).__name__}: {str(exc)[:200]}", url))
            time.sleep(config.CRAWL_DELAY_SECONDS)
        with db() as c:
            pending = c.execute("SELECT count(*) FROM crawl_queue WHERE status='pending'").fetchone()[0]
        STATE.message = "Stopped" if STATE.stop_requested else ("Crawl complete" if pending == 0 else f"Page limit reached ({pending} queued for the next run)")
        ingest.embed_missing()
    except Exception as exc:
        LOG.exception("crawl failed")
        STATE.message = f"Crawl error: {exc}"
    finally:
        with db() as c:
            c.execute("UPDATE crawl_queue SET status='pending' WHERE status='working'")
            c.execute("UPDATE crawl_runs SET finished_at=CURRENT_TIMESTAMP, processed=?, saved=?, unchanged=?, failed=?, skipped=?, robots_blocked=?, message=? WHERE id=?",
                      (STATE.counts["processed"], STATE.counts["saved"], STATE.counts["unchanged"], STATE.counts["failed"],
                       STATE.counts["skipped"], STATE.counts["robots_blocked"], STATE.message, run_id))
        with STATE.lock:
            STATE.running = False
            STATE.current_url = ""


def _finish(url: str, status: str, detail: str) -> None:
    with db() as c:
        c.execute("UPDATE crawl_queue SET status=?, detail=?, updated_at=CURRENT_TIMESTAMP WHERE url=?", (status, detail, url))


def start_background(trigger: str = "manual", max_pages: int | None = None, resync: bool = True) -> bool:
    if STATE.running:
        return False
    threading.Thread(target=crawl, kwargs={"trigger": trigger, "max_pages": max_pages, "resync": resync}, daemon=True, name="crawler").start()
    return True


def scheduler_loop() -> None:
    interval = config.CRAWL_INTERVAL_HOURS * 3600 if config.CRAWL_INTERVAL_HOURS > 0 else float("inf")
    last_embed = 0.0
    while True:
        time.sleep(60)
        if not STATE.running and time.time() - last_embed > 3600:
            last_embed = time.time()
            try:
                ingest.embed_missing(limit=800)  # backfill vectors gradually within free-tier quotas
            except Exception:
                LOG.exception("embedding backfill failed")
        with db() as c:
            last = c.execute("SELECT strftime('%s', max(started_at)) FROM crawl_runs").fetchone()[0]
        if interval != float("inf") and (last is None or time.time() - int(last) >= interval):
            start_background("scheduled")


def recover_interrupted() -> None:
    with db() as c:
        c.execute("UPDATE crawl_queue SET status='pending' WHERE status='working'")
        c.execute("UPDATE crawl_runs SET finished_at=CURRENT_TIMESTAMP, message='Interrupted (server restarted)' WHERE finished_at IS NULL")
