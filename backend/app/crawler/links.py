"""Link discovery from HTML (anchors, canonical, frames, embeds, JS handlers, data attributes) and sitemaps."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from urllib.parse import parse_qs, urlparse

from bs4 import BeautifulSoup

from app.crawler import urls

JS_URL = re.compile(r"""(?:window\.open|location(?:\.href)?\s*=|location\.assign|location\.replace|openPdf|viewPdf|showPdf)\s*\(?\s*['"]([^'"]+)['"]""", re.I)
DOC_IN_TEXT = re.compile(r"""['"]([^'"\s]+\.(?:pdf|docx?|xlsx?|pptx?|csv|rtf))['"]""", re.I)
DATA_ATTRS = ("data-href", "data-url", "data-src", "data-file", "data-pdf", "data-link", "data-target-url")
VIEWER_PARAMS = ("url", "file", "src", "pdf", "doc")


def _unwrap_viewer(url: str) -> str:
    """docs.google.com/viewer?url=… or /pdfjs/web/viewer.html?file=… → the underlying document."""
    p = urlparse(url)
    qs = parse_qs(p.query)
    for key in VIEWER_PARAMS:
        if key in qs and qs[key]:
            inner = qs[key][0]
            if re.search(r"\.(pdf|docx?|xlsx?|pptx?)(\?|$)", inner, re.I) or inner.startswith("http"):
                return inner
    return url


def extract_links(html: str, base_url: str) -> list[tuple[str, str]]:
    """Return [(normalised_url, via)] for in-scope links. `via` is one of link | canonical | frame | script."""
    soup = BeautifulSoup(html, "lxml")
    base_tag = soup.find("base", href=True)
    base = urls.normalize(base_tag["href"], base_url) if base_tag else base_url
    found: dict[str, str] = {}

    def add(raw: str | None, via: str) -> None:
        if not raw:
            return
        raw = raw.strip()
        n = urls.normalize(raw, base)
        if n:
            n = urls.normalize(_unwrap_viewer(n), base) or n
        if n and urls.allowed(n) and n not in found:
            found[n] = via

    for a in soup.find_all(["a", "area"], href=True):
        add(a["href"], "link")
        if a.get("onclick"):
            for m in JS_URL.finditer(a["onclick"]):
                add(m.group(1), "script")
    for link in soup.find_all("link", href=True):
        rel = " ".join(link.get("rel") or []).lower()
        if "canonical" in rel or "alternate" in rel and "hreflang" not in link.attrs:
            add(link["href"], "canonical")
    for tag in soup.find_all(["iframe", "frame", "embed"], src=True):
        add(tag["src"], "frame")
    for tag in soup.find_all("object", data=True):
        add(tag["data"], "frame")
    for tag in soup.find_all(True):
        for attr in DATA_ATTRS:
            val = tag.get(attr)
            # lazy-loaded <img data-src> are decorative; only follow data-* links to documents or pages
            if val and not (tag.name == "img" or re.search(r"\.(png|jpe?g|webp|gif|svg)(\?|$)", str(val), re.I)):
                add(val, "link")
        handler = tag.get("onclick")
        if handler and tag.name != "a":
            for m in JS_URL.finditer(handler):
                add(m.group(1), "script")
    for form in soup.find_all("form", action=True):
        if (form.get("method") or "get").lower() == "get" and not form.find("input", attrs={"type": "password"}):
            pass  # GET forms are search boxes; not followed to avoid infinite query spaces
    for script in soup.find_all("script"):
        code = script.string or ""
        if len(code) < 200_000:
            for m in DOC_IN_TEXT.finditer(code):
                add(m.group(1), "script")
            for m in JS_URL.finditer(code):
                add(m.group(1), "script")
    return list(found.items())


def canonical_of(html: str, base_url: str) -> str | None:
    soup = BeautifulSoup(html[:200_000], "lxml")
    tag = soup.find("link", rel=lambda v: v and "canonical" in (v if isinstance(v, list) else [v]), href=True)
    if not tag:
        return None
    n = urls.normalize(tag["href"], base_url)
    return n if n and urls.allowed(n) else None


def parse_sitemap(data: bytes) -> tuple[list[str], list[str]]:
    """Return (page_urls, nested_sitemap_urls)."""
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return [], []
    tag = root.tag.rsplit("}", 1)[-1]
    locs = [el.text.strip() for el in root.iter() if el.tag.rsplit("}", 1)[-1] == "loc" and el.text]
    if tag == "sitemapindex":
        return [], locs
    return locs, []


def looks_like_sitemap(url: str, content_type: str, data: bytes) -> bool:
    return (url.lower().endswith(".xml") or "xml" in content_type) and (b"<urlset" in data[:2000] or b"<sitemapindex" in data[:2000])
