"""Question → answer orchestration.

understand + generate queries (planner) → multi-query hybrid retrieval with evidence map (orchestrator) → soft evidence gate
→ grounded composition (Gemini) → formatting → validation (citations, numbers, quotes, sub-question coverage) → response.
Every stage is timed and a diagnostic trace is stored for administrators.
"""
from __future__ import annotations

import logging
import re
import time

from app.answer import citations as cit
from app.answer import generator as gen
from app.cache.redis_cache import cache, key_for
from app.core.config import settings
from app.db.models import QueryLog
from app.db.session import session_scope
from app.knowledge import taxonomy as tx
from app.providers import llm
from app.answer import clarify
from app.retrieval import orchestrator, planner
from app.retrieval.query import small_talk_kind

LOG = logging.getLogger("pccoe.service")

SMALL_TALK = {
    "greeting": "Hi! I'm the {college} Knowledge Assistant. Ask me anything about {college} — admissions, fees, departments and "
                "faculty, syllabus, exams and timetables, rules, scholarships, placements, clubs, notices or contacts. I answer "
                "from official {college} sources and cite them.",
    "thanks": "You're welcome! Ask anytime.",
    "bye": "Goodbye! Come back whenever you have a question about {college}.",
    "ack": "Great — what else would you like to know about {college}?",
    "identity": "I answer questions about {college} using only its official websites and documents, and every answer links to "
                "the exact page or PDF page it came from. I understand English, Hindi, Marathi and Hinglish, spelling mistakes "
                "and follow-up questions.",
}


def _result(answer: str, citations: list | None = None, **meta) -> dict:
    return {"answer": answer, "citations": citations or [], "meta": meta}


def answer(question: str, history: list[str] | None = None, user_id: int | None = None) -> dict:
    history = history or []
    t0 = time.perf_counter()
    timings: dict = {}
    trace: dict = {"question": question}

    kind = small_talk_kind(question)
    if kind:
        return _finish(_result(SMALL_TALK[kind].format(college=settings.college_name), route="small-talk",
                               evidence_status="none"), question, timings, t0, user_id, trace)

    akey = key_for("answer-v2", cache.kb_version(), question.strip().casefold(), history[-2:])
    hit = cache.get_json("answer", akey)
    if hit:
        hit["meta"]["cache"] = "hit"
        trace["cache"] = "hit"
        return _finish(hit, question, timings, t0, user_id, trace, cache_hit=True)

    # 1. understanding + query generation
    plan = planner.build_plan(question, history)
    timings["planner_ms"] = plan.planner_ms
    if plan.analysis.is_recency_reply and not plan.academic_years:  # "latest" -> the newest year actually published
        newest = clarify.newest_year(plan)
        if newest:
            plan.academic_years = [newest]
            for sub in plan.subquestions:  # say the year in the searches too, so that year's documents are found
                sub.queries.insert(0, planner.QuerySpec(f"{plan.normalized} {newest}", "normalized"))
    trace["plan"] = plan.trace()
    if plan.clarification:
        return _finish(_result(plan.clarification, route="clarify", evidence_status="clarify", language=plan.language),
                       question, timings, t0, user_id, trace)
    if plan.answer_type == "non_college" and llm.enabled():
        try:
            t = time.perf_counter()
            g = llm.generate_full(question, system=f"You help students of {settings.college_full_name}. This question is not about "
                                  "the college: answer briefly in the user's language and never state college-specific facts.",
                                  temperature=0.4, max_tokens=700, deadline_s=20)
            timings["generation_ms"] = round((time.perf_counter() - t) * 1000, 1)
            return _finish(_result(gen.format_answer(g.text) + "\n\n*General answer — not from official college sources.*",
                                   route="general", evidence_status="general", model=g.model), question, timings, t0, user_id, trace)
        except llm.LLMUnavailable:
            pass

    # 2. retrieval
    ev = orchestrator.retrieve(plan)
    timings.update({k: v for k, v in ev.timings.items() if k.endswith("_ms")})
    trace["retrieval"] = {
        "candidates": ev.candidates, "vector_available": ev.vector_available, "errors": ev.timings.get("strategy_errors", []),
        "groups": [{"question": g.question, "best_rerank": round(g.best_rerank, 3), "coverage": round(g.coverage, 2), "rounds": g.rounds,
                    "top": [{"title": h.title[:80], "url": h.url, "unit": h.unit_number, "rerank": round(h.rerank or 0, 3),
                             "found_by": (h.signals or {}).get("found_by", [])[:3]} for h in g.hits[:5]]} for g in ev.groups]}
    if not ev.plausible:
        return _finish(_abstain(plan, ev, "no relevant evidence retrieved"), question, timings, t0, user_id, trace)
    # several official variants (years / programmes / departments / semesters) and the user named none: ask which
    ask = clarify.clarification(plan, ev)
    if ask:
        trace["clarify"] = {"options": ask[1]}
        return _finish(_result(ask[0], route="clarify", evidence_status="clarify", language=plan.language, options=ask[1]),
                       question, timings, t0, user_id, trace)

    # 3. grounded composition
    t = time.perf_counter()
    gen_result, passages, ctx_stats, err = gen.compose(plan, ev, history)
    timings["generation_ms"] = round((time.perf_counter() - t) * 1000, 1)
    trace["context"] = ctx_stats
    trace["llm"] = {"model": getattr(gen_result, "model", None), "attempts": getattr(gen_result, "attempts", None) or getattr(err, "attempts", []),
                    "error": getattr(err, "kind", None), "truncated": getattr(gen_result, "truncated", False)}
    if gen_result is not None and "NOT_IN_SOURCES" in gen_result.text and max((g.best_rerank for g in ev.groups), default=0) >= 0.3:
        # related official evidence exists but not the exact item: say what is missing, then give the closest official facts
        t = time.perf_counter()
        retry, passages2, stats2, err2 = gen.compose(plan, ev, history, partial=True)
        timings["generation_partial_ms"] = round((time.perf_counter() - t) * 1000, 1)
        trace["llm"]["partial_retry"] = getattr(err2, "kind", None) or "ok"
        if retry is not None and "NOT_IN_SOURCES" not in retry.text:
            gen_result, passages, ctx_stats = retry, passages2, stats2
    if gen_result is not None and "NOT_IN_SOURCES" in gen_result.text:
        return _finish(_abstain(plan, ev, "model found no support in the retrieved passages"), question, timings, t0, user_id, trace)

    route, note = "rag", ""
    if gen_result is None:
        composed = gen.extractive(plan, passages)
        route = "rag-extractive"
        if err is not None and err.kind != "disabled":
            note = f"\n\n*AI answer generation is temporarily unavailable ({err.user_message}), so these are direct excerpts from the official sources.*"
        if not composed:
            return _finish(_abstain(plan, ev, "no extractable lines"), question, timings, t0, user_id, trace)
    else:
        composed = gen.format_answer(gen_result.text)
        if gen_result.truncated:
            note = "\n\n*(The answer was cut short; ask a narrower question for the remaining details.)*"

    # 4. validation
    t = time.perf_counter()
    text_, cites, report = cit.validate(composed, passages)
    timings["validation_ms"] = round((time.perf_counter() - t) * 1000, 1)
    covered = [any(c["chunk_id"] in {h.chunk_id for h in g.hits} for c in cites) for g in ev.groups]
    report["subquestions_covered"] = f"{sum(covered)}/{len(covered)}"
    trace["validation"] = report
    grounded = bool(cites)
    if not cites:
        cites = [cit.citation_for(h, i) for i, h in enumerate({h.url: h for h in passages[:3]}.values(), 1)]
        text_ += "\n\n*The answer could not be tied to specific passages; the sources consulted are listed below.*"
    status = "grounded" if grounded and all(covered) else ("partial" if grounded else "unverified")
    res = _result(text_ + note, cites, route=route, grounded=grounded, evidence_status=status, model=getattr(gen_result, "model", None),
                  language=plan.language)
    if route == "rag" and grounded and report["unsupported_numbers"] == 0 and not plan.is_followup:
        cache.set_json("answer", akey, res, settings.cache_answer_ttl_s)
    return _finish(res, question, timings, t0, user_id, trace,
                   citation_failures=report["invalid_markers"] + report["unsupported_numbers"] + report.get("unverified_quotes", 0))


