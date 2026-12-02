# PCCOE AI Knowledge Assistant

An AI assistant that answers questions about **Pimpri Chinchwad College of Engineering (PCCOE), Pune** using only the college's
official websites and documents — and cites the exact page, PDF page or slide every answer comes from.

It crawls `*.pccoepune.com` (respecting robots.txt), reads web pages, PDFs (with OCR for scanned pages), Word, Excel, PowerPoint,
CSV, RTF and images, indexes everything in PostgreSQL + pgvector, and answers with a hybrid retrieval pipeline and Gemini.
When it cannot verify something, it says so and explains why (not crawled yet, awaiting OCR, blocked by robots.txt, …).

> Independent student project. Not an official PCCOE service; confirm important decisions with the college office.

## Quick start (Windows, Docker Desktop)

```powershell
git clone https://github.com/Shrav2005/pccoe-knowledge-assistant.git
cd pccoe-knowledge-assistant
.\scripts\setup.ps1        # checks Docker, creates .env with random secrets, builds and starts everything
```

Open **http://127.0.0.1:8800**, register the username `admin` (listed in `ADMIN_USERS`), open **Admin dashboard → Jobs** and
click **Start incremental sync** to crawl the PCCOE sites. Answers improve as pages are indexed; the dashboard shows live progress.

| Command | What it does |
|---|---|
| `.\scripts\start.ps1` | Start / restart all services (never creates duplicates) |
| `.\scripts\build.ps1` | Rebuild the image after code changes (OneDrive-safe) and restart |
| `.\scripts\stop.ps1` | Stop services (data is kept) |
| `.\scripts\backup.ps1` | Database dump + document archive into `backups\` |
| `.\scripts\restore.ps1 -DbDump backups\x.dump [-StorageArchive backups\y.tgz]` | Restore (asks for confirmation) |
| `.\scripts\dev.ps1` | Development mode: DB/Redis in Docker, API + worker + Vite with hot reload |
| `docker compose logs -f worker` | Watch crawling / OCR / embedding |

Requirements: Docker Desktop with **≥ 6 GB** assigned to its VM (the stack is capped at ≈ 4.5 GB: worker 2 GB, API 1.2 GB,
PostgreSQL 1 GB, Redis 320 MB). A Gemini API key is optional — without it answers are verbatim cited excerpts.

## Architecture

```
React + TypeScript + Tailwind (Vite)  ──►  FastAPI (api container)  ──►  PostgreSQL 17 + pgvector (source of truth)
                                              │   ▲                         ▲
                                              ▼   │                         │
                                      Redis (optional cache)        Worker container (jobs)
                                                                   crawl · parse · OCR · chunk · embed · evaluate
```

* **Crawler** – persistent, resumable queue in PostgreSQL (`sources`), sitemap + link + JS-handler + iframe discovery, canonical
  and checksum de-duplication, robots.txt, per-host rate limiting, SSRF checks, conditional requests for incremental sync,
  headless Chromium (Playwright) for thin/JavaScript pages. Every URL has a state:
  `discovered → pending → fetching → parsed → indexed` or `failed` / `excluded` with the exact reason.
* **Extraction** – HTML (headings, lists, tables with headers; menus/footers and site-wide boilerplate removed), PDF via PyMuPDF
  (every page kept with its number, headings, ruled tables), DOCX, PPTX (slides, tables, speaker notes), XLSX/XLS (sheet + cell
  range), CSV, TXT/MD, RTF, XML, legacy DOC/PPT/ODF via LibreOffice, PNG/JPG/WEBP and scanned pages via RapidOCR with confidence.
  Per-document page accounting: expected / extracted / missing / failed / OCR pages.
* **Knowledge base** – Source → Document → Page/Slide/Sheet → Chunk (parent/child) → Embedding, plus departments, programmes,
  verified HOD/role records with evidence, and entity tags (departments, semesters, academic years) on every chunk.
* **Retrieval** – PostgreSQL full-text (English + exact tokens) + phrase + exact-code matching + pgvector HNSW, fused with
  reciprocal rank fusion, entity-aware filters (a Mechanical question never returns Computer-only evidence), local cross-encoder
  reranking, evidence gate, surrounding-passage context.
* **Answers** – Gemini (model fallback chain) composes from numbered passages only; citations are validated (unknown markers
  removed, numbers checked against the cited passage). Verified HOD answers come straight from the role records, ranked by
  source authority (Academic Council > department page > event report). Clarifying questions for genuinely ambiguous input.
* **Models** – embeddings `BAAI/bge-small-en-v1.5` and reranker `ms-marco-MiniLM-L-6-v2` run locally (open source, no quota).

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) and [docs/OPERATIONS.md](docs/OPERATIONS.md) (backup, updates, troubleshooting).

## Tests and evaluation

```powershell
cd backend; ..\.venv\Scripts\python -m pytest        # isolated pccoe_test database; never touches live data
cd frontend; npm test; npm run build
docker compose exec worker python -m app.evaluation.runner   # PCCOE evaluation set against the live index
```

## Deployment

The repository is a standard Docker Compose application: any VM with Docker (e.g. a 2 vCPU / 8 GB cloud VM) runs it with
`docker compose up -d` behind an HTTPS reverse proxy (set `APP_BIND=127.0.0.1`, `COOKIE_SECURE=true`). For a zero-cost,
best-effort cloud option, see the [Oracle Always Free deployment guide](docs/OPERATIONS.md#oracle-cloud-always-free).
Oracle may reclaim idle free instances, so this is not a guaranteed-uptime service. `render.yaml` describes the same topology
for Render (web service + background worker + managed PostgreSQL with pgvector + Key Value). See
[docs/OPERATIONS.md](docs/OPERATIONS.md#deployment).
