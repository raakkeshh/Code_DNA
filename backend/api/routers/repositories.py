"""Repository registration, ZIP upload, job polling, and safe deletion endpoints."""

from __future__ import annotations

from pathlib import Path
import shutil

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile, status

from api.config import APIConfig
from api.deps import (
    get_config,
    get_current_user_id,
    get_job_manager,
    get_rate_limiter,
    get_store,
    require_auth,
)
from api.job_manager import AnalysisJobManager
from api.schemas import (
    AnalyzeRequest,
    DeleteRepositoryResponse,
    JobListResponse,
    JobRecord,
    RegisterGitHubRequest,
    RepositoryListResponse,
    RepositoryRecord,
)
from api.security import (
    ArchiveValidationError,
    SlidingWindowRateLimiter,
    safe_extract_archive,
    slugify_repo_id,
    validate_repo_id,
)
from api.storage import RepositoryStore, utc_now_iso
from core.repository import InvalidGitHubURLError, validate_github_url

router = APIRouter(tags=["repositories"], dependencies=[Depends(require_auth)])


@router.get("/repositories", response_model=RepositoryListResponse)
def list_repositories(
    owner_id: str = Depends(get_current_user_id),
    store: RepositoryStore = Depends(get_store),
) -> RepositoryListResponse:
    """List persisted analyzed and registered projects owned by the current user."""
    return RepositoryListResponse(repositories=store.list_repositories(owner_id))


@router.post(
    "/repositories/github",
    response_model=dict,
    status_code=status.HTTP_201_CREATED,
)
def register_github_repository(
    payload: RegisterGitHubRequest,
    request: Request,
    owner_id: str = Depends(get_current_user_id),
    store: RepositoryStore = Depends(get_store),
    job_manager: AnalysisJobManager = Depends(get_job_manager),
    rate_limiter: SlidingWindowRateLimiter = Depends(get_rate_limiter),
) -> dict:
    """Validate and register a public HTTPS GitHub repository URL for the current user."""
    rate_limiter.check(request, bucket_prefix="ingest")
    try:
        validated = validate_github_url(payload.github_url)
        owner = validated.owner
        repo_name = validated.name
        normalized_url = validated.normalized_url
    except InvalidGitHubURLError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    existing = store.find_repository_by_url(owner_id, normalized_url)
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"GitHub repository '{normalized_url}' is already in your projects as "
                f"'{existing.name}'. Open it from Projects or reanalyze it there."
            ),
        )

    if payload.repo_id:
        candidate_id = validate_repo_id(payload.repo_id)
        try:
            store.get_repository(candidate_id, owner_id)
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Project ID '{candidate_id}' already exists.",
            )
        except HTTPException as exc:
            if exc.status_code != status.HTTP_404_NOT_FOUND:
                raise
        repo_id = store.allocate_unique_repo_id(owner_id, candidate_id)
    else:
        repo_id = store.allocate_unique_repo_id(
            owner_id, slugify_repo_id(f"{owner}-{repo_name}")
        )

    now = utc_now_iso()
    rec = RepositoryRecord(
        repo_id=repo_id,
        owner_id=owner_id,
        name=repo_name,
        owner=owner,
        source_type="github",
        url=normalized_url,
        status="registered",
        created_at=now,
        updated_at=now,
    )
    store.save_repository(rec)

    job: JobRecord | None = None
    if payload.auto_analyze:
        job = job_manager.submit_analysis(repo_id, owner_id)
        rec = store.get_repository(repo_id, owner_id)

    return {
        "repository": rec.model_dump(),
        "job": job.model_dump() if job else None,
    }


