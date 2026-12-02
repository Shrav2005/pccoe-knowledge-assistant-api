"""Hybrid retrieval: PostgreSQL FTS + phrase + exact match + pgvector, reciprocal rank fusion, entity filters, cross-encoder
reranking, evidence validation and surrounding-passage context. Every hit carries full provenance."""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field

from sqlalchemy import text

from app.cache.redis_cache import cache, key_for
from app.core.config import settings
from app.db.session import session_scope
from app.knowledge import taxonomy as tx
from app.providers import reranker
from app.providers.embeddings import embed_query_cached
from app.retrieval.query import QueryAnalysis

LOG = logging.getLogger("pccoe.search")
RRF_K = 60
GENERIC = {"department", "college", "faculty", "engineering", "academic", "pccoe", "pune", "student", "students", "information",
           "details", "institute", "university", "year", "dept", "programme", "program", "course"}
LEXEME = re.compile(r"[a-z0-9]+")


@dataclass
class Hit:
    chunk_id: int
    document_id: int
    title: str
    url: str
    heading: str
    section_ref: str
    content: str
    unit_type: str
    unit_number: int | None
    category: str
    departments: list[str]
    academic_years: list[str]
    semesters: list[int]
    file_format: str
    meta: dict
    rrf: float = 0.0
    rerank: float | None = None
    score: float = 0.0
    coverage: float = 0.0
    signals: dict = field(default_factory=dict)
    context: str = ""

    def to_dict(self) -> dict:
        return {k: getattr(self, k) for k in self.__dataclass_fields__}

    @staticmethod
    def from_dict(d: dict) -> "Hit":
        return Hit(**d)


@dataclass
class RetrievalResult:
    hits: list[Hit]
    confident: bool
    top_score: float
    coverage: float
    timings: dict
    reason: str = ""
    cache_hit: bool = False


# ---------------------------------------------------------------- SQL helpers

def _filters(a: QueryAnalysis) -> tuple[str, dict]:
    clauses, params = ["c.level = 'child'"], {}
    if a.departments:
        # exclude chunks that belong only to other departments; untagged/college-wide chunks stay eligible
        # chunks naming 3+ departments are college-wide (cut-off tables, intake lists, fee structures): never filtered out
        clauses.append("(cardinality(c.departments) = 0 OR cardinality(c.departments) >= 3 "
                       "OR c.departments && CAST(:depts AS varchar[]))")
        params["depts"] = a.departments
    return " AND ".join(clauses), params


def _tsquery_terms(terms: list[str]) -> str:
    lex = []
    for t in terms:
        for w in LEXEME.findall(t.lower()):
            if len(w) > 1 or w.isdigit():
                lex.append(w)
    return " | ".join(dict.fromkeys(lex))[:2000]


# Words so common in a college corpus that they carry almost no ranking signal (ts_rank has no IDF).
TOPICAL = GENERIC | {"syllabus", "exam", "exams", "examination", "examinations", "fee", "fees", "notice", "notices", "schedule",
                     "timetable", "semester", "sem", "course", "courses", "subject", "subjects", "curriculum", "structure", "scheme",
                     "give", "tell", "about", "show", "list", "detail", "pune", "b", "tech", "btech"}


YEAR_RANGE = re.compile(r"\b((?:19|20)\d\d)\s*[-–/]\s*(?:\d{2}|(?:19|20)\d\d)\b")


def _run_fts(s, where: str, params: dict, expr: str, k: int) -> list[int]:
    sql = (f"SELECT c.id FROM chunks c, to_tsquery('english', :q) qe, to_tsquery('simple', :q) qs "
           f"WHERE {where} AND (c.tsv @@ qe OR c.tsv @@ qs) "
           f"ORDER BY ts_rank_cd(c.tsv, qe, 32) + 0.5 * ts_rank_cd(c.tsv, qs, 32) DESC LIMIT :k")
    try:
        return [r[0] for r in s.execute(text(sql), {**params, "q": expr, "k": k})]
    except Exception as exc:
        LOG.warning("fts failed: %s", exc)
        s.rollback()
        return []


