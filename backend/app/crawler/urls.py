"""URL normalisation, scope checks, SSRF protection, exclusion rules and crawl priority."""
from __future__ import annotations

import ipaddress
import re
import socket
import time
from urllib.parse import parse_qsl, unquote, urlencode, urljoin, urlparse, urlunparse

from app.core.config import settings

TRACKING_PARAMS = re.compile(r"^(utm_\w+|fbclid|gclid|mc_cid|mc_eid|_ga|ref|share)$", re.I)
DOC_EXT = {"pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "csv", "txt", "rtf", "xml", "odt", "ods", "odp", "png", "jpg", "jpeg", "webp", "md"}
IMAGE_EXT = {"png", "jpg", "jpeg", "webp"}
# Never fetched: media and assets that carry no institutional text.
EXCLUDE_EXT = re.compile(r"\.(gif|bmp|svg|ico|tiff?|heic|mp4|mp3|m4a|wav|avi|mov|wmv|flv|mkv|webm|zip|rar|7z|tar|gz|exe|msi|apk|dmg|iso|"
                         r"css|js|mjs|map|woff2?|ttf|otf|eot|json)$", re.I)
EXCLUDE_PATH = re.compile(r"/(wp-json|wp-admin|xmlrpc\.php|cgi-bin|feed|cart|checkout|login|logout|signin|signup|register|admin)(/|$)|"
                          r"[?&](replytocom|share|print|sort|order|lang)=", re.I)
LOW_VALUE = re.compile(r"balance|audit|magazine|gallery|photo|newsletter|brochure|tender|quotation|/bs/", re.I)
HIGH_VALUE = re.compile(r"fee|fra|syllabus|curriculum|calendar|timetable|time-table|notice|circular|placement|hostel|admission|scholar|"
                        r"rule|regulation|exam|result|hod|faculty|academic|contact|club|policy|eligib|intake|department|about|programme|"
                        r"course|structure|attendance", re.I)
OLD_YEAR = re.compile(r"20(0\d|1\d)")


def file_ext(url: str) -> str:
    path = unquote(urlparse(url).path).lower()
    m = re.search(r"\.([a-z0-9]{1,5})$", path)
    return m.group(1) if m else ""


def normalize(url: str, base: str | None = None) -> str | None:
    """Absolute, scheme/host lower-cased, fragment and tracking parameters removed, https for allowed hosts."""
    if not url:
        return None
    url = url.strip().replace("\\", "/")
    if url.startswith(("mailto:", "tel:", "javascript:", "data:", "whatsapp:", "#")):
        return None
    if base:
        url = urljoin(base, url)
    try:
        p = urlparse(url)
    except ValueError:
        return None
    if p.scheme not in ("http", "https") or not p.hostname:
        return None
    host = p.hostname.lower().rstrip(".")
    try:
        port = p.port
    except ValueError:
        return None
    netloc = host + (f":{port}" if port and port not in (80, 443) else "")
    path = re.sub(r"/{2,}", "/", p.path or "/")
    path = re.sub(r"/index\.(php|html?)$", "/", path, flags=re.I)
    query = urlencode([(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if not TRACKING_PARAMS.match(k)])
    scheme = "https" if in_scope(host) else p.scheme
    return urlunparse((scheme, netloc, path, "", query, ""))


def in_scope(host: str) -> bool:
    host = host.lower()
    return any(host == d or host.endswith("." + d) for d in settings.allowed_domains)


def allowed(url: str) -> bool:
    p = urlparse(url)
    return p.scheme in ("http", "https") and bool(p.hostname) and not p.username and not p.password and in_scope(p.hostname)


_dns_ok: dict[str, float] = {}


def resolves_public(host: str) -> bool:
    """SSRF guard: all resolved addresses must be public. Only successful checks are cached (10 min), so a transient
    DNS failure is retried instead of blocking the host for the life of the process."""
    if _dns_ok.get(host, 0) > time.time():
        return True
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
            return False
    _dns_ok[host] = time.time() + 600
    return True


def exclusion_reason(url: str) -> str | None:
    if not allowed(url):
        return "outside allowed domains"
    path = urlparse(url).path
    if EXCLUDE_EXT.search(path):
        return f"non-text asset (.{file_ext(url)})"
    if EXCLUDE_PATH.search(url):
        return "account, feed or utility URL"
    if len(url) > 1500:
        return "URL too long"
    return None


def priority(url: str, depth: int) -> float:
    """Lower is fetched first. Every in-scope URL is eventually fetched; priority only orders the queue."""
    path = unquote(urlparse(url).path)
    score = depth * 1.0
    ext = file_ext(url)
    if ext in DOC_EXT:
        score += 1.5
    if ext in IMAGE_EXT:
        score += 3
    if HIGH_VALUE.search(path):
        score -= 1.5
    if LOW_VALUE.search(path):
        score += 3
    if OLD_YEAR.search(path):
        score += 2
    return round(score, 2)
