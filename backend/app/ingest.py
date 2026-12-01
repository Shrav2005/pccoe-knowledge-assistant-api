"""Document parsing, chunking and incremental indexing into SQLite (chunks + FTS5 + embeddings)."""
from __future__ import annotations

import csv
import hashlib
import io
import logging
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote, urlparse

import numpy as np
from bs4 import BeautifulSoup

from . import config, llm, taxonomy
from .db import db

LOG = logging.getLogger("cka.ingest")
INDEX_VERSION = {"value": 0}  # bumped whenever chunks change so the dense matrix is reloaded
_index_lock = threading.Lock()


@dataclass
class Parsed:
    title: str
    kind: str
    pages: list[tuple[int | None, str]] = field(default_factory=list)  # (page number or None, text)
    links: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n\n".join(t for _, t in self.pages)


# ---------------------------------------------------------------- parsing

NOISE_SELECTORS = ["script", "style", "noscript", "svg", "iframe", "form", "button", "header", "footer", "nav"]
NOISE_CLASS_RE = re.compile(r"(^|[\s_-])(nav|navbar|menu|footer|header|breadcrumb|cookie|social|sidebar-menu|top-bar|topbar|marquee-nav)([\s_-]|$)", re.I)


def _table_to_text(table) -> str:
    rows = []
    for tr in table.find_all("tr"):
        cells = [re.sub(r"\s+", " ", c.get_text(" ", strip=True)) for c in tr.find_all(["th", "td"])]
        cells = [c for c in cells if c]
        if cells:
            rows.append(" | ".join(cells))
    return "\n".join(rows)


def parse_html(html: str, url: str) -> Parsed:
    soup = BeautifulSoup(html, "html.parser")
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    links = [a["href"] for a in soup.find_all("a", href=True)]
    for el in soup(NOISE_SELECTORS):
        el.decompose()
    for el in soup.find_all(True, attrs={"class": True}):
        if el.attrs is None:
            continue
        classes = " ".join(el.get("class") or [])
        if NOISE_CLASS_RE.search(classes) and len(el.get_text(" ", strip=True)) < 3000:
            el.decompose()
    for table in soup.find_all("table"):
        table.replace_with(soup.new_string("\n" + _table_to_text(table) + "\n"))
    for br in soup.find_all("br"):
        br.replace_with("\n")
    block_tags = ["p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "tr", "dd", "dt"]
    for tag in soup.find_all(block_tags):
        tag.insert_after("\n")
    for h in soup.find_all(["h1", "h2", "h3", "h4"]):
        text = h.get_text(" ", strip=True)
        if text:
            h.replace_with(f"\n## {text}\n")
    body = soup.body or soup
    text = body.get_text(" ")
    lines = [re.sub(r"[ \t ]+", " ", line).strip() for line in text.splitlines()]
    cleaned, seen_short = [], set()
    for line in lines:
        if not line:
            continue
        if len(line) < 40:  # repeated short lines are usually menus
            if line in seen_short:
                continue
            seen_short.add(line)
        cleaned.append(line)
    if not title:
        h1 = soup.find("h1")
        title = h1.get_text(" ", strip=True) if h1 else url
    return Parsed(title=title[:300], kind="Web page", pages=[(None, "\n".join(cleaned))], links=links)


def parse_pdf(data: bytes) -> Parsed:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    pages = []
    for i, page in enumerate(reader.pages, 1):
        try:
            text = page.extract_text() or ""
        except Exception:  # damaged page streams should not abort the document
            text = ""
        text = re.sub(r"[ \t]+", " ", text)
        text = re.sub(r"\n{3,}", "\n\n", text).strip()
        pages.append((i, text))
    title = ""
    try:
        if reader.metadata and reader.metadata.title:
            title = str(reader.metadata.title)
    except Exception:
        pass
    return Parsed(title=title, kind="PDF", pages=pages)


def parse_docx(data: bytes) -> Parsed:
    import docx

    d = docx.Document(io.BytesIO(data))
    parts = [p.text for p in d.paragraphs if p.text.strip()]
    for table in d.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells if c.text.strip()]
            if cells:
                parts.append(" | ".join(dict.fromkeys(cells)))
    return Parsed(title="", kind="Word document", pages=[(None, "\n".join(parts))])


