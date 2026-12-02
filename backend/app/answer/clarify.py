"""Evidence-driven clarifying questions ("which academic year / programme / department / semester do you mean?").

The planner says which dimensions the answer depends on that the user did not specify (``plan.varies_by``); the options
offered come only from the official documents actually retrieved, so nothing is hardcoded and nothing absent is offered.
"""
from __future__ import annotations

import logging
import re

from sqlalchemy import text

from app.db.session import session_scope
from app.knowledge import taxonomy as tx
from app.retrieval.orchestrator import Evidence
from app.retrieval.planner import Plan
from app.retrieval.search import Hit

STRONG = 0.5          # rerank score for a passage to count as really answering the question
MAX_OPTIONS = 6
LOG = logging.getLogger("pccoe.clarify")
# words too generic to identify a kind of document by its title
GENERIC_TITLE_WORDS = {"list", "document", "documents", "details", "detail", "official", "information", "info", "pdf",
                       "notice", "report", "data", "pccoe", "college", "students", "student", "the", "and", "for"}
DIMENSIONS = ("academic_year", "programme", "department", "semester")

# question text per dimension and reply language (interface strings, not answers)
ASK = {
    "academic_year": {"en": "The official sources have this for more than one academic year. Which one do you want?",
                      "hinglish": "Official sources mein yeh ek se zyada academic years ke liye hai. Aapko kaunsa year chahiye?",
                      "romanised-mr": "Official sources madhe he ekapeksha jast academic years sathi aahe. Tumhala konta year pahije?",
                      "hi": "आधिकारिक स्रोतों में यह जानकारी एक से अधिक शैक्षणिक वर्षों के लिए है। आपको कौन सा वर्ष चाहिए?",
                      "mr": "अधिकृत स्रोतांमध्ये ही माहिती एकापेक्षा जास्त शैक्षणिक वर्षांसाठी आहे. तुम्हाला कोणते वर्ष हवे आहे?"},
    "programme": {"en": "This differs by programme. Which programme do you mean?",
                  "hinglish": "Yeh programme ke hisaab se alag hai. Aap kaunse programme ki baat kar rahe ho?",
                  "romanised-mr": "He programme nusar vegla aahe. Tumhi kontya programme baddal vicharat aahat?",
                  "hi": "यह प्रोग्राम के अनुसार अलग है। आप किस प्रोग्राम के बारे में पूछ रहे हैं?",
                  "mr": "हे प्रोग्रामनुसार वेगळे आहे. तुम्ही कोणत्या प्रोग्रामबद्दल विचारत आहात?"},
    "department": {"en": "This differs by department. Which department do you mean?",
                   "hinglish": "Yeh department ke hisaab se alag hai. Aapko kaunsa department chahiye?",
                   "romanised-mr": "He department nusar vegla aahe. Tumhala konta department pahije?",
                   "hi": "यह विभाग के अनुसार अलग है। आपको कौन सा विभाग चाहिए?",
                   "mr": "हे विभागानुसार वेगळे आहे. तुम्हाला कोणता विभाग हवा आहे?"},
    "semester": {"en": "This differs by semester. Which semester do you mean?",
                 "hinglish": "Yeh semester ke hisaab se alag hai. Aapko kaunsa semester chahiye?",
                 "romanised-mr": "He semester nusar vegla aahe. Tumhala konta semester pahije?",
                 "hi": "यह सेमेस्टर के अनुसार अलग है। आपको कौन सा सेमेस्टर चाहिए?",
                 "mr": "हे सेमेस्टरनुसार वेगळे आहे. तुम्हाला कोणते सेमेस्टर हवे आहे?"},
}
REPLY_HINT = {"en": "Reply with one of these.", "hinglish": "Inmein se ek reply karo.", "romanised-mr": "Yatil ek reply kara.",
              "hi": "इनमें से एक लिखें।", "mr": "यापैकी एक लिहा."}
REPLY_HINT_YEAR = {"en": "Reply with one of these, or say **latest**.",
                   "hinglish": "Inmein se ek reply karo, ya **latest** likho.",
                   "romanised-mr": "Yatil ek reply kara, kinva **latest** liha.",
                   "hi": "इनमें से एक लिखें, या **latest** लिखें।",
                   "mr": "यापैकी एक लिहा, किंवा **latest** लिहा."}
LATEST = {"en": "latest", "hinglish": "latest", "romanised-mr": "latest", "hi": "नवीनतम", "mr": "नवीनतम"}


def _strong_hits(ev: Evidence) -> list[Hit]:
    seen, out = set(), []
    for g in ev.groups[:1] or []:  # the main sub-question; auxiliary ones (e.g. "whom to contact") never trigger a question
        for h in g.hits[:8]:
            if (h.rerank or 0) >= STRONG and h.chunk_id not in seen:
                seen.add(h.chunk_id)
                out.append(h)
    return out


def _values(h: Hit, dim: str) -> list[str]:
    if dim == "academic_year":
        return list(h.academic_years or [])
    if dim == "department":
        return list(h.departments or [])
    if dim == "semester":
        return [f"Semester {s}" for s in (h.semesters or [])]
    if dim == "programme":
        return tx.find_programmes(f"{h.title} {h.heading}")
    return []


