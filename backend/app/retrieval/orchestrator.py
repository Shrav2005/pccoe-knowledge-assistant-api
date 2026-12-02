"""Multi-query, multi-strategy retrieval with per-sub-question evidence maps.

plan → for each sub-question, run every generated query in parallel through PostgreSQL FTS, phrase and exact-identifier
matching and pgvector → type-weighted reciprocal rank fusion → official role records added as structured evidence →
cross-encoder rerank against the sub-question → adaptive top-k → (if weak) second round with backup queries and relaxed
filters → surrounding-passage context. Every hit records which generated queries found it.
"""
from __future__ import annotations

import copy
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from sqlalchemy import text

from app.core.config import settings
from app.db.session import session_scope
from app.providers import reranker
from app.retrieval import search
from app.retrieval.planner import Plan, QuerySpec
from app.retrieval.search import Hit

LOG = logging.getLogger("pccoe.orchestrator")
RRF_K = 60
TOPK = {"simple": 6, "profile": 9, "complex": 5, "multi": 5}   # per sub-question
MAX_VECTOR_QUERIES = 6
_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="retrieve")


@dataclass
class SubEvidence:
    index: int
    question: str
    hits: list[Hit] = field(default_factory=list)
    best_rerank: float = 0.0
    coverage: float = 0.0
    rounds: int = 1


@dataclass
class Evidence:
    groups: list[SubEvidence]
    timings: dict
    candidates: int
    vector_available: bool = True

    @property
    def hits(self) -> list[Hit]:
        seen, out = set(), []
        for g in self.groups:
            for h in g.hits:
                if h.chunk_id not in seen:
                    seen.add(h.chunk_id)
                    out.append(h)
        return out

    @property
    def plausible(self) -> bool:
        return any(g.hits and (g.best_rerank >= 0.01 or g.coverage >= 0.34) for g in self.groups)

    @property
    def strong(self) -> bool:
        return all(g.hits and (g.best_rerank >= 0.5 or (g.best_rerank >= settings.rerank_threshold and g.coverage >= settings.min_term_coverage))
                   for g in self.groups)


def _analysis_for(plan: Plan, departments: list[str]):
    a = copy.copy(plan.analysis)
    a.departments = departments
    a.academic_years = plan.academic_years
    return a


def _run(strategy: str, q: QuerySpec, a, k: int) -> tuple[QuerySpec, str, list[int], str | None]:
    fn = getattr(search, strategy)  # resolved at call time
    try:
        with session_scope() as s:
            return q, strategy, fn(s, q.text, a, k), None
    except Exception as exc:  # one failing strategy (e.g. vector index down) never breaks retrieval
        return q, strategy, [], f"{strategy}: {type(exc).__name__}"


def _role_evidence(plan: Plan, departments: list[str]) -> list[Hit]:
    """Official role records (HOD/Director…) extracted with evidence, offered to the model as structured passages."""
    persons = [p for p in (plan.entities.get("persons") or []) if isinstance(p, str) and len(p) > 3]
    if not departments and not persons:
        return []
    conds, params = [], {}
    if departments:
        conds.append("dep.name = ANY(:depts)")
        params["depts"] = departments
    for i, p in enumerate(persons[:3]):
        surname = re.split(r"[\s.]+", p.strip())[-1]
        if len(surname) > 2:
            conds.append(f"f.person ILIKE :p{i}")
            params[f"p{i}"] = f"%{surname}%"
    if not conds:
        return []
    with session_scope() as s:
        rows = s.execute(text(
            "SELECT f.id, f.person, f.role, f.department_label, f.academic_period, f.evidence, f.unit_number, d.id AS doc_id, d.title, "
            "d.original_url, d.file_format, coalesce(dep.name, '') AS dept FROM faculty_roles f JOIN documents d ON d.id = f.document_id "
            f"LEFT JOIN departments dep ON dep.id = f.department_id WHERE ({' OR '.join(conds)}) "
            "AND d.processing_status IN ('indexed','partial') ORDER BY d.processed_at DESC LIMIT 12"), params).all()
    out = []
    for r in rows:
        period = f", academic years {r.academic_period}" if r.academic_period else ""
        content = (f"Official record — {r.person}: {r.role}, {r.dept or r.department_label}{period}. "
                   f"Source text: \"{r.evidence[:300]}\"")
        out.append(Hit(-r.id, r.doc_id, r.title, r.original_url, "Role record", "", content,
                       "page" if r.file_format == "pdf" else "section", r.unit_number, "faculty", [r.dept] if r.dept else [], [], [],
                       r.file_format, {"role_record": True}))
    return out


