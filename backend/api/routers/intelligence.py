"""Semantic & Hybrid Search (M6) and Evidence-Grounded RAG Assistant (M7) endpoints."""

from __future__ import annotations

import json
import logging

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse

from api.config import APIConfig
from api.deps import get_config, get_current_user_id, get_rate_limiter, get_store, require_auth
from api.schemas import AskRequest, SearchRequest
from api.security import SlidingWindowRateLimiter
from api.storage import RepositoryStore
from core.llm_provider import LLMConfigurationError
from core.models import LLMConfig, SearchQuery
from core.rag_engine import RAGConfig, RAGEngine

logger = logging.getLogger(__name__)
router = APIRouter(tags=["intelligence"], dependencies=[Depends(require_auth)])


@router.post("/repositories/{repo_id}/search")
def semantic_search_repository(
    repo_id: str,
    payload: SearchRequest,
    request: Request,
    owner_id: str = Depends(get_current_user_id),
    store: RepositoryStore = Depends(get_store),
    rate_limiter: SlidingWindowRateLimiter = Depends(get_rate_limiter),
) -> dict:
    """Execute Module 6 semantic, lexical (BM25), or hybrid (RRF) code search."""
    rate_limiter.check(request, bucket_prefix="search")
    _rec, _pr, _graph, _qr, search_engine = store.load_artifacts(repo_id, owner_id)
    if search_engine is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Search index has not been built for repository '{repo_id}'.",
        )

    sq = SearchQuery(
        query=payload.query,
        top_k=payload.top_k,
        mode=payload.mode,
        min_similarity=payload.min_similarity,
        file_path_prefix=payload.file_path_prefix,
        symbol_type=payload.symbol_type,
        exclude_tests=payload.exclude_tests,
    )
    resp = search_engine.search(sq)
    return resp.to_dict()


def _resolve_ask_settings(
    payload: AskRequest,
    config: APIConfig,
) -> tuple[str, str, bool]:
    """Enforce server-locked provider/model when enabled, else honor dev overrides."""
    if config.enforce_server_llm:
        eff_provider = config.default_llm_provider
        eff_model = config.default_llm_model
        return eff_provider, eff_model, eff_provider == "retrieval_only"

    is_retrieval_only = payload.retrieval_only
    eff_provider = (
        "retrieval_only"
        if is_retrieval_only
        else (payload.provider or config.default_llm_provider)
    )
    if eff_provider == "openai_compatible" and not config.allow_remote_llm:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "Remote LLM transmission is disabled by server configuration "
                "(set CODEDNA_ALLOW_REMOTE=true on the backend to enable opt-in remote calls)."
            ),
        )
    default_model_by_provider = {
        "mock": "mock-codedna-v1",
        "retrieval_only": "none",
        "ollama": config.default_llm_model if config.default_llm_provider == "ollama" else "qwen2.5-coder:7b",
        "openai_compatible": (
            config.default_llm_model
            if config.default_llm_provider == "openai_compatible"
            else "openai/gpt-oss-120b"
        ),
    }
    eff_model = (payload.model_name or "").strip() or default_model_by_provider.get(
        eff_provider, config.default_llm_model
    )
    return eff_provider, eff_model, (is_retrieval_only or eff_provider == "retrieval_only")