def fts(s, q: str, a: QueryAnalysis, k: int) -> list[int]:
    """Two passes: all specific terms together (AND — precise and fast), then any specific term (OR). Generic topical words
    are dropped when specific words exist, otherwise 'syllabus' would outrank 'distributed systems' in every booklet."""
    # PostgreSQL indexes '2024-25' as '2024' + '-25' (and 'A.Y.2025-26' as one token): searching for '25' can never match,
    # so academic-year ranges are reduced to their start year here; the year itself is matched via chunk metadata.
    q = YEAR_RANGE.sub(r"\1", q)
    terms = tx.content_terms(q)
    specific = [t for t in terms if t not in TOPICAL]
    where, params = _filters(a)
    out: list[int] = []
    year_words = {y[:4] for y in (a.academic_years or [])}  # ranked via chunk metadata (adjust), not required as words
    if len(specific) >= 1:
        lex = [w for t in specific for w in LEXEME.findall(t.lower()) if (len(w) > 1 or w.isdigit()) and w not in year_words]
        if lex and a.academic_years:
            # a year was asked for: passages tagged with that year come first, so a common phrase ("academic
            # calendar") cannot bury that year's documents under hundreds of other years' matches
            out = _run_fts(s, where + " AND c.academic_years && CAST(:years AS varchar[])",
                           {**params, "years": list(a.academic_years)}, " & ".join(dict.fromkeys(lex))[:2000], max(2, k // 2))
        if lex:
            out += [i for i in _run_fts(s, where, params, " & ".join(dict.fromkeys(lex))[:2000], k) if i not in out]
        if len(out) < k and len(dict.fromkeys(lex)) >= 2:
            out += [i for i in _weighted_fts(s, where, params, list(dict.fromkeys(lex)), k) if i not in out]
    expr = _tsquery_terms(specific or terms)
    if expr and len(out) < k:
        out += [i for i in _run_fts(s, where, params, expr, k) if i not in out]
    return out[:k]


def _weighted_fts(s, where: str, params: dict, words: list[str], k: int) -> list[int]:
    """Partial-match pass ranked by term rarity (IDF from the corpus lexicon): a chunk matching the rare, informative words
    of a question ('cutoff') outranks one that only matches common ones ('college', 'engineering'), even when the
    question also contains words the document never uses ('cs', 'wise')."""
    import math

    from app.retrieval import lexicon

    weights = {}
    for w in words[:8]:
        df, n = lexicon.doc_freq(w)
        if df is None:
            weights[w] = 0.5 if len(w) < 3 else math.log(n)  # too short to be in the lexicon / rarer than the lexicon floor
        else:
            weights[w] = math.log(n / (df + 1))
    usable = {w: wt for w, wt in weights.items() if wt > 0.3}
    if not usable:
        return []
    # candidates come only from selective words (fast GIN lookups); common words still add to the score
    ordered = sorted(usable, key=usable.get, reverse=True)
    selective = [w for w in ordered if usable[w] >= 2.5][:4] or ordered[:2]
    p = {**params, "k": k, "sel": " | ".join(selective)}
    score = []
    for i, w in enumerate(ordered):
        p[f"t{i}"], p[f"w{i}"] = w, round(usable[w], 3)
        score.append(f"CASE WHEN c.tsv @@ to_tsquery('english', :t{i}) OR c.tsv @@ to_tsquery('simple', :t{i}) THEN :w{i} ELSE 0 END")
    sql = (f"SELECT c.id FROM chunks c WHERE {where} AND (c.tsv @@ to_tsquery('english', :sel) OR c.tsv @@ to_tsquery('simple', :sel)) "
           f"ORDER BY ({' + '.join(score)}) DESC, length(c.content) LIMIT :k")
    try:
        return [r[0] for r in s.execute(text(sql), p)]
    except Exception as exc:
        LOG.warning("weighted fts failed: %s", exc)
        s.rollback()
        return []


def phrase(s, q: str, a: QueryAnalysis, k: int) -> list[int]:
    words = [w for w in tx.content_terms(YEAR_RANGE.sub(r"\1", q)) if not re.search(r"[ऀ-ॿ]", w)]
    if len(words) < 2:
        return []
    where, params = _filters(a)
    sql = f"SELECT c.id FROM chunks c, phraseto_tsquery('english', :p) qp WHERE {where} AND c.tsv @@ qp ORDER BY ts_rank_cd(c.tsv, qp, 32) DESC LIMIT :k"
    try:
        return [r[0] for r in s.execute(text(sql), {**params, "p": " ".join(words[:6]), "k": k})]
    except Exception:
        s.rollback()
        return []


NAME_TITLES = re.compile(r"\b(mr|mrs|ms|dr|prof|professor|sir|madam|shri|smt)\b\.?", re.I)


def name_pattern(name: str) -> str | None:
    """Case/spacing-tolerant regex for a person's name: 'Abhishek Raut' matches 'Mr. Abhishek Raut', 'Mr.AbhishekRaut',
    'Abhishek S. Raut' and 'Raut Abhishek'. Initials-only first names ('A. B. Patil') match by initial."""
    parts = [p for p in re.split(r"[\s.]+", NAME_TITLES.sub(" ", name)) if p]
    parts = [re.sub(r"[^A-Za-z]", "", p) for p in parts]
    parts = [p for p in parts if p]
    if not parts or max(len(p) for p in parts) < 3:
        return None
    if len(parts) == 1:
        return rf"\m{parts[0]}"
    first, last = parts[0], parts[-1]
    gap = r"[\s.]*(?:[a-z]{1,2}[\s.]+)?"  # optional middle initial
    fwd = rf"{first}{gap}{last}" if len(first) > 1 else rf"\m{first}[\s.]+(?:[a-z][\s.]+)?{last}"
    return rf"(?:{fwd}|{last}[\s,.]+{first})"


def person(s, name: str, a: QueryAnalysis, k: int) -> list[int]:
    """Chunks that literally mention the named person (trigram-indexed regex), most specific first."""
    pat = name_pattern(name)
    if not pat:
        return []
    # ILIKE on the longest name part lets the trigram index narrow candidates before the (slower) regex runs
    parts = [re.sub(r"[^A-Za-z]", "", p) for p in re.split(r"[\s.]+", NAME_TITLES.sub(" ", name))]
    anchor = max(parts, key=len)
    try:
        rows = s.execute(text("SELECT c.id FROM chunks c WHERE c.level='child' AND c.content ILIKE :like AND c.content ~* :p "
                              "ORDER BY length(c.content) LIMIT :k"), {"like": f"%{anchor}%", "p": pat, "k": k}).all()
    except Exception as exc:
        LOG.warning("person search failed: %s", exc)
        s.rollback()
        return []
    return [r[0] for r in rows]


def mentions(hit: "Hit", name: str) -> bool:
    pat = name_pattern(name)
    return bool(pat and re.search(pat.replace(r"\m", r"\b"), f"{hit.title} {hit.heading} {hit.content}", re.I))


def exact(s, q: str, a: QueryAnalysis, k: int) -> list[int]:
    """Exact tokens that stemming would blur: codes (BTE101), clause numbers (4.2.1), amounts, acronyms, quoted phrases."""
    tokens = re.findall(r'"([^"]{3,80})"', q)
    tokens += [t for t in re.findall(r"\b(?:[A-Z]{2,}[A-Z0-9&-]*\d*|\d+(?:\.\d+){1,3}|[A-Z]+\d{2,}\w*)\b", q) if len(t) >= 3]
    tokens = list(dict.fromkeys(tokens))[:4]
    if not tokens:
        return []
    where, params = _filters(a)
    out: list[int] = []
    for i, t in enumerate(tokens):
        rows = s.execute(text(f"SELECT c.id FROM chunks c WHERE {where} AND c.content ILIKE :p LIMIT :k"),
                         {**params, "p": f"%{t}%", "k": k}).all()
        out += [r[0] for r in rows if r[0] not in out]
    return out[:k]


def vector(s, q: str, a: QueryAnalysis, k: int) -> list[int]:
    try:
        v = embed_query_cached(q)
    except Exception as exc:
        LOG.warning("query embedding failed: %s", exc)
        return []
    where, params = _filters(a)
    s.execute(text("SET LOCAL hnsw.ef_search = 120"))
    try:
        s.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))
    except Exception:
        s.rollback()
        s.execute(text("SET LOCAL hnsw.ef_search = 120"))
    vec = "[" + ",".join(f"{x:.6f}" for x in v) + "]"
    sql = (f"SELECT c.id FROM embeddings e JOIN chunks c ON c.id = e.chunk_id WHERE {where} AND e.status='valid' "
           f"ORDER BY e.vector <=> CAST(:v AS vector) LIMIT :k")
    return [r[0] for r in s.execute(text(sql), {**params, "v": vec, "k": k})]