def _persons(plan: Plan) -> list[str]:
    """Named people the user asked about (from the planner's entity extraction)."""
    names = [p for p in (plan.entities.get("persons") or []) if isinstance(p, str) and search.name_pattern(p)]
    return list(dict.fromkeys(names))[:3]


def _gather(plan: Plan, queries: list[QuerySpec], a) -> tuple[dict[int, float], dict[int, list], list[str]]:
    k = settings.retrieval_candidates
    tasks = []
    vec_budget = MAX_VECTOR_QUERIES
    for name in _persons(plan):  # entity search: every chunk that literally names the person (case/spacing tolerant)
        tasks.append(("person", QuerySpec(name, "entity", 0, 1.5), k))
    for q in queries:
        tasks.append(("fts", q, k))
        if q.type in ("exact", "normalized", "semantic", "contextual", "synonym", "backup", "entity") and vec_budget > 0:
            tasks.append(("vector", q, k))
            vec_budget -= 1
        if q.type in ("exact", "normalized", "section", "entity", "keyword"):
            tasks.append(("phrase", q, 20))
        if q.type in ("exact", "section", "entity"):
            tasks.append(("exact", q, 20))
    futures = [_pool.submit(_run, fn, q, a, kk) for fn, q, kk in tasks]
    fused: dict[int, float] = {}
    found_by: dict[int, list] = {}
    errors: list[str] = []
    for f in futures:
        q, strategy, ids, err = f.result()
        if err:
            errors.append(err)
        w = q.priority * {"fts": 1.0, "vector": 1.0, "phrase": 0.6, "exact": 0.8, "person": 1.0}.get(strategy, 1.0)
        for rank, cid in enumerate(ids, 1):
            fused[cid] = fused.get(cid, 0.0) + w / (RRF_K + rank)
            fb = found_by.setdefault(cid, [])
            if len(fb) < 6:
                fb.append(f"{strategy}:{q.type}:{q.text[:60]}")
    return fused, found_by, errors


def _select(sub_q: str, cand: list[Hit], plan: Plan, a, k: int) -> tuple[list[Hit], float, float]:
    terms = [t for t in re.findall(r"[a-z0-9]+", sub_q.lower()) if len(t) > 2]
    for h in cand:
        h.coverage = search.coverage(h, terms)
    persons = _persons(plan)
    if persons:
        # entity constraint: evidence about a named person must mention that person (like the department filter);
        # name-matching passages are guaranteed a place in the rerank pool
        for h in cand:
            h.meta = {**(h.meta or {}), "mentions_entity": any(search.mentions(h, p) for p in persons)}
        cand = sorted(cand, key=lambda h: not h.meta["mentions_entity"])
    pool = cand[: settings.rerank_top_k]
    scores = reranker.rerank(sub_q, [f"{h.title}. {h.heading}. {h.content}" for h in pool]) if pool else None
    for i, h in enumerate(pool):
        h.rerank = scores[i] if scores else None
        base = 0.7 * h.rerank + 0.3 * h.rrf if scores else 0.5 * h.rrf + 0.5 * h.coverage
        entity_adj = (0.2 if h.meta.get("mentions_entity") else -0.6) if persons else 0.0
        metadata_text = " ".join(str(v) for v in (
            h.title, h.heading, h.section_ref, h.category, h.meta.get("table_headers", [])
        )).casefold()
        entity_values = []
        for values in plan.entities.values():
            if isinstance(values, list):
                entity_values.extend(str(v) for v in values if isinstance(v, str) and v)
        constraints = plan.constraints if isinstance(plan.constraints, dict) else {}
        for values in constraints.values():
            if isinstance(values, list):
                entity_values.extend(str(v) for v in values if isinstance(v, str) and v)
            elif isinstance(values, str) and values:
                entity_values.append(values)
        entity_overlap = sum(bool(v and v.casefold() in metadata_text) for v in entity_values)
        table_adj = 0.12 if plan.requires_table and h.meta.get("table") else (0.03 if h.meta.get("table") else 0.0)
        h.score = round(base + search.adjust(h, a) + (0.15 if h.meta.get("role_record") else 0.0) + entity_adj
                        + 0.04 * min(entity_overlap, 4) + table_adj, 4)
    pool.sort(key=lambda h: -h.score)
    out, per_doc = [], {}
    for h in pool:
        per_doc[h.document_id] = per_doc.get(h.document_id, 0) + 1
        if per_doc[h.document_id] <= 4:
            out.append(h)
        if len(out) >= k:
            break
    if persons:
        out = [h for h in out if h.meta.get("mentions_entity")] or out[:2]  # keep off-entity passages only as a last resort
    best = max((h.rerank or 0.0) for h in out[:5]) if out else 0.0
    if persons and not any(h.meta.get("mentions_entity") for h in out):
        best = 0.0  # the named person never appears: treat as weak evidence
    cov = max((h.coverage for h in out[:5]), default=0.0)
    return out, best, cov


