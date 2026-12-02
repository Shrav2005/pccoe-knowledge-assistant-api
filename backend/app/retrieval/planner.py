"""Query understanding + intelligent query generation.

One structured LLM call turns the user's message into: normalized question, intent, answer type, entities, optional
clarification, sub-questions and complementary typed search queries (exact / normalized / semantic / keyword / synonym /
document / contextual / entity / section) with adaptive limits, plus backup queries for a second retrieval round.
If the LLM is unavailable, a deterministic fallback (corpus spelling correction + keywords + detected entities) is used,
so query generation can never make the chatbot unavailable. Nothing here encodes answers to specific questions.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from dataclasses import asdict, dataclass, field

from app.core.config import settings
from app.knowledge import taxonomy as tx
from app.providers import llm
from app.retrieval import lexicon
from app.retrieval.query import QueryAnalysis, analyze

LOG = logging.getLogger("pccoe.planner")

QUERY_TYPES = ("exact", "normalized", "semantic", "keyword", "synonym", "document", "contextual", "entity", "section")
TYPE_WEIGHT = {"exact": 1.0, "normalized": 1.0, "entity": 1.0, "section": 1.0, "semantic": 0.9, "contextual": 0.9,
               "keyword": 0.8, "synonym": 0.7, "document": 0.7, "backup": 0.8}
LIMITS = {"simple": 4, "profile": 7, "complex": 10, "multi": 12}  # total queries; tuned for latency vs recall
ANSWER_TYPES = ("fact", "rule", "person", "contact", "list", "comparison", "procedure", "schedule", "fees", "general", "non_college")


@dataclass
class QuerySpec:
    text: str
    type: str
    subq: int = 0
    priority: float = 1.0
    entity: str = ""
    source_types: list[str] = field(default_factory=list)
    year: str = ""


@dataclass
class SubQuestion:
    question: str
    queries: list[QuerySpec] = field(default_factory=list)


@dataclass
class Plan:
    original: str
    normalized: str
    language: str
    intent: str
    answer_type: str
    complexity: str
    entities: dict
    subquestions: list[SubQuestion]
    backup: list[QuerySpec]
    clarification: str | None
    departments: list[str]
    semesters: list[int]
    academic_years: list[str]
    is_followup: bool
    resolved: str
    source: str                     # llm | fallback | cache
    corrections: dict
    analysis: QueryAnalysis
    constraints: dict = field(default_factory=dict)
    output_format: str = "direct"
    requires_table: bool = False
    planner_error: str | None = None
    planner_ms: float = 0.0
    varies_by: list[str] = field(default_factory=list)  # unspecified dimensions the answer depends on

    @property
    def all_queries(self) -> list[QuerySpec]:
        return [q for s in self.subquestions for q in s.queries]

    def trace(self) -> dict:
        return {"normalized": self.normalized, "language": self.language, "intent": self.intent, "answer_type": self.answer_type,
                "complexity": self.complexity, "entities": self.entities, "departments": self.departments,
                "semesters": self.semesters, "academic_years": self.academic_years, "followup": self.is_followup,
                "constraints": self.constraints, "output_format": self.output_format, "requires_table": self.requires_table,
                "corrections": self.corrections, "varies_by": self.varies_by, "source": self.source, "planner_error": self.planner_error,
                "subquestions": [{"question": s.question, "queries": [{"text": q.text, "type": q.type} for q in s.queries]} for s in self.subquestions],
                "backup": [q.text for q in self.backup]}


PROMPT = """You are the query planner of a search assistant for {college_full} (official websites and documents only).
Recent user messages in this conversation (oldest first; use only to resolve references like "he", "that", "and IT?"):
{history}

Current message: {question}
Spelling corrections found against the college corpus (may be empty): {corrections}
Today is {today}; the current academic year is {current_ay} (Indian academic years run June-May). Resolve relative time
("this year", "last year", "previous year", "current", "upcoming") into explicit academic years like {prev_ay} in
"normalized", in entities.years and in the queries — but ONLY when the user used such an expression. Never add a
year the user did not ask about (no "current year" by default): leave entities.years empty and the queries year-free.

