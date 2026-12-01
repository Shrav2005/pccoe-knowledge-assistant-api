"""Context-aware query understanding: auditable rules first, optional model-assisted planning second.

Planner output is only a retrieval hint. It never changes the user's stated constraints and is never evidence.
"""
from __future__ import annotations

import difflib
import json
import re
import threading
import time
from dataclasses import dataclass, field

from . import config, llm, taxonomy

SMALL_TALK = {
    "greeting": re.compile(r"^(hi+|hello+|hey+|heya|howdy|namaste|namaskar|good (morning|afternoon|evening))( there| bro| buddy| assistant)?[!. ]*$", re.I),
    "thanks": re.compile(r"^(thanks?|thank you|thx|ty|dhanyavad|dhanyawad|shukriya)( so much| very much| a lot)?[!. ]*$", re.I),
    "bye": re.compile(r"^(bye|goodbye|see you|see ya|good night|tata)[!. ]*$", re.I),
    "ack": re.compile(r"^(ok(ay)?|got it|nice|cool|great|sounds good|fine|hmm+|alright)[!. ]*$", re.I),
    "identity": re.compile(r"^(who are you|what are you|what can you do|help|how (do|can) (i|you) use (this|you))\??$", re.I),
}


@dataclass
class QueryPlan:
    original: str
    resolved: str
    language: str
    topics: list[str]
    departments: list[str]
    fee_subtypes: list[str]
    program: str | None
    year_of_study: str | None
    academic_year: str | None
    wants_list: bool
    is_followup: bool
    clarification: str | None = None
    small_talk: str | None = None
    planner_queries: list[str] = field(default_factory=list)
    planner_used: bool = False
    variants: list[str] = field(default_factory=list)
    english_terms: list[str] = field(default_factory=list)
    own_topics: list[str] = field(default_factory=list)

    @property
    def primary_topic(self) -> str | None:
        for t in ("hod", "fees", "hostel", "placements", "syllabus", "faculty", "admissions", "exams", "calendar", "scholarship",
                  "contact", "clubs", "transport", "rules", "notices"):
            if t in self.topics:
                return t
        return self.topics[0] if self.topics else None


VOCABULARY = sorted(set("""
hostel fees fee tuition syllabus curriculum placement placements scholarship scholarships admission admissions examination exam exams
timetable calendar faculty department library transport canteen result results notice notices club clubs attendance eligibility
mess hod computer mechanical civil electronics telecommunication information technology contact address principal director
ragging internship semester professor professors academic regulations rules grievance companies package recruiters seminar
""".split()))


def correct_typos(text: str) -> list[str]:
    """Map misspelt domain words (hostle, sylabus, placment) to vocabulary terms for the rule-based stage."""
    out = []
    for word in re.findall(r"[a-z]{4,}", text.casefold()):
        if word in VOCABULARY or word in taxonomy.STOPWORDS or word in taxonomy.MULTILINGUAL_TERMS:
            continue
        match = difflib.get_close_matches(word, VOCABULARY, n=1, cutoff=0.8)
        if match:
            out.append(match[0])
    return out


def translate_terms(text: str) -> list[str]:
    """Map Devanagari / Romanised Hindi-Marathi words to English retrieval terms."""
    out = []
    for word in re.findall(r"[\wऀ-ॿ]+", text.casefold()):
        mapped = taxonomy.MULTILINGUAL_TERMS.get(word)
        if mapped is None and re.search(r"[ऀ-ॿ]", word):
            # try stripping common Marathi/Hindi suffixes (चे, ची, चा, ला, मध्ये, साठी, ों, ें)
            for suffix in ("मध्ये", "साठी", "च्या", "ांचे", "ांची", "चे", "ची", "चा", "ला", "ना", "ों", "ें", "ी"):
                if word.endswith(suffix) and taxonomy.MULTILINGUAL_TERMS.get(word[: -len(suffix)]):
                    mapped = taxonomy.MULTILINGUAL_TERMS[word[: -len(suffix)]]
                    break
        if mapped:
            out.extend(mapped.split())
    return list(dict.fromkeys(out))


def content_terms(text: str) -> list[str]:
    words = re.findall(r"[a-z0-9&]+(?:[.-][a-z0-9]+)*|[ऀ-ॿ]+", taxonomy.norm(text))
    out = []
    for w in words:
        if w in taxonomy.STOPWORDS or w in taxonomy.DEVANAGARI_STOPWORDS:
            continue
        if len(w) < 2 and not w.isdigit():
            continue
        out.append(w)
    return list(dict.fromkeys(out))


def small_talk_kind(text: str) -> str | None:
    t = re.sub(r"\s+", " ", text.strip())
    for kind, pattern in SMALL_TALK.items():
        if pattern.match(t):
            return kind
    return None


