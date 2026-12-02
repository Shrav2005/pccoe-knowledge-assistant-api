"""Word, PowerPoint, Excel, CSV, text, RTF, XML, images and legacy Office formats (via LibreOffice)."""
from __future__ import annotations

import csv
import io
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from app.core.config import settings
from app.ingestion.types import strip_invisible, Block, ParsedDocument, Unit


def _clean(s: str) -> str:
    s = strip_invisible(str(s) if s is not None else "")
    return re.sub(r"[ \t\u00a0]+", " ", str(s or "")).strip()


# ---------------------------------------------------------------- Word

def parse_docx(data: bytes) -> ParsedDocument:
    import docx
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    d = docx.Document(io.BytesIO(data))
    sections: list[Unit] = []
    current = Unit("section", 1, label="")
    sections.append(current)

    def add_block(b: Block) -> None:
        nonlocal current
        if b.kind == "heading" and b.level <= 2 and current.blocks:
            current = Unit("section", len(sections) + 1, label=b.text)
            sections.append(current)
        elif b.kind == "heading" and not current.label:
            current.label = b.text
        current.blocks.append(b)

    body = d.element.body
    for child in body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            p = Paragraph(child, d)
            text = _clean(p.text)
            if not text:
                continue
            style = (p.style.name if p.style is not None else "") or ""
            m = re.match(r"Heading\s*(\d)", style, re.I)
            if m or style.lower() == "title":
                add_block(Block("heading", text, level=int(m.group(1)) if m else 1))
            elif "list" in style.lower():
                add_block(Block("list", f"- {text}"))
            else:
                add_block(Block("text", text))
        elif tag == "tbl":
            t = Table(child, d)
            rows = []
            for r in t.rows:
                cells = [_clean(c.text) for c in r.cells]
                dedup = [c for i, c in enumerate(cells) if i == 0 or c != cells[i - 1]]
                if any(dedup):
                    rows.append(dedup)
            if rows:
                add_block(Block("table", rows=rows, header=len(rows) > 1))
    extras = []
    for s in d.sections:
        for part in (s.header, s.footer):
            try:
                txt = _clean(" ".join(p.text for p in part.paragraphs))
                if txt and txt not in extras:
                    extras.append(txt)
            except Exception:
                pass
    if extras:
        sections[0].blocks.insert(0, Block("text", "Header/footer: " + " | ".join(extras)))
    title = _clean(d.core_properties.title or "") or next((b.text for u in sections for b in u.blocks if b.kind == "heading"), "")
    units = [u for u in sections if u.blocks] or [Unit("section", 1, status="empty", method="empty")]
    for i, u in enumerate(units, 1):
        u.number = i
    return ParsedDocument(title=title, file_format="docx", units=units, expected_units=len(units), extraction_method="python-docx")


# ---------------------------------------------------------------- PowerPoint

def parse_pptx(data: bytes) -> ParsedDocument:
    from pptx import Presentation

    prs = Presentation(io.BytesIO(data))
    units = []
    for i, slide in enumerate(prs.slides, 1):
        blocks: list[Block] = []
        title = ""
        try:
            if slide.shapes.title is not None and slide.shapes.title.text.strip():
                title = _clean(slide.shapes.title.text)
                blocks.append(Block("heading", title, level=2))
        except Exception:
            pass
        for shape in slide.shapes:
            if getattr(shape, "has_text_frame", False) and shape.text_frame.text.strip():
                txt = _clean(shape.text_frame.text)
                if txt and txt != title:
                    blocks.append(Block("text", shape.text_frame.text.strip()))
            if getattr(shape, "has_table", False):
                rows = [[_clean(c.text) for c in r.cells] for r in shape.table.rows]
                rows = [r for r in rows if any(r)]
                if rows:
                    blocks.append(Block("table", rows=rows, header=len(rows) > 1))
        try:
            if slide.has_notes_slide and slide.notes_slide.notes_text_frame.text.strip():
                blocks.append(Block("text", "Speaker notes: " + slide.notes_slide.notes_text_frame.text.strip()))
        except Exception:
            pass
        units.append(Unit("slide", i, label=title, blocks=blocks, status="extracted" if blocks else "empty",
                          method="text" if blocks else "empty"))
    title = _clean(prs.core_properties.title or "") or (units[0].label if units else "")
    return ParsedDocument(title=title, file_format="pptx", units=units, expected_units=len(units), extraction_method="python-pptx")


# ---------------------------------------------------------------- Excel

def _col(n: int) -> str:
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def _sheet_unit(index: int, name: str, rows: list[tuple[int, list[str]]], max_cols: int) -> Unit:
    rows = [(r, cells) for r, cells in rows if any(c for c in cells)]
    if not rows:
        return Unit("sheet", index, label=name, status="empty", method="empty")
    width = max(len(c) for _, c in rows)
    grid = [c + [""] * (width - len(c)) for _, c in rows]
    first_row, last_row = rows[0][0], rows[-1][0]
    table = Block("table", rows=[["Row"] + grid[0]] + [[str(r)] + g for (r, _), g in zip(rows[1:], grid[1:])],
                  header=True, cells=f"A{first_row}:{_col(max(width, 1))}{last_row}")
    return Unit("sheet", index, label=name, blocks=[Block("heading", f"Sheet: {name}", level=2), table])


