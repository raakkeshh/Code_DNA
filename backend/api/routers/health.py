"""Health, readiness, and LLM provider status endpoints."""

from __future__ import annotations

import json
import os
from urllib.error import URLError
from urllib.request import Request as URLRequest, build_opener

from fastapi import APIRouter, Depends

from api.config import APIConfig
from api.database import MongoDatabaseManager
from api.deps import get_config, get_db, get_store, require_auth
from api.schemas import HealthResponse, ProviderStatusResponse, ReadinessResponse
from api.storage import RepositoryStore
from core.llm_provider import _NoRedirectHandler, load_dotenv_into_mapping

router = APIRouter(tags=["health"])


def probe_provider_status(config: APIConfig) -> ProviderStatusResponse:
    """Inspect server-controlled LLM and embedding status without leaking secrets."""
    ollama_reachable = False
    ollama_models: list[str] = []
    tags_url = f"{config.ollama_base_url.rstrip('/')}/api/tags"
    try:
        req = URLRequest(tags_url, method="GET")
        opener = build_opener(_NoRedirectHandler())
        with opener.open(req, timeout=1.5) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                ollama_reachable = True
                for m in parsed.get("models") or []:
                    if isinstance(m, dict) and m.get("name"):
                        ollama_models.append(str(m["name"]))
    except (URLError, TimeoutError, OSError, json.JSONDecodeError):
        ollama_reachable = False

    dotenv = load_dotenv_into_mapping(config.dotenv_path)
    openai_key = os.environ.get("CODEDNA_LLM_API_KEY") or dotenv.get("CODEDNA_LLM_API_KEY") or ""
    key_ok = bool(openai_key.strip() and openai_key.strip() != "your_api_key_here")

    return ProviderStatusResponse(
        default_provider=config.default_llm_provider,
        default_model=config.default_llm_model,
        ollama_base_url=config.ollama_base_url,
        ollama_reachable=ollama_reachable,
        ollama_models=ollama_models,
        allow_remote_llm=config.allow_remote_llm,
        openai_base_url=config.openai_base_url,
        openai_key_configured=key_ok,
        embedding_model=(
            "bm25-lexical" if config.retrieval_mode == "lexical" else config.embedding_model
        ),
        embedding_device=config.embedding_device,
        retrieval_mode=config.retrieval_mode,
        api_auth_enabled=bool(config.api_token),
        model_locked=config.enforce_server_llm,
    )


@router.get("/health", response_model=HealthResponse)
def health_check() -> HealthResponse:
    """Liveness check for Docker and orchestrator probes."""
    return HealthResponse()


@router.get("/ready", response_model=ReadinessResponse)
def readiness_check(
    config: APIConfig = Depends(get_config),
    db: MongoDatabaseManager = Depends(get_db),
    store: RepositoryStore = Depends(get_store),
) -> ReadinessResponse:
    """Readiness check verifying writable storage, MongoDB connectivity, and provider status."""
    writable = False
    try:
        probe = store.storage_dir / ".ready_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        writable = True
    except OSError:
        writable = False

    db_ok = db.ping()
    provider_status = probe_provider_status(config)
    return ReadinessResponse(
        status="ready" if (writable and db_ok) else "degraded",
        storage_writable=writable,
        database_connected=db_ok,
        embedding_model=config.embedding_model,
        provider_status=provider_status,
    )


@router.get(
    "/providers/status",
    response_model=ProviderStatusResponse,
    dependencies=[Depends(require_auth)],
)
def get_providers_status(
    config: APIConfig = Depends(get_config),
) -> ProviderStatusResponse:
    """Report available LLM and embedding providers (never returns secret keys)."""
    return probe_provider_status(config)
