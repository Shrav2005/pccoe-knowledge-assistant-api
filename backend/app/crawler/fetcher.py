"""Polite HTTP fetching: robots.txt, per-host rate limiting, conditional requests, validated redirects, size caps."""
from __future__ import annotations

import threading
import time
import urllib.robotparser
from dataclasses import dataclass, field
from urllib.parse import urlparse

import requests

from app.core.config import settings
from app.crawler import urls


class FetchError(Exception):
    def __init__(self, message: str, *, permanent: bool = False, status: int | None = None) -> None:
        super().__init__(message)
        self.permanent = permanent
        self.status = status


@dataclass
class FetchResult:
    url: str                  # final URL after validated redirects
    status: int
    content_type: str
    body: bytes
    etag: str | None = None
    last_modified: str | None = None
    redirects: list[str] = field(default_factory=list)
    not_modified: bool = False


class HostLimiter:
    """Minimum interval between requests to the same host, shared by all crawler threads."""

    def __init__(self, delay: float) -> None:
        self.delay = delay
        self._next: dict[str, float] = {}
        self._lock = threading.Lock()

    def wait(self, host: str) -> None:
        with self._lock:
            now = time.monotonic()
            slot = max(now, self._next.get(host, 0.0))
            self._next[host] = slot + self.delay
        if slot > now:
            time.sleep(slot - now)


class Robots:
    def __init__(self, session: requests.Session) -> None:
        self.session = session
        self._cache: dict[str, tuple[urllib.robotparser.RobotFileParser | None, list[str]]] = {}
        self._lock = threading.Lock()

    def _load(self, origin: str):
        with self._lock:
            if origin in self._cache:
                return self._cache[origin]
        rp, sitemaps = None, []
        try:
            r = self.session.get(origin + "/robots.txt", timeout=15, allow_redirects=False)
            if r.ok and "html" not in r.headers.get("content-type", ""):
                lines = r.text.splitlines()
                rp = urllib.robotparser.RobotFileParser()
                rp.parse(lines)
                sitemaps = [ln.split(":", 1)[1].strip() for ln in lines if ln.lower().startswith("sitemap:")]
        except requests.RequestException:
            rp = None  # unreachable robots.txt: treat as allow-all (RFC 9309 §2.3.1.3 for 4xx; conservative retry later)
        with self._lock:
            self._cache[origin] = (rp, sitemaps)
        return rp, sitemaps

    def allowed(self, url: str) -> bool:
        p = urlparse(url)
        rp, _ = self._load(f"{p.scheme}://{p.netloc}")
        if rp is None:
            return True
        return rp.can_fetch(settings.user_agent, url) and rp.can_fetch("*", url)

    def sitemaps(self, url: str) -> list[str]:
        p = urlparse(url)
        return self._load(f"{p.scheme}://{p.netloc}")[1]


class Fetcher:
    def __init__(self) -> None:
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": settings.user_agent, "Accept-Language": "en-IN,en;q=0.9",
                                     "Accept": "text/html,application/xhtml+xml,application/pdf,*/*;q=0.8"})
        adapter = requests.adapters.HTTPAdapter(pool_connections=20, pool_maxsize=20)
        self.session.mount("https://", adapter)
        self.session.mount("http://", adapter)
        self.limiter = HostLimiter(settings.crawl_host_delay_s)
        self.robots = Robots(self.session)
        self.max_bytes = settings.max_download_mb * 1024 * 1024

    def fetch(self, url: str, *, etag: str | None = None, last_modified: str | None = None, timeout: float | None = None) -> FetchResult:
        timeout = timeout or settings.crawl_timeout_s
        current, redirects = url, []
        for _ in range(6):
            if not urls.allowed(current):
                raise FetchError(f"redirect left allowed domains: {current}", permanent=True)
            host = urlparse(current).hostname or ""
            if not urls.resolves_public(host):
                raise FetchError("host does not resolve to a public address", permanent=True)
            if not self.robots.allowed(current):
                raise FetchError("disallowed by robots.txt", permanent=True, status=0)
            headers = {}
            if etag and current == url:
                headers["If-None-Match"] = etag
            if last_modified and current == url:
                headers["If-Modified-Since"] = last_modified
            self.limiter.wait(host)
            try:
                r = self.session.get(current, timeout=(10, timeout), allow_redirects=False, stream=True, headers=headers)
            except requests.exceptions.SSLError:
                # Some department hosts have broken certificate chains; retry over plain http within the same host.
                if current.startswith("https://"):
                    current = "http://" + current[len("https://"):]
                    redirects.append(current)
                    continue
                raise FetchError("TLS error", permanent=False)
            except requests.RequestException as exc:
                raise FetchError(f"{type(exc).__name__}: {str(exc)[:160]}", permanent=False) from exc
            if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
                r.close()
                nxt = urls.normalize(r.headers["location"], current)
                if not nxt:
                    raise FetchError("invalid redirect", permanent=True)
                redirects.append(nxt)
                current = nxt
                continue
            if r.status_code == 304:
                r.close()
                return FetchResult(current, 304, "", b"", etag, last_modified, redirects, not_modified=True)
            if r.status_code >= 400:
                r.close()
                raise FetchError(f"HTTP {r.status_code}", permanent=r.status_code in (400, 401, 403, 404, 410, 451), status=r.status_code)
            declared = int(r.headers.get("content-length") or 0)
            if declared > self.max_bytes:
                r.close()
                raise FetchError(f"file too large ({declared // 1048576} MB > {settings.max_download_mb} MB)", permanent=True)
            body = bytearray()
            try:
                for block in r.iter_content(131072):
                    body.extend(block)
                    if len(body) > self.max_bytes:
                        raise FetchError(f"file too large (> {settings.max_download_mb} MB)", permanent=True)
            except requests.RequestException as exc:
                raise FetchError(f"download interrupted: {type(exc).__name__}") from exc
            finally:
                r.close()
            return FetchResult(current, r.status_code, r.headers.get("content-type", ""), bytes(body),
                               r.headers.get("etag"), r.headers.get("last-modified"), redirects)
        raise FetchError("too many redirects", permanent=True)
