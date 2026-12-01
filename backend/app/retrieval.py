"""Hybrid retrieval (SQLite FTS5 + dense vectors), six-term score fusion, metadata adjustments and the confidence gate.

R = 0.38 D + 0.26 C + 0.14 L + 0.10 T + 0.10 F + 0.02 P          (Eq. 1)
"""
from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field

import numpy as np

from . import config, ingest, llm, taxonomy
from .db import db
from .query import QueryPlan, content_terms

W_D, W_C, W_L, W_T, W_F, W_P = 0.38, 0.26, 0.14, 0.10, 0.10, 0.02
LEXICAL_MAX = W_C + W_L + W_T + W_F + W_P  # 0.62: best score reachable without a dense signal

_dense_lock = threading.Lock()
_dense = {"version": -1, "rowids": np.zeros(0, dtype=np.int64), "matrix": np.zeros((0, config.EMBED_DIM), dtype=np.float32)}


def stem(word: str) -> str:
    if re.search(r"[ऀ-ॿ]", word) or word.isdigit():
        return word
    for suffix, repl in (("ies", "y"), ("sses", "ss"), ("es", ""), ("s", "")):
        if len(word) > len(suffix) + 2 and word.endswith(suffix) and not word.endswith("ss"):
            if suffix == "es" and not re.search(r"(ch|sh|x|z)es$", word):
                continue
            return word[: -len(suffix)] + repl
    return word


def tokens(text: str) -> set[str]:
    return {stem(w) for w in re.findall(r"[a-z0-9]+|[ऀ-ॿ]+", taxonomy.norm(text))}


@dataclass
class Hit:
    rowid: int
    chunk_id: str
    source_id: int
    text: str
    title: str
    url: str
    page: int | None
    category: str
    department: str
    year: str
    doc_type: str
    dense: float = 0.0
    fts_rank: int | None = None
    score: float = 0.0
    coverage: float = 0.0
    variant: str = ""
    components: dict = field(default_factory=dict)


@dataclass
class RetrievalResult:
    hits: list[Hit]
    confident: bool
    top_score: float
    best_coverage: float
    dense_used: bool
    reason: str = ""


# ---------------------------------------------------------------- candidate generation

def _fts_query(terms: list[str]) -> str:
    safe = [t.replace('"', "") for t in terms if t.replace('"', "").strip()]
    return " OR ".join(f'"{t}"' for t in safe[:16])


def fts_candidates(terms: list[str], limit: int = 50) -> list[tuple[int, int]]:
    """Return (chunk rowid, 1-based FTS rank)."""
    q = _fts_query(terms)
    if not q:
        return []
    with db() as c:
        try:
            rows = c.execute(
                "SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ? ORDER BY bm25(chunks_fts, 1.0, 4.0, 2.0, 1.0, 2.0, 1.0) LIMIT ?",
                (q, limit),
            ).fetchall()
        except Exception:
            return []
    return [(r[0], i + 1) for i, r in enumerate(rows)]


def _load_dense() -> None:
    version = ingest.INDEX_VERSION["value"]
    with _dense_lock:
        if _dense["version"] == version:
            return
        with db() as c:
            rows = c.execute("SELECT rowid, embedding FROM chunks WHERE embedding IS NOT NULL").fetchall()
        if rows:
            _dense["rowids"] = np.fromiter((r[0] for r in rows), dtype=np.int64, count=len(rows))
            mats = [np.frombuffer(r[1], dtype=np.float32) for r in rows]
            mats = [m for m in mats if m.shape[0] == config.EMBED_DIM]
            if len(mats) != len(rows):
                rows = [r for r in rows if len(r[1]) == config.EMBED_DIM * 4]
                _dense["rowids"] = np.fromiter((r[0] for r in rows), dtype=np.int64, count=len(rows))
            _dense["matrix"] = np.vstack(mats) if mats else np.zeros((0, config.EMBED_DIM), dtype=np.float32)
        else:
            _dense["rowids"] = np.zeros(0, dtype=np.int64)
            _dense["matrix"] = np.zeros((0, config.EMBED_DIM), dtype=np.float32)
        _dense["version"] = version