@router.post(
    "/repositories/upload",
    response_model=dict,
    status_code=status.HTTP_201_CREATED,
)
async def upload_repository_archive(
    request: Request,
    file: UploadFile = File(...),
    name: str | None = Form(default=None),
    auto_analyze: bool = Form(default=True),
    owner_id: str = Depends(get_current_user_id),
    config: APIConfig = Depends(get_config),
    store: RepositoryStore = Depends(get_store),
    job_manager: AnalysisJobManager = Depends(get_job_manager),
    rate_limiter: SlidingWindowRateLimiter = Depends(get_rate_limiter),
) -> dict:
    """Upload and safely extract a Python `.zip` archive into user-isolated storage."""
    rate_limiter.check(request, bucket_prefix="ingest")
    filename = file.filename or "upload.zip"
    raw_bytes = await file.read(config.max_archive_bytes + 1)
    if len(raw_bytes) > config.max_archive_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=f"Uploaded ZIP exceeds {config.max_archive_bytes} byte limit.",
        )

    base_name = (name or "").strip() or Path(filename).stem or "uploaded-repo"
    repo_id = store.allocate_unique_repo_id(owner_id, slugify_repo_id(base_name))
    pdir = store.repo_dir(repo_id, owner_id)
    paths = store.project_paths(repo_id, owner_id)
    source_dir = paths["repository"]
    try:
        for sub in paths.values():
            sub.mkdir(parents=True, exist_ok=True)
        extracted_count, extracted_bytes = safe_extract_archive(
            raw_bytes,
            filename,
            source_dir,
            max_archive_bytes=config.max_archive_bytes,
            max_total_bytes=config.max_extract_bytes,
            max_files=config.max_extract_files,
            max_file_bytes=config.max_file_bytes,
        )
    except ArchiveValidationError as exc:
        shutil.rmtree(pdir, ignore_errors=True)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    now = utc_now_iso()
    rec = RepositoryRecord(
        repo_id=repo_id,
        owner_id=owner_id,
        name=base_name,
        owner="upload",
        source_type="archive",
        url=f"archive://{repo_id}",
        status="registered",
        created_at=now,
        updated_at=now,
        warnings=[f"Safely extracted {extracted_count} file(s) ({extracted_bytes} bytes)."],
    )
    store.save_repository(rec)

    job: JobRecord | None = None
    if auto_analyze:
        job = job_manager.submit_analysis(repo_id, owner_id)
        rec = store.get_repository(repo_id, owner_id)

    return {
        "repository": rec.model_dump(),
        "job": job.model_dump() if job else None,
    }


@router.post(
    "/repositories/sample",
    response_model=dict,
    status_code=status.HTTP_201_CREATED,
)
def load_sample_repository(
    request: Request,
    fixture: str = Query(default="search_project", pattern="^(search_project|impact_project|quality_project)$"),
    owner_id: str = Depends(get_current_user_id),
    store: RepositoryStore = Depends(get_store),
    job_manager: AnalysisJobManager = Depends(get_job_manager),
    rate_limiter: SlidingWindowRateLimiter = Depends(get_rate_limiter),
) -> dict:
    """Register an isolated copy of a curated fixture repository for the current user."""
    rate_limiter.check(request, bucket_prefix="ingest")
    fixtures_root = Path(__file__).resolve().parents[2] / "tests" / "fixtures"
    fixture_dir = (fixtures_root / fixture).resolve()
    if not fixture_dir.is_dir() or not fixture_dir.is_relative_to(fixtures_root.resolve()):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Sample fixture not found.")

    repo_id = store.allocate_unique_repo_id(owner_id, slugify_repo_id(f"sample-{fixture}"))
    paths = store.project_paths(repo_id, owner_id)
    for sub in paths.values():
        sub.mkdir(parents=True, exist_ok=True)
    shutil.copytree(fixture_dir, paths["repository"], dirs_exist_ok=True)

    now = utc_now_iso()
    rec = RepositoryRecord(
        repo_id=repo_id,
        owner_id=owner_id,
        name=fixture,
        owner="sample",
        source_type="sample",
        url=f"sample://{fixture}",
        status="registered",
        created_at=now,
        updated_at=now,
    )
    store.save_repository(rec)
    job = job_manager.submit_analysis(repo_id, owner_id)
    rec = store.get_repository(repo_id, owner_id)
    return {
        "repository": rec.model_dump(),
        "job": job.model_dump(),
    }


@router.get("/repositories/{repo_id}", response_model=RepositoryRecord)
def get_repository(
    repo_id: str,
    owner_id: str = Depends(get_current_user_id),
    store: RepositoryStore = Depends(get_store),
) -> RepositoryRecord:
    """Return metadata and analysis statistics for a user-owned project."""
    return store.get_repository(repo_id, owner_id)


