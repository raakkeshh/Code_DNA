"""FastAPI application factory for CodeDNA Module 8 & Auth API."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from api.config import APIConfig
from api.database import MongoDatabaseManager
from api.job_manager import AnalysisJobManager
from api.routers import analysis, auth, code, health, intelligence, repositories
from api.security import SlidingWindowRateLimiter
from api.storage import RepositoryStore
from core.embedding_engine import EmbedderProtocol


def create_app(
    config: APIConfig | None = None,
    *,
    embedder: EmbedderProtocol | None = None,
    mongo_client: Any | None = None,
) -> FastAPI:
    """Create and configure the CodeDNA FastAPI application instance."""
    cfg = config or APIConfig.from_env()
    db = MongoDatabaseManager(cfg, client=mongo_client)
    db.ensure_indexes()

    store = RepositoryStore(cfg, db, embedder=embedder)
    store.recover_interrupted_jobs()
    job_manager = AnalysisJobManager(store, cfg)
    rate_limiter = SlidingWindowRateLimiter(
        max_requests=cfg.rate_limit_expensive_per_min,
        window_seconds=60.0,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        try:
            yield
        finally:
            job_manager.shutdown()
            db.close()

    app = FastAPI(
        title="CodeDNA Intelligence API",
        version="1.0.0",
        description=(
            "Static Python codebase intelligence API powering AST exploration, "
            "NetworkX dependency graphs, reverse-BFS change impact analysis, code quality metrics, "
            "semantic/hybrid code search, evidence-grounded RAG, and multi-user authentication."
        ),
        lifespan=lifespan,
    )
    app.state.config = cfg
    app.state.db = db
    app.state.store = store
    app.state.job_manager = job_manager
    app.state.rate_limiter = rate_limiter

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-API-Key", "X-CSRF-Token"],
    )

    app.include_router(health.router, prefix="/api")
    app.include_router(auth.router, prefix="/api")
    app.include_router(repositories.router, prefix="/api")
    app.include_router(code.router, prefix="/api")
    app.include_router(analysis.router, prefix="/api")
    app.include_router(intelligence.router, prefix="/api")

    return app


app = create_app()