def _years_in_text(text_: str) -> set[int]:
    """Academic years written in any common form (2024-25, 2024-2025, 2024–25) -> their starting years."""
    out = set()
    for m in re.finditer(r"\b((?:19|20)\d\d)\s*[-–/]\s*((?:19|20)?\d\d)\b", text_ or ""):
        start, end = int(m.group(1)), int(m.group(2)[-2:])
        if (start + 1) % 100 == end:
            out.add(start)
    return out


def _title_values(text_: str, dim: str) -> list[str]:
    if dim == "academic_year":
        return tx.find_academic_years(text_)
    if dim == "programme":
        return tx.find_programmes(text_)
    if dim == "department":
        return tx.find_departments(text_)
    return []


def _title_options(plan: Plan, dim: str) -> dict[str, set[int]]:
    """The same kind of document often exists once per year / programme / department ("Academic Calendar ... 2024-25").
    Using the document type the planner identified, find indexed documents whose title names it and read the variants
    from those titles."""
    kinds = [k for k in ((getattr(plan, "entities", None) or {}).get("document_types") or []) if isinstance(k, str)][:3]
    out: dict[str, set[int]] = {}
    for kind in kinds:
        words = [re.sub(r"[^a-z0-9]", "", w) for w in kind.lower().split()]
        words = [w for w in words if len(w) >= 3 and w not in GENERIC_TITLE_WORDS][:3]
        if not words:
            continue
        try:
            with session_scope() as s:
                rows = s.execute(text(
                    "SELECT d.id, d.title, d.academic_year FROM documents d WHERE d.processing_status IN ('indexed','partial') AND "
                    + " AND ".join(f"regexp_replace(lower(d.title), '[^a-z0-9]', '', 'g') LIKE :w{i}" for i in range(len(words)))
                    + " LIMIT 300"), {f"w{i}": f"%{w}%" for i, w in enumerate(words)}).all()
        except Exception as exc:  # an optimisation: never fatal
            LOG.warning("title lookup failed: %s", exc)
            return out
        for r in rows:
            vals = _title_values(r.title or "", dim)
            if dim == "academic_year" and not vals and r.academic_year:
                vals = tx.find_academic_years(r.academic_year)
            if 1 <= len(vals) <= 2:
                for v in vals:
                    out.setdefault(v, set()).add(r.id)
    return out


def _specified(plan: Plan, dim: str) -> bool:
    a = plan.analysis
    return bool({"academic_year": plan.academic_years, "department": plan.departments,
                 "semester": plan.semesters or getattr(a, "year_of_study", None),
                 "programme": getattr(a, "programmes", None)}.get(dim))


def options_for(plan: Plan, ev: Evidence, dim: str) -> list[str]:
    """Distinct values of one dimension among the strong passages; each must come from its own document, and passages
    that span several values at once (a 5-year placement table, a college-wide list) answer every option and are ignored."""
    docs: dict[str, set[int]] = {}
    strong = _strong_hits(ev)
    if any(len(_values(h, dim)) >= 3 or (dim == "academic_year" and len(_years_in_text(h.content)) >= 3) for h in strong[:1]):
        return []  # the best passage already covers the variants side by side (e.g. a year-wise table): just answer
    for h in strong:
        vals = _values(h, dim)
        if 1 <= len(vals) <= 2:
            for v in vals:
                docs.setdefault(v, set()).add(h.document_id)
    for v, ids in _title_options(plan, dim).items():
        docs.setdefault(v, set()).update(ids)
    values = list(docs)
    if len({d for ds in docs.values() for d in ds}) < 2:
        return []
    if dim == "academic_year":
        values.sort(reverse=True)
    elif dim == "semester":
        values.sort(key=lambda v: int(re.sub(r"\D", "", v) or 0))
    return values[:MAX_OPTIONS] if len(values) >= 2 else []


def clarification(plan: Plan, ev: Evidence) -> tuple[str, list[str]] | None:
    """(message, options) when the answer depends on something the user did not say and the sources have several
    variants of it; None otherwise. Never asked on a follow-up turn (that is usually the user's reply to this question)."""
    if plan.is_followup or plan.source != "llm":
        return None
    for dim in [d for d in (plan.varies_by or []) if d in DIMENSIONS]:
        if _specified(plan, dim):
            continue
        opts = options_for(plan, ev, dim)
        if opts:
            lang = plan.language if plan.language in REPLY_HINT else "en"
            shown = [f"{o} ({LATEST[lang]})" if dim == "academic_year" and i == 0 else o for i, o in enumerate(opts)]
            msg = ASK[dim][lang] + "\n\n" + "\n".join(f"- **{o}**" for o in shown) + "\n\n" + (REPLY_HINT_YEAR if dim == "academic_year" else REPLY_HINT)[lang]
            return msg, opts
    return None


def newest_year(plan: Plan) -> str | None:
    """For a "latest" reply: the most recent academic year among official documents of the kind being discussed."""
    years = list(_title_options(plan, "academic_year"))
    return max(years) if years else None
