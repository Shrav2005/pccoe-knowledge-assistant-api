"""Format detection and dispatch to the right parser."""
from __future__ import annotations

from urllib.parse import unquote, urlparse

from app.crawler.urls import file_ext
from app.ingestion.parsers import office
from app.ingestion.parsers.html import parse_html
from app.ingestion.parsers.pdf import parse_pdf
from app.ingestion.types import ParsedDocument

SUPPORTED = {"html", "pdf", "docx", "pptx", "xlsx", "xls", "csv", "txt", "md", "rtf", "xml", "png", "jpg", "jpeg", "webp",
             "doc", "ppt", "odt", "odp", "ods"}


def detect_format(url: str, content_type: str, data: bytes) -> str | None:
    ct = (content_type or "").split(";")[0].strip().lower()
    ext = file_ext(url)
    head = data[:8]
    if head.startswith(b"%PDF"):
        return "pdf"
    if head.startswith(b"\x89PNG"):
        return "png"
    if head.startswith(b"\xff\xd8"):
        return "jpg"
    if head[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if head.startswith(b"{\\rtf"):
        return "rtf"
    if head.startswith(b"PK"):
        if ext in ("docx", "pptx", "xlsx", "odt", "odp", "ods"):
            return ext
        if "wordprocessingml" in ct:
            return "docx"
        if "presentationml" in ct:
            return "pptx"
        if "spreadsheetml" in ct:
            return "xlsx"
        return None  # zip archive
    if head.startswith(b"\xd0\xcf\x11\xe0"):  # OLE2: legacy Office
        if ext in ("doc", "xls", "ppt"):
            return ext
        return {"application/msword": "doc", "application/vnd.ms-excel": "xls", "application/vnd.ms-powerpoint": "ppt"}.get(ct)
    if ext in ("csv", "txt", "md", "xml"):
        return ext
    if "text/csv" in ct:
        return "csv"
    if "text/plain" in ct:
        return "txt"
    if "html" in ct or ext in ("", "php", "html", "htm", "asp", "aspx", "jsp"):
        sniff = data[:2000].lower()
        if b"<html" in sniff or b"<!doctype" in sniff or b"<body" in sniff or b"<div" in sniff or "html" in ct:
            return "html"
    if "xml" in ct:
        return "xml"
    return None


def parse(fmt: str, data: bytes, url: str) -> ParsedDocument:
    if fmt == "html":
        return parse_html(data.decode("utf-8", errors="replace"), url)
    if fmt == "pdf":
        doc = parse_pdf(data)
    elif fmt in office.LEGACY_TARGET:
        converted, target = office.convert_legacy(data, fmt)
        doc = parse(target, converted, url)
        doc.file_format = fmt
        doc.extraction_method = f"libreoffice→{doc.extraction_method}"
    elif fmt == "docx":
        doc = office.parse_docx(data)
    elif fmt == "pptx":
        doc = office.parse_pptx(data)
    elif fmt == "xlsx":
        doc = office.parse_xlsx(data)
    elif fmt == "xls":
        doc = office.parse_xls(data)
    elif fmt == "csv":
        doc = office.parse_csv(data)
    elif fmt in ("txt", "md"):
        doc = office.parse_text(data, fmt)
    elif fmt == "rtf":
        doc = office.parse_rtf(data)
    elif fmt == "xml":
        doc = office.parse_xml(data)
    elif fmt in ("png", "jpg", "jpeg", "webp"):
        doc = office.parse_image(data, fmt)
    else:
        raise ValueError(f"unsupported format {fmt}")
    if not doc.title:
        doc.title = unquote(urlparse(url).path.rsplit("/", 1)[-1]) or url
    return doc