def parse_pptx(data: bytes) -> Parsed:
    from pptx import Presentation

    prs = Presentation(io.BytesIO(data))
    pages = []
    for i, slide in enumerate(prs.slides, 1):
        parts = []
        for shape in slide.shapes:
            if getattr(shape, "has_text_frame", False) and shape.text_frame.text.strip():
                parts.append(shape.text_frame.text.strip())
            if getattr(shape, "has_table", False):
                for row in shape.table.rows:
                    cells = [c.text.strip() for c in row.cells if c.text.strip()]
                    if cells:
                        parts.append(" | ".join(cells))
        pages.append((i, "\n".join(parts)))
    return Parsed(title="", kind="Presentation", pages=pages)


def parse_xlsx(data: bytes) -> Parsed:
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    parts = []
    for ws in wb.worksheets:
        parts.append(f"## Sheet: {ws.title}")
        for n, row in enumerate(ws.iter_rows(values_only=True)):
            if n > 5000:
                break
            cells = [str(v).strip() for v in row if v is not None and str(v).strip()]
            if cells:
                parts.append(" | ".join(cells))
    return Parsed(title="", kind="Spreadsheet", pages=[(None, "\n".join(parts))])


def parse_text(data: bytes, kind: str = "Text") -> Parsed:
    text = data.decode("utf-8", errors="replace")
    if kind == "CSV":
        rows = list(csv.reader(io.StringIO(text)))
        text = "\n".join(" | ".join(c.strip() for c in r if c.strip()) for r in rows)
    return Parsed(title="", kind=kind, pages=[(None, text)])


def detect_format(url: str, content_type: str, data: bytes) -> str | None:
    path = urlparse(url).path.lower()
    ct = (content_type or "").lower()
    if data[:5] == b"%PDF-" or "pdf" in ct or path.endswith(".pdf"):
        return "pdf"
    if path.endswith(".docx") or "wordprocessingml" in ct:
        return "docx"
    if path.endswith(".pptx") or "presentationml" in ct:
        return "pptx"
    if path.endswith(".xlsx") or "spreadsheetml" in ct:
        return "xlsx"
    if path.endswith(".csv") or "text/csv" in ct:
        return "csv"
    if path.endswith((".txt", ".md")) or ct.startswith("text/plain") or "markdown" in ct:
        return "txt"
    if "html" in ct or path.endswith((".php", ".html", ".htm", "/")) or not ct:
        return "html"
    return None


def parse_document(url: str, content_type: str, data: bytes) -> Parsed | None:
    fmt = detect_format(url, content_type, data)
    if fmt is None:
        return None
    if fmt == "html":
        return parse_html(data.decode("utf-8", errors="replace"), url)
    parsed = {"pdf": parse_pdf, "docx": parse_docx, "pptx": parse_pptx, "xlsx": parse_xlsx,
              "csv": lambda d: parse_text(d, "CSV"), "txt": parse_text}[fmt](data)
    if not parsed.title:
        parsed.title = unquote(Path(urlparse(url).path).name) or url
    return parsed


def extraction_quality(parsed: Parsed) -> str:
    text = parsed.text
    if parsed.kind == "PDF":
        if parsed.pages and sum(len(t) for _, t in parsed.pages) / max(1, len(parsed.pages)) < 60:
            return "low"  # likely a scanned PDF without a text layer
        bad = sum(text.count(ch) for ch in ("�", "\x00")) + sum(1 for ch in text if 0xE000 <= ord(ch) <= 0xF8FF)
        if text and bad / len(text) >= 0.003:
            return "low"
    return "text"


# ---------------------------------------------------------------- chunking

def _split_sentences(paragraph: str) -> list[str]:
    parts = re.split(r"(?<=[.!?।])\s+(?=[A-Z0-9ऀ-ॿ(])", paragraph)
    out = []
    for p in parts:
        while len(p) > config.CHUNK_SIZE:
            cut = p.rfind(" ", 0, config.CHUNK_SIZE)
            cut = cut if cut > config.CHUNK_SIZE // 2 else config.CHUNK_SIZE
            out.append(p[:cut])
            p = p[cut:].strip()
        if p:
            out.append(p)
    return out


