"""Server-controlled environment configuration for CodeDNA Module 8 & Auth API."""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import secrets

from core.llm_provider import load_dotenv_into_mapping


def _parse_bool(raw: str | None, default: bool = False) -> bool:
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _parse_int(raw: str | None, default: int, minimum: int = 1) -> int:
    if raw is None or not raw.strip():
        return default
    try:
        val = int(raw.strip())
        return max(minimum, val)
    except ValueError:
        return default


def _parse_csv(raw: str | None, default: tuple[str, ...]) -> list[str]:
    if raw is None or not raw.strip():
        return list(default)
    return [item.strip() for item in raw.split(",") if item.strip()]


@dataclass(slots=True)
class APIConfig:
    """Validated runtime settings for API storage, MongoDB, auth, security bounds, and LLM providers."""

    storage_dir: Path = field(
        default_factory=lambda: Path(__file__).resolve().parent.parent / "data"
    )
    cors_origins: list[str] = field(
        default_factory=lambda: [
            "http://localhost:5173",
            "http://127.0.0.1:5173",
            "http://localhost:3000",
            "http://127.0.0.1:3000",
            "http://localhost:8080",
            "http://127.0.0.1:8080",
        ]
    )
    frontend_url: str = "http://localhost:5173"
    frontend_dist_dir: Path | None = None
    environment: str = "development"
    mongodb_uri: str = "mongodb://127.0.0.1:27017"
    mongodb_database: str = "codedna"
    session_secret: str = field(default_factory=lambda: secrets.token_hex(32))
    session_ttl_hours: int = 168  # 7 days
    cookie_secure: bool = False
    cookie_samesite: str = "lax"
    api_token: str | None = None
    max_archive_bytes: int = 20 * 1024 * 1024  # 20 MiB compressed upload limit
    max_extract_bytes: int = 50 * 1024 * 1024  # 50 MiB uncompressed limit
    max_extract_files: int = 5_000
    max_file_bytes: int = 1 * 1024 * 1024  # 1 MiB individual file limit
    max_concurrent_jobs: int = 2
    job_timeout_seconds: int = 300
    stale_job_seconds: int = 600
    max_cached_repos: int = 2
    retrieval_mode: str = "semantic"
    rate_limit_expensive_per_min: int = 30
    rate_limit_auth_per_min: int = 15
    default_llm_provider: str = "mock"
    default_llm_model: str = "mock-codedna-v1"
    enforce_server_llm: bool = False
    ollama_base_url: str = "http://localhost:11434"
    allow_remote_llm: bool = False
    openai_base_url: str = "https://api.openai.com/v1"
    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    embedding_device: str = "cpu"
    dotenv_path: Path = field(
        default_factory=lambda: Path(__file__).resolve().parent.parent.parent / ".env"
    )

    @classmethod
    def from_env(cls, dotenv_path: str | Path | None = None) -> APIConfig:
        """Build configuration from environment variables and optional .env file."""
        resolved_dotenv = (
            Path(dotenv_path)
            if dotenv_path is not None
            else Path(__file__).resolve().parent.parent.parent / ".env"
        )
        dotenv = load_dotenv_into_mapping(resolved_dotenv)

        def _get(*keys: str) -> str | None:
            for key in keys:
                val = os.environ.get(key) or dotenv.get(key)
                if val is not None and val.strip() != "":
                    return val
            return None

        default_storage = Path(__file__).resolve().parent.parent / "data"
        storage_raw = _get("STORAGE_ROOT", "CODEDNA_STORAGE_DIR")
        storage_path = Path(storage_raw).resolve() if storage_raw else default_storage

        env_mode = (_get("ENVIRONMENT", "CODEDNA_ENV") or "development").strip().lower()
        is_prod = env_mode == "production"

        frontend_url = (
            _get("FRONTEND_URL", "RENDER_EXTERNAL_URL") or "http://localhost:5173"
        ).strip().rstrip("/")
        cors_list = _parse_csv(
            _get("CORS_ALLOWED_ORIGINS", "CODEDNA_CORS_ORIGINS"),
            (
                "http://localhost:5173",
                "http://127.0.0.1:5173",
                "http://localhost:3000",
                "http://127.0.0.1:3000",
                "http://localhost:8080",
                "http://127.0.0.1:8080",
            ),
        )
        if frontend_url and frontend_url not in cors_list and frontend_url.startswith(("http://", "https://")):
            cors_list.append(frontend_url)

        dist_raw = (_get("FRONTEND_DIST_DIR", "CODEDNA_FRONTEND_DIST_DIR") or "").strip()
        if dist_raw:
            frontend_dist_dir: Path | None = Path(dist_raw).resolve()
        else:
            docker_dist = Path(__file__).resolve().parent.parent / "frontend_dist"
            repo_dist = Path(__file__).resolve().parent.parent.parent / "frontend" / "dist"
            if (docker_dist / "index.html").is_file():
                frontend_dist_dir = docker_dist
            elif is_prod and (repo_dist / "index.html").is_file():
                frontend_dist_dir = repo_dist
            else:
                frontend_dist_dir = None

        cookie_secure = _parse_bool(_get("COOKIE_SECURE"), is_prod)
        raw_samesite = (_get("COOKIE_SAMESITE") or "lax").strip().lower()
        if raw_samesite not in ("lax", "strict", "none"):
            raw_samesite = "lax"

        session_secret = (_get("SESSION_SECRET", "CODEDNA_SESSION_SECRET") or "").strip()
        if not session_secret:
            session_secret = secrets.token_hex(32)

        raw_provider = (
            _get("CODEDNA_DEFAULT_LLM_PROVIDER", "CODEDNA_LLM_PROVIDER") or "mock"
        ).strip().lower()
        if raw_provider not in ("mock", "retrieval_only", "ollama", "openai_compatible"):
            raw_provider = "mock"

        raw_model = (_get("CODEDNA_LLM_MODEL") or "").strip()
        if not raw_model:
            raw_model = {
                "mock": "mock-codedna-v1",
                "retrieval_only": "none",
                "ollama": "qwen2.5-coder:7b",
                "openai_compatible": "openai/gpt-oss-120b",
            }.get(raw_provider, "mock-codedna-v1")

        enforce_raw = _get("CODEDNA_ENFORCE_SERVER_LLM")
        enforce_server_llm = (
            _parse_bool(enforce_raw, False)
            if enforce_raw is not None
            else (raw_provider == "openai_compatible")
        )

        raw_retrieval = (_get("CODEDNA_RETRIEVAL_MODE", "RETRIEVAL_MODE") or "").strip().lower()
        if raw_retrieval in ("lexical", "bm25", "lightweight"):
            retrieval_mode = "lexical"
        elif raw_retrieval in ("semantic", "hybrid", "sentence_transformer", "embeddings"):
            retrieval_mode = "semantic"
        else:
            retrieval_mode = "lexical" if is_prod else "semantic"

        job_timeout = _parse_int(_get("CODEDNA_JOB_TIMEOUT_SECONDS"), 300)
        stale_default = max(180, job_timeout + 60)

        return cls(
            storage_dir=storage_path,
            cors_origins=cors_list,
            frontend_url=frontend_url,
            frontend_dist_dir=frontend_dist_dir,
            environment=env_mode,
            mongodb_uri=(_get("MONGODB_URI", "CODEDNA_MONGODB_URI") or "mongodb://127.0.0.1:27017").strip(),
            mongodb_database=(_get("MONGODB_DATABASE", "CODEDNA_MONGODB_DATABASE") or "codedna").strip(),
            session_secret=session_secret,
            session_ttl_hours=_parse_int(_get("SESSION_TTL_HOURS", "CODEDNA_SESSION_TTL_HOURS"), 168),
            cookie_secure=cookie_secure,
            cookie_samesite=raw_samesite,
            api_token=(_get("CODEDNA_API_TOKEN") or "").strip() or None,
            max_archive_bytes=_parse_int(
                _get("MAX_UPLOAD_SIZE", "CODEDNA_MAX_ARCHIVE_BYTES"), 20 * 1024 * 1024
            ),
            max_extract_bytes=_parse_int(
                _get("MAX_EXTRACTED_SIZE", "CODEDNA_MAX_EXTRACT_BYTES"), 50 * 1024 * 1024
            ),
            max_extract_files=_parse_int(
                _get("MAX_ARCHIVE_FILE_COUNT", "CODEDNA_MAX_EXTRACT_FILES"), 5_000
            ),
            max_file_bytes=_parse_int(_get("CODEDNA_MAX_FILE_BYTES"), 1 * 1024 * 1024),
            max_concurrent_jobs=_parse_int(
                _get("CODEDNA_MAX_CONCURRENT_JOBS"), 1 if is_prod else 2
            ),
            job_timeout_seconds=job_timeout,
            stale_job_seconds=_parse_int(_get("CODEDNA_STALE_JOB_SECONDS"), stale_default),
            max_cached_repos=_parse_int(
                _get("CODEDNA_MAX_CACHED_REPOS"), 1 if is_prod else 4
            ),
            retrieval_mode=retrieval_mode,
            rate_limit_expensive_per_min=_parse_int(
                _get("CODEDNA_RATE_LIMIT_EXPENSIVE_PER_MIN"), 30
            ),
            rate_limit_auth_per_min=_parse_int(
                _get("CODEDNA_RATE_LIMIT_AUTH_PER_MIN"), 15
            ),
            default_llm_provider=raw_provider,
            default_llm_model=raw_model,
            enforce_server_llm=enforce_server_llm,
            ollama_base_url=(_get("CODEDNA_OLLAMA_BASE_URL") or "http://localhost:11434").strip(),
            allow_remote_llm=_parse_bool(_get("CODEDNA_ALLOW_REMOTE"), False),
            openai_base_url=(_get("CODEDNA_OPENAI_BASE_URL") or "https://api.openai.com/v1").strip(),
            embedding_model=(
                _get("CODEDNA_EMBEDDING_MODEL") or "sentence-transformers/all-MiniLM-L6-v2"
            ).strip(),
            embedding_device=(_get("CODEDNA_EMBEDDING_DEVICE") or "cpu").strip(),
            dotenv_path=resolved_dotenv,
        )