def dense_candidates(variants: list[str], limit: int = 40) -> dict[str, list[tuple[int, float]]] | None:
    if not llm.enabled():
        return None
    _load_dense()
    if _dense["matrix"].shape[0] == 0:
        return None
    qv = llm.embed(variants, task="RETRIEVAL_QUERY")
    if qv is None:
        return None
    sims = qv @ _dense["matrix"].T
    out = {}
    for i, v in enumerate(variants):
        top = np.argsort(-sims[i])[:limit]
        out[v] = [(int(_dense["rowids"][j]), float(sims[i, j])) for j in top]
    return out


def load_hits(rowids: list[int]) -> dict[int, Hit]:
    if not rowids:
        return {}
    out = {}
    with db() as c:
        for start in range(0, len(rowids), 500):
            part = rowids[start:start + 500]
            marks = ",".join("?" * len(part))
            for r in c.execute(f"SELECT rowid,id,source_id,text,title,url,page,category,department,year,doc_type FROM chunks WHERE rowid IN ({marks})", part):
                out[r["rowid"]] = Hit(rowid=r["rowid"], chunk_id=r["id"], source_id=r["source_id"], text=r["text"], title=r["title"],
                                      url=r["url"], page=r["page"], category=r["category"], department=r["department"],
                                      year=r["year"], doc_type=r["doc_type"])
    return out


# ---------------------------------------------------------------- scoring

def score_hit(hit: Hit, terms: list[str], phrase: str, dense: float, fts_rank: int | None) -> tuple[float, float, dict]:
    qterms = list(dict.fromkeys(stem(t) for t in terms))
    if not qterms:
        return 0.0, 0.0, {}
    body = tokens(hit.text)
    meta = tokens(f"{hit.title} {hit.url} {hit.category} {hit.department}")
    title_url = tokens(f"{hit.title} {hit.url}")
    found = [t for t in qterms if t in body or t in meta]
    C = len(found) / len(qterms)
    L = 0.0
    for line in hit.text.split("\n"):
        if len(line) < 3:
            continue
        lt = tokens(line)
        L = max(L, sum(t in lt for t in qterms) / len(qterms))
        if L >= 1:
            break
    T = sum(t in title_url for t in qterms) / len(qterms)
    F = 1.0 / (1.0 + 0.04 * (fts_rank - 1)) if fts_rank else 0.0
    P = 1.0 if phrase and len(phrase.split()) > 1 and phrase in taxonomy.norm(hit.text) else 0.0
    D = min(1.0, max(0.0, dense))
    R = W_D * D + W_C * C + W_L * L + W_T * T + W_F * F + W_P * P
    return R, C, {"D": round(D, 3), "C": round(C, 3), "L": round(L, 3), "T": round(T, 3), "F": round(F, 3), "P": P}


def metadata_adjust(hit: Hit, plan: QueryPlan) -> float:
    adj = 0.0
    topic = plan.primary_topic
    wanted_categories = set(plan.topics)
    if "hod" in wanted_categories:
        wanted_categories.add("faculty")
    if plan.fee_subtypes == ["hostel"]:
        wanted_categories.add("hostel")
    if hit.category in wanted_categories:
        adj += 0.06
    if hit.category == "finance" and topic not in (None, "fees"):
        adj -= 0.10
    if plan.academic_year and hit.year and hit.year != plan.academic_year:
        adj -= 0.12
    if plan.departments:
        if hit.department and hit.department not in plan.departments:
            adj -= 0.25
        elif hit.department in plan.departments:
            adj += 0.05
        elif not any(re.search(p, taxonomy.norm(hit.text)) for d in plan.departments for p in taxonomy.DEPARTMENTS.get(d, [])):
            adj -= 0.05
    if topic == "hod" and re.search(r"\bHOD\b|head of (the )?department", hit.text, re.I):
        adj += 0.05
    if plan.fee_subtypes and "fees" in plan.topics:
        text = taxonomy.norm(hit.text + " " + hit.title + " " + hit.url)
        wanted = any(re.search(p, text) for s in plan.fee_subtypes for p in taxonomy.FEE_SUBTYPES[s])
        if wanted:
            adj += 0.04
    return adj