def load(s, ids: list[int]) -> dict[int, Hit]:
    if not ids:
        return {}
    rows = s.execute(text(
        "SELECT c.id, c.document_id, c.title, c.url, c.heading, c.section_ref, c.content, c.unit_type, c.unit_number, c.category, "
        "c.departments, c.academic_years, c.semesters, d.file_format, c.meta FROM chunks c JOIN documents d ON d.id = c.document_id "
        "WHERE c.id = ANY(:ids)"), {"ids": ids}).all()
    return {r.id: Hit(r.id, r.document_id, r.title, r.url, r.heading, r.section_ref, r.content, r.unit_type, r.unit_number, r.category,
                      list(r.departments or []), list(r.academic_years or []), list(r.semesters or []), r.file_format, r.meta or {})
            for r in rows}


# ---------------------------------------------------------------- scoring

def _stem(w: str) -> str:
    for suf, rep in (("ies", "y"), ("es", ""), ("s", "")):
        if len(w) > len(suf) + 2 and w.endswith(suf) and not w.endswith("ss"):
            return w[: -len(suf)] + rep
    return w


def _key(w: str) -> str:
    """Light normalisation: plural stripping plus a 5-letter prefix, so exam/examination and eligible/eligibility match."""
    w = _stem(w)
    return w[:5] if len(w) > 5 else w


