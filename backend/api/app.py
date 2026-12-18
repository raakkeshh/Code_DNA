"""FastAPI application factory for CodeDNA Module 8 & Auth API."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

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

    _mount_frontend_spa(app, cfg.frontend_dist_dir)

    return app


def _mount_frontend_spa(app: FastAPI, dist_dir: Path | None) -> None:
    """Serve compiled React frontend assets and SPA routes under the same origin."""
    if dist_dir is None:
        return
    dist_resolved = dist_dir.resolve()
    index_file = dist_resolved / "index.html"
    if not index_file.is_file():
        return

    assets_dir = dist_resolved / "assets"
    if assets_dir.is_dir():
        app.mount(
            "/assets",
            StaticFiles(directory=str(assets_dir)),
            name="frontend-assets",
        )

    @app.get("/{full_path:path}", include_in_schema=False)
    async def serve_spa(full_path: str):
        clean = full_path.lstrip("/")
        first_segment = clean.split("/", 1)[0]
        if first_segment in ("api", "docs", "redoc", "openapi.json"):
            raise HTTPException(status_code=404, detail="Not Found")

        if clean:
            candidate = (dist_resolved / clean).resolve()
            if candidate.is_relative_to(dist_resolved) and candidate.is_file():
                return FileResponse(candidate)

        return FileResponse(
            index_file,
            headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
        )


app = create_app()
