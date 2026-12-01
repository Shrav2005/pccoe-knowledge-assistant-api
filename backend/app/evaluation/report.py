"""Generate a coverage & quality report from the live database (all numbers are measured, none are typed in).

    docker compose exec worker python -m app.evaluation.report > docs/COVERAGE_REPORT.md
"""
from __future__ import annotations

import datetime as dt

from sqlalchemy import text

from app.db.session import session_scope


def q(s, sql: str):
    return s.execute(text(sql))


def table(rows, head) -> str:
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for r in rows:
        out.append("| " + " | ".join("" if v is None else str(v) for v in r) + " |")
    return "\n".join(out)


def main() -> str:
    with session_scope() as s:
        now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        status = q(s, "SELECT status, count(*) FROM sources GROUP BY 1 ORDER BY 2 DESC").all()
        hosts = q(s, "SELECT domain, count(*), count(*) FILTER (WHERE status='indexed'), count(*) FILTER (WHERE status IN ('pending','discovered','fetching')), "
                     "count(*) FILTER (WHERE status='failed'), count(*) FILTER (WHERE status='excluded') FROM sources GROUP BY 1 ORDER BY 2 DESC").all()
        fmts = q(s, "SELECT file_format, count(*), sum(expected_units), sum(extracted_units), round(sum(file_size)/1048576.0,1) FROM documents GROUP BY 1 ORDER BY 2 DESC").all()
        units = q(s, "SELECT status, count(*) FROM document_units GROUP BY 1 ORDER BY 2 DESC").all()
        ocr = q(s, "SELECT count(*), round(avg(ocr_confidence)::numeric,3), count(*) FILTER (WHERE status='low_confidence') FROM document_units WHERE extraction_method LIKE '%ocr%'").one()
        missing = q(s, "SELECT coalesce(sum(jsonb_array_length(missing_units)),0) FROM documents").scalar()
        chunks = q(s, "SELECT count(*) FILTER (WHERE level='child'), count(*) FILTER (WHERE level='parent'), "
                      "count(*) FILTER (WHERE level='child' AND embedding_status='done'), count(*) FILTER (WHERE level='child' AND embedding_status<>'done') FROM chunks").one()
        vectors = q(s, "SELECT count(*), count(DISTINCT model) FROM embeddings").one()
        cats = q(s, "SELECT category, count(*) FROM documents GROUP BY 1 ORDER BY 2 DESC").all()
        depts = q(s, "SELECT dep.name, count(d.id) FROM departments dep LEFT JOIN documents d ON d.department_id=dep.id GROUP BY 1 ORDER BY 2 DESC").all()
        roles = q(s, "SELECT dep.name, string_agg(DISTINCT f.person, '; ') FROM faculty_roles f JOIN departments dep ON dep.id=f.department_id "
                     "JOIN documents d ON d.id=f.document_id WHERE f.role='HOD' AND d.original_url LIKE '%academic-council%' GROUP BY 1 ORDER BY 1").all()
        excl = q(s, "SELECT coalesce(exclusion_reason, crawl_status), count(*) FROM sources WHERE status='excluded' GROUP BY 1 ORDER BY 2 DESC LIMIT 12").all()
        fails = q(s, "SELECT left(failure_reason, 70), count(*) FROM sources WHERE status='failed' GROUP BY 1 ORDER BY 2 DESC LIMIT 12").all()
        jobs = q(s, "SELECT id, job_type, status, trigger, started_at::timestamp(0), finished_at::timestamp(0) FROM jobs ORDER BY id").all()
        ev = q(s, "SELECT id, summary FROM evaluation_runs WHERE finished_at IS NOT NULL ORDER BY id DESC LIMIT 1").first()
        ev_rows = []
        if ev:
            ev_rows = s.execute(text("SELECT case_id, route, passed, latency_ms, checks FROM evaluation_results WHERE run_id=:r ORDER BY id"), {"r": ev.id}).all()
        ql = q(s, "SELECT count(*), percentile_cont(0.5) WITHIN GROUP (ORDER BY total_ms)::int, percentile_cont(0.95) WITHIN GROUP (ORDER BY total_ms)::int "
                  "FROM query_logs WHERE route NOT IN ('small-talk','clarify')").one()

    md = [f"# Coverage & quality report\n\nGenerated {now} from the live database.\n",
          "## Source discovery\n", table(status, ["URL status", "count"]), "",
          table(hosts, ["host", "URLs", "indexed", "pending", "failed", "excluded"]), "",
          "### Exclusion reasons\n", table(excl, ["reason", "URLs"]), "",
          "### Failure reasons\n", table(fails, ["reason", "URLs"]), "",
          "## Documents & extraction\n", table(fmts, ["format", "documents", "pages/units expected", "pages/units extracted", "MB"]), "",
          table(units, ["page/unit status", "count"]), "",
          f"OCR: **{ocr[0]}** pages/images transcribed, mean confidence **{ocr[1]}**, {ocr[2]} flagged low-confidence. Missing pages: **{missing}**.\n",
          "## Index\n",
          f"* Retrieval chunks: **{chunks[0]}** (+{chunks[1]} parent/section chunks)\n* Embedded: **{chunks[2]}** · not yet embedded: {chunks[3]}\n"
          f"* Vectors: **{vectors[0]}** from {vectors[1]} model(s)\n",
          table(cats, ["category", "documents"]), "", table(depts, ["department", "documents"]), "",
          "## Verified HOD records (Academic Council)\n", table(roles, ["department", "HOD"]) if roles else "_none extracted yet_", "",
          "## Answers\n", f"Questions answered (excluding small talk/clarifications): {ql[0]} · median {ql[1]} ms · p95 {ql[2]} ms\n"]
    if ev:
        md += [f"## Evaluation run {ev.id}\n", f"Summary: `{ev.summary}`\n",
               table([(r.case_id, r.route, "PASS" if r.passed else ("SKIP" if r.route == "skipped" else "FAIL"), r.latency_ms,
                       ", ".join(f"{k}={'ok' if v is True else v}" for k, v in (r.checks or {}).items())) for r in ev_rows],
                     ["case", "route", "result", "ms", "checks"])]
    md += ["", "## Jobs\n", table(jobs, ["#", "type", "status", "trigger", "started", "finished"])]
    return "\n".join(md)


if __name__ == "__main__":
    print(main())