def chunk_text(text: str, size: int | None = None, overlap: int | None = None) -> list[str]:
    """Paragraph- and sentence-aligned chunks of at most `size` characters with ~`overlap` characters carried over."""
    size = size or config.CHUNK_SIZE
    overlap = config.CHUNK_OVERLAP if overlap is None else overlap
    units: list[str] = []
    for para in re.split(r"\n\s*\n|\n(?=## )", text):
        para = para.strip()
        if not para:
            continue
        if len(para) <= size:
            units.append(para)
        else:
            lines = para.split("\n")
            buf = ""
            for line in lines:
                if len(line) > size:
                    if buf:
                        units.append(buf)
                        buf = ""
                    units.extend(_split_sentences(line))
                elif len(buf) + len(line) + 1 > size:
                    units.append(buf)
                    buf = line
                else:
                    buf = f"{buf}\n{line}" if buf else line
            if buf:
                units.append(buf)
    chunks: list[str] = []
    current = ""
    for unit in units:
        if current and len(current) + len(unit) + 2 > size:
            chunks.append(current)
            tail = current[-overlap:] if overlap else ""
            if tail and " " in tail:
                tail = tail[tail.find(" ") + 1:]
            current = (tail + "\n" + unit) if tail and len(tail) + len(unit) + 1 <= size else unit
        else:
            current = f"{current}\n\n{unit}" if current else unit
    if current.strip():
        chunks.append(current)
    return [c.strip() for c in chunks if len(c.strip()) >= 20]


# ---------------------------------------------------------------- HOD records

def extract_hod_records(content: str) -> list[dict]:
    text = re.sub(r"\s+", " ", content)
    starts = [m.start() for m in re.finditer(r"\b\d+\s+HOD\s*[-–]\s*", text, flags=re.I)]
    period_match = re.search(r"academic years?\s+(.{1,80}?)(?:\.|$)", text, flags=re.I)
    period = period_match.group(1).strip() if period_match else None
    found = []
    for i, start in enumerate(starts):
        end = starts[i + 1] if i + 1 < len(starts) else min(len(text), start + 300)
        row = text[start:end].strip()
        row = re.split(r"\b(Member|Chairman|Secretary)\b", row, maxsplit=1, flags=re.I)[0].strip()
        label = re.match(r"\d+\s+HOD\s*[-–]\s*", row, flags=re.I)
        person_start = re.search(r"\b(?:Prof|Professor|Dr|Mrs|Mr|Ms)\.?\s*", row)
        if not label or not person_start or person_start.start() <= label.end():
            continue
        department = row[label.end():person_start.start()].strip(" -–:;()")
        person = row[person_start.start():].strip(" -–:;")
        if department and person:
            found.append({"department": department, "person": person, "evidence": row, "academic_period": period})
    return found


def canonical_department(label: str) -> str:
    v = taxonomy.norm(label)
    if "regional" in v:
        if "computer" in v:
            return "Computer Engineering (Regional Language)"
        if "civil" in v:
            return "Civil Engineering (Regional Language)"
    if "vlsi" in v or re.search(r"\bee\b", v):
        return "Electronics Engineering (VLSI Design & Technology)"
    if re.search(r"\bas\s*&\s*h\b|\bash\b", v):
        return "Applied Sciences & Humanities"
    if v.strip() == "it":
        return "Information Technology"
    if re.search(r"\be\s*&\s*tc\b", v):
        return "Electronics & Telecommunication"
    if v.strip() == "mds":
        return "Artificial Intelligence & Data Science"
    if v.strip() == "bvoc":
        return "B.Voc"
    found = taxonomy.find_departments(label)
    return found[0] if found else label.strip()


def reindex_hod(c, source_id: int, content: str, content_hash: str) -> None:
    c.execute("DELETE FROM faculty_roles WHERE source_id=?", (source_id,))
    for r in extract_hod_records(content):
        c.execute(
            "INSERT OR REPLACE INTO faculty_roles(source_id,department,person,role,evidence,academic_period,source_hash) VALUES(?,?,?,?,?,?,?)",
            (source_id, canonical_department(r["department"]), r["person"], "HOD", r["evidence"], r["academic_period"], content_hash),
        )


# ---------------------------------------------------------------- indexing

def _fts_row(chunk: dict) -> tuple:
    return (chunk["text"], chunk["title"], chunk["category"], chunk["department"], chunk["url"].replace("/", " / "), chunk["year"])


