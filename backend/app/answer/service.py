"""Question → answer orchestration with timings, caching, role verification and grounded generation."""
from __future__ import annotations

import logging
import re
import time

from sqlalchemy import text

from app.answer import citations as cit
from app.answer import generator as gen
from app.cache.redis_cache import cache, key_for
from app.core.config import settings
from app.db.models import QueryLog
from app.db.session import session_scope
from app.knowledge import taxonomy as tx
from app.providers import llm
from app.retrieval import query as qmod
from app.retrieval import search

LOG = logging.getLogger("pccoe.service")

SMALL_TALK = {
    "greeting": "Hi! I'm the {college} Knowledge Assistant. Ask me about admissions, fees, departments and HODs, syllabus, exams and "
                "timetables, attendance rules, scholarships, placements, clubs, notices or contacts — I answer from official {college} "
                "sources and cite them.",
    "thanks": "You're welcome! Ask anytime.",
    "bye": "Goodbye! Come back whenever you have a question about {college}.",
    "ack": "Great — what else would you like to know about {college}?",
    "identity": "I answer questions about {college} using only its official website and documents, and every answer links to the "
                "exact page or PDF page it came from. Try *“Who is the HOD of Mechanical Engineering?”*, *“When do Semester VII "
                "exams begin?”* or *“What is the attendance requirement?”*. I understand English, Hindi, Marathi and Hinglish.",
}
COLLEGE_CUES = re.compile(r"\b(college|pccoe|campus|department|dept|branch|semester|sem|exam|admission|hostel|fees?|hod|faculty|placement|"
                          r"syllabus|student|principal|director|club|notice|scholarship|library|canteen|course|programme|program|attendance)\b", re.I)


def _result(answer: str, citations: list | None = None, **meta) -> dict:
    return {"answer": answer, "citations": citations or [], "meta": meta}


# ---------------------------------------------------------------- verified roles

def role_answer(a: qmod.QueryAnalysis) -> dict | None:
    with session_scope() as s:
        rows = s.execute(text(
            "SELECT f.person, f.role, f.academic_period, f.evidence, f.unit_number, f.department_label, dep.name AS department, "
            "d.title, d.original_url, d.file_format, d.processed_at, c.id AS chunk_id "
            "FROM faculty_roles f JOIN departments dep ON dep.id = f.department_id JOIN documents d ON d.id = f.document_id "
            "LEFT JOIN chunks c ON c.id = f.chunk_id "
            "WHERE dep.name = ANY(:depts) AND f.role = 'HOD' AND d.processing_status IN ('indexed','partial') "
            "ORDER BY dep.name, d.processed_at DESC"), {"depts": a.departments}).all()
    if not rows:
        return None
    from app.knowledge.entities import person_key

    def authority(r) -> int:
        u = f"{r.original_url} {r.title}".lower()
        if "academic-council" in u or "academic council" in u:
            return 3
        if re.search(r"hod|desk|about|faculty|staff|people", u) and not re.search(r"activit|event|news|achievement|report|spectrum|gallery|club", u):
            return 2
        return 1

    lines, citations, by_dept = [], [], {}
    for r in rows:
        by_dept.setdefault(r.department, []).append(r)
    for dept, all_items in by_dept.items():
        top = max(authority(i) for i in all_items)
        items = [i for i in all_items if authority(i) == top]
        groups: dict[str, list] = {}
        for i in items:
            groups.setdefault(person_key(i.person), []).append(i)
        names = [max((re.sub(r"\s+", " ", i.person) for i in g), key=len) for g in groups.values()]
        items = [i for g in groups.values() for i in g]
        refs = []
        for i in items[:3]:
            page = i.unit_number if i.file_format == "pdf" else None
            url = i.original_url + (f"#page={page}" if page else "")
            if not any(c["url"] == url for c in citations):
                citations.append({"ref": len(citations) + 1, "title": i.title, "url": url, "source_url": i.original_url, "format": i.file_format,
                                  "page": page, "location": f"Page {page}" if page else None, "section": None, "heading": None,
                                  "snippet": i.evidence[:280], "chunk_id": i.chunk_id})
            refs.append(next(c["ref"] for c in citations if c["url"] == url))
        marks = "".join(f"[{r}]" for r in dict.fromkeys(refs))
        period = next((i.academic_period for i in items if i.academic_period), None)
        when = f" (academic years {period})" if period else ""
        source_kind = {3: "the Academic Council record", 2: "the department's official page", 1: "a department activity report"}[top]
        if len(names) == 1:
            lines.append(f"**{names[0]}** is listed as Head of Department, **{dept}**{when}, in {source_kind}. {marks}")
            if top == 1:
                lines.append("_This comes from an event report, which may be dated — please confirm the current HOD with the department._")
        else:
            lines.append(f"Official sources list different names for the HOD of **{dept}**: " + "; ".join(f"**{n}**" for n in names) +
                         f". {marks} The sources may be from different periods — please confirm with the department office.")
    return _result("\n\n".join(lines), citations, route="verified-role", grounded=True)