@router.post("/repositories/{repo_id}/analyze", response_model=JobRecord)
def trigger_reanalysis(
    repo_id: str,
    request: Request,
    payload: AnalyzeRequest | None = None,
    owner_id: str = Depends(get_current_user_id),
    job_manager: AnalysisJobManager = Depends(get_job_manager),
    rate_limiter: SlidingWindowRateLimiter = Depends(get_rate_limiter),
) -> JobRecord:
    """Start or re-run asynchronous Modules 1–6 analysis and indexing."""
    rate_limiter.check(request, bucket_prefix="analyze")
    req_body = payload or AnalyzeRequest()
    return job_manager.submit_analysis(
        repo_id,
        owner_id,
        rebuild_index=req_body.rebuild_index,
        max_chunk_tokens=req_body.max_chunk_tokens,
    )


@router.post("/repositories/{repo_id}/reupload", response_model=dict)
async def reupload_project_archive(
    repo_id: str,
    request: Request,
    file: UploadFile = File(...),
    owner_id: str = Depends(get_current_user_id),
    config: APIConfig = Depends(get_config),
    store: RepositoryStore = Depends(get_store),
    job_manager: AnalysisJobManager = Depends(get_job_manager),
    rate_limiter: SlidingWindowRateLimiter = Depends(get_rate_limiter),
) -> dict:
    """Restore missing ephemeral ZIP files into an existing user-owned archive project and reanalyze."""
    rate_limiter.check(request, bucket_prefix="ingest")
    rec = store.get_repository(repo_id, owner_id)
    if rec.source_type != "archive":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Archive re-upload is only supported for ZIP-uploaded projects.",
        )
    if rec.status == "deleting":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Project '{rec.name}' is being deleted.",
        )

    filename = file.filename or "upload.zip"
    raw_bytes = await file.read(config.max_archive_bytes + 1)
    if len(raw_bytes) > config.max_archive_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=f"Uploaded ZIP exceeds {config.max_archive_bytes} byte limit.",
        )

    paths = store.project_paths(repo_id, owner_id)
    source_dir = paths["repository"]
    shutil.rmtree(source_dir, ignore_errors=True)
    for sub in paths.values():
        sub.mkdir(parents=True, exist_ok=True)

    try:
        extracted_count, extracted_bytes = safe_extract_archive(
            raw_bytes,
            filename,
            source_dir,
            max_archive_bytes=config.max_archive_bytes,
            max_total_bytes=config.max_extract_bytes,
            max_files=config.max_extract_files,
            max_file_bytes=config.max_file_bytes,
        )
    except ArchiveValidationError as exc:
        shutil.rmtree(source_dir, ignore_errors=True)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    rec.warnings = [f"Re-uploaded archive: extracted {extracted_count} file(s) ({extracted_bytes} bytes)."]
    rec.error_message = None
    store.save_repository(rec)
    job = job_manager.submit_analysis(repo_id, owner_id, rebuild_index=True)
    rec = store.get_repository(repo_id, owner_id)
    return {
        "repository": rec.model_dump(),
        "job": job.model_dump(),
    }


@router.delete("/repositories/{repo_id}", response_model=DeleteRepositoryResponse)
def delete_repository(
    repo_id: str,
    owner_id: str = Depends(get_current_user_id),
    store: RepositoryStore = Depends(get_store),
    job_manager: AnalysisJobManager = Depends(get_job_manager),
) -> DeleteRepositoryResponse:
    """Permanently delete a user-owned project's files, artifacts, indexes, and metadata."""
    valid = validate_repo_id(repo_id)
    store.delete_repository(
        valid,
        owner_id,
        cancel_active_jobs=job_manager.cancel_project_jobs,
    )
    return DeleteRepositoryResponse(status="deleted", repo_id=valid)


@router.get("/repositories/{repo_id}/jobs", response_model=JobListResponse)
def list_repository_jobs(
    repo_id: str,
    owner_id: str = Depends(get_current_user_id),
    store: RepositoryStore = Depends(get_store),
) -> JobListResponse:
    """Return background analysis job history for a user-owned project."""
    return JobListResponse(jobs=store.list_jobs_for_repo(repo_id, owner_id))


@router.get("/jobs/{job_id}", response_model=JobRecord)
def get_job_status(
    job_id: str,
    owner_id: str = Depends(get_current_user_id),
    store: RepositoryStore = Depends(get_store),
) -> JobRecord:
    """Poll stage progression for an owned background job."""
    return store.get_job(job_id, owner_id)
