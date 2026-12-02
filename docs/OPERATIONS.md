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

### Oracle Cloud Always Free

For a no-cost deployment, an OCI Ampere A1 VM can run the full Compose stack on ARM. The current Always Free allowance is
up to 2 OCPUs and 12 GB RAM, with up to 200 GB of block storage shared across eligible resources. Availability is not
guaranteed: OCI may reclaim an Always Free instance if it is idle, and new instances may be unavailable in a region. This is
appropriate for a college-project demo, not a strict uptime commitment. See Oracle's
[Always Free resource limits](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm).

1. Create an Ubuntu ARM VM in your OCI home region. Assign a public IPv4 address and allow inbound TCP ports 80 and 443 in
   the subnet security list or network security group. Restrict SSH (TCP 22) to your own current IP. Choose enough boot
   storage for Docker images and uploaded documents.
2. Connect over SSH and install the required packages:
   ```bash
   sudo apt update
   sudo apt install -y docker.io docker-compose-v2 git curl python3
   sudo systemctl enable --now docker
   sudo usermod -aG docker "$USER"
   ```
   Sign out and reconnect so the group change takes effect. If Ubuntu's UFW firewall is active, allow TCP ports 80 and 443
   there as well.
3. Clone this public repository and launch the setup script:
   ```bash
   git clone https://github.com/Shrav2005/pccoe-knowledge-assistant-api.git
   cd pccoe-knowledge-assistant-api
   bash scripts/deploy-oci.sh
   ```
   The script detects the VM's public IP, creates `.env` with random database/session/admin secrets if needed, keeps `.env`
   private on the VM, builds the app natively for ARM, and starts the Compose stack with Caddy. It does not expose the database
   or API port directly. A free `sslip.io` hostname and HTTPS certificate are configured automatically; after startup the
   URL is printed by the script. `GEMINI_API_KEY` is optional.
4. Open the printed URL, register the username in `ADMIN_USERS` (default `admin`), and start the first crawl from
   **Admin dashboard → Jobs**.

The database, Redis, document storage, and Caddy certificates use named Docker volumes, so they survive container rebuilds
and VM reboots as long as the VM's boot volume remains. Keep an off-VM backup for protection against instance/volume loss.
For updates, SSH in, run `git pull --ff-only`, then rerun `bash scripts/deploy-oci.sh`. Do not run `docker compose down -v`
unless you intentionally want to delete persistent data.

### Vercel frontend with the OCI backend

The root `vercel.json` deploys the Vite frontend and a small Node.js API proxy as Vercel services. Public `/api/*` requests
go to the proxy, which forwards them to the OCI HTTPS origin; all other paths go to the frontend. The proxy preserves the
browser's same-origin session-cookie flow. The persistent FastAPI API, worker, PostgreSQL, Redis, and document storage remain
on the OCI VM.

Import the repository with its root directory set to the repository root. Once the OCI deployment script prints its HTTPS
URL, set `API_ORIGIN` to that origin in the Vercel project's environment variables for the `api_proxy` service, then redeploy.
Do not include a path in `API_ORIGIN`; for example, use `https://<oci-hostname>`. No Vercel service binding is needed: the
proxy calls an external OCI host, while `/api/*` is exposed through the top-level Vercel rewrite.

**Render:** `render.yaml` defines the web service, background worker, PostgreSQL (enable the `vector` extension — the migration
does `CREATE EXTENSION vector`) and a Key Value (Redis) instance. The web and worker services each need ≥ 2 GB RAM (local models).
Note: Render's worker disk is ephemeral; original documents are re-downloaded on the next sync if lost (the index lives in PostgreSQL).

## Permanent public URL

A `trycloudflare.com` quick tunnel gets a **new random URL every time it restarts**. For a link that never changes, use one of:

**ngrok static domain (free, no domain needed)**
1. Sign up at ngrok.com → *Your Authtoken* (copy it) → *Domains* → claim the free static domain (e.g. `pccoe-assistant.ngrok-free.app`).
2. In `.env`: `NGROK_AUTHTOKEN=...`, `NGROK_DOMAIN=pccoe-assistant.ngrok-free.app`, `COOKIE_SECURE=true`.
3. `docker compose --profile ngrok up -d` → the site is at `https://<NGROK_DOMAIN>` permanently (survives restarts and reboots).

**Cloudflare named tunnel (your own domain on Cloudflare)**
1. Cloudflare dashboard → Zero Trust → Networks → Tunnels → *Create tunnel* (cloudflared) → copy the token.
2. Add a public hostname (e.g. `assistant.example.com`) → service `http://api:8000`.
3. In `.env`: `CLOUDFLARE_TUNNEL_TOKEN=...`, `COOKIE_SECURE=true`; then `docker compose --profile cloudflare up -d`.

Afterwards remove the old quick tunnel: `docker rm -f pccoe-quick-tunnel`.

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
