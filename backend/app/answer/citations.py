"""Citation validation: markers must reference supplied evidence; numeric claims must appear in a cited passage."""
from __future__ import annotations

import re

from app.retrieval.search import Hit

MARKER = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\](?!\()")
NUMBER = re.compile(r"(?<![\w.])(?:₹|rs\.?\s*)?\d[\d,]*(?:\.\d+)?%?", re.I)


DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")


def _norm_num(s: str) -> str:
    return re.sub(r"[^0-9.%]", "", s.translate(DEVANAGARI_DIGITS)).rstrip(".")


def _rounded_forms(nums: set[str]) -> set[str]:
    """A passage value 98.9251126 legitimately appears in an answer as 98.93 / 98.9 / 99: accept correct roundings
    (never other numbers)."""
    out: set[str] = set()
    for n in nums:
        v = n.rstrip("%")
        if "." not in v:
            continue
        try:
            f = float(v)
        except ValueError:
            continue
        decimals = len(v.split(".")[1])
        for d in range(0, min(decimals, 4)):
            out.add(f"{f:.{d}f}")
    return out


def citation_for(h: Hit, ref: int) -> dict:
    page = h.unit_number if h.unit_type in ("page", "slide", "sheet", "image") else None
    anchor = f"#page={page}" if page and h.file_format == "pdf" else ""
    location = {"page": "Page", "slide": "Slide", "sheet": "Sheet", "image": "Image"}.get(h.unit_type)
    return {"ref": ref, "title": h.title or h.url, "url": h.url + anchor, "source_url": h.url, "format": h.file_format,
            "page": page, "location": f"{location} {page}" if location and page else None, "section": h.section_ref or None,
            "heading": h.heading or None, "snippet": re.sub(r"\s+", " ", h.content)[:280], "chunk_id": h.chunk_id}


def validate(answer: str, evidence: list[Hit]) -> tuple[str, list[dict], dict]:
    """Return (answer with renumbered markers, citations, report)."""
    report = {"invalid_markers": 0, "unsupported_numbers": 0, "sentences_checked": 0, "details": []}
    used: list[int] = []
    for m in MARKER.finditer(answer):
        for n in re.findall(r"\d+", m.group(1)):
            k = int(n)
            if 1 <= k <= len(evidence):
                if k not in used:
                    used.append(k)
            else:
                report["invalid_markers"] += 1
    key_map: dict[tuple, int] = {}
    old_to_new: dict[int, int] = {}
    citations: list[dict] = []
    for k in used:
        h = evidence[k - 1]
        key = (h.url, h.unit_number)
        if key not in key_map:
            key_map[key] = len(citations) + 1
            citations.append(citation_for(h, key_map[key]))
        old_to_new[k] = key_map[key]

    # numeric support check, sentence by sentence. Today's date and the current/previous academic year are given to the
    # model by the prompt (e.g. "2026-27 data is not published yet"), so they are supported without a passage.
    from app.retrieval.planner import academic_calendar

    calendar = {_norm_num(x) for x in re.findall(r"\d+", " ".join(academic_calendar()))}
    calendar |= {y[:4] for y in calendar if len(y) == 4} | {str(int(y) + 1) for y in calendar if len(y) == 4}

    def check_sentence(sentence: str) -> str:
        refs = [int(n) for m in MARKER.finditer(sentence) for n in re.findall(r"\d+", m.group(1))]
        refs = [r for r in refs if 1 <= r <= len(evidence)]
        nums = [_norm_num(x) for x in NUMBER.findall(MARKER.sub("", sentence))]
        nums = [n for n in nums if len(n.replace(".", "").replace("%", "")) >= 2]
        if not refs or not nums:
            return sentence
        report["sentences_checked"] += 1
        # numbers may legitimately come from the passage header too (page number, clause/section, academic year, title)
        pool = " ".join(f"{evidence[r - 1].content} {evidence[r - 1].context} {evidence[r - 1].title} {evidence[r - 1].heading} "
                        f"{evidence[r - 1].unit_number or ''} {evidence[r - 1].section_ref} {' '.join(evidence[r - 1].academic_years)}"
                        for r in refs)
        pool_nums = {_norm_num(x) for x in NUMBER.findall(pool)}
        pool_digits = re.sub(r"[^\d]", "", pool)
        rounded = _rounded_forms(pool_nums)
        missing = [n for n in nums if n not in pool_nums and n.replace(".", "").replace("%", "") not in pool_digits
                   and n.rstrip("%") not in rounded and n not in calendar]
        if missing:
            report["unsupported_numbers"] += len(missing)
            report["details"].append({"numbers": missing[:5], "refs": refs[:6], "sentence": sentence[:160]})
            return sentence.rstrip() + " *(⚠ not verified in the cited source)*"
        return sentence

    lines = []
    for line in answer.split("\n"):
        parts = re.split(r"(?<=[.!?])\s+(?=[A-Z*\[(])", line) if not line.lstrip().startswith("|") else [line]
        lines.append(" ".join(check_sentence(p) for p in parts) if not line.lstrip().startswith("|") else check_sentence(line))
    answer = "\n".join(lines)

    def repl(m: re.Match) -> str:
        out = []
        for n in re.findall(r"\d+", m.group(1)):
            new = old_to_new.get(int(n))
            if new and new not in out:
                out.append(new)
        return "".join(f"[{n}]" for n in out)

    # quotations must appear verbatim (ignoring whitespace/case) in the passages
    corpus = re.sub(r"\s+", " ", " ".join(h.content + " " + h.context for h in evidence)).lower()
    report["quotes_checked"] = report["unverified_quotes"] = 0
    # a quotation is a quoted span on one line, without markdown or citation markers inside it
    for qm in re.finditer(r"[\"“]([^\"”\n\[\]*`|]{15,300})[\"”]", answer):
        report["quotes_checked"] += 1
        if re.sub(r"\s+", " ", qm.group(1)).lower().strip(" .,") not in corpus:
            report["unverified_quotes"] += 1
            report["details"].append({"quote": qm.group(1)[:160]})

    answer = MARKER.sub(repl, answer)
    answer = re.sub(r"(\[\d+\])(?:\s*\1)+", r"\1", answer)  # [1][1] -> [1]
    answer = re.sub(r"[ \t]+([.,;:])", r"\1", answer).strip()
    return answer, citations, report
