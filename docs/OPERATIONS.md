# Operations

## Services

| Service | Port (host) | Memory cap | Notes |
|---|---|---|---|
| `api` | `127.0.0.1:8800` (`APP_PORT`) | 1.2 GB | FastAPI + built frontend, 1 process (models are shared, requests run in a threadpool) |
| `worker` | – | 2 GB, 3 CPUs | Crawl, OCR, embeddings, evaluation |
| `db` | `127.0.0.1:55432` (`DB_PORT`) | 1 GB | PostgreSQL 17 + pgvector 0.8 |
| `redis` | `127.0.0.1:56379` (`REDIS_PORT`) | 320 MB | LRU cache, optional |

Health: `GET /api/health/live` (process), `GET /api/health` (database, pgvector, Redis, model, counts; 503 if the DB is down).

## Day-to-day

* **Start a crawl / sync**: Admin dashboard → Jobs → *Start incremental sync* (or
  `docker compose exec worker python -c "from app.jobs import queue; print(queue.enqueue('crawl', {'resync': True}))"`).
  A scheduled sync runs every `CRAWL_INTERVAL_HOURS` (default 24) after the first successful crawl. Crawls never start on boot.
* **Pause / resume / cancel**: Jobs tab. Paused crawls resume from the persistent queue; finished pages are not refetched.
* **After a crawl**: OCR and embedding-repair jobs are queued automatically when needed.
* **Retry failures**: Jobs → *Retry failed URLs* (404/410 are not retried).
* **Re-index after parser changes**: Jobs → *Re-extract & re-index stored documents* (uses stored originals, no network).
* **Inspect a source**: Sources tab → click a row (status, reasons, pages, OCR confidence, chunks and their tags).
* **Upload a document** not on the website: Sources tab → *Upload document*.

## Backup & restore

```powershell
.\scripts\backup.ps1                                   # backups\pccoe-db-<time>.dump + pccoe-storage-<time>.tgz
.\scripts\restore.ps1 -DbDump backups\pccoe-db-<time>.dump -StorageArchive backups\pccoe-storage-<time>.tgz
```
Dumps are PostgreSQL custom format (`pg_restore`). Restore asks for confirmation and replaces the current database.
Migrations: `docker compose exec api alembic downgrade -1` rolls back the latest schema change.

## Deployment

**Any Docker host (recommended):** a VM with 2+ vCPU and 8 GB RAM.
```bash
git clone <repo> && cd <repo> && cp .env.example .env   # fill secrets
docker compose up -d --build
```
Put an HTTPS reverse proxy (Caddy, Nginx, Cloudflare Tunnel) in front of `127.0.0.1:8800`, then set `COOKIE_SECURE=true`.

**Render:** `render.yaml` defines the web service, background worker, PostgreSQL (enable the `vector` extension — the migration
does `CREATE EXTENSION vector`) and a Key Value (Redis) instance. The web and worker services each need ≥ 2 GB RAM (local models).
Document originals and rendered pages use shared S3-compatible object storage so both services can read the same files after
restarts. Before deploying, configure `S3_BUCKET`, `S3_ENDPOINT_URL`, `S3_REGION`, `S3_ACCESS_KEY_ID` and
`S3_SECRET_ACCESS_KEY` in the Render dashboard; use the provider's endpoint and credentials, and grant access only to the
application bucket. For AWS S3, leave `S3_ENDPOINT_URL` empty and provide an AWS region. `S3_PREFIX` is configurable.
The database remains the source of truth for indexed text and metadata; Redis remains a disposable cache.

Existing files in an old local `/data/storage` directory are not copied automatically. Before switching an already-running
deployment to object storage, copy that directory to the bucket under the configured prefix while preserving the relative
paths stored in each document's `storage_path` and `rendered_path`. Then verify a reparse job can read a stored document.
For AWS S3, from a host that can access the old storage directory, run
`aws s3 sync /data/storage "s3://$S3_BUCKET/$S3_PREFIX"` with credentials scoped to this bucket. For an S3-compatible
provider, add its CLI's endpoint option. Do this before changing `STORAGE_BACKEND` to `s3`; keep the local copy until
verification succeeds.
Local Docker continues to use its persistent `storage` volume by default.

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| Docker Desktop stops responding, `500 Internal Server Error` from the Docker API | The Docker VM ran out of memory (many other containers). Stop unused stacks, raise Docker's memory in *Settings → Resources* or `%UserProfile%\.wslconfig` (`[wsl2] memory=10GB`), then `docker desktop restart`. Jobs resume automatically. |
| API answers slowly while a crawl runs | Expected: the worker shares CPU. The worker is capped at 3 CPUs; lower `CRAWL_CONCURRENCY` for faster answers during crawls. |
| Answers say "AI summarisation is unavailable" | Gemini key missing/invalid or all models overloaded; answers fall back to cited excerpts. Check `GEMINI_API_KEY`, logs (`pccoe.llm`). |
| "Awaiting OCR" in answers | Scanned pages are queued; run Jobs → *Run OCR on scanned pages*. |
| Pages from a subdomain never indexed | Check Coverage → exclusion reasons (e.g. `mechanical.pccoepune.com` disallows all crawlers in robots.txt). |
| `docker build` fails with "invalid file request" inside OneDrive | OneDrive "online-only" files: right-click the project folder → *Always keep on this device*. |
| Redis down | The app keeps working (cache is optional); the dashboard shows "unavailable — PostgreSQL fallback". |
