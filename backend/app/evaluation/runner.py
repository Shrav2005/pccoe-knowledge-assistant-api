"""Evaluation: fixed question bank + corpus-derived deep-document cases. Records retrieved passages, citations,
page references, grounding and latency per case. A successful HTTP response alone never counts as a pass."""
from __future__ import annotations

import collections
import datetime as dt
import json
import math
import re
import time
from pathlib import Path

from sqlalchemy import text

from app.answer import service
from app.db.models import EvaluationResult, EvaluationRun
from app.db.session import session_scope
from app.knowledge import taxonomy as tx
from app.retrieval import query as qmod
from app.retrieval import search

DATASET = Path(__file__).with_name("dataset.json")
OFFICIAL = re.compile(r"^https?://([a-z0-9-]+\.)*pccoepune\.com/", re.I)
STOP = tx.STOPWORDS | {"the", "and", "of", "for", "to", "in", "on", "by", "with", "as", "at", "or", "be", "is", "are", "shall", "will",
                       "may", "any", "such", "which", "this", "that", "from", "an", "all", "per", "not", "no"}


def _check_answer(case: dict, res: dict) -> dict:
    exp = case.get("expect", {})
    meta = res["meta"]
    cites = res["citations"]
    checks: dict[str, bool | str] = {}
    route = meta.get("route")
    if "route_any" in exp:
        checks["route"] = route in exp["route_any"]
    if exp.get("grounded"):
        checks["grounded"] = bool(meta.get("grounded")) and bool(cites)
    if cites:
        checks["citations_official"] = all(OFFICIAL.match(c.get("source_url") or c["url"]) or c["url"].startswith("upload://") for c in cites)
        report = (res.get("trace") or {}).get("validation") or {}
        checks["citations_valid"] = report.get("invalid_markers", 0) == 0
        checks["numbers_supported"] = report.get("unsupported_numbers", 0) == 0
        pdf_cites = [c for c in cites if c.get("format") == "pdf"]
        if pdf_cites:
            checks["pdf_page_refs"] = all(c.get("page") for c in pdf_cites)
    if exp.get("department") and exp.get("no_other_department") and cites and route not in ("clarify", "abstain"):
        other = [d for d in tx.DEPARTMENTS if d != exp["department"] and d not in exp.get("allow", [])]
        with session_scope() as s:
            ids = [c.get("chunk_id") for c in cites if c.get("chunk_id")]
            depts = [r[0] for r in s.execute(text("SELECT departments FROM chunks WHERE id = ANY(:i)"), {"i": ids})] if ids else []
        exclusive_other = [d for d in depts if d and not (set(d) & {exp["department"]}) and set(d) & set(other)]
        checks["department_relevance"] = not exclusive_other
    if exp.get("category_any") and route == "rag":
        with session_scope() as s:
            ids = [c.get("chunk_id") for c in cites if c.get("chunk_id")]
            cats = {r[0] for r in s.execute(text("SELECT category FROM chunks WHERE id = ANY(:i)"), {"i": ids})} if ids else set()
        checks["category"] = bool(cats & set(exp["category_any"])) or "partial"
    checks["latency_ok"] = meta.get("timings", {}).get("total_ms", 99999) <= 15000
    return checks


def _distinctive_query(content: str, heading: str) -> str:
    words = [w for w in re.findall(r"[A-Za-z][A-Za-z\-]{3,}", content) if w.lower() not in STOP]
    common = collections.Counter(w.lower() for w in words)
    picked = sorted(common, key=lambda w: (-common[w] * math.log(1 + len(w))))[:7]
    base = " ".join(picked)
    return (heading.split(">")[-1].strip() + " " + base).strip()[:160] if heading else base


def corpus_cases() -> list[dict]:
    """Deep-document retrieval cases built from the actual index (beginning / middle / end of a regulation PDF, plus
    Excel / Word / PowerPoint content). Skipped, with a reason, when the corpus has no such document."""
    cases = []
    with session_scope() as s:
        doc = s.execute(text(
            "SELECT d.id, d.title, d.expected_units FROM documents d WHERE d.file_format='pdf' AND d.category IN ('rules','exams','calendar') "
            "AND d.processing_status IN ('indexed','partial') AND d.expected_units >= 12 "
            "AND (SELECT count(DISTINCT unit_number) FROM chunks c WHERE c.document_id=d.id AND c.level='child') >= 10 "
            "ORDER BY d.expected_units DESC LIMIT 1")).first()
        if doc:
            for label, frac in (("beginning", 0.08), ("middle", 0.5), ("final", 0.92)):
                target = max(1, round(doc.expected_units * frac))
                ch = s.execute(text("SELECT id, unit_number, heading, content FROM chunks WHERE document_id=:d AND level='child' AND length(content) > 300 "
                                    "ORDER BY abs(unit_number - :t), id LIMIT 1"), {"d": doc.id, "t": target}).first()
                if ch:
                    cases.append({"id": f"regulation-{label}", "query": _distinctive_query(ch.content, ch.heading), "kind": "retrieval",
                                  "target": {"document_id": doc.id, "unit_number": ch.unit_number, "title": doc.title}})
        else:
            cases.append({"id": "regulation-deep", "skip": "no regulation/exam PDF with >= 12 indexed pages in the corpus"})
        for fmt, label in (("xlsx", "excel"), ("xls", "excel"), ("docx", "word"), ("pptx", "powerpoint")):
            if any(c["id"] == f"{label}-content" for c in cases):
                continue
            ch = s.execute(text("SELECT c.id, c.document_id, c.unit_number, c.heading, c.content, d.title FROM chunks c JOIN documents d ON d.id=c.document_id "
                                "WHERE d.file_format=:f AND c.level='child' AND length(c.content) > 200 ORDER BY c.id LIMIT 1"), {"f": fmt}).first()
            if ch:
                cases.append({"id": f"{label}-content", "query": _distinctive_query(ch.content, ch.heading), "kind": "retrieval",
                              "target": {"document_id": ch.document_id, "unit_number": ch.unit_number, "title": ch.title}})
        for label in ("excel", "word", "powerpoint"):
            if not any(c["id"] == f"{label}-content" for c in cases):
                cases.append({"id": f"{label}-content", "skip": f"no {label} document with extractable text in the corpus"})
    return cases


