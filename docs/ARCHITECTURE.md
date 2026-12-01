# Architecture

## Components

| Component | Code | Responsibility |
|---|---|---|
| API | `backend/app/main.py`, `app/api/` | Auth, chat, conversations, admin dashboard API, serves the built frontend |
| Worker | `app/jobs/worker.py` | Runs jobs from the `jobs` table (crawl, retry, reprocess, OCR, embed, evaluate) in two lanes, embeds pending chunks when idle, schedules incremental syncs |
| Crawler | `app/crawler/` | URL normalisation & scope (`urls.py`), polite fetching (`fetcher.py`), link discovery (`links.py`), headless rendering (`browser.py`), the resumable crawl loop (`engine.py`) |
| Ingestion | `app/ingestion/` | Format detection and parsers (`parsers/`), OCR (`ocr.py`), structure-aware chunking (`chunking.py`), indexing / diffing / embeddings (`pipeline.py`) |
| Knowledge | `app/knowledge/` | Taxonomy (departments, topics, semesters, languages) and evidence-backed role extraction |
| Retrieval | `app/retrieval/` | Query understanding + optional planner (`query.py`), hybrid search, fusion, reranking, context (`search.py`) |
| Answering | `app/answer/` | Orchestration, verified roles, caching, logs (`service.py`), prompting & fallbacks (`generator.py`), citation validation (`citations.py`) |
| Providers | `app/providers/` | Gemini text generation, local/Gemini embeddings, local cross-encoder |
| Cache | `app/cache/redis_cache.py` | Optional Redis; versioned keys; transparent fallback |
| Evaluation | `app/evaluation/` | Fixed question bank + corpus-derived deep-document cases |

## Data model (PostgreSQL)

```
sources (URL inventory: status, crawl/extraction/indexing status, reasons, hashes, ETag, depth, priority)
  └─ documents (format, checksum, storage path, category, department, academic year, page accounting, OCR status)
       └─ document_units (page | slide | sheet | section | image: faithful text, structured blocks, OCR confidence)
       └─ chunks (parent/child, heading path, clause ref, unit number, departments[], academic_years[], semesters[], tsvector)
            └─ embeddings (vector(384) HNSW cosine, model, dimensions)
faculty_roles (department, person, role, evidence, document, page)      entities (programmes, notices, regulations, …)
departments · programmes · boilerplate_blocks · jobs · job_logs · query_logs · evaluation_runs/results · users · conversations · messages
```

Schema changes are Alembic migrations in `backend/alembic/versions/` (`alembic upgrade head` / `alembic downgrade -1`).

## Request path (one question)

1. **Understand** (rules, ~1 ms): language, Hindi/Marathi/Romanised term mapping, typo correction, topic, department, programme,
   semester (`7th sem` = `Semester VII` = `S7` = 7), academic year, follow-up resolution from the last user turns (the current
   question's own constraints always win), clarification when genuinely ambiguous.
2. **Plan** (optional Gemini call, only for non-English, misspelt, pronoun follow-ups or topic-less questions): up to 3 English
   search queries. Hints only — never evidence, never new constraints.
3. **Verified roles**: HOD questions with a department are answered from `faculty_roles` (evidence + source page), ranked by authority.
4. **Retrieve**: for each query variant — FTS (english + simple), phrase, exact tokens, pgvector — then reciprocal rank fusion,
   department filter (chunks tagged only with other departments are excluded), cross-encoder rerank, metadata adjustments
   (category, academic-year conflicts, semester match, low-confidence OCR), evidence gate, neighbouring passages as context.
5. **Compose**: Gemini with numbered passages and strict rules → `NOT_IN_SOURCES` becomes an explained abstention; without a model,
   verbatim cited excerpts.
6. **Validate citations**: markers must point at supplied passages; numbers in a cited sentence must appear in the cited passage
   (otherwise flagged "not verified"); citations carry URL, `#page=N`, page/slide/sheet, clause and a snippet.
7. **Cache & log**: grounded model answers are cached in Redis under the current knowledge-base version; timings per stage are
   stored in `query_logs` for the dashboard.

## Freshness & incremental updates

* Sync jobs revisit known URLs with `If-None-Match` / `If-Modified-Since`; unchanged documents are skipped by checksum.
* Changed documents are re-parsed; chunks are diffed by content hash so unchanged chunks keep their embeddings; removed chunks
  are deleted from FTS and vector indexes automatically (cascade).
* Every index change bumps `kb_version`; cache keys include it, so stale answers and citations are never served.

## Security

Environment-only secrets; PBKDF2-SHA256 (600k) passwords; HS256 JWT in HTTP-only SameSite cookies; login throttling; per-user
chat rate limit; admin routes require an admin user or `X-Admin-Token`; crawler restricted to allowed domains with SSRF checks
on every redirect and in the headless browser; upload type/size limits; crawled text treated as untrusted data in prompts;
security headers and request IDs on every response; logs redact keys.
