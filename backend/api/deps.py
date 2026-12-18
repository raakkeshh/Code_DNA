"""Shared FastAPI state dependencies, session auth, ownership checks, and rate limiters."""

from __future__ import annotations

from typing import Any

from fastapi import Request

from api.auth import authenticate_session_request
from api.config import APIConfig
from api.database import MongoDatabaseManager
from api.job_manager import AnalysisJobManager
from api.security import SlidingWindowRateLimiter, verify_api_token
from api.storage import RepositoryStore


def get_config(request: Request) -> APIConfig:
    return request.app.state.config


def get_db(request: Request) -> MongoDatabaseManager:
    return request.app.state.db


def get_store(request: Request) -> RepositoryStore:
    return request.app.state.store


def get_job_manager(request: Request) -> AnalysisJobManager:
    return request.app.state.job_manager


def get_rate_limiter(request: Request) -> SlidingWindowRateLimiter:
    return request.app.state.rate_limiter


def require_auth(request: Request) -> dict[str, Any]:
    """Enforce optional deployment token + valid MongoDB user session + CSRF on mutations."""
    cfg: APIConfig = request.app.state.config
    db: MongoDatabaseManager = request.app.state.db
    verify_api_token(request, cfg.api_token)
    user_doc, _session_doc = authenticate_session_request(request, db, cfg, verify_csrf=True)
    request.state.user_doc = user_doc
    request.state.user_id = str(user_doc["_id"])
    return user_doc


def get_current_user_id(request: Request) -> str:
    """Return the authenticated user's ID (verifying session if not already attached)."""
    if hasattr(request.state, "user_id") and request.state.user_id:
        return str(request.state.user_id)
    user_doc = require_auth(request)
    return str(user_doc["_id"])
