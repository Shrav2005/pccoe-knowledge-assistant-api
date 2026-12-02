"""Format-neutral representation of an extracted document: units (page/slide/sheet/section) made of typed blocks."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Block:
    kind: str                      # heading | text | list | table
    text: str = ""
    level: int = 0                 # heading level (1 = top)
    rows: list[list[str]] | None = None   # tables: first row is the header when header=True
    header: bool = False
    cells: str = ""                # spreadsheet cell range for provenance, e.g. "A1:F40"

    def render(self) -> str:
        if self.kind == "table" and self.rows:
            return "\n".join(" | ".join(c for c in row) for row in self.rows)
        if self.kind == "heading":
            return f"{'#' * min(max(self.level, 1), 4)} {self.text}"
        return self.text


@dataclass
class Unit:
    unit_type: str                 # page | slide | sheet | section | image
    number: int
    label: str = ""
    blocks: list[Block] = field(default_factory=list)
    method: str = "text"           # text | ocr | text+ocr | rendered | empty
    ocr_confidence: float | None = None
    status: str = "extracted"      # extracted | empty | needs_ocr | failed | low_confidence
    error: str | None = None

    @property
    def text(self) -> str:
        return "\n\n".join(b.render() for b in self.blocks if b.render().strip())


@dataclass
class ParsedDocument:
    title: str
    file_format: str
    units: list[Unit]
    expected_units: int
    extraction_method: str
    links: list[tuple[str, str]] = field(default_factory=list)
    canonical: str | None = None
    meta: dict = field(default_factory=dict)
    rendered_html: str | None = None

    @property
    def text(self) -> str:
        return "\n\n".join(u.text for u in self.units)


_INVISIBLE = dict.fromkeys([0x200B, 0x200C, 0x200D, 0x2060, 0xFEFF, 0x00AD, 0x180E], None)


def strip_invisible(s: str) -> str:
    """Remove zero-width / soft-hyphen characters that some PDF generators glue to every word (they break search)."""
    return s.translate(_INVISIBLE) if s else s