def _needs_context(text: str, topics: list[str], departments: list[str]) -> bool:
    words = re.findall(r"\S+", text)
    if len(words) > 8:
        return False
    if taxonomy.FOLLOWUP_CUES.search(text):
        return True
    # Elliptical: only a department / year / sub-type ("and for mechanical?", "TE?", "hostel one")
    return not topics


def clarification_for(text: str, topics: list[str], departments: list[str], fee_subtypes: list[str], program: str | None,
                      year: str | None, academic_year: str | None) -> str | None:
    terms = content_terms(text)
    if "fees" in topics and not fee_subtypes and not program and not year and not academic_year and "hostel" not in topics and len(terms) <= 3:
        return ("Which fee do you mean — **tuition** (B.Tech/M.Tech/MBA/MCA), **hostel**, **mess**, **admission/registration**, "
                "**examination**, **transport**, or **deposit**? If it's tuition, tell me the programme and year too (e.g. *B.Tech 2025-26*).")
    if "hod" in topics and not departments:
        return ("Which department's HOD do you need? For example: Computer, IT, E&TC, Mechanical, Civil, CSE (AI & ML), "
                "AI & DS, or Applied Sciences & Humanities.")
    if "syllabus" in topics and not departments and not year and len(terms) <= 2:
        return "Which branch and year's syllabus do you need? For example: *TE Computer syllabus* or *SE IT syllabus*."
    if "placements" in topics and not departments and len(terms) <= 1:
        return "Do you want overall placement statistics, or for a specific branch (e.g. Computer, IT, E&TC, Mechanical)?"
    return None


def understand(question: str, history: list[str]) -> QueryPlan:
    text = question.strip()
    language = taxonomy.detect_language(text)
    english = list(dict.fromkeys(translate_terms(text) + correct_typos(text)))
    probe = text + " " + " ".join(english)
    topics = taxonomy.find_topics(probe)
    departments = taxonomy.find_departments(probe)
    fee_subtypes = taxonomy.find_fee_subtypes(probe)
    program = taxonomy.find_program(probe)
    year = taxonomy.find_year_of_study(text)
    academic_year = taxonomy.find_academic_year(text)
    small = small_talk_kind(text)
    own_topics = list(topics)

    resolved = text
    is_followup = False
    previous = next((h for h in reversed(history) if not small_talk_kind(h) and len(h.split()) >= 2), None)
    if previous and not small and _needs_context(text, topics, departments):
        is_followup = True
        resolved = f"{previous} — follow-up: {text}"
        prev_probe = previous + " " + " ".join(translate_terms(previous) + correct_typos(previous))
        topics = list(dict.fromkeys(topics + taxonomy.find_topics(prev_probe)))
        if not departments:
            departments = taxonomy.find_departments(prev_probe)
        if not fee_subtypes:
            fee_subtypes = taxonomy.find_fee_subtypes(prev_probe)
        program = program or taxonomy.find_program(prev_probe)
        year = year or taxonomy.find_year_of_study(previous)
        academic_year = academic_year or taxonomy.find_academic_year(previous)

    if "hostel" in topics and "fees" in topics and "hostel" not in fee_subtypes:
        fee_subtypes.append("hostel")
    wants_list = bool(re.search(r"\b(list|all|which|names?|members?|clubs|companies|recruiters|faculty|staff|courses|programs?|branches|departments)\b", taxonomy.norm(resolved)))
    plan = QueryPlan(
        original=text, resolved=resolved, language=language, topics=topics, departments=departments, fee_subtypes=fee_subtypes,
        program=program, year_of_study=year, academic_year=academic_year, wants_list=wants_list, is_followup=is_followup,
        small_talk=small, english_terms=english, own_topics=own_topics,
    )
    if not small:
        plan.clarification = clarification_for(resolved, topics, departments, fee_subtypes, program, year, academic_year)
    return plan


# ---------------------------------------------------------------- model-assisted planner

_plan_cache: dict[str, tuple[float, dict | None]] = {}
_plan_lock = threading.Lock()
PLAN_TTL_OK = 3600
PLAN_TTL_FAIL = 30
PLAN_CACHE_MAX = 512

PLANNER_PROMPT = """You plan search queries for a college information assistant ({college}).
The student wrote a message that may be informal, misspelled, abbreviated, in Hindi/Marathi/Hinglish, or a follow-up.
Recent user turns (oldest first), for resolving pronouns and follow-ups only:
{history}

Current message: {question}

Return JSON with exactly these keys:
- "intent": short English description of what the student wants
- "topic": one of fees, hostel, placements, syllabus, hod, faculty, admissions, exams, calendar, notices, clubs, scholarship, contact, transport, rules, accreditation, facilities, research, grievance, programs, international, general, non_college
- "department": department name in full English or ""
- "year": year of study or academic year mentioned, or ""
- "missing": what essential detail is missing (or "")
- "queries": up to 3 short, focused ENGLISH search queries for the college's official website, expanding abbreviations (comp = Computer Engineering, entc = Electronics & Telecommunication, FE/SE/TE/BE = first/second/third/final year, hod = Head of Department, fra = Fee Regulating Authority)
Do not add constraints the student did not state. Do not answer the question."""