def coverage(hit: Hit, terms: list[str]) -> float:
    specific = list(dict.fromkeys(_key(t) for t in terms if t not in GENERIC and not re.search(r"[ऀ-ॿ]", t)))
    if not specific:
        return 1.0
    words = {_key(w) for w in LEXEME.findall(f"{hit.title} {hit.heading} {hit.content} {hit.url}".lower())}
    prefixes = {w[:4] for w in words if len(w) >= 4}
    return sum(t in words or (len(t) == 4 and t in prefixes) for t in specific) / len(specific)


def department_evidence(hit: Hit, depts: list[str]) -> bool:
    """A department-specific question needs department-specific evidence, not just the word 'department'."""
    if not depts:
        return True
    if set(hit.departments) & set(depts):
        return True
    body = tx.norm(f"{hit.title} {hit.heading} {hit.content}")
    return any(re.search(p, body) for d in depts for p in tx.DEPARTMENTS.get(d, ("", [], []))[1])


def _recency(years: list[str]) -> float:
    """No year asked -> the current documents win: the newest academic year of a hit vs. today's academic year."""
    import datetime as _dt

    starts = [int(m.group(1)) for y in years for m in [re.match(r"(20\d\d)", str(y))] if m]
    if not starts:
        return 0.0
    today = _dt.date.today()
    current = today.year if today.month >= 6 else today.year - 1  # Indian academic years start in June/July
    age = max(0, current - max(starts))
    return 0.04 if age == 0 else -min(0.16, 0.05 * age)


def adjust(hit: Hit, a: QueryAnalysis) -> float:
    adj = 0.0
    wanted = set(a.topics) | ({"faculty"} if "hod" in a.topics else set()) | ({"hostel"} if "hostel" in a.fee_subtypes else set())
    if hit.category in wanted:
        adj += 0.05
    if hit.category == "finance" and a.primary_topic not in ("fees", None):
        adj -= 0.10
    if a.departments:
        if set(hit.departments) & set(a.departments):
            adj += 0.05
        elif not department_evidence(hit, a.departments):
            adj -= 0.30
    if a.academic_years and hit.academic_years and not set(hit.academic_years) & set(a.academic_years):
        adj -= 0.15
    elif not a.academic_years and hit.academic_years:
        adj += _recency(hit.academic_years)
    sems = set(a.semesters) | set(tx.YEAR_TO_SEMESTERS.get(a.year_of_study or "", []))
    if sems and hit.semesters:
        adj += 0.06 if set(hit.semesters) & sems else -0.06
    if hit.meta.get("low_confidence"):
        adj -= 0.05
    return adj


# ---------------------------------------------------------------- context

def attach_context(s, hits: list[Hit], budget_chars: int = 2400) -> None:
    """Add the neighbouring passages from the same page/section so answers do not lose surrounding conditions."""
    for h in hits:
        rows = s.execute(text(
            "SELECT content FROM chunks WHERE document_id=:d AND level='child' AND coalesce(unit_number,-1)=coalesce(:u,-1) "
            "AND chunk_index BETWEEN (SELECT chunk_index FROM chunks WHERE id=:id) - 1 AND (SELECT chunk_index FROM chunks WHERE id=:id) + 1 "
            "AND id <> :id ORDER BY chunk_index"), {"d": h.document_id, "u": h.unit_number, "id": h.chunk_id}).all()
        extra = "\n…\n".join(r[0] for r in rows)
        h.context = extra[: max(0, budget_chars - len(h.content))] if extra else ""


# ---------------------------------------------------------------- main entry