Return ONE JSON object:
{{
 "normalized": "the question rewritten clearly in English (spelling fixed, abbreviations expanded, references resolved)",
 "language": "en | hi | mr | hinglish | romanised-mr | mixed",
 "intent": "short description of what the user wants",
 "answer_type": one of {answer_types},
 "entities": {{"persons": [], "departments": [], "programmes": [], "document_types": [], "years": [], "identifiers": [], "topics": []}},
 "constraints": {{"categories": [], "time_period": "", "location": "", "category_or_status": "", "negations": [], "relationships": []}},
 "output_format": "direct | table | comparison | list | procedure | timeline | calculation",
 "requires_table": true or false,
 "varies_by": dimensions among ["academic_year", "programme", "department", "semester"] that the answer depends on but
   the user (including the conversation) did NOT specify, and where official information is published separately per value
   (e.g. academic calendar, timetable, cutoffs, fee structure, intake -> academic_year; syllabus -> department and
   semester; HOD -> department; fees -> programme). Empty for people, contacts, general facts, rules that apply to all,
   for questions that ask for all values (e.g. "all years", "branch-wise", "compare"), and for overall / record /
   trend questions that one multi-year summary answers best (e.g. "highest package", "placement statistics",
   "how many students placed over the years"),
 "needs_clarification": true only if the question is so ambiguous that searching would be guesswork,
 "clarification": "one short clarifying question, or empty",
 "complexity": "simple | profile | complex | multi",
 "subquestions": [
   {{"question": "self-contained sub-question in English",
     "queries": [{{"text": "...", "type": "exact|normalized|semantic|keyword|synonym|document|contextual|entity|section"}}]}}
 ],
 "backup_queries": ["broader or differently-worded queries to try only if the first round finds little"]
}}
Rules for queries:
- Write queries the way the information is likely WORDED IN OFFICIAL COLLEGE DOCUMENTS (regulations, notices, circulars,
  fee structures, syllabus booklets, faculty profiles, department pages, annual reports), not the way the student asked.
- Use complementary types: keep important names/identifiers exactly ("exact"/"entity"), a corrected version ("normalized"),
  the underlying meaning in institutional terminology ("semantic"), compact key terms ("keyword"), alternative terms
  ("synonym"), the likely document ("document"), and clause/section/heading phrases for rules ("section").
- Budget: simple 2-4 queries total, person profile 4-7, complex policy 5-10, multi-part: 2-4 per sub-question.
- Split multi-part or complex questions into independent sub-questions (e.g. requirement, consequence, exceptions).
- Common student abbreviations: comp/CE/CS = Computer Engineering, IT = Information Technology, ENTC/E&TC = Electronics &
  Telecommunication, mech = Mechanical, AIML = CSE (AI & ML), AIDS = AI & Data Science, FE/SE/TE/BE = first/second/third/final
  year, sem = semester, HOD = Head of Department, FRA = Fees Regulating Authority, CAP = Centralized Admission Process,
  NRI = Non-Resident Indian, IL = Institute Level.
- Never invent facts, never answer the question, never add constraints the user did not state (no department, year or
  programme unless stated or clearly implied by the conversation).
- A student describing a PROBLEM or asking "what should I do", "whom should I contact", "how can I get/correct/apply",
  "is there a way": plan sub-questions for (a) the official rule, procedure, form, documents or deadline involved and
  (b) a final sub-question "Which PCCOE office or person handles <topic>, and what are their phone number and email?"
  whose queries name the office that would handle it as documents name it (for example admission cell, accounts / fee
  section, scholarship section, examination cell, student section, training and placement cell, hostel office, transport,
  library, registrar, grievance committee) together with words like contact, phone, email, in-charge, coordinator.
  When the problem spans several areas (e.g. fees + scholarship + documents), give each area its own sub-question.
