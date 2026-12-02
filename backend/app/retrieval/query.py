"""Query understanding: rules first (auditable, fast); the LLM planner is consulted only when the rules are not enough.
Planner output is a retrieval hint — never evidence, and it never overrides constraints the user stated."""
from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass, field

from app.core.config import settings
from app.knowledge import taxonomy as tx
from app.providers import llm

SMALL_TALK = {
    "greeting": re.compile(r"^(hi+|hello+|hey+|heya|howdy|namaste|namaskar|good (morning|afternoon|evening))( there| bro| buddy| assistant| team)?[!. ]*$", re.I),
    "thanks": re.compile(r"^(thanks?|thank you|thx|ty|dhanyavad|dhanyawad|shukriya)( so much| very much| a lot| bro)?[!. ]*$", re.I),
    "bye": re.compile(r"^(bye|goodbye|see you|see ya|good night|tata)[!. ]*$", re.I),
    "ack": re.compile(r"^(ok(ay)?|got it|nice|cool|great|sounds good|fine|hmm+|alright|perfect)[!. ]*$", re.I),
    "identity": re.compile(r"^(who are you|what are you|what can you do|help|how (do|can) (i|you) use (this|you)|what do you know)\??$", re.I),
}
RECENCY_REPLY_WORDS = {"latest", "newest", "recent", "most", "current", "the", "one", "year", "please", "pls", "wala", "wali",
                       "vala", "chalu", "naya", "nava", "navin", "sabse", "sarvat", "नवीनतम", "नवीन", "सर्वात", "नया", "सबसे", "ताज़ा"}
COMPARE = re.compile(r"\b(compare|comparison|difference between|differences between|versus|vs\.?|better)\b", re.I)


@dataclass
class QueryAnalysis:
    original: str
    resolved: str
    language: str
    english_terms: list[str]
    topics: list[str]
    own_topics: list[str]
    departments: list[str]
    programmes: list[str]
    semesters: list[int]
    year_of_study: str | None
    academic_years: list[str]
    fee_subtypes: list[str]
    is_followup: bool = False
    is_recency_reply: bool = False   # "latest" as the answer to a which-year question
    is_comparison: bool = False
    wants_list: bool = False
    sub_questions: list[str] = field(default_factory=list)
    clarification: str | None = None
    small_talk: str | None = None
    planner: dict | None = None
    search_queries: list[str] = field(default_factory=list)

    @property
    def primary_topic(self) -> str | None:
        order = ("hod", "fees", "hostel", "attendance", "exams", "calendar", "placements", "syllabus", "faculty", "admissions",
                 "scholarship", "contact", "clubs", "events", "transport", "rules", "notices", "accreditation", "programs", "about")
        pool = self.own_topics or self.topics
        for t in order:
            if t in pool:
                return t
        return pool[0] if pool else None

    @property
    def core_terms(self) -> list[str]:
        terms = [t for t in tx.content_terms(self.original) if not re.search(r"[ऀ-ॿ]", t)]
        return list(dict.fromkeys(terms + self.english_terms))[:14]


def small_talk_kind(text: str) -> str | None:
    t = re.sub(r"\s+", " ", text.strip())
    return next((k for k, p in SMALL_TALK.items() if p.match(t)), None)


def _clarify(a: QueryAnalysis) -> str | None:
    terms = tx.content_terms(a.resolved)
    if "fees" in a.topics and not a.fee_subtypes and not a.programmes and not a.academic_years and not a.departments \
            and "hostel" not in a.topics and len(terms) <= 2:
        return ("Which fee do you mean — **tuition** (B.Tech / M.Tech / MCA), **hostel**, **mess**, **admission/registration**, "
                "**examination**, **transport** or **deposit**? For tuition, add the programme and year (e.g. *B.Tech 2025-26*).")
    if a.primary_topic == "hod" and not a.departments:
        return ("Which department's HOD do you need? For example: Computer, IT, E&TC, Mechanical, Civil, CSE (AI & ML), AI & DS, "
                "Computer (Regional Language), MCA or First Year (Applied Sciences).")
    if a.primary_topic == "syllabus" and not a.departments and not a.semesters and not a.year_of_study and len(terms) <= 2:
        return "Which branch and year/semester? For example *TE Computer syllabus* or *Semester VII IT syllabus*."
    return None


