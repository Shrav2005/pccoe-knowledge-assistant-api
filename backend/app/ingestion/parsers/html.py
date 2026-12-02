"""HTML → structured blocks (headings, paragraphs, lists, tables with headers), boilerplate removed."""
from __future__ import annotations

import re

from bs4 import BeautifulSoup, Comment, Declaration, Doctype, NavigableString, ProcessingInstruction, Tag

from app.ingestion.types import strip_invisible, Block, ParsedDocument, Unit

REMOVE_TAGS = ["script", "style", "noscript", "svg", "canvas", "iframe", "form", "button", "select", "input", "nav", "footer", "template"]
BOILERPLATE = re.compile(r"(^|[\s_-])(nav|navbar|navigation|menu|mega-?menu|footer|breadcrumbs?|cookie|social|share|top-?bar|"
                         r"header-top|site-header|sidebar-menu|copyright|marquee|modal|popup|skip-link|accessibility)([\s_-]|$)", re.I)
BLOCK_TAGS = {"p", "div", "section", "article", "main", "li", "dd", "dt", "blockquote", "pre", "address", "figcaption", "td", "th", "span"}
HEADINGS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}


def _clean(text: str) -> str:
    text = strip_invisible(str(text) if text is not None else "")
    return re.sub(r"[ \t ​]+", " ", text).strip()


def _table_rows(table: Tag) -> tuple[list[list[str]], bool]:
    rows: list[list[str]] = []
    header = False
    for i, tr in enumerate(table.find_all("tr")):
        cells = tr.find_all(["th", "td"])
        row = []
        for c in cells:
            txt = _clean(c.get_text(" ", strip=True))
            span = int(c.get("colspan", 1) or 1) if str(c.get("colspan", "1")).isdigit() else 1
            row.extend([txt] * min(span, 10))
        if any(row):
            rows.append(row)
            if i == 0 and (tr.find("th") or tr.find_parent("thead")):
                header = True
    if rows and not header and len(rows) > 2:
        first = rows[0]
        header = all(c and not re.search(r"\d{3,}", c) for c in first) and len(first) > 1
    return rows, header


def _strip_boilerplate(soup: BeautifulSoup) -> None:
    for c in soup.find_all(string=lambda s: isinstance(s, (Comment, Declaration, Doctype, ProcessingInstruction))):
        c.extract()
    for el in soup(REMOVE_TAGS):
        el.decompose()
    for el in soup.find_all("header"):
        if len(el.get_text(" ", strip=True)) < 2500 or el.find("nav"):
            el.decompose()
    for el in soup.find_all(True):
        if getattr(el, "decomposed", False) or el.attrs is None:
            continue
        attrs = el.attrs or {}
        ident = " ".join(attrs.get("class") or []) + " " + str(attrs.get("id") or "") + " " + str(attrs.get("role") or "")
        if BOILERPLATE.search(ident) and len(el.get_text(" ", strip=True)) < 4000:
            el.decompose()


def html_to_blocks(html: str) -> tuple[str, list[Block]]:
    soup = BeautifulSoup(html, "lxml")
    title = _clean(soup.title.get_text(" ", strip=True)) if soup.title else ""
    _strip_boilerplate(soup)
    root = soup.find("main") or soup.find(attrs={"role": "main"}) or soup.body or soup
    blocks: list[Block] = []
    buf: list[str] = []

    def flush() -> None:
        text = _clean(" ".join(buf))
        buf.clear()
        if text:
            blocks.append(Block("text", text))

    def walk(node) -> None:
        for child in list(node.children):
            if isinstance(child, (Comment, Declaration, Doctype, ProcessingInstruction)):
                continue
            if isinstance(child, NavigableString):
                if child.parent and child.parent.name not in ("script", "style"):
                    s = str(child)
                    if s.strip():
                        buf.append(s)
                continue
            if not isinstance(child, Tag):
                continue
            name = child.name
            if name in HEADINGS:
                flush()
                text = _clean(child.get_text(" ", strip=True))
                if text:
                    blocks.append(Block("heading", text, level=HEADINGS[name]))
            elif name == "table":
                flush()
                rows, header = _table_rows(child)
                if rows:
                    blocks.append(Block("table", rows=rows, header=header))
            elif name in ("ul", "ol"):
                flush()
                items = [_clean(li.get_text(" ", strip=True)) for li in child.find_all("li", recursive=False)]
                items = [i for i in items if i]
                if items:
                    blocks.append(Block("list", "\n".join(f"- {i}" for i in items)))
            elif name == "br":
                flush()
            elif name in BLOCK_TAGS - {"span", "td", "th"}:
                flush()
                walk(child)
                flush()
            else:
                walk(child)

    walk(root)
    flush()
    # drop exact duplicate short blocks (repeated widgets)
    seen, out = set(), []
    for b in blocks:
        key = (b.kind, b.render()[:300])
        if b.kind != "heading" and len(b.render()) < 200 and key in seen:
            continue
        seen.add(key)
        out.append(b)
    if not title:
        h1 = next((b.text for b in out if b.kind == "heading"), "")
        title = h1
    return title, out


def text_length(blocks: list[Block]) -> int:
    return sum(len(b.render()) for b in blocks)


def parse_html(html: str, url: str) -> ParsedDocument:
    title, blocks = html_to_blocks(html)
    unit = Unit("section", 1, label=title, blocks=blocks, method="text", status="extracted" if blocks else "empty")
    return ParsedDocument(title=title or url, file_format="html", units=[unit], expected_units=1, extraction_method="html")
