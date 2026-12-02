"""Typed application settings loaded from environment variables (and a .env file for local runs)."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Annotated

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

CsvList = Annotated[list[str], NoDecode]

BACKEND_ROOT = Path(__file__).resolve().parents[2]
PROJECT_ROOT = BACKEND_ROOT.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(str(PROJECT_ROOT / ".env"), str(BACKEND_ROOT / ".env")),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- identity
    college_name: str = "PCCOE"
    college_full_name: str = "Pimpri Chinchwad College of Engineering, Pune"
    environment: str = "development"

    # --- storage
    database_url: str = ""
    postgres_user: str = "pccoe"
    postgres_password: str = ""
    postgres_db: str = "pccoe"
    db_host: str = "127.0.0.1"
    db_port: int = 55432
    db_pool_size: int = 10
    redis_url: str = ""
    redis_port: int = 56379
    storage_backend: str = "local"  # local | s3
    storage_dir: Path = PROJECT_ROOT / "data" / "storage"
    s3_bucket: str = ""
    s3_endpoint_url: str = ""
    s3_region: str = "auto"
    s3_access_key_id: str = ""
    s3_secret_access_key: str = ""
    s3_prefix: str = ""
    model_cache_dir: Path = PROJECT_ROOT / "data" / "models"

    # --- crawl scope & politeness
    start_url: str = "https://www.pccoepune.com/"
    allowed_domains: CsvList = Field(default_factory=lambda: ["pccoepune.com"])
    seed_urls: CsvList = Field(default_factory=lambda: [
        "https://www.pccoepune.com/",
        "https://www.pccoepune.com/sitemap.xml",
        "https://computer.pccoepune.com/", "https://it.pccoepune.com/", "https://entc.pccoepune.com/",
        "https://mechanical.pccoepune.com/", "https://civil.pccoepune.com/", "https://fe.pccoepune.com/",
        "https://aiml.pccoepune.com/", "https://mca.pccoepune.com/", "https://compregional.pccoepune.com/",
        "https://research.pccoepune.com/", "https://i-mace.pccoepune.com/", "https://sig.pccoepune.com/",
    ])
    crawl_max_pages: int = 20000          # per run; the persistent queue resumes on the next run
    crawl_max_depth: int = 10
    crawl_concurrency: int = 4
    crawl_host_delay_s: float = 0.5       # minimum gap between requests to the same host
    crawl_timeout_s: float = 30
    crawl_max_retries: int = 3
    crawl_interval_hours: float = 24      # scheduled incremental sync; 0 disables
    max_download_mb: int = 60
    user_agent: str = "PCCOEKnowledgeAssistant/3.0 (student information assistant; polite crawler)"
    dynamic_render: bool = True           # use a headless browser when static HTML is too thin
    browser_channel: str = ""             # "" = bundled Chromium; "msedge" / "chrome" use an installed browser

    # --- extraction
    ocr_enabled: bool = True
    ocr_min_chars_per_page: int = 40      # pages with less text are OCR'd
    ocr_max_pages_per_doc: int = 400
    soffice_path: str = ""                # LibreOffice for legacy .doc/.xls/.ppt; autodetected when empty

    # --- chunking / retrieval
    chunk_target_tokens: int = 320
    chunk_max_tokens: int = 480
    chunk_overlap_tokens: int = 48
    retrieval_candidates: int = 60
    rerank_top_k: int = 20
    context_chunks: int = 10
    rerank_threshold: float = 0.15        # sigmoid(reranker logit) for the best passage
    min_term_coverage: float = 0.5

    # --- models
    embedding_provider: str = "local"     # local | gemini
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    embedding_dim: int = 384
    model_threads: int = 4                # ONNX intra-op threads per model (avoid CPU oversubscription)
    reranker_model: str = "Xenova/ms-marco-MiniLM-L-6-v2"
    reranker_enabled: bool = True
    llm_provider: str = "gemini"          # gemini | none
    gemini_api_key: str = ""
    gemini_models: CsvList = Field(default_factory=lambda: [
        "gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-3.1-flash-lite", "gemini-3.5-flash"])
    gemini_planner_models: CsvList = Field(default_factory=lambda: ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"])
    gemini_embedding_model: str = "gemini-embedding-001"
    llm_timeout_s: float = 20
    llm_deadline_s: float = 35

    # --- cache
    cache_enabled: bool = True
    cache_answer_ttl_s: int = 6 * 3600
    cache_retrieval_ttl_s: int = 3600
    cache_embedding_ttl_s: int = 7 * 24 * 3600

    # --- auth & API
    jwt_secret: str = ""
    jwt_lifetime_minutes: int = 720
    cookie_secure: str = "auto"
    admin_token: str = ""
    admin_users: CsvList = Field(default_factory=lambda: ["admin"])
    allow_registration: bool = True
    cors_origins: CsvList = Field(default_factory=lambda: ["http://localhost:5173", "http://127.0.0.1:5173"])
    max_message_chars: int = 2000
    chat_rate_per_minute: int = 20

    @field_validator("allowed_domains", "seed_urls", "gemini_models", "gemini_planner_models", "admin_users", "cors_origins", mode="before")
    @classmethod
    def _split_csv(cls, v):
        if isinstance(v, str):
            v = v.strip()
            if v.startswith("["):
                import json
                return json.loads(v)
            return [x.strip() for x in v.split(",") if x.strip()]
        return v

    @field_validator("storage_backend")
    @classmethod
    def _validate_storage_backend(cls, value: str) -> str:
        backend = value.strip().lower()
        if backend not in {"local", "s3"}:
            raise ValueError("STORAGE_BACKEND must be 'local' or 's3'.")
        return backend

    @property
    def sqlalchemy_url(self) -> str:
        if self.database_url:
            url = self.database_url
            for prefix in ("postgres://", "postgresql://"):  # hosted providers hand out driver-less URLs
                if url.startswith(prefix):
                    return "postgresql+psycopg://" + url[len(prefix):]
            return url
        return f"postgresql+psycopg://{self.postgres_user}:{self.postgres_password}@{self.db_host}:{self.db_port}/{self.postgres_db}"

    @property
    def effective_redis_url(self) -> str:
        return self.redis_url or f"redis://127.0.0.1:{self.redis_port}/0"

    @property
    def llm_enabled(self) -> bool:
        return self.llm_provider == "gemini" and bool(self.gemini_api_key)


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    s.storage_dir.mkdir(parents=True, exist_ok=True)
    s.model_cache_dir.mkdir(parents=True, exist_ok=True)
    return s


settings = get_settings()
