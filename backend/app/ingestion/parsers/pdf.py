"""PDF → one unit per physical page (1-based), with headings, paragraphs and tables. Thin pages are flagged for OCR."""
from __future__ import annotations

import logging
import re
import statistics

import pymupdf

from app.core.config import settings
from app.ingestion.types import strip_invisible, Block, ParsedDocument, Unit

LOG = logging.getLogger("pccoe.pdf")
pymupdf.TOOLS.mupdf_display_errors(False)


def _clean(s: str) -> str:
    s = strip_invisible(str(s) if s is not None else "")
    s = s.replace("­", "").replace("�", " ")
    return re.sub(r"[ \t ]+", " ", s).strip()


def _overlaps(b, rects) -> bool:
    x0, y0, x1, y1 = b
    for r in rects:
        if x0 < r.x1 and x1 > r.x0 and y0 < r.y1 and y1 > r.y0:
            return True
    return False


TABLE_BUDGET_S = 5.0  # per document. find_tables is pure Python (holds the GIL), so it is bounded tightly; text is always extracted
TABLE_MAX_PAGES = 15  # larger documents skip table detection entirely


def _page_blocks(page: "pymupdf.Page", budget: dict | None = None) -> list[Block]:
    import time as _time

    blocks: list[Block] = []
    table_rects = []
    try:
        n_draw = len(page.get_drawings()) if (budget is None or budget["left"] > 0) else 0
        # ruled tables need drawn lines; skip the (slow) finder otherwise, on extremely dense pages, or once the budget is spent
        if 8 <= n_draw <= 600:
            t0 = _time.perf_counter()
            for t in page.find_tables().tables:
                rows = [[_clean(str(c or "")) for c in row] for row in t.extract()]
                rows = [r for r in rows if any(r)]
                if len(rows) >= 2 and max(len(r) for r in rows) >= 2:
                    header = bool(t.header and t.header.names and any(t.header.names))
                    blocks.append(Block("table", rows=rows, header=header))
                    table_rects.append(t.bbox if isinstance(t.bbox, pymupdf.Rect) else pymupdf.Rect(t.bbox))
            if budget is not None:
                budget["left"] -= _time.perf_counter() - t0
    except Exception as exc:  # table detection is best-effort; text extraction still runs
        LOG.debug("table detection failed on page %s: %s", page.number + 1, exc)
    data = page.get_text("dict", flags=pymupdf.TEXT_PRESERVE_WHITESPACE | pymupdf.TEXT_MEDIABOX_CLIP)
    lines = []
    for b in data.get("blocks", []):
        if b.get("type") != 0 or _overlaps(b["bbox"], table_rects):
            continue
        for ln in b.get("lines", []):
            spans = [s for s in ln.get("spans", []) if s.get("text", "").strip()]
            if not spans:
                continue
            text = _clean("".join(s["text"] for s in spans))
            size = max(s["size"] for s in spans)
            bold = all("bold" in s.get("font", "").lower() or (s.get("flags", 0) & 16) for s in spans)
            lines.append((b["number"], text, size, bold, ln["bbox"][1]))
    if not lines:
        return blocks
    body = statistics.median([l[2] for l in lines])
    text_blocks: list[Block] = []
    para: list[str] = []
    last_block = None

    def flush():
        if para:
            text_blocks.append(Block("text", _clean(" ".join(para))))
            para.clear()

    for bno, text, size, bold, _y in lines:
        is_heading = len(text) < 120 and not text.endswith((".", ",", ";")) and (size >= body * 1.18 or (bold and len(text) < 80 and size >= body * 0.98))
        if is_heading and re.search(r"[A-Za-zऀ-ॿ]{3}", text):
            flush()
            level = 1 if size >= body * 1.5 else 2 if size >= body * 1.18 else 3
            text_blocks.append(Block("heading", text, level=level))
        else:
            if last_block is not None and bno != last_block:
                flush()
            para.append(text)
        last_block = bno
    flush()
    # keep reading order: text then tables found on the page
    return text_blocks + blocks


def parse_pdf(data: bytes) -> ParsedDocument:
    doc = pymupdf.open(stream=data, filetype="pdf")
    if doc.needs_pass:
        doc.close()
        raise ValueError("PDF is password protected")
    title = ""
    try:
        title = (doc.metadata or {}).get("title") or ""
    except Exception:
        pass
    units: list[Unit] = []
    budget = {"left": TABLE_BUDGET_S if doc.page_count <= TABLE_MAX_PAGES else 0.0}
    for i in range(doc.page_count):
        n = i + 1
        try:
            page = doc.load_page(i)
            blocks = _page_blocks(page, budget)
            chars = sum(len(b.render()) for b in blocks)
            unit = Unit("page", n, blocks=blocks, method="text")
            if chars < settings.ocr_min_chars_per_page:
                has_images = bool(page.get_images(full=False)) or len(page.get_drawings()) > 50
                unit.status = "needs_ocr" if has_images or chars == 0 else "extracted"
                if not blocks and not has_images:
                    unit.status = "empty"
                    unit.method = "empty"
            elif "�" in page.get_text()[:4000] and page.get_text().count("�") > 20:
                unit.status = "needs_ocr"  # broken font encoding: text layer unreadable
            units.append(unit)
        except Exception as exc:
            units.append(Unit("page", n, status="failed", method="empty", error=f"{type(exc).__name__}: {exc}"[:300]))
    expected = doc.page_count
    doc.close()
    return ParsedDocument(title=_clean(title), file_format="pdf", units=units, expected_units=expected, extraction_method="pymupdf")


def render_page_png(data: bytes, page_number: int, dpi: int = 200) -> bytes:
    doc = pymupdf.open(stream=data, filetype="pdf")
    try:
        page = doc.load_page(page_number - 1)
        zoom = dpi / 72
        # cap very large pages to ~16 MP to bound memory/time
        w, h = page.rect.width * zoom, page.rect.height * zoom
        if w * h > 16_000_000:
            zoom *= (16_000_000 / (w * h)) ** 0.5
        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
        return pix.tobytes("png")
    finally:
        doc.close()