def parse_xlsx(data: bytes) -> ParsedDocument:
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    units = []
    for i, ws in enumerate(wb.worksheets, 1):
        rows = []
        for r_idx, row in enumerate(ws.iter_rows(values_only=True), 1):
            if r_idx > 20000:
                break
            rows.append((r_idx, [_clean(v) if v is not None else "" for v in row]))
        units.append(_sheet_unit(i, ws.title, rows, ws.max_column or 0))
    wb.close()
    return ParsedDocument(title="", file_format="xlsx", units=units, expected_units=len(units), extraction_method="openpyxl")


def parse_xls(data: bytes) -> ParsedDocument:
    import xlrd

    book = xlrd.open_workbook(file_contents=data)
    units = []
    for i in range(book.nsheets):
        sh = book.sheet_by_index(i)
        rows = [(r + 1, [_clean(sh.cell_value(r, c)) for c in range(sh.ncols)]) for r in range(min(sh.nrows, 20000))]
        units.append(_sheet_unit(i + 1, sh.name, rows, sh.ncols))
    return ParsedDocument(title="", file_format="xls", units=units, expected_units=len(units), extraction_method="xlrd")


def parse_csv(data: bytes) -> ParsedDocument:
    text = data.decode("utf-8-sig", errors="replace")
    rows = list(csv.reader(io.StringIO(text)))
    unit = _sheet_unit(1, "CSV", [(i + 1, r) for i, r in enumerate(rows[:20000])], max((len(r) for r in rows), default=0))
    return ParsedDocument(title="", file_format="csv", units=[unit], expected_units=1, extraction_method="csv")


# ---------------------------------------------------------------- text-like

def _text_units(text: str) -> list[Unit]:
    blocks = []
    for para in re.split(r"\n\s*\n", text):
        para = para.strip()
        if not para:
            continue
        m = re.match(r"^(#{1,6})\s+(.*)", para)
        if m:
            blocks.append(Block("heading", m.group(2).strip(), level=len(m.group(1))))
        else:
            blocks.append(Block("text", para))
    return [Unit("section", 1, blocks=blocks, status="extracted" if blocks else "empty", method="text" if blocks else "empty")]


def parse_text(data: bytes, fmt: str = "txt") -> ParsedDocument:
    text = data.decode("utf-8-sig", errors="replace")
    return ParsedDocument(title="", file_format=fmt, units=_text_units(text), expected_units=1, extraction_method="text")


def parse_rtf(data: bytes) -> ParsedDocument:
    from striprtf.striprtf import rtf_to_text

    text = rtf_to_text(data.decode("latin-1", errors="replace"))
    return ParsedDocument(title="", file_format="rtf", units=_text_units(text), expected_units=1, extraction_method="striprtf")


def parse_xml(data: bytes) -> ParsedDocument:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(data, "xml")
    text = "\n".join(t.strip() for t in soup.stripped_strings)
    return ParsedDocument(title="", file_format="xml", units=_text_units(text.replace("\n", "\n\n")), expected_units=1, extraction_method="xml")


def parse_image(data: bytes, fmt: str) -> ParsedDocument:
    """Images are queued for the OCR job (never OCR'd inline, so crawling is not blocked)."""
    from PIL import Image

    Image.open(io.BytesIO(data)).verify()  # reject corrupt images early
    unit = Unit("image", 1, status="needs_ocr", method="empty")
    return ParsedDocument(title="", file_format=fmt, units=[unit], expected_units=1, extraction_method="ocr")


# ---------------------------------------------------------------- legacy formats via LibreOffice

def soffice() -> str | None:
    if settings.soffice_path and Path(settings.soffice_path).exists():
        return settings.soffice_path
    for name in ("soffice", "libreoffice"):
        p = shutil.which(name)
        if p:
            return p
    for p in (r"C:\Program Files\LibreOffice\program\soffice.exe", r"C:\Program Files (x86)\LibreOffice\program\soffice.exe"):
        if Path(p).exists():
            return p
    return None


LEGACY_TARGET = {"doc": "docx", "odt": "docx", "ppt": "pptx", "odp": "pptx", "ods": "xlsx"}


def convert_legacy(data: bytes, fmt: str) -> tuple[bytes, str]:
    exe = soffice()
    if not exe:
        raise RuntimeError(f"legacy .{fmt} needs LibreOffice, which is not installed")
    target = LEGACY_TARGET[fmt]
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / f"input.{fmt}"
        src.write_bytes(data)
        subprocess.run([exe, "--headless", "--norestore", "--convert-to", target, "--outdir", tmp, str(src)],
                       check=True, timeout=120, capture_output=True,
                       env={"HOME": tmp, "PATH": "/usr/bin:/bin", "SystemRoot": "C:\\Windows"} if not exe.endswith(".exe") else None)
        out = Path(tmp) / f"input.{target}"
        if not out.exists():
            raise RuntimeError(f"LibreOffice could not convert .{fmt}")
        return out.read_bytes(), target
