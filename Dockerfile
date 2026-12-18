# Stage 1: Build the production React frontend using relative `/api` calls
FROM node:20-alpine AS frontend-builder

WORKDIR /frontend

COPY frontend/package*.json ./
RUN npm ci

COPY frontend/ ./
ENV VITE_API_BASE_URL=/api
RUN npm run build

# Stage 2: Minimal Python 3.11 runtime serving both FastAPI & compiled SPA
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    ENVIRONMENT=production \
    COOKIE_SECURE=true \
    COOKIE_SAMESITE=lax \
    STORAGE_ROOT=/app/data \
    HF_HOME=/app/hf_cache \
    FRONTEND_DIST_DIR=/app/frontend_dist \
    CODEDNA_RETRIEVAL_MODE=lexical \
    CODEDNA_MAX_CONCURRENT_JOBS=1 \
    CODEDNA_MAX_CACHED_REPOS=1 \
    OMP_NUM_THREADS=1 \
    MKL_NUM_THREADS=1 \
    TOKENIZERS_PARALLELISM=false

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

COPY backend/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir --extra-index-url https://download.pytorch.org/whl/cpu -r requirements.txt

COPY backend/core ./core
COPY backend/api ./api
COPY backend/main.py ./main.py
COPY backend/migrate_legacy_projects.py ./migrate_legacy_projects.py
COPY backend/tests/fixtures ./tests/fixtures
COPY --from=frontend-builder /frontend/dist /app/frontend_dist

RUN mkdir -p /app/data /app/hf_cache \
    && useradd --create-home --shell /bin/bash codedna \
    && chown -R codedna:codedna /app

USER codedna

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import os, urllib.request; port = os.environ.get('PORT', '8000'); urllib.request.urlopen(f'http://127.0.0.1:{port}/api/health', timeout=3)" || exit 1

CMD ["sh", "-c", "uvicorn api.app:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1"]
