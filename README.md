# AI College Knowledge Assistant

A retrieval-augmented chatbot that answers student questions about a college (configured for **PCCOE, Pune**) using only its official website and documents, and links every answer to the page or PDF page it came from.

- **Hybrid retrieval**: SQLite FTS5 (BM25) + dense vectors (Gemini embeddings), fused with the six-term ranker `R = 0.38D + 0.26C + 0.14L + 0.10T + 0.10F + 0.02P` and metadata adjustments (topic, department, academic year).
- **Query understanding**: rule-based extraction (topic, fee sub-type, department, programme, year, follow-ups, typos, Hindi/Marathi/Hinglish terms) plus an optional Gemini planner that proposes up to 3 search queries (retrieval hints only).
- **Answering**: confidence gate (τ = 0.50, term coverage ≥ 0.6/0.75) → Gemini composes a cited answer from passages, in the user's language. If no model is reachable it falls back to cited extractive excerpts; if evidence is weak it abstains instead of guessing.
- **Live official-source refresh**: when the index lacks evidence, up to 4 relevant official URLs are fetched (robots.txt, SSRF and size checks), indexed, and retrieval is repeated.
- **Ingestion**: domain-scoped crawler with a persistent priority queue, sitemap discovery, robots.txt, manual redirect validation, HTML (tables kept), PDF (per-page, for `#page=` citations), DOCX, PPTX, XLSX, CSV/TXT; incremental sync by chunk hash; scheduled recrawl (default 24 h).
- **Accounts**: registration/login, PBKDF2-SHA256 (600k iterations), HS256 JWT in an HTTP-only cookie, login throttling, private per-user conversations.

## Run locally (Windows)

```powershell
copy backend\.env.example backend\.env   # then put your GEMINI_API_KEY in backend\.env
.\start.ps1                               # creates .venv, builds the UI, serves http://127.0.0.1:8000
```

Register an account named in `ADMIN_USERS` (default `admin`) to get the **Sync now** and **Upload** buttons on the *Sources & coverage* page. Without a Gemini key the app still works using lexical retrieval and extractive answers.

Development mode (hot reload): `cd backend; ..\.venv\Scripts\python -m uvicorn app.main:app --reload --port 8000` and in another terminal `cd frontend; npm run dev` (Vite proxies `/api` to port 8000).

## Tests

```powershell
cd backend; ..\.venv\Scripts\python -m pip install -r requirements-dev.txt; ..\.venv\Scripts\python -m pytest
cd frontend; npm test
```

## Deploy

The repository builds a single Docker image (frontend + API). `backend/seed/index.db` holds a knowledge-only snapshot (no users or chats), imported on first boot so a fresh deployment can answer immediately. The scheduler then keeps it fresh.

**Render (recommended):** New → Blueprint → select this repository. Set `GEMINI_API_KEY` and `ADMIN_USERS` when prompted. `render.yaml` uses the Starter plan with a 2 GB disk so accounts, chats and the index persist across deploys. On the free plan, remove the `disk:` block: the index is re-seeded on each restart, but accounts and chats are lost.

**Any Docker host:**

```bash
docker build -t college-assistant .
docker run -p 10000:10000 -v assistant-data:/app/data -e GEMINI_API_KEY=... -e ADMIN_USERS=admin -e JWT_SECRET=$(openssl rand -hex 32) college-assistant
```

Behind HTTPS, set `COOKIE_SECURE=true`. To refresh the seed snapshot after a crawl: `python -c "from app import db; db.export_seed('seed/index.db')"` (run from `backend/`).

## API

| Method & path | Purpose |
|---|---|
| `GET /api/health`, `GET /api/stats` | Liveness, index and usage counts |
| `POST /api/auth/register`, `/login`, `/logout`, `GET /api/auth/me` | Accounts (cookie session) |
| `POST /api/chat` `{message, conversation_id?}` | Ask; stores the turn in the user's conversation |
| `GET/PATCH/DELETE /api/conversations[/{id}]` | List, restore, rename, delete own conversations |
| `POST /api/query` | One-off question without history |
| `GET /api/sources`, `/api/coverage` | Indexed sources, coverage by topic/host/queue |
| `GET /api/scraper/status`, `/api/scraper/history` | Live crawl progress and past runs |
| `POST /api/scraper/sync`, `/api/scraper/stop`, `/api/ingest` | Admin only (ADMIN_USERS or `X-Admin-Token`) |

## Configuration

All settings are environment variables; see `backend/.env.example`. Notable: `GEMINI_MODEL` (tried first, then a fallback chain), `ALLOWED_DOMAINS`, `SEED_URLS`, `MAX_CRAWL_PAGES`, `CRAWL_INTERVAL_HOURS` (0 disables), `CONFIDENCE_THRESHOLD`, `ALLOW_REGISTRATION`.

## Known limits

- The Gemini **free tier allows ~1,000 embedding requests/day**. Vectors are backfilled hourly as quota allows; until then retrieval runs lexical-only (scores are rescaled so the gate still applies).
- OCR for scanned PDFs is **not** implemented; such PDFs are flagged "low text quality".
- Coverage is bounded by the crawl cap, robots.txt and host availability; check *Sources & coverage*.
- The taxonomy, department aliases and multilingual word list are written for PCCOE and need adapting for another college.
- Ranking weights and thresholds are hand-set, not tuned on labelled data. No formal security audit has been done.
- The assistant is an information aid, not an official authority.
