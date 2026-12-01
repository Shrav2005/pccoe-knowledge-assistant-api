"""Runtime configuration. Every value can be overridden with an environment variable."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

BACKEND_ROOT = Path(__file__).resolve().parents[1]
load_dotenv(BACKEND_ROOT / ".env")


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)).strip())
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)).strip())
    except ValueError:
        return default


def _list(name: str, default: str) -> list[str]:
    return [x.strip() for x in os.getenv(name, default).split(",") if x.strip()]


COLLEGE_NAME = os.getenv("COLLEGE_NAME", "PCCOE")
COLLEGE_FULL_NAME = os.getenv("COLLEGE_FULL_NAME", "Pimpri Chinchwad College of Engineering, Pune")

DATA_DIR = Path(os.getenv("DATA_DIR", str(BACKEND_ROOT / "data"))).resolve()
DOCUMENTS_DIR = DATA_DIR / "documents"
UPLOADS_DIR = DATA_DIR / "uploads"
SEED_DB = Path(os.getenv("SEED_DB", str(BACKEND_ROOT / "seed" / "index.db")))
DB_PATH = Path(os.getenv("DATABASE_PATH", str(DATA_DIR / "pccoe.db"))).resolve()
for _d in (DATA_DIR, DOCUMENTS_DIR, UPLOADS_DIR, DB_PATH.parent):
    _d.mkdir(parents=True, exist_ok=True)

# Crawl scope. A host is allowed when it equals a listed domain or is a subdomain of one.
START_URL = os.getenv("COLLEGE_START_URL", os.getenv("PCCOE_START_URL", "https://www.pccoepune.com/"))
ALLOWED_DOMAINS = [d.lower() for d in _list("ALLOWED_DOMAINS", "pccoepune.com")]
SEED_URLS = _list(
    "SEED_URLS",
    ",".join([
        "https://www.pccoepune.com/",
        "https://www.pccoepune.com/admission-home.php",
        "https://www.pccoepune.com/academic-council.php",
        "https://www.pccoepune.com/account.php",
        "https://www.pccoepune.com/contact-us.php",
        "https://www.pccoepune.com/facilities.php",
        "https://www.pccoepune.com/scholarship-details.php",
        "https://www.pccoepune.com/rules-and-regulations.php",
        "https://www.pccoepune.com/pccoe-collegiate-clubs.php",
        "https://www.pccoepune.com/direct-downloads.php",
        "https://www.pccoepune.com/news-and-events.php",
        "https://aiml.pccoepune.com/",
        "https://research.pccoepune.com/",
    ]),
)
MAX_CRAWL_PAGES = _int("MAX_CRAWL_PAGES", 600)
MAX_CRAWL_DEPTH = _int("MAX_CRAWL_DEPTH", 4)
CRAWL_DELAY_SECONDS = _float("CRAWL_DELAY_SECONDS", 0.4)
CRAWL_INTERVAL_HOURS = _float("CRAWL_INTERVAL_HOURS", 24)
CRAWL_ON_EMPTY_START = os.getenv("CRAWL_ON_EMPTY_START", "true").lower() in ("1", "true", "yes")
MAX_DOWNLOAD_BYTES = _int("MAX_DOWNLOAD_MB", 40) * 1024 * 1024
USER_AGENT = os.getenv("CRAWLER_USER_AGENT", "PCCOEKnowledgeAssistant/1.0 (+student information assistant; polite crawler)")

# Chunking and ranking
CHUNK_SIZE = _int("CHUNK_SIZE", 1150)
CHUNK_OVERLAP = _int("CHUNK_OVERLAP", 160)
CONFIDENCE_THRESHOLD = _float("CONFIDENCE_THRESHOLD", 0.50)

# Providers
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "auto").lower()  # auto | gemini | mock
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
_DEFAULT_CHAIN = "gemini-3.5-flash-lite,gemini-3.8-flash,gemini-3.1-flash-lite,gemini-3.5-flash"
GEMINI_MODELS = list(dict.fromkeys(([os.getenv("GEMINI_MODEL").strip()] if os.getenv("GEMINI_MODEL", "").strip() else [])
                                   + _list("GEMINI_MODELS", _DEFAULT_CHAIN)))
GEMINI_PLANNER_MODELS = _list("GEMINI_PLANNER_MODELS", "gemini-3.5-flash-lite,gemini-3.1-flash-lite")
GEMINI_EMBED_MODEL = os.getenv("GEMINI_EMBED_MODEL", "gemini-embedding-001")
EMBED_DIM = _int("EMBED_DIM", 768)

# Auth
JWT_SECRET = os.getenv("JWT_SECRET", "").strip()  # generated and persisted in the DB when empty
JWT_LIFETIME_MINUTES = _int("JWT_LIFETIME_MINUTES", 720)
COOKIE_SECURE = os.getenv("COOKIE_SECURE", "auto").lower()  # auto | true | false
ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "").strip()
ADMIN_USERS = {u.lower() for u in _list("ADMIN_USERS", "")}
ALLOW_REGISTRATION = os.getenv("ALLOW_REGISTRATION", "true").lower() in ("1", "true", "yes")
CORS_ORIGINS = _list("CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173")

# Conversation limits
MAX_MESSAGE_CHARS = 2000
MAX_STORED_MESSAGES = 300
MAX_CONTEXT_MESSAGES = 120