def analyze(question: str, history: list[str]) -> QueryAnalysis:
    text = question.strip()
    lang = tx.detect_language(text)
    english = list(dict.fromkeys(tx.translate_terms(text) + tx.correct_typos(text)))
    probe = text + " " + " ".join(english)
    own_topics = tx.find_topics(probe)
    a = QueryAnalysis(
        original=text, resolved=text, language=lang, english_terms=english, topics=list(own_topics), own_topics=own_topics,
        departments=tx.find_departments(probe), programmes=tx.find_programmes(text), semesters=tx.find_semesters(text),
        year_of_study=tx.find_year_of_study(text), academic_years=tx.find_academic_years(text), fee_subtypes=tx.find_fee_subtypes(probe),
        small_talk=small_talk_kind(text),
    )
    if a.small_talk:
        return a
    if a.year_of_study and not a.semesters:
        a.semesters = []  # keep explicit; year→semester mapping is applied as a soft boost in retrieval
    a.is_comparison = bool(COMPARE.search(text)) and len(a.departments) >= 2 or bool(re.search(r"\bvs\.?\b", text, re.I))
    a.wants_list = bool(re.search(r"\b(list|all|which|names?|members?|clubs|companies|recruiters|courses|programmes?|programs?|branches|departments)\b", tx.norm(text)))
    parts = [p.strip() for p in re.split(r"\?\s+|\band also\b|;\s+", text) if len(p.strip().split()) >= 3]
    a.sub_questions = parts if len(parts) > 1 else []

    # follow-up resolution: bounded recent user turns; the current question's own constraints always win
    words = text.split()
    previous = next((h for h in reversed(history[-6:]) if not small_talk_kind(h) and len(h.split()) >= 2), None)
    # A question that names its own topic ("which companies visit this college for placements") is a NEW question, even if it
    # contains "this"/"that". Only short, topic-less messages ("and IT?", "his email?", "what about mechanical") are follow-ups.
    explicit = re.search(r"^\s*(and|also|what about|how about|ani|aur)\b|\b(his|her|their|them|he|she|they|same one|uska|uski|unka|unki|tyacha|tichi)\b",
                         text, re.I)
    # a reply made only of recency words ("latest", "the newest one") answers our "which year?" question
    recency_reply = all(w in RECENCY_REPLY_WORDS for w in re.findall(r"[\wऀ-ॿ]+", text.lower())) and len(words) <= 4
    elliptical = len(words) <= 8 and (not own_topics or (explicit and len(words) <= 5) or recency_reply)
    if previous and elliptical:
        a.is_followup = True
        a.is_recency_reply = recency_reply
        a.resolved = f"{previous} — follow-up: {text}"
        prev_probe = previous + " " + " ".join(tx.translate_terms(previous) + tx.correct_typos(previous))
        a.topics = list(dict.fromkeys(own_topics + tx.find_topics(prev_probe)))
        if not a.departments:
            a.departments = tx.find_departments(prev_probe)
        if not a.fee_subtypes and not own_topics:
            a.fee_subtypes = tx.find_fee_subtypes(prev_probe)
        a.programmes = a.programmes or tx.find_programmes(previous)
        a.semesters = a.semesters or tx.find_semesters(previous)
        a.year_of_study = a.year_of_study or tx.find_year_of_study(previous)
        a.academic_years = a.academic_years or tx.find_academic_years(previous)
    if "hostel" in a.topics and "fees" in a.topics and "hostel" not in a.fee_subtypes:
        a.fee_subtypes.append("hostel")
    a.clarification = None  # ambiguity is judged by the query planner (LLM), not by hand-written rules
    return a


# ---------------------------------------------------------------- model-assisted planner (optional)

_cache: dict[str, tuple[float, dict | None]] = {}
_lock = threading.Lock()
PLANNER_PROMPT = """You turn a student's message into search queries for {college}'s official website.
The message may be informal, misspelt, abbreviated, Hindi/Marathi/Hinglish, or a follow-up.
Recent user messages (oldest first), only for resolving references:
{history}
Current message: {question}

Return JSON with keys:
"intent": short English description; "topic": one of fees, hostel, placements, syllabus, hod, faculty, admissions, exams, calendar,
notices, events, clubs, scholarship, contact, transport, attendance, rules, accreditation, facilities, research, grievance, programs,
about, non_college; "department": full English department name or ""; "semester": number or ""; "academic_year": like 2025-26 or "";
"queries": up to 3 short ENGLISH search queries (expand abbreviations: comp=Computer Engineering, entc=Electronics & Telecommunication,
FE/SE/TE/BE=first/second/third/final year, sem=semester, hod=Head of Department, fra=Fee Regulating Authority).
Never add constraints the student did not state. Never answer the question."""


