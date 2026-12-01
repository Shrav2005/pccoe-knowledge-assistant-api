# syntax=docker/dockerfile:1.7
# ---------- frontend build ----------
FROM node:22-alpine AS frontend
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# ---------- backend runtime (used by the worker) ----------
FROM python:3.12-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    MODEL_CACHE_DIR=/opt/models PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright HF_HUB_DISABLE_SYMLINKS_WARNING=1 \
    STORAGE_DIR=/data/storage
RUN apt-get update && apt-get install -y --no-install-recommends \
        libreoffice-writer-nogui libreoffice-calc-nogui libreoffice-impress-nogui \
        libgl1 libglib2.0-0 curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY backend/requirements.txt ./requirements.txt
RUN pip install -r requirements.txt && python -m playwright install --with-deps chromium && rm -rf /var/lib/apt/lists/*
# bake the open-source models into the image (no download at runtime)
RUN python -c "from fastembed import TextEmbedding; from fastembed.rerank.cross_encoder import TextCrossEncoder; \
TextEmbedding('BAAI/bge-small-en-v1.5', cache_dir='/opt/models'); TextCrossEncoder('Xenova/ms-marco-MiniLM-L-6-v2', cache_dir='/opt/models')" \
 && python -c "from rapidocr import RapidOCR; RapidOCR()"
COPY backend/alembic.ini ./alembic.ini
COPY backend/alembic ./alembic
COPY backend/app ./app
RUN useradd --create-home --uid 10001 app && mkdir -p /data/storage && chown -R app:app /data /app /opt/models \
 && chmod -R a+rX /opt/ms-playwright && find / -path /proc -prune -o -type d -name rapidocr -print 2>/dev/null | head -1 | xargs -r chown -R app:app
USER app

# ---------- API + built frontend ----------
FROM runtime AS app
COPY --from=frontend --chown=app:app /web/dist ./frontend/dist
EXPOSE 8000