# ---------------------------------------------------------------- main

def answer(question: str, history: list[str] | None = None, user_id: int | None = None) -> dict:
    history = history or []
    t0 = time.perf_counter()
    timings: dict[str, float] = {}
    a = qmod.analyze(question, history)
    timings["understand_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    college = settings.college_name

    if a.small_talk:
        res = _result(SMALL_TALK[a.small_talk].format(college=college), route="small-talk", grounded=False)
        return _finish(res, a, timings, t0, user_id)

    akey = key_for("answer-v1", cache.kb_version(), tx.norm(a.original), a.language)
    if not a.is_followup:
        hit = cache.get_json("answer", akey)
        if hit:
            hit["meta"]["cache"] = "hit"
            return _finish(hit, a, timings, t0, user_id, cache_hit=True)

    if llm.enabled() and (a.clarification or qmod.needs_planner(a)):
        t = time.perf_counter()
        qmod.apply_plan(a, qmod.plan(a, history))  # one lightweight call, only when the rules are not enough
        timings["planner_ms"] = round((time.perf_counter() - t) * 1000, 1)
    if a.clarification:
        return _finish(_result(a.clarification, route="clarify", grounded=False), a, timings, t0, user_id)

    if a.primary_topic == "hod" and set(a.own_topics) <= {"hod", "faculty"} and a.departments and not a.is_comparison:  # "HOD email" -> full search
        res = role_answer(a)
        if res:
            if a.language != "en" and llm.enabled():
                try:
                    res["answer"], _ = llm.generate(f"Translate into {tx.LANGUAGE_NAMES[a.language]}. Keep names, markdown and [n] markers unchanged:\n\n"
                                                    + res["answer"], models=settings.gemini_planner_models, max_tokens=500, deadline_s=10)
                except llm.LLMUnavailable:
                    pass
            if not a.is_followup:
                cache.set_json("answer", akey, res, settings.cache_answer_ttl_s)
            return _finish(res, a, timings, t0, user_id)

    queries = qmod.search_queries(a)
    r = search.retrieve(a, queries)
    timings.update(r.timings)
    if not r.confident and not a.planner and llm.enabled():
        # second pass: let the planner fix spelling / rephrase (e.g. "ditributed system syllabus"), then search again
        t = time.perf_counter()
        qmod.apply_plan(a, qmod.plan(a, history))
        timings["planner_ms"] = round((time.perf_counter() - t) * 1000, 1)
        if a.search_queries:
            queries = qmod.search_queries(a)
            r2 = search.retrieve(a, queries)
            timings["retrieval_retry_ms"] = r2.timings.get("retrieval_total_ms")
            if r2.confident or (r2.hits and not r.hits):
                r = r2
    debug = {"queries": queries, "confident": r.confident, "top_score": round(r.top_score, 3), "coverage": round(r.coverage, 3),
             "retrieval_cache": r.cache_hit, "planner": bool(a.planner)}

    if not r.confident:
        no_cue = not a.own_topics and not a.departments and not COLLEGE_CUES.search(question) and \
            (a.planner or {}).get("topic") in ("non_college", None) and llm.enabled()
        if no_cue and (a.planner or {}).get("topic") == "non_college":
            try:
                t = time.perf_counter()
                txt, model = llm.generate(question, system=f"You help students of {settings.college_full_name}. This question is not about the "
                                          f"college: answer briefly in {tx.LANGUAGE_NAMES.get(a.language, 'English')} and never state college-specific facts.",
                                          temperature=0.4, max_tokens=700, deadline_s=20)
                timings["generation_ms"] = round((time.perf_counter() - t) * 1000, 1)
                res = _result(txt + "\n\n*General answer — not from official college sources.*", route="general", grounded=False, model=model, **debug)
                return _finish(res, a, timings, t0, user_id)
            except llm.LLMUnavailable:
                pass
        # Soft gate: plausible evidence goes to the model, which must answer only from it or reply NOT_IN_SOURCES
        # (and every citation is validated). Refuse up front only when nothing relevant was retrieved.
        plausible = bool(r.hits) and llm.enabled() and (r.coverage >= 0.34 or max((h.rerank or 0) for h in r.hits[:5]) >= 0.01)
        if not plausible:
            return _finish(_abstain(a, r.hits, r.reason, debug), a, timings, t0, user_id)
        debug["soft_gate"] = True

    evidence = r.hits
    t = time.perf_counter()
    composed, model = gen.compose(a, evidence, history)
    timings["generation_ms"] = round((time.perf_counter() - t) * 1000, 1)
    route = "rag"
    if composed is not None and "NOT_IN_SOURCES" in composed:
        return _finish(_abstain(a, evidence, "model found no support in the retrieved passages", debug), a, timings, t0, user_id)
    if composed is None:
        composed = gen.extractive(a, evidence)
        route = "rag-extractive"
        if not composed:
            return _finish(_abstain(a, evidence, "no extractable lines", debug), a, timings, t0, user_id)
    t = time.perf_counter()
    text_, cites, report = cit.validate(composed, evidence)
    timings["citation_ms"] = round((time.perf_counter() - t) * 1000, 1)
    grounded = bool(cites)
    if not cites:
        cites = [cit.citation_for(h, i) for i, h in enumerate({h.url: h for h in evidence[:3]}.values(), 1)]
        text_ += "\n\n*The answer above could not be tied to specific passages; sources consulted are listed below.*"
    res = _result(text_, cites, route=route, grounded=grounded, model=model, citation_report=report, **debug)
    if route == "rag" and grounded and not a.is_followup and report["unsupported_numbers"] == 0:  # never cache fallback answers
        cache.set_json("answer", akey, res, settings.cache_answer_ttl_s)
    return _finish(res, a, timings, t0, user_id, citation_failures=report["invalid_markers"] + report["unsupported_numbers"])


def _abstain(a: qmod.QueryAnalysis, related: list, reason: str, debug: dict) -> dict:
    kind = gen.diagnose_missing(a)
    topic = a.primary_topic
    lead = gen.MISSING_TEXT[kind].format(college=settings.college_name)
    if topic in ("fees", "hod", "faculty") and kind == "not_retrieved":
        lead += " I won't substitute information for a different category, department or person."
    msg = lead + " Please confirm with the college office, or try adding the department, programme, semester or academic year."
    citations = []
    for h in related[:3]:
        if h.url not in {c["source_url"] for c in citations}:
            citations.append(cit.citation_for(h, len(citations) + 1))
    if citations:
        msg += "\n\nThese official pages may be related (not verified as answering your question):"
    return _result(msg, citations, route="abstain", grounded=False, missing=kind, reason=reason, related_only=True, **debug)


def _finish(res: dict, a: qmod.QueryAnalysis, timings: dict, t0: float, user_id: int | None, cache_hit: bool = False,
            citation_failures: int = 0) -> dict:
    total = round((time.perf_counter() - t0) * 1000)
    timings["total_ms"] = total
    res["meta"]["timings"] = timings
    res["meta"]["language"] = a.language
    try:
        with session_scope() as s:
            s.add(QueryLog(user_id=user_id, question=a.original[:2000], route=res["meta"].get("route", "?"),
                           grounded=bool(res["meta"].get("grounded")), cache_hit=cache_hit, citation_count=len(res["citations"]),
                           citation_failures=citation_failures, timings=timings, total_ms=total))
    except Exception:
        LOG.exception("query log failed")
    return res