def build_chunks(url: str, parsed: Parsed) -> list[dict]:
    category = taxonomy.infer_source_category(url, parsed.title, parsed.text)
    department = taxonomy.infer_source_department(url, parsed.title, parsed.text)
    year = taxonomy.find_academic_year(parsed.title + " " + unquote(url)) or ""
    out = []
    idx = 0
    for page, text in parsed.pages:
        for piece in chunk_text(text):
            out.append({
                "idx": idx, "page": page, "text": piece, "hash": hashlib.sha256(piece.encode()).hexdigest(),
                "title": parsed.title, "url": url, "category": category, "department": department, "year": year,
                "doc_type": parsed.kind,
            })
            idx += 1
    return out


def upsert_source(url: str, parsed: Parsed, *, file_path: str | None = None, origin: str = "crawl",
                  embed_now: bool = True) -> str:
    """Index a parsed document. Returns 'new', 'changed', 'unchanged' or 'empty'."""
    content = parsed.text
    if len(content.strip()) < 40:
        return "empty"
    digest = hashlib.sha256(content.encode()).hexdigest()
    chunks = build_chunks(url, parsed)
    if not chunks:
        return "empty"
    meta = chunks[0]
    with _index_lock, db() as c:
        existing = c.execute("SELECT id,content_hash FROM sources WHERE url=?", (url,)).fetchone()
        quality = extraction_quality(parsed)
        if existing and existing["content_hash"] == digest:
            has_chunks = c.execute("SELECT 1 FROM chunks WHERE source_id=? LIMIT 1", (existing["id"],)).fetchone()
            if has_chunks:
                c.execute("UPDATE sources SET fetched_at=CURRENT_TIMESTAMP, status='indexed', error='' WHERE id=?", (existing["id"],))
                return "unchanged"
        if existing:
            source_id = existing["id"]
            c.execute(
                "UPDATE sources SET title=?,kind=?,content=?,content_hash=?,fetched_at=CURRENT_TIMESTAMP,status='indexed',file_path=COALESCE(?,file_path),"
                "pages=?,extraction_quality=?,category=?,department=?,year=?,origin=?,error='' WHERE id=?",
                (parsed.title, parsed.kind, content, digest, file_path, len(parsed.pages) if parsed.kind != "Web page" else 0, quality,
                 meta["category"], meta["department"], meta["year"], origin, source_id),
            )
            status = "changed"
        else:
            cur = c.execute(
                "INSERT INTO sources(url,title,kind,content,content_hash,file_path,pages,extraction_quality,category,department,year,origin) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (url, parsed.title, parsed.kind, content, digest, file_path, len(parsed.pages) if parsed.kind != "Web page" else 0, quality,
                 meta["category"], meta["department"], meta["year"], origin),
            )
            source_id = cur.lastrowid
            status = "new"
        old = {r["id"]: r for r in c.execute("SELECT rowid,id,hash,embedding FROM chunks WHERE source_id=?", (source_id,))}
        keep_ids = set()
        for ch in chunks:
            cid = hashlib.sha1(f"{url}#{ch['idx']}".encode()).hexdigest()
            keep_ids.add(cid)
            prev = old.get(cid)
            if prev and prev["hash"] == ch["hash"]:
                c.execute("UPDATE chunks SET page=?,title=?,category=?,department=?,year=?,doc_type=?,updated_at=CURRENT_TIMESTAMP WHERE id=?",
                          (ch["page"], ch["title"], ch["category"], ch["department"], ch["year"], ch["doc_type"], cid))
                c.execute("DELETE FROM chunks_fts WHERE rowid=?", (prev["rowid"],))
                c.execute("INSERT INTO chunks_fts(rowid,body,title,category,department,url,year) VALUES(?,?,?,?,?,?,?)", (prev["rowid"], *_fts_row(ch)))
                continue
            if prev:
                c.execute("DELETE FROM chunks_fts WHERE rowid=?", (prev["rowid"],))
                c.execute("DELETE FROM chunks WHERE id=?", (cid,))
            cur = c.execute(
                "INSERT INTO chunks(id,source_id,idx,text,hash,page,title,url,category,department,year,doc_type) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (cid, source_id, ch["idx"], ch["text"], ch["hash"], ch["page"], ch["title"], url, ch["category"], ch["department"], ch["year"], ch["doc_type"]),
            )
            c.execute("INSERT INTO chunks_fts(rowid,body,title,category,department,url,year) VALUES(?,?,?,?,?,?,?)", (cur.lastrowid, *_fts_row(ch)))
        for cid, prev in old.items():
            if cid not in keep_ids:
                c.execute("DELETE FROM chunks_fts WHERE rowid=?", (prev["rowid"],))
                c.execute("DELETE FROM chunks WHERE id=?", (cid,))
        reindex_hod(c, source_id, content, digest)
        INDEX_VERSION["value"] += 1
    if embed_now:
        embed_missing(source_id=source_id)
    return status