def model_plan(question: str, history: list[str]) -> dict | None:
    if not llm.enabled():
        return None
    key = json.dumps([question.strip().casefold(), history[-3:]], ensure_ascii=False)
    now = time.time()
    with _plan_lock:
        hit = _plan_cache.get(key)
        if hit and hit[0] > now:
            return hit[1]
    prompt = PLANNER_PROMPT.format(college=config.COLLEGE_FULL_NAME, question=question,
                                   history="\n".join(f"- {h}" for h in history[-3:]) or "- (none)")
    try:
        data = llm.generate_json(prompt, models=config.GEMINI_PLANNER_MODELS, temperature=0.0, max_tokens=512, deadline_s=12)
        queries = [q.strip() for q in data.get("queries", []) if isinstance(q, str) and 2 < len(q.strip()) < 200][:3]
        result: dict | None = {**data, "queries": queries}
        ttl = PLAN_TTL_OK
    except llm.ProviderUnavailable:
        result, ttl = None, PLAN_TTL_FAIL
    with _plan_lock:
        if len(_plan_cache) >= PLAN_CACHE_MAX:
            for k in sorted(_plan_cache, key=lambda k: _plan_cache[k][0])[: PLAN_CACHE_MAX // 4]:
                _plan_cache.pop(k, None)
        _plan_cache[key] = (now + ttl, result)
    return result


def apply_model_plan(plan: QueryPlan, model: dict | None) -> None:
    """Let the planner fill constraints the rules missed (never override ones the user stated)."""
    if not model:
        return
    hint = " ".join([str(model.get("intent", "")), str(model.get("department", "")), str(model.get("year", "")), *model.get("queries", [])])
    topic = model.get("topic")
    if topic in taxonomy.TOPICS and topic not in plan.topics:
        plan.topics.append(topic)
    if not plan.departments and model.get("department"):
        plan.departments = taxonomy.find_departments(str(model["department"]))
    if "fees" in plan.topics and not plan.fee_subtypes:
        plan.fee_subtypes = taxonomy.find_fee_subtypes(hint)
    plan.program = plan.program or taxonomy.find_program(hint)
    plan.academic_year = plan.academic_year or taxonomy.find_academic_year(str(model.get("year", "")))
    if plan.clarification:
        plan.clarification = clarification_for(plan.resolved + " " + hint, plan.topics, plan.departments, plan.fee_subtypes,
                                               plan.program, plan.year_of_study, plan.academic_year)


INTENT_EXPANSIONS = {
    "fees": "fee structure FRA approved fees tuition",
    "hostel": "hostel accommodation fees boys girls mess",
    "placements": "training and placement statistics companies recruiters package",
    "syllabus": "syllabus curriculum course structure scheme",
    "hod": "head of department HOD academic council",
    "faculty": "faculty members professors staff",
    "admissions": "admission process eligibility documents CAP",
    "exams": "examination rules result grading",
    "calendar": "academic calendar schedule semester",
    "notices": "notice circular announcement",
    "clubs": "student clubs chapters activities",
    "scholarship": "scholarship freeship government schemes",
    "contact": "contact phone email address",
    "transport": "transport bus route",
    "rules": "rules regulations policy",
    "parents": "parents guardian",
}


def build_variants(plan: QueryPlan, model: dict | None) -> list[str]:
    variants = [plan.resolved if plan.is_followup else plan.original]
    if plan.english_terms:
        extra = [w for w in content_terms(plan.original) if not re.search(r"[ऀ-ॿ]", w) and w not in taxonomy.MULTILINGUAL_TERMS]
        variants.append(" ".join(dict.fromkeys(plan.english_terms + extra)))
    topic = plan.primary_topic
    concept = []
    if topic:
        concept.append(topic)
    concept += plan.fee_subtypes + plan.departments
    if plan.program:
        concept.append(plan.program)
    if plan.year_of_study:
        concept.append({"FE": "first year", "SE": "second year", "TE": "third year", "BE": "final year"}[plan.year_of_study])
    if plan.academic_year:
        concept.append(plan.academic_year)
    if concept:
        variants.append(" ".join(concept))
    if topic in INTENT_EXPANSIONS:
        variants.append(" ".join(content_terms(plan.resolved)[:6]) + " " + INTENT_EXPANSIONS[topic])
    if topic == "hod" and plan.departments:
        variants.append(f"HOD {plan.departments[0]} head of department academic council")
    if model:
        variants.extend(model.get("queries", []))
    seen, out = set(), []
    for v in variants:
        v = re.sub(r"\s+", " ", v).strip()
        if v and v.casefold() not in seen:
            seen.add(v.casefold())
            out.append(v)
    return out[:9]