@router.post("/repositories/{repo_id}/ask")
def ask_rag_assistant(
    repo_id: str,
    payload: AskRequest,
    request: Request,
    owner_id: str = Depends(get_current_user_id),
    config: APIConfig = Depends(get_config),
    store: RepositoryStore = Depends(get_store),
    rate_limiter: SlidingWindowRateLimiter = Depends(get_rate_limiter),
) -> dict:
    """Answer developer questions grounded in M2-M6 repository artifacts via Module 7 RAG."""
    eff_provider, eff_model, is_retrieval_only = _resolve_ask_settings(payload, config)
    if eff_provider == "openai_compatible" and not config.allow_remote_llm:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "Remote LLM transmission is disabled by server configuration "
                "(set CODEDNA_ALLOW_REMOTE=true on the backend to enable opt-in remote calls)."
            ),
        )

    rate_limiter.check(request, bucket_prefix="rag")
    _rec, parse_result, graph, quality_report, search_engine = store.load_artifacts(repo_id, owner_id)

    eff_base_url: str | None = None
    if eff_provider == "ollama":
        eff_base_url = config.ollama_base_url
    elif eff_provider == "openai_compatible":
        eff_base_url = config.openai_base_url

    llm_cfg = LLMConfig(
        provider=eff_provider,
        model_name=eff_model,
        base_url=eff_base_url,
        allow_remote=config.allow_remote_llm if eff_provider == "openai_compatible" else False,
    )
    rag_cfg = RAGConfig(
        top_k=payload.top_k,
        search_mode=payload.search_mode,
        exclude_tests_by_default=payload.exclude_tests,
    )

    try:
        engine = RAGEngine(
            search_engine=search_engine,
            dependency_graph=graph,
            quality_report=quality_report,
            parse_result=parse_result,
            llm_config=llm_cfg,
            rag_config=rag_cfg,
            dotenv_path=config.dotenv_path,
        )
    except LLMConfigurationError as exc:
        logger.warning("Assistant configuration error in /ask: %s", exc)
        if config.enforce_server_llm:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="The assistant is temporarily unavailable.",
            ) from exc
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    rag_resp = engine.ask(
        payload.question,
        retrieval_only=is_retrieval_only,
        use_history=payload.use_history,
        top_k=payload.top_k,
        search_mode=payload.search_mode,
        exclude_tests=payload.exclude_tests,
    )
    return rag_resp.to_dict()


@router.post("/repositories/{repo_id}/ask/stream")
def stream_ask_rag_assistant(
    repo_id: str,
    payload: AskRequest,
    request: Request,
    owner_id: str = Depends(get_current_user_id),
    config: APIConfig = Depends(get_config),
    store: RepositoryStore = Depends(get_store),
    rate_limiter: SlidingWindowRateLimiter = Depends(get_rate_limiter),
) -> StreamingResponse:
    """Stream Module 7 RAG response tokens as NDJSON events with final validation trailer."""
    eff_provider, eff_model, is_retrieval_only = _resolve_ask_settings(payload, config)
    if eff_provider == "openai_compatible" and not config.allow_remote_llm:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "Remote LLM transmission is disabled by server configuration "
                "(set CODEDNA_ALLOW_REMOTE=true on the backend to enable opt-in remote calls)."
            ),
        )

    rate_limiter.check(request, bucket_prefix="rag")
    _rec, parse_result, graph, quality_report, search_engine = store.load_artifacts(repo_id, owner_id)

    eff_base_url: str | None = None
    if eff_provider == "ollama":
        eff_base_url = config.ollama_base_url
    elif eff_provider == "openai_compatible":
        eff_base_url = config.openai_base_url

    llm_cfg = LLMConfig(
        provider=eff_provider,
        model_name=eff_model,
        base_url=eff_base_url,
        allow_remote=config.allow_remote_llm if eff_provider == "openai_compatible" else False,
    )
    rag_cfg = RAGConfig(
        top_k=payload.top_k,
        search_mode=payload.search_mode,
        exclude_tests_by_default=payload.exclude_tests,
    )

    try:
        engine = RAGEngine(
            search_engine=search_engine,
            dependency_graph=graph,
            quality_report=quality_report,
            parse_result=parse_result,
            llm_config=llm_cfg,
            rag_config=rag_cfg,
            dotenv_path=config.dotenv_path,
        )
    except LLMConfigurationError as exc:
        logger.warning("Assistant configuration error in /ask/stream: %s", exc)
        if config.enforce_server_llm:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="The assistant is temporarily unavailable.",
            ) from exc
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    def _event_stream():
        for chunk in engine.stream_ask(
            payload.question,
            retrieval_only=is_retrieval_only,
            use_history=payload.use_history,
            top_k=payload.top_k,
            search_mode=payload.search_mode,
            exclude_tests=payload.exclude_tests,
            include_status_markers=False,
            repair_on_stream_end=True,
        ):
            if (
                chunk.startswith("[PRELIMINARY - UNVERIFIED")
                or chunk.lstrip().startswith("[VALIDATION:")
                or chunk.lstrip().startswith("[STREAM ERROR:")
            ):
                continue
            yield json.dumps({"type": "chunk", "content": chunk}) + "\n"
        final_resp = engine.last_stream_response
        if final_resp is not None:
            yield json.dumps({"type": "final", "response": final_resp.to_dict()}) + "\n"

    return StreamingResponse(_event_stream(), media_type="application/x-ndjson")