def retrieve(plan: Plan) -> Evidence:
    t0 = time.perf_counter()
    timings: dict[str, float] = {}
    k = TOPK.get(plan.complexity, 6)
    a = _analysis_for(plan, plan.departments)
    groups: list[SubEvidence] = []
    total_candidates = 0
    errors: list[str] = []
    roles = _role_evidence(plan, plan.departments)

    def one(i: int, sub) -> tuple[SubEvidence, int, list[str]]:
        g = SubEvidence(i, sub.question)
        errors: list[str] = []
        total_candidates = 0
        t = time.perf_counter()
        fused, found_by, errs = _gather(plan, sub.queries, a)
        errors += errs
        timings[f"search_{i}_ms"] = round((time.perf_counter() - t) * 1000, 1)
        hits = _load(fused, found_by)
        if i == 0:
            hits = roles + hits
        total_candidates += len(hits)
        t = time.perf_counter()
        g.hits, g.best_rerank, g.coverage = _select(sub.question, hits, plan, a, k)
        timings[f"rerank_{i}_ms"] = round((time.perf_counter() - t) * 1000, 1)
        weak = not g.hits or g.best_rerank < 0.3
        if weak and (plan.backup or plan.departments or _persons(plan)):
            # second round: backup queries, and no department filter (the entity may be tagged differently)
            t = time.perf_counter()
            a2 = _analysis_for(plan, [])
            extra = plan.backup or [QuerySpec(plan.normalized, "normalized")]
            fused2, fb2, errs2 = _gather(plan, list(sub.queries[:3]) + extra, a2)
            errors += errs2
            more = _load(fused2, fb2)
            merged = {h.chunk_id: h for h in g.hits}
            for h in more:
                merged.setdefault(h.chunk_id, h)
            hits2, best2, cov2 = _select(sub.question, list(merged.values()), plan, a2, k)
            if best2 >= g.best_rerank:
                g.hits, g.best_rerank, g.coverage = hits2, best2, cov2
            g.rounds = 2
            total_candidates += len(more)
            timings[f"round2_{i}_ms"] = round((time.perf_counter() - t) * 1000, 1)
        return g, total_candidates, errors

    # sub-questions are independent: search them concurrently (database I/O overlaps with reranking)
    subs = list(enumerate(plan.subquestions))
    if len(subs) > 1:
        with ThreadPoolExecutor(max_workers=min(4, len(subs)), thread_name_prefix="subq") as pool:
            results = list(pool.map(lambda x: one(*x), subs))
    else:
        results = [one(i, sub) for i, sub in subs]
    for g, n, errs in results:
        groups.append(g)
        total_candidates += n
        errors += errs

    t = time.perf_counter()
    with session_scope() as s:
        search.attach_context(s, [h for g in groups for h in g.hits if h.chunk_id > 0])
    timings["context_ms"] = round((time.perf_counter() - t) * 1000, 1)
    timings["retrieval_total_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    ev = Evidence(groups, timings, total_candidates, vector_available=not any(e.startswith("vector") for e in errors))
    if errors:
        timings["strategy_errors"] = sorted(set(errors))  # type: ignore[assignment]
    return ev


def _load(fused: dict[int, float], found_by: dict[int, list]) -> list[Hit]:
    ranked = sorted(fused, key=fused.get, reverse=True)[: max(settings.rerank_top_k * 2, 30)]
    if not ranked:
        return []
    with session_scope() as s:
        loaded = search.load(s, ranked)
    top = fused[ranked[0]]
    out = []
    for cid in ranked:
        h = loaded.get(cid)
        if h is None:
            continue
        h.rrf = fused[cid] / top
        h.signals = {"found_by": found_by.get(cid, [])}
        out.append(h)
    return out