def delete_source(url: str) -> None:
    with _index_lock, db() as c:
        row = c.execute("SELECT id FROM sources WHERE url=?", (url,)).fetchone()
        if not row:
            return
        for r in c.execute("SELECT rowid FROM chunks WHERE source_id=?", (row["id"],)).fetchall():
            c.execute("DELETE FROM chunks_fts WHERE rowid=?", (r["rowid"],))
        c.execute("DELETE FROM chunks WHERE source_id=?", (row["id"],))
        c.execute("DELETE FROM faculty_roles WHERE source_id=?", (row["id"],))
        c.execute("DELETE FROM sources WHERE id=?", (row["id"],))
        INDEX_VERSION["value"] += 1


def embed_missing(source_id: int | None = None, limit: int = 5000) -> int:
    """Embed chunks that have no vector yet. Returns the number embedded."""
    if not llm.enabled():
        return 0
    done = 0
    while done < limit:
        with db() as c:
            q = "SELECT id,text,title FROM chunks WHERE embedding IS NULL"
            args: tuple = ()
            if source_id is not None:
                q += " AND source_id=?"
                args = (source_id,)
            rows = c.execute(q + " LIMIT 100", args).fetchall()
        if not rows:
            break
        vectors = llm.embed([r["text"] for r in rows], titles=[r["title"] for r in rows])
        if vectors is None:
            LOG.info("embedding unavailable; %d chunks left without vectors for now", len(rows))
            break
        with _index_lock, db() as c:
            for r, v in zip(rows, vectors):
                c.execute("UPDATE chunks SET embedding=? WHERE id=?", (v.astype(np.float32).tobytes(), r["id"]))
            INDEX_VERSION["value"] += 1
        done += len(rows)
    return done


def rebuild_fts_if_inconsistent() -> bool:
    with db() as c:
        n_chunks = c.execute("SELECT count(*) FROM chunks").fetchone()[0]
        n_fts = c.execute("SELECT count(*) FROM chunks_fts").fetchone()[0]
        if n_chunks == n_fts:
            return False
        LOG.warning("FTS row count %d differs from chunks %d; rebuilding", n_fts, n_chunks)
        c.execute("DELETE FROM chunks_fts")
        for r in c.execute("SELECT rowid,text,title,category,department,url,year FROM chunks").fetchall():
            c.execute("INSERT INTO chunks_fts(rowid,body,title,category,department,url,year) VALUES(?,?,?,?,?,?,?)",
                      (r["rowid"], r["text"], r["title"], r["category"], r["department"], r["url"].replace("/", " / "), r["year"]))
    INDEX_VERSION["value"] += 1
    return True


def migrate_legacy_sources() -> int:
    """Chunk sources stored by the prototype (document-level rows with 'Page N:' markers)."""
    with db() as c:
        rows = c.execute("SELECT s.id,s.url,s.title,s.kind,s.content,s.file_path FROM sources s "
                         "WHERE NOT EXISTS (SELECT 1 FROM chunks WHERE source_id=s.id)").fetchall()
    migrated = 0
    for r in rows:
        parsed = None
        if r["kind"] == "PDF" and r["file_path"] and Path(r["file_path"]).exists():
            try:
                parsed = parse_pdf(Path(r["file_path"]).read_bytes())
                parsed.title = r["title"]
            except Exception:
                parsed = None
        if parsed is None:
            content = r["content"]
            if r["kind"] == "PDF":
                sections = re.findall(r"Page\s+(\d+)\s*:\s*(.*?)(?=\sPage\s+\d+\s*:|$)", content, flags=re.S)
                pages = [(int(p), t.strip()) for p, t in sections] or [(None, content)]
            else:
                pages = [(None, content)]
            parsed = Parsed(title=r["title"], kind=r["kind"], pages=pages)
        with db() as c:
            c.execute("UPDATE sources SET content_hash='' WHERE id=?", (r["id"],))
        if upsert_source(r["url"], parsed, file_path=r["file_path"], embed_now=False) != "empty":
            migrated += 1
    return migrated