def retrieve(a: QueryAnalysis, queries: list[str], top_k: int | None = None) -> RetrievalResult:
    top_k = top_k or settings.context_chunks
    t0 = time.perf_counter()
    timings: dict[str, float] = {}
    ckey = key_for("retrieval-v1", cache.kb_version(), queries, a.departments, a.academic_years, a.semesters, a.year_of_study,
                   a.topics, a.fee_subtypes)
    cached = cache.get_json("retrieval", ckey)
    if cached:
        hits = [Hit.from_dict(h) for h in cached["hits"]]
        return RetrievalResult(hits, cached["confident"], cached["top_score"], cached["coverage"], {"cache_ms": round((time.perf_counter() - t0) * 1000, 1)},
                               cached.get("reason", ""), cache_hit=True)
    k = settings.retrieval_candidates
    lists: list[tuple[str, float, list[int]]] = []
    with session_scope() as s:
        t = time.perf_counter()
        for i, q in enumerate(queries):
            lists.append((f"fts{i}", 1.0, fts(s, q, a, k)))
        for i, q in enumerate(dict.fromkeys([queries[0], *a.search_queries[:2]])):
            lists.append((f"phrase{i}", 0.6, phrase(s, q, a, 20)))
        lists.append(("exact", 0.8, exact(s, a.original, a, 20)))
        timings["fts_ms"] = round((time.perf_counter() - t) * 1000, 1)
        t = time.perf_counter()
        for i, q in enumerate(queries[:3]):
            lists.append((f"vec{i}", 1.0, vector(s, q, a, k)))
        timings["vector_ms"] = round((time.perf_counter() - t) * 1000, 1)
        t = time.perf_counter()
        fused: dict[int, float] = {}
        signals: dict[int, dict] = {}
        for name, weight, ids in lists:
            for rank, cid in enumerate(ids, 1):
                fused[cid] = fused.get(cid, 0.0) + weight / (RRF_K + rank)
                signals.setdefault(cid, {})[name] = rank
        candidates = sorted(fused, key=fused.get, reverse=True)[: max(settings.rerank_top_k, top_k)]
        hits = load(s, candidates)
        timings["fusion_ms"] = round((time.perf_counter() - t) * 1000, 1)
        ordered = [hits[c] for c in candidates if c in hits]
        max_rrf = max(fused.values()) if fused else 1.0
        terms = a.core_terms + [t for q in a.search_queries for t in tx.content_terms(q)][:10]
        for h in ordered:
            h.rrf = fused[h.chunk_id] / max_rrf
            h.signals = signals.get(h.chunk_id, {})
            h.coverage = coverage(h, terms)
        t = time.perf_counter()
        # rerank against the clearest statement of the question: the planner's corrected intent (fixes typos,
        # translations, pronouns) when available, otherwise the resolved/original text
        intent = str((a.planner or {}).get("intent") or "").strip()
        rerank_query = intent if len(intent) > 5 else (a.resolved if a.is_followup else a.original)
        scores = reranker.rerank(rerank_query, [f"{h.title}. {h.heading}. {h.content}" for h in ordered]) if ordered else None
        timings["rerank_ms"] = round((time.perf_counter() - t) * 1000, 1)
        for i, h in enumerate(ordered):
            h.rerank = scores[i] if scores else None
            base = 0.7 * h.rerank + 0.3 * h.rrf if scores else 0.5 * h.rrf + 0.5 * h.coverage
            h.score = round(base + adjust(h, a), 4)
        ordered.sort(key=lambda h: -h.score)
        # department-specific questions: drop evidence with no department link at all
        if a.departments and not a.is_comparison:
            ordered = [h for h in ordered if department_evidence(h, a.departments)] or []
        # diversity: at most 4 passages per document
        final, per_doc = [], {}
        for h in ordered:
            per_doc[h.document_id] = per_doc.get(h.document_id, 0) + 1
            if per_doc[h.document_id] <= 4:
                final.append(h)
            if len(final) >= top_k:
                break
        t = time.perf_counter()
        attach_context(s, final)
        timings["context_ms"] = round((time.perf_counter() - t) * 1000, 1)
    top = final[0].score if final else 0.0
    best_cov = max((h.coverage for h in final[:5]), default=0.0)
    if scores is not None:
        best_rerank = max((h.rerank or 0) for h in final[:5]) if final else 0.0
        # evidence gate: a strong cross-encoder judgement, or a moderate one backed by lexical coverage
        confident = bool(final) and (best_rerank >= 0.5 or (best_rerank >= settings.rerank_threshold and best_cov >= settings.min_term_coverage))
    else:
        confident = bool(final) and top >= 0.55 and best_cov >= settings.min_term_coverage
    reason = "" if confident else (f"best evidence below threshold (rerank={max((h.rerank or 0) for h in final[:5]) if final else 0:.2f}, coverage={best_cov:.2f})"
                                   if final else "no candidates")
    result = RetrievalResult(final, confident, top, best_cov, timings, reason)
    timings["retrieval_total_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    cache.set_json("retrieval", ckey, {"hits": [h.to_dict() for h in final], "confident": confident, "top_score": top,
                                       "coverage": best_cov, "reason": reason}, settings.cache_retrieval_ttl_s)
    return result