def _abstain(plan: planner.Plan, ev, reason: str) -> dict:
    extra = [t for q in plan.all_queries[:4] for t in re.findall(r"[a-z0-9]+", q.text.lower()) if len(t) > 3]
    kind, urls = gen.diagnose_missing(plan.analysis, extra)
    lead = gen.MISSING_TEXT[kind].format(college=settings.college_name)
    msg = lead + " Please confirm with the college office if it is urgent."
    citations = []
    for h in [h for h in ev.hits if h.chunk_id > 0][:3]:
        if h.url not in {c["source_url"] for c in citations}:
            citations.append(cit.citation_for(h, len(citations) + 1))
    if citations:
        msg += "\n\nThese official pages may be related (not verified as answering your question):"
    return _result(msg, citations, route="abstain", grounded=False, evidence_status=kind, missing=kind, reason=reason,
                   related_only=True, pending_documents=urls)


def _finish(res: dict, question: str, timings: dict, t0: float, user_id: int | None, trace: dict, cache_hit: bool = False,
            citation_failures: int = 0) -> dict:
    total = round((time.perf_counter() - t0) * 1000)
    timings["total_ms"] = total
    res["meta"]["timings"] = timings
    trace["route"] = res["meta"].get("route")
    trace["evidence_status"] = res["meta"].get("evidence_status")
    try:
        with session_scope() as s:
            s.add(QueryLog(user_id=user_id, question=question[:2000], route=res["meta"].get("route", "?"),
                           grounded=bool(res["meta"].get("grounded")), cache_hit=cache_hit, citation_count=len(res["citations"]),
                           citation_failures=citation_failures, timings=timings, total_ms=total, trace=trace))
    except Exception:
        LOG.exception("query log failed")
    res["trace"] = trace
    return res