"""

RELATIVE_PREV = re.compile(r"\b(last|previous|prev|past)\s+(year|yr|session)\b|pichle\s+saal|pichhle\s+saal|gelya\s+varsh|magil\s+varsh|मागील\s+वर्ष|पिछले\s+साल", re.I)
RELATIVE_CUR = re.compile(r"\b(this|current|present)\s+(year|yr|session)\b|is\s+saal|ya\s+varsh|चालू\s+वर्ष|इस\s+साल", re.I)


def academic_calendar() -> tuple[str, str, str]:
    """(today ISO date, current academic year '2026-27', previous academic year '2025-26') from the real clock."""
    import datetime as _dt

    d = _dt.date.today()
    start = d.year if d.month >= 6 else d.year - 1
    return d.isoformat(), f"{start}-{str(start + 1)[2:]}", f"{start - 1}-{str(start)[2:]}"


_cache: dict[str, tuple[float, dict]] = {}
_cache_lock = threading.Lock()


def _llm_plan(question: str, history: list[str], corrections: dict) -> dict:
    key = json.dumps([question.strip().casefold(), history[-3:]], ensure_ascii=False)
    with _cache_lock:
        hit = _cache.get(key)
        if hit and hit[0] > time.time():
            return hit[1]
    today, cur, prev = academic_calendar()
    prompt = PROMPT.format(college_full=settings.college_full_name, question=question, corrections=json.dumps(corrections) or "{}",
                           history="\n".join(f"- {h}" for h in history[-3:]) or "- (none)", answer_types=" | ".join(ANSWER_TYPES),
                           today=today, current_ay=cur, prev_ay=prev)
    # A truncated / malformed plan is retried on the next planner model (with more room) before falling back to keyword
    # queries, so the first attempt at a question gets the same quality as a repeat.
    chain = list(dict.fromkeys(list(settings.gemini_planner_models) + list(settings.gemini_models)))
    t_end = time.monotonic() + 18  # runs on past the caller's cap so a late plan is cached for the next ask
    data, last = None, None
    for i in range(len(chain)):
        remaining = t_end - time.monotonic()
        if remaining < 2:
            break
        try:
            data = llm.generate_json(prompt, models=chain[i:], temperature=0.0, max_tokens=2048, deadline_s=remaining)
            break
        except llm.LLMUnavailable as exc:
            last = exc
            if exc.kind not in ("invalid_json", "empty", "blocked"):
                raise  # the chain already tried every model for transport errors
            LOG.info("planner: %s on %s, retrying next model", exc.kind, chain[i])
    if data is None:
        raise last or llm.LLMUnavailable("planner unavailable", "unavailable")
    with _cache_lock:
        if len(_cache) > 1000:
            _cache.clear()
        _cache[key] = (time.time() + 3600, data)
    return data


def _clean_text(s) -> str:
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    return s[:200]


def _fallback_subquestions(a: QueryAnalysis, corrected: str) -> list[SubQuestion]:
    base = a.resolved if a.is_followup else a.original
    qs = [QuerySpec(base, "exact")]
    if corrected.casefold() != base.casefold():
        qs.append(QuerySpec(corrected, "normalized"))
    keywords = [t for t in tx.content_terms(corrected) if not re.search(r"[ऀ-ॿ]", t)]
    keywords = list(dict.fromkeys(keywords + a.english_terms))
    if keywords:
        qs.append(QuerySpec(" ".join(keywords[:8]), "keyword"))
    ent = a.departments + [f"semester {s}" for s in a.semesters] + a.academic_years + a.programmes
    if ent and keywords:
        qs.append(QuerySpec(" ".join(keywords[:5] + ent[:3]), "entity"))
    return [SubQuestion(corrected, qs)]


_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="planner")


def build_plan(question: str, history: list[str]) -> Plan:
    t0 = time.perf_counter()
    a = analyze(question, history)
    corrections = {}
    try:
        corrections = lexicon.correct(question)
    except Exception as exc:  # lexicon is an optimisation; never fatal
        LOG.debug("lexicon unavailable: %s", exc)
    corrected = lexicon.apply(a.resolved if a.is_followup else question, corrections)

    data, source, err = None, "fallback", None
    if llm.enabled():
        # Hard wall-clock cap: a plan normally takes ~2 s; when Gemini is overloaded the keyword planner answers instead of
        # making the user wait. A late LLM plan still finishes in the background and is cached for the next asker.
        # Non-English questions get a longer wait: the LLM plan is what translates them into English search queries.
        cap = settings.planner_deadline_s if a.language == "en" else settings.planner_deadline_multilingual_s
        fut = _POOL.submit(_llm_plan, question, history, corrections)
        try:
            data = fut.result(timeout=cap)
            source = "llm"
        except FutureTimeout:
            err = f"timeout: planner exceeded {cap:g}s"
            LOG.info("planner fallback (%s)", err)
        except llm.LLMUnavailable as exc:
            err = f"{exc.kind}: {exc}"
            LOG.info("planner fallback (%s)", err)

    if data:
        complexity = data.get("complexity") if data.get("complexity") in LIMITS else "simple"
        budget = LIMITS[complexity]
        subs: list[SubQuestion] = []
        seen: set[str] = set()
        for i, sq in enumerate((data.get("subquestions") or [])[:5]):
            qtext = _clean_text(sq.get("question")) or _clean_text(data.get("normalized")) or question
            sub = SubQuestion(qtext)
            for q in sq.get("queries") or []:
                t = _clean_text(q.get("text") if isinstance(q, dict) else q)
                typ = (q.get("type") if isinstance(q, dict) else "semantic") or "semantic"
                if len(t) < 3 or t.casefold() in seen:
                    continue
                seen.add(t.casefold())
                sub.queries.append(QuerySpec(t, typ if typ in QUERY_TYPES else "semantic", i, TYPE_WEIGHT.get(typ, 0.8)))
            subs.append(sub)
        # the user's own wording is always searched (exact), on the first sub-question
        if not subs:
            subs = [SubQuestion(_clean_text(data.get("normalized")) or question)]
        own = a.resolved if a.is_followup else question
        if own.casefold() not in seen:
            subs[0].queries.insert(0, QuerySpec(own, "exact", 0, 1.0))
        # enforce the adaptive budget (keep at least 2 per sub-question)
        total = sum(len(s.queries) for s in subs)
        while total > budget and max(len(s.queries) for s in subs) > 2:
            longest = max(subs, key=lambda s: len(s.queries))
            longest.queries.pop()
            total -= 1
        ents = data.get("entities") or {}
        llm_depts = [d for name in (ents.get("departments") or []) for d in tx.find_departments(str(name))]
        departments = list(dict.fromkeys(a.departments + llm_depts))
        # The model sometimes adds the current academic year on its own; keep its years only when the user (or the
        # conversation being followed up) actually wrote a year or a relative-time expression such as "last year".
        said_year = bool(a.academic_years or RELATIVE_PREV.search(a.resolved) or RELATIVE_CUR.search(a.resolved)
                         or re.search(r"\b(?:19|20)\d\d\b|\b\d\d\s*[-–/]\s*\d\d\b", a.resolved))
        llm_years = [y for v in ents.get("years") or [] for y in tx.find_academic_years(str(v))] if said_year else []
        years = list(dict.fromkeys(a.academic_years + llm_years))
        backup = [QuerySpec(_clean_text(b), "backup", 0, 0.8) for b in (data.get("backup_queries") or [])[:4] if _clean_text(b)]
        answer_type = data.get("answer_type") if data.get("answer_type") in ANSWER_TYPES else "general"
        clar = _clean_text(data.get("clarification")) if data.get("needs_clarification") else None
        constraints = data.get("constraints") if isinstance(data.get("constraints"), dict) else {}
        output_format = data.get("output_format") if data.get("output_format") in {
            "direct", "table", "comparison", "list", "procedure", "timeline", "calculation"
        } else ("table" if re.search(r"\b(table|branch[- ]wise|category[- ]wise|matrix|distribution|compare|comparison)\b", question, re.I) else "direct")
        # reply language: the word-count detector is deterministic for Hindi/Marathi/Hinglish; the LLM can add a language
        # the detector missed, but "mixed"/unknown labels never override it
        lang = a.language if a.language != "en" else (data.get("language") if data.get("language") in tx.LANGUAGE_NAMES else "en")
        plan = Plan(question, _clean_text(data.get("normalized")) or corrected, lang,
                    _clean_text(data.get("intent")), answer_type, complexity, ents, subs, backup, clar or None,
                    departments, a.semesters, years, a.is_followup, a.resolved, source, corrections, a,
                    constraints, output_format, bool(data.get("requires_table")) or output_format in ("table", "comparison"), err)
        plan.varies_by = [d for d in (data.get("varies_by") or []) if isinstance(d, str)][:4]
    else:
        subs = _fallback_subquestions(a, corrected)
        table_like = bool(re.search(r"\b(table|branch[- ]wise|category[- ]wise|matrix|distribution|compare|comparison|all \w+s)\b", question, re.I))
        plan = Plan(question, corrected, a.language, "", "general", "simple", {}, subs, [], None,
                    a.departments, a.semesters, a.academic_years, a.is_followup, a.resolved, source, corrections, a,
                    {}, "table" if table_like else "direct", table_like, err)
    if not plan.academic_years:  # relative time words also work when the AI planner is unavailable
        _, cur, prev = academic_calendar()
        if RELATIVE_PREV.search(question):
            plan.academic_years = [prev]
        elif RELATIVE_CUR.search(question):
            plan.academic_years = [cur]
    plan.planner_ms = round((time.perf_counter() - t0) * 1000, 1)
    return plan
