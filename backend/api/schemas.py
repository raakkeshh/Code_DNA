"""Typed Pydantic v2 request and response schemas for CodeDNA Module 8 REST API."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class HealthResponse(BaseModel):
    status: str = "ok"
    service: str = "codedna-api"
    version: str = "1.0.0"


class ProviderStatusResponse(BaseModel):
    default_provider: str
    default_model: str
    ollama_base_url: str
    ollama_reachable: bool
    ollama_models: list[str] = Field(default_factory=list)
    allow_remote_llm: bool
    openai_base_url: str
    openai_key_configured: bool
    embedding_model: str
    embedding_device: str
    retrieval_mode: str = "semantic"
    api_auth_enabled: bool
    model_locked: bool = False


class ReadinessResponse(BaseModel):
    status: Literal["ready", "degraded"]
    storage_writable: bool
    database_connected: bool = True
    embedding_model: str
    provider_status: ProviderStatusResponse


class RegisterRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=80)
    email: str = Field(..., min_length=3, max_length=254)
    password: str = Field(..., min_length=8, max_length=128)


class LoginRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=254)
    password: str = Field(..., min_length=1, max_length=128)


class UpdateProfileRequest(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=80)
    email: str | None = Field(default=None, min_length=3, max_length=254)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(..., min_length=1, max_length=128)
    new_password: str = Field(..., min_length=8, max_length=128)


class UpdatePreferencesRequest(BaseModel):
    preferences: dict[str, Any] = Field(default_factory=dict)


class UserPublicResponse(BaseModel):
    user_id: str
    name: str
    email: str
    created_at: str
    updated_at: str


class AuthSessionResponse(BaseModel):
    user: UserPublicResponse
    csrf_token: str
    preferences: dict[str, Any] = Field(default_factory=dict)


class StorageSummaryResponse(BaseModel):
    total_projects: int
    total_analyzed_files: int
    repository_storage_bytes: int
    artifact_storage_bytes: int
    total_storage_bytes: int


class RegisterGitHubRequest(BaseModel):
    github_url: str = Field(..., min_length=10, max_length=500)
    repo_id: str | None = Field(default=None, max_length=64)
    auto_analyze: bool = True


class AnalyzeRequest(BaseModel):
    rebuild_index: bool = True
    max_chunk_tokens: int = Field(default=220, ge=64, le=1024)


class RepositoryStatsSummary(BaseModel):
    total_python_files: int = 0
    total_source_bytes: int = 0
    functions_count: int = 0
    classes_count: int = 0
    methods_count: int = 0
    graph_nodes: int = 0
    graph_edges: int = 0
    circular_dependencies_count: int = 0
    quality_score: float | None = None
    hotspots_count: int = 0
    indexed_chunks_count: int = 0
    coverage_status: str = "unavailable"
    search_mode: str = "semantic_hybrid"
    search_status_message: str | None = None


class RepositoryRecord(BaseModel):
    repo_id: str
    owner_id: str = ""
    name: str
    owner: str = "local"
    source_type: Literal["github", "archive", "sample"]
    url: str = ""
    storage_reference: str = ""
    status: Literal["registered", "analyzing", "ready", "failed", "deleting"] = "registered"
    artifacts_available: bool = True
    source_available: bool = True
    recovery_action: Literal["none", "reanalyze_github", "reupload_zip"] = "none"
    snapshot_hash: str = ""
    commit_sha: str | None = None
    branch: str | None = None
    created_at: str
    updated_at: str
    last_analyzed_at: str | None = None
    last_job_id: str | None = None
    error_message: str | None = None
    warnings: list[str] = Field(default_factory=list)
    stats: RepositoryStatsSummary = Field(default_factory=RepositoryStatsSummary)


class RepositoryListResponse(BaseModel):
    repositories: list[RepositoryRecord]


class JobStageProgress(BaseModel):
    stage: Literal[
        "queued",
        "cloning",
        "scanning",
        "parsing",
        "graph_construction",
        "quality_analysis",
        "indexing",
        "ready",
        "failed",
    ]
    progress_percent: int = Field(ge=0, le=100)
    message: str = ""


class JobRecord(BaseModel):
    job_id: str
    repo_id: str
    status: Literal["queued", "running", "completed", "failed"]
    current_stage: str
    progress_percent: int = Field(ge=0, le=100)
    stage_history: list[JobStageProgress] = Field(default_factory=list)
    created_at: str
    started_at: str | None = None
    updated_at: str | None = None
    heartbeat_at: str | None = None
    finished_at: str | None = None
    error: str | None = None
    warnings: list[str] = Field(default_factory=list)


class JobListResponse(BaseModel):
    jobs: list[JobRecord]


class DeleteRepositoryResponse(BaseModel):
    status: Literal["deleted"]
    repo_id: str


class OverviewResponse(BaseModel):
    repository: RepositoryRecord
    complexity_distribution: list[dict[str, Any]]
    component_breakdown: list[dict[str, Any]]
    top_hotspots: list[dict[str, Any]]
    recent_jobs: list[JobRecord]
    warnings: list[str] = Field(default_factory=list)


class FileTreeResponse(BaseModel):
    repo_id: str
    total_files: int
    files: list[dict[str, Any]]


class FileDetailResponse(BaseModel):
    repo_id: str
    file_path: str
    module_name: str
    line_count: int
    size_bytes: int
    sha256: str
    source_code: str
    functions: list[dict[str, Any]]
    classes: list[dict[str, Any]]
    imports: list[dict[str, Any]]
    variables: list[dict[str, Any]]
    function_calls: list[dict[str, Any]]
    incoming_dependencies: list[dict[str, Any]]
    outgoing_dependencies: list[dict[str, Any]]


class SymbolListResponse(BaseModel):
    repo_id: str
    total: int
    limit: int
    offset: int
    symbols: list[dict[str, Any]]


class GraphViewResponse(BaseModel):
    repo_id: str
    view_mode: Literal["file", "symbol"]
    total_graph_nodes: int
    total_graph_edges: int
    returned_nodes: int
    returned_edges: int
    truncated: bool = False
    nodes: list[dict[str, Any]]
    edges: list[dict[str, Any]]
    cycle_node_ids: list[str] = Field(default_factory=list)
    summary: dict[str, Any] = Field(default_factory=dict)


class ImpactRequest(BaseModel):
    targets: list[str] = Field(..., min_length=1, max_length=10)
    max_depth: int = Field(default=10, ge=1, le=50)
    include_heuristic: bool = False
    expand_container_targets: bool = True


class SearchRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=500)
    mode: Literal["hybrid", "semantic", "lexical"] = "hybrid"
    top_k: int = Field(default=8, ge=1, le=25)
    exclude_tests: bool = False
    symbol_type: str | None = None
    file_path_prefix: str | None = None
    min_similarity: float | None = Field(default=None, ge=-1.0, le=1.0)


class AskRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=1500)
    provider: Literal["mock", "retrieval_only", "ollama", "openai_compatible"] | None = None
    model_name: str | None = Field(default=None, max_length=120)
    retrieval_only: bool = False
    top_k: int = Field(default=5, ge=1, le=12)
    search_mode: Literal["hybrid", "semantic", "lexical"] = "hybrid"
    exclude_tests: bool = True
    use_history: bool = False