def needs_planner(a: QueryAnalysis) -> bool:
    return llm.enabled() and (a.language != "en" or bool(tx.correct_typos(a.original)) or
                              (a.is_followup and bool(tx.FOLLOWUP_CUES.search(a.original))) or (not a.own_topics and len(a.original.split()) <= 12))


def plan(a: QueryAnalysis, history: list[str]) -> dict | None:
    key = json.dumps([a.original.casefold(), history[-3:]], ensure_ascii=False)
    now = time.time()
    with _lock:
        hit = _cache.get(key)
        if hit and hit[0] > now:
            return hit[1]
    try:
        data = llm.generate_json(PLANNER_PROMPT.format(college=settings.college_full_name, question=a.original,
                                                       history="\n".join(f"- {h}" for h in history[-3:]) or "- (none)"),
                                 models=settings.gemini_planner_models, temperature=0.0, max_tokens=400, deadline_s=8)
        data["queries"] = [q.strip() for q in data.get("queries", []) if isinstance(q, str) and 2 < len(q.strip()) < 160][:3]
        result, ttl = data, 3600
    except llm.LLMUnavailable:
        result, ttl = None, 30
    with _lock:
        if len(_cache) > 512:
            for k in sorted(_cache, key=lambda k: _cache[k][0])[:128]:
                _cache.pop(k, None)
        _cache[key] = (now + ttl, result)
    return result


def apply_plan(a: QueryAnalysis, p: dict | None) -> None:
    if not p:
        return
    a.planner = p
    hint = " ".join([str(p.get("intent", "")), str(p.get("department", "")), *p.get("queries", [])])
    topic = p.get("topic")
    if topic in tx.TOPICS and topic not in a.topics:
        a.topics.append(topic)
        if not a.own_topics:
            a.own_topics.append(topic)
    if not a.departments and p.get("department"):
        a.departments = tx.find_departments(str(p["department"]))
    if not a.semesters and str(p.get("semester", "")).isdigit():
        a.semesters = [int(p["semester"])]
    if not a.academic_years:
        a.academic_years = tx.find_academic_years(str(p.get("academic_year", "")))
    # fee categories are never inferred by the planner: guessing "tuition" for "what is the fee" would change the question
    a.search_queries = p.get("queries", [])
    if a.clarification:
        a.clarification = _clarify(a)


EXPANSIONS = {
    "fees": "fee structure FRA approved fees tuition", "hostel": "hostel fees mess accommodation", "placements": "placement statistics recruiters package",
    "syllabus": "syllabus curriculum course structure scheme", "hod": "head of department HOD", "faculty": "faculty members professors",
    "admissions": "admission process eligibility documents CAP", "exams": "examination schedule rules result",
    "calendar": "academic calendar schedule timetable", "attendance": "attendance requirement percentage", "notices": "notice circular",
    "scholarship": "scholarship freeship government schemes", "contact": "contact phone email address location railway station directions", "rules": "rules regulations policy",
    "clubs": "student clubs activities", "programs": "programmes offered departments courses",
}


def search_queries(a: QueryAnalysis) -> list[str]:
    qs = [a.resolved if a.is_followup else a.original]
    if a.english_terms:
        qs.append(" ".join(dict.fromkeys([t for t in tx.content_terms(a.original) if not re.search(r"[ऀ-ॿ]", t)] + a.english_terms)))
    concept = []
    if a.primary_topic:
        concept.append(a.primary_topic)
    concept += a.fee_subtypes + a.departments + a.programmes + [f"semester {s}" for s in a.semesters] + a.academic_years
    if a.year_of_study:
        concept.append({"FE": "first year", "SE": "second year", "TE": "third year", "BE": "final year"}[a.year_of_study])
    if concept:
        qs.append(" ".join(concept))
    if a.primary_topic in EXPANSIONS:
        qs.append(" ".join(tx.content_terms(a.resolved)[:6]) + " " + EXPANSIONS[a.primary_topic])
    qs += a.search_queries
    out, seen = [], set()
    for q in qs:
        q = re.sub(r"\s+", " ", q).strip()
        if q and q.casefold() not in seen:
            seen.add(q.casefold())
            out.append(q)
    return out[:7]
