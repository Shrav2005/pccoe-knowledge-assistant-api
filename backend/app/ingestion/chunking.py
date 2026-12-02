"""Structure-aware chunking: heading paths, paragraph/sentence boundaries, table rows with headers, clause references,
page/slide/sheet provenance, and parent (section) / child (retrieval) chunks."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field

from app.core.config import settings
from app.ingestion.types import Block, Unit

CLAUSE_RE = re.compile(
    r"^\s*(?:(?:clause|rule|section|article|regulation|chapter|annexure|appendix)\s+([0-9IVXivx]+(?:\.[0-9]+)*[A-Za-z]?)"
    r"|((?:\d{1,2}\.){1,4}\d{0,2})\s|(\([a-zivx]{1,4}\))\s)", re.I)
SENTENCE_SPLIT = re.compile(r"(?<=[.!?।;])\s+(?=[A-Z0-9ऀ-ॿ(\"'])")


def tokens(text: str) -> int:
    return int(len(re.findall(r"\S+", text)) * 1.3) + 1


@dataclass
class ChunkDraft:
    content: str
    unit_type: str
    unit_number: int | None
    heading: str = ""
    section_ref: str = ""
    level: str = "child"
    parent_key: int | None = None
    meta: dict = field(default_factory=dict)

    @property
    def content_hash(self) -> str:
        return hashlib.sha256(self.content.encode()).hexdigest()

    @property
    def token_count(self) -> int:
        return tokens(self.content)


def _clause(text: str) -> str:
    m = CLAUSE_RE.match(text)
    if not m:
        return ""
    ref = next(g for g in m.groups() if g)
    return ref.strip().rstrip(".")


def _split_text(text: str, max_tok: int) -> list[str]:
    if tokens(text) <= max_tok:
        return [text]
    pieces, buf = [], ""
    for sent in SENTENCE_SPLIT.split(text):
        if tokens(sent) > max_tok:  # pathological: no sentence breaks
            words = sent.split()
            step = int(max_tok / 1.3)
            for i in range(0, len(words), step):
                pieces.append(" ".join(words[i:i + step]))
            continue
        if buf and tokens(buf + " " + sent) > max_tok:
            pieces.append(buf)
            buf = sent
        else:
            buf = f"{buf} {sent}".strip()
    if buf:
        pieces.append(buf)
    return pieces


DATA_CELL = re.compile(r"^[\s\d.,()%₹/+\-–_:]*\d[\s\d.,()%₹/+\-–_:]*$")
WIDE_TABLE = 12


def _clean(c) -> str:
    return re.sub(r"\s+", " ", str(c or "")).strip()


def _wide_table_pieces(rows: list[list[str]], max_tok: int) -> list[str]:
    """Wide tables (cut-offs, intake, fee matrices) lose meaning when flattened: cell 23 of a row means nothing without its
    column. Rebuild column names from (possibly several, merged-cell) header rows, carry row labels down blank cells, and
    emit 'row label — group: column: value' lines, one piece per top-level column group (e.g. per branch)."""
    width = max(len(r) for r in rows)
    rows = [[_clean(c) for c in r] + [""] * (width - len(r)) for r in rows]
    # header rows: the leading rows that are mostly words, not numbers (max 3)
    n_head = 0
    for r in rows[:3]:
        cells = [c for c in r if c]
        if cells and sum(bool(DATA_CELL.match(c)) for c in cells) / len(cells) < 0.3:
            n_head += 1
        else:
            break
    n_head = max(n_head, 1)
    head, body = rows[:n_head], rows[n_head:]
    if not body:
        return []
    # label columns: leading columns whose body values are mostly non-numeric (category names, branch names, ...)
    n_label = 0
    for j in range(min(3, width)):
        vals = [r[j] for r in body if r[j]]
        if vals and sum(bool(DATA_CELL.match(v)) for v in vals) / len(vals) < 0.5:
            n_label += 1
        else:
            break
    # merged header cells span to the right (upper rows only)
    filled = []
    for depth, r in enumerate(head):
        r = list(r)
        if depth < n_head - 1:
            last = ""
            for j in range(n_label, width):
                if r[j]:
                    last = r[j]
                elif last:
                    r[j] = last
        filled.append(r)
    groups = [filled[0][j] if n_head > 1 else "" for j in range(width)]
    leaf = []
    for j in range(width):
        parts = [r[j] for r in (filled[1:] if n_head > 1 else filled) if r[j]]
        leaf.append(" ".join(dict.fromkeys(parts)) or groups[j] or f"column {j + 1}")
    label_name = " / ".join(dict.fromkeys(p for j in range(n_label) for p in (r[j] for r in head) if p))
    # carry row labels down merged (blank) cells
    prev = [""] * n_label
    labelled = []
    for r in body:
        if not any(r[n_label:]):
            continue
        labs = []
        for j in range(n_label):
            if j and r[j - 1] and r[j - 1] != prev[j - 1]:
                labs.append(r[j])  # a new parent label starts a new group: do not inherit the old sub-label
            else:
                labs.append(r[j] or prev[j])
        prev = labs
        labelled.append((" / ".join(l for l in labs if l) or "row", r))
    order = list(dict.fromkeys(groups[j] for j in range(n_label, width)))
    pieces = []
    for g in order:
        cols = [j for j in range(n_label, width) if groups[j] == g]
        intro = f"{label_name} | " if label_name else ""
        head_line = f"{intro}{g + ': ' if g else ''}{', '.join(leaf[j] for j in cols)}"
        buf: list[str] = []
        for lab, r in labelled:
            vals = "; ".join(f"{leaf[j]}: {r[j]}" for j in cols if r[j])
            if not vals:
                continue
            line = f"{lab} — {g + ' — ' if g else ''}{vals}"
            if buf and tokens("\n".join([head_line] + buf + [line])) > max_tok:
                pieces.append("\n".join([head_line] + buf))
                buf = []
            buf.append(line)
        if buf:
            pieces.append("\n".join([head_line] + buf))
    return pieces


def _table_pieces(block: Block, max_tok: int) -> list[str]:
    rows = block.rows or []
    if not rows:
        return []
    if max(len(r) for r in rows) > WIDE_TABLE and len(rows) >= 2:
        wide = _wide_table_pieces(rows, max_tok)
        if wide:
            cells = f" (cells {block.cells})" if block.cells else ""
            return [p + cells if cells and i == 0 else p for i, p in enumerate(wide)]
    header = rows[0] if block.header else None
    body = rows[1:] if header else rows
    head_line = " | ".join(header) if header else ""
    pieces, buf = [], []
    for row in body:
        if header and len(header) == len(row) and len(header) <= 12:
            line = "; ".join(f"{h}: {v}" for h, v in zip(header, row) if v) if any(header) else " | ".join(row)
        else:
            line = " | ".join(row)
        candidate = "\n".join(([head_line] if head_line else []) + buf + [line])
        if buf and tokens(candidate) > max_tok:
            pieces.append("\n".join(([head_line] if head_line else []) + buf))
            buf = [line]
        else:
            buf.append(line)
    if buf or head_line:
        pieces.append("\n".join(([head_line] if head_line else []) + buf))
    cells = f" (cells {block.cells})" if block.cells else ""
    return [p + cells if cells and i == 0 else p for i, p in enumerate(pieces)]


def chunk_units(units: list[Unit]) -> list[ChunkDraft]:
    target, max_tok, overlap = settings.chunk_target_tokens, settings.chunk_max_tokens, settings.chunk_overlap_tokens
    out: list[ChunkDraft] = []
    seen: set[str] = set()

    for unit in units:
        if not unit.blocks:
            continue
        path: list[tuple[int, str]] = []
        if unit.label and unit.unit_type in ("sheet", "slide"):
            path = [(1, unit.label)]
        sections: list[tuple[str, list[Block]]] = []
        current: list[Block] = []
        current_heading = " > ".join(h for _, h in path)

        for b in unit.blocks:
            if b.kind == "heading":
                if current:
                    sections.append((current_heading, current))
                    current = []
                path = [(lvl, h) for lvl, h in path if lvl < b.level] + [(b.level, b.text)]
                current_heading = " > ".join(h for _, h in path)[-300:]
                continue
            current.append(b)
        if current:
            sections.append((current_heading, current))

        for heading, blocks in sections:
            section_text = "\n\n".join(b.render() for b in blocks).strip()
            if not section_text:
                continue
            parent_key = None
            if tokens(section_text) > target * 1.5:
                # Parent chunk keeps the whole section (bounded) for context expansion.
                parent_text = section_text if tokens(section_text) <= 1600 else section_text[:9000]
                parent = ChunkDraft(parent_text, unit.unit_type, unit.number, heading, _clause(section_text), level="parent")
                out.append(parent)
                parent_key = len(out) - 1
            pieces: list[str] = []
            piece_meta: list[dict] = []
            buf = ""
            for b in blocks:
                if b.kind == "table":
                    if buf:
                        pieces.append(buf)
                        piece_meta.append({})
                        buf = ""
                    table_pieces = _table_pieces(b, max_tok)
                    pieces.extend(table_pieces)
                    headers = [h for h in (b.rows[0] if b.header and b.rows else []) if h]
                    piece_meta.extend({
                        "table": True,
                        "table_headers": headers,
                        "table_range": b.cells or "",
                        "low_confidence": unit.status == "low_confidence",
                    } for _ in table_pieces)
                    continue
                for part in _split_text(b.render(), max_tok):
                    if buf and tokens(buf + "\n" + part) > target:
                        pieces.append(buf)
                        piece_meta.append({})
                        tail = " ".join(buf.split()[-int(overlap / 1.3):]) if overlap and b.kind == "text" else ""
                        buf = (tail + " … " + part) if tail and tokens(tail + part) <= max_tok else part
                    else:
                        buf = f"{buf}\n{part}" if buf else part
            if buf:
                pieces.append(buf)
                piece_meta.append({})
            for p, meta in zip(pieces, piece_meta):
                p = p.strip()
                if len(p) < 15:
                    continue
                h = hashlib.sha256(p.encode()).hexdigest()
                if h in seen:
                    continue
                seen.add(h)
                out.append(ChunkDraft(p, unit.unit_type, unit.number, heading, _clause(p), parent_key=parent_key, meta=meta))
    return out