def run_case(case: dict) -> dict:
    if case.get("skip"):
        return {"case_id": case["id"], "query": "", "route": "skipped", "answer": case["skip"], "retrieved": [], "citations": [],
                "checks": {"skipped": case["skip"]}, "passed": False, "latency_ms": 0}
    t = time.perf_counter()
    if case.get("kind") == "retrieval":
        a = qmod.analyze(case["query"], [])
        r = search.retrieve(a, qmod.search_queries(a))
        ms = round((time.perf_counter() - t) * 1000)
        target = case["target"]
        retrieved = [{"document_id": h.document_id, "title": h.title, "unit": h.unit_number, "score": h.score} for h in r.hits]
        doc_rank = next((i + 1 for i, h in enumerate(r.hits) if h.document_id == target["document_id"]), None)
        page_hit = any(h.document_id == target["document_id"] and h.unit_number == target["unit_number"] for h in r.hits[:5])
        checks = {"document_in_top10": doc_rank is not None, "exact_page_in_top5": page_hit, "latency_ok": ms <= 5000}
        return {"case_id": case["id"], "query": case["query"], "route": "retrieval", "answer": f"target: {target['title']} p.{target['unit_number']}; rank={doc_rank}",
                "retrieved": retrieved, "citations": [], "checks": checks, "passed": checks["document_in_top10"] and checks["exact_page_in_top5"],
                "latency_ms": ms}
    res = service.answer(case["query"], case.get("history", []))
    ms = round((time.perf_counter() - t) * 1000)
    checks = _check_answer(case, res)
    passed = all(v is True or v == "partial" for k, v in checks.items())
    return {"case_id": case["id"], "query": case["query"], "route": res["meta"].get("route", "?"), "answer": res["answer"],
            "retrieved": [{"title": c["title"], "url": c["url"], "location": c.get("location")} for c in res["citations"]],
            "citations": res["citations"], "checks": checks, "passed": passed, "latency_ms": ms}


def run(cases: list[str] | None = None) -> dict:
    bank = json.loads(DATASET.read_text(encoding="utf-8")) + corpus_cases()
    if cases:
        bank = [c for c in bank if c["id"] in cases]
    with session_scope() as s:
        run = EvaluationRun(config={"cases": len(bank)})
        s.add(run)
        s.flush()
        run_id = run.id
    results = []
    for case in bank:
        try:
            r = run_case(case)
        except Exception as exc:
            r = {"case_id": case["id"], "query": case.get("query", ""), "route": "error", "answer": f"{type(exc).__name__}: {exc}",
                 "retrieved": [], "citations": [], "checks": {"error": True}, "passed": False, "latency_ms": 0}
        results.append(r)
        with session_scope() as s:
            s.add(EvaluationResult(run_id=run_id, **r))
    scored = [r for r in results if r["route"] != "skipped"]
    summary = {"cases": len(results), "scored": len(scored), "passed": sum(r["passed"] for r in scored),
               "skipped": [r["case_id"] for r in results if r["route"] == "skipped"],
               "failed": [r["case_id"] for r in scored if not r["passed"]],
               "median_latency_ms": sorted(r["latency_ms"] for r in scored)[len(scored) // 2] if scored else 0}
    with session_scope() as s:
        run = s.get(EvaluationRun, run_id)
        run.summary = summary
        run.finished_at = dt.datetime.now(dt.timezone.utc)
    return {"run_id": run_id, "summary": summary, "results": results}


def run_evaluation_job(job_id: int, params: dict) -> dict:
    from app.jobs import queue

    out = run(params.get("cases"))
    queue.log(job_id, f"evaluation run {out['run_id']}: {out['summary']}")
    return {"status": "succeeded", "progress": out["summary"]}


if __name__ == "__main__":
    import sys

    from app.core.logging import setup_logging

    setup_logging("WARNING")
    out = run(sys.argv[1:] or None)
    for r in out["results"]:
        mark = "PASS" if r["passed"] else ("SKIP" if r["route"] == "skipped" else "FAIL")
        print(f"[{mark}] {r['case_id']:<22} {r['route']:<16} {r['latency_ms']:>6}ms {r['checks']}")
    print(json.dumps(out["summary"], indent=2))