def expand_sources(hits: list[Hit], terms: list[str], n_sources: int) -> list[Hit]:
    """Pull every chunk of the best source(s) so answer-bearing tables in later chunks are not missed."""
    best_sources = list(dict.fromkeys(h.source_id for h in hits))[:n_sources]
    if not best_sources:
        return hits
    base = {h.source_id: h.score for h in hits}
    with db() as c:
        marks = ",".join("?" * len(best_sources))
        rows = c.execute(f"SELECT rowid FROM chunks WHERE source_id IN ({marks}) ORDER BY source_id, idx LIMIT 600", best_sources).fetchall()
    loaded = load_hits([r[0] for r in rows])
    known = {h.rowid for h in hits}
    qterms = [stem(t) for t in terms]
    extra = []
    for h in loaded.values():
        if h.rowid in known:
            continue
        body = tokens(h.text + " " + h.title)
        cov = sum(t in body for t in qterms) / max(1, len(qterms))
        h.coverage = cov
        h.score = 0.55 * base.get(h.source_id, 0) + 0.45 * cov
        h.variant = "source-expansion"
        extra.append(h)
    merged = sorted(hits + extra, key=lambda h: -h.score)
    return merged[:30]


def retrieve(plan: QueryPlan, variants: list[str], top_k: int = 12) -> RetrievalResult:
    dense_map = dense_candidates(variants) if variants else None
    dense_used = dense_map is not None
    scored: dict[int, Hit] = {}
    per_variant: list[tuple[str, list[str], dict[int, int], dict[int, float]]] = []
    all_rowids: set[int] = set()
    for v in variants:
        terms = content_terms(v)
        if v == variants[0] and plan.english_terms:
            terms = list(dict.fromkeys(terms + plan.english_terms))
        fts = dict(fts_candidates(terms)) if terms else {}
        dense = dict(dense_map.get(v, [])) if dense_map else {}
        per_variant.append((v, terms, fts, dense))
        all_rowids.update(fts)
        all_rowids.update(dense)
    loaded = load_hits(sorted(all_rowids))
    for v, terms, fts, dense in per_variant:
        phrase = " ".join(terms)
        for rowid in set(fts) | set(dense):
            base = loaded.get(rowid)
            if base is None:
                continue
            R, C, comp = score_hit(base, terms, phrase, dense.get(rowid, 0.0), fts.get(rowid))
            prev = scored.get(rowid)
            if prev is None or R > prev.score:
                hit = Hit(**{k: getattr(base, k) for k in ("rowid", "chunk_id", "source_id", "text", "title", "url", "page",
                                                           "category", "department", "year", "doc_type")})
                hit.score, hit.coverage, hit.variant, hit.components = R, C, v, comp
                hit.dense, hit.fts_rank = dense.get(rowid, 0.0), fts.get(rowid)
                scored[rowid] = hit
    hits = list(scored.values())
    if not dense_used:
        for h in hits:  # rescale so the threshold keeps its meaning without a dense signal
            h.score = h.score / LEXICAL_MAX
    for h in hits:
        h.score += metadata_adjust(h, plan)
    hits.sort(key=lambda h: -h.score)
    if not hits:
        return RetrievalResult([], False, 0.0, 0.0, dense_used, "no candidates")

    top = hits[0]
    gate_terms = content_terms(top.variant) or ["x"]
    min_cov = 0.6 if len(gate_terms) >= 3 else 0.75
    best_cov = max(h.coverage for h in hits[:5])
    confident = top.score >= config.CONFIDENCE_THRESHOLD and best_cov >= min_cov
    reason = "" if confident else f"top score {top.score:.2f} / coverage {best_cov:.2f} below gate"

    topic = plan.primary_topic
    n_expand = 3 if plan.wants_list else (2 if topic == "hod" else 1)
    if plan.wants_list or topic in ("fees", "hod", "faculty", "clubs", "placements", "syllabus", "calendar", "hostel", "contact"):
        hits = expand_sources(hits[:top_k], content_terms(" ".join(variants[:3])) + plan.english_terms, n_expand)
    else:
        hits = hits[:top_k]
    # one source should not crowd out all others
    final, per_source = [], {}
    for h in hits:
        per_source[h.source_id] = per_source.get(h.source_id, 0) + 1
        if per_source[h.source_id] <= 8:
            final.append(h)
    return RetrievalResult(final, confident, top.score, best_cov, dense_used, reason)
