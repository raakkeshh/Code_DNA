"""Per-user isolated project persistence, MongoDB metadata sync, and artifact caching."""

from __future__ import annotations

from collections import OrderedDict
from datetime import datetime, timezone
import gc
import json
from pathlib import Path
import shutil
import threading
from typing import Any, Callable
import uuid

from fastapi import HTTPException, status
from pymongo.errors import PyMongoError

from api.config import APIConfig
from api.database import MongoDatabaseManager
from api.schemas import (
    JobRecord,
    JobStageProgress,
    RepositoryRecord,
    StorageSummaryResponse,
)
from api.security import (
    project_subpaths,
    safe_repo_dir,
    validate_job_id,
    validate_repo_id,
    validate_user_id,
)
from core.embedding_engine import EmbedderProtocol, EmbeddingEngine, EmbeddingError
from core.graph_builder import (
    DependencyGraph,
    load_analysis_from_json_file,
    load_graph_from_json_file,
)
from core.models import BatchParseResult, EmbeddingConfig, QualityAnalysisResult
from core.pipeline import load_quality_report_from_json_file
from core.semantic_search import SemanticSearchEngine
from core.vector_store import VectorStoreError


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _dir_size_bytes(root: Path) -> int:
    if not root.exists():
        return 0
    total = 0
    for item in root.rglob("*"):
        if item.is_file() and not item.is_symlink():
            try:
                total += item.stat().st_size
            except OSError:
                continue
    return total


class RepositoryStore:
    """Thread-safe per-user project metadata (MongoDB) and isolated artifact storage."""

    def __init__(
        self,
        config: APIConfig,
        db: MongoDatabaseManager,
        *,
        embedder: EmbedderProtocol | None = None,
    ) -> None:
        self.config = config
        self.db = db
        self.storage_dir = config.storage_dir
        self.users_dir = self.storage_dir / "users"
        self.users_dir.mkdir(parents=True, exist_ok=True)

        self._embedder_override = embedder
        self._cached_embedder: EmbedderProtocol | None = embedder
        self.worker_instance_id = uuid.uuid4().hex[:12]
        self._lock = threading.RLock()
        self._artifact_cache: OrderedDict[tuple[str, str], dict[str, Any]] = OrderedDict()

    def get_embedder(self) -> EmbedderProtocol:
        if self._embedder_override is not None:
            return self._embedder_override
        with self._lock:
            if self._cached_embedder is None:
                self._cached_embedder = EmbeddingEngine(
                    EmbeddingConfig(
                        model_name=self.config.embedding_model,
                        device=self.config.embedding_device,
                    )
                )
            return self._cached_embedder

    def repo_dir(self, repo_id: str, owner_id: str) -> Path:
        return safe_repo_dir(self.storage_dir, repo_id, owner_id=owner_id)

    def project_paths(self, repo_id: str, owner_id: str) -> dict[str, Path]:
        return project_subpaths(self.repo_dir(repo_id, owner_id))

    def _job_path(self, repo_id: str, owner_id: str, job_id: str) -> Path:
        valid_job = validate_job_id(job_id)
        jobs_dir = self.project_paths(repo_id, owner_id)["temporary"] / "jobs"
        jobs_dir.mkdir(parents=True, exist_ok=True)
        return (jobs_dir / f"{valid_job}.json").resolve()

    def invalidate_cache(self, repo_id: str, owner_id: str) -> None:
        with self._lock:
            self._artifact_cache.pop((owner_id, repo_id), None)

    def _enrich_storage_status(self, record: RepositoryRecord) -> RepositoryRecord:
        if not record.owner_id or not record.repo_id:
            return record
        paths = self.project_paths(record.repo_id, record.owner_id)
        artifacts_ok = (
            (paths["graphs"] / "graph.json").is_file()
            and (paths["analysis"] / "analysis.json").is_file()
        )
        if record.source_type == "github":
            source_ok = True
        else:
            repo_src = paths["repository"]
            source_ok = repo_src.is_dir() and any(
                p.is_file() for p in repo_src.rglob("*.py")
            )

        recovery: str = "none"
        if record.status == "ready" and not artifacts_ok:
            recovery = "reanalyze_github" if record.source_type == "github" else (
                "reanalyze_github" if source_ok else "reupload_zip"
            )
        elif record.status == "failed" and record.source_type == "archive" and not source_ok:
            recovery = "reupload_zip"

        record.artifacts_available = artifacts_ok
        record.source_available = source_ok
        record.recovery_action = recovery  # type: ignore[assignment]
        return record

    def _doc_to_record(self, doc: dict[str, Any]) -> RepositoryRecord:
        payload = dict(doc)
        payload.pop("_id", None)
        payload.pop("normalized_url", None)
        payload["repo_id"] = payload.get("project_id", payload.get("repo_id", ""))
        payload["name"] = payload.get("project_name", payload.get("name", ""))
        payload["url"] = payload.get("repository_url", payload.get("url", ""))
        rec = RepositoryRecord.model_validate(payload)
        return self._enrich_storage_status(rec)

    def _record_to_doc(self, record: RepositoryRecord) -> dict[str, Any]:
        dumped = record.model_dump()
        norm_url = record.url.strip().rstrip("/").lower() if record.source_type == "github" else ""
        return {
            "project_id": record.repo_id,
            "owner_id": record.owner_id,
            "project_name": record.name,
            "owner": record.owner,
            "source_type": record.source_type,
            "repository_url": record.url,
            "normalized_url": norm_url,
            "storage_reference": record.storage_reference or f"users/{record.owner_id}/projects/{record.repo_id}",
            "status": record.status,
            "snapshot_hash": record.snapshot_hash,
            "commit_sha": record.commit_sha,
            "branch": record.branch,
            "created_at": record.created_at,
            "updated_at": record.updated_at,
            "last_analyzed_at": record.last_analyzed_at,
            "last_job_id": record.last_job_id,
            "error_message": record.error_message,
            "warnings": dumped["warnings"],
            "stats": dumped["stats"],
        }

    def list_repositories(self, owner_id: str) -> list[RepositoryRecord]:
        valid_owner = validate_user_id(owner_id)
        self.db.require_ready()
        try:
            docs = list(
                self.db.projects.find(
                    {"owner_id": valid_owner, "status": {"$ne": "deleting"}}
                ).sort("updated_at", -1)
            )
            return [self._doc_to_record(d) for d in docs]
        except PyMongoError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Unable to load projects from database.",
            ) from exc

    def get_repository(self, repo_id: str, owner_id: str) -> RepositoryRecord:
        valid_repo = validate_repo_id(repo_id)
        valid_owner = validate_user_id(owner_id)
        self.db.require_ready()
        try:
            doc = self.db.projects.find_one(
                {"project_id": valid_repo, "owner_id": valid_owner}
            )
        except PyMongoError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Unable to query project.",
            ) from exc
        if not doc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Project '{valid_repo}' not found.",
            )
        return self._doc_to_record(doc)

    def save_repository(self, record: RepositoryRecord) -> RepositoryRecord:
        valid_repo = validate_repo_id(record.repo_id)
        valid_owner = validate_user_id(record.owner_id)
        self.db.require_ready()
        with self._lock:
            pdir = self.repo_dir(valid_repo, valid_owner)
            for sub in project_subpaths(pdir).values():
                sub.mkdir(parents=True, exist_ok=True)
            record.updated_at = utc_now_iso()
            record.storage_reference = f"users/{valid_owner}/projects/{valid_repo}"
            doc = self._record_to_doc(record)
            try:
                self.db.projects.update_one(
                    {"project_id": valid_repo, "owner_id": valid_owner},
                    {"$set": doc},
                    upsert=True,
                )
            except PyMongoError as exc:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Unable to save project metadata.",
                ) from exc
            return record

    def find_repository_by_url(self, owner_id: str, normalized_url: str) -> RepositoryRecord | None:
        valid_owner = validate_user_id(owner_id)
        target = normalized_url.strip().rstrip("/").lower()
        if not target:
            return None
        self.db.require_ready()
        try:
            doc = self.db.projects.find_one(
                {
                    "owner_id": valid_owner,
                    "normalized_url": target,
                    "status": {"$ne": "deleting"},
                }
            )
        except PyMongoError:
            return None
        return self._doc_to_record(doc) if doc else None

    def allocate_unique_repo_id(self, owner_id: str, base_slug: str) -> str:
        valid_owner = validate_user_id(owner_id)
        self.db.require_ready()
        with self._lock:
            candidate = base_slug
            idx = 2
            while True:
                exists_db = self.db.projects.find_one({"project_id": candidate}) is not None
                exists_fs = self.repo_dir(candidate, valid_owner).exists()
                if not exists_db and not exists_fs:
                    return validate_repo_id(candidate)
                suffix = f"-{idx}"
                candidate = f"{base_slug[: max(1, 63 - len(suffix))]}{suffix}"
                idx += 1

    def delete_repository(
        self,
        repo_id: str,
        owner_id: str,
        *,
        cancel_active_jobs: Callable[[str, str], None] | None = None,
    ) -> None:
        valid_repo = validate_repo_id(repo_id)
        valid_owner = validate_user_id(owner_id)
        self.get_repository(valid_repo, valid_owner)

        with self._lock:
            try:
                self.db.projects.update_one(
                    {"project_id": valid_repo, "owner_id": valid_owner},
                    {"$set": {"status": "deleting", "updated_at": utc_now_iso()}},
                )
            except PyMongoError as exc:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Unable to lock project for deletion.",
                ) from exc

            if cancel_active_jobs is not None:
                cancel_active_jobs(valid_owner, valid_repo)

            self.invalidate_cache(valid_repo, valid_owner)

            pdir = self.repo_dir(valid_repo, valid_owner)
            if pdir.exists():
                try:
                    shutil.rmtree(pdir, ignore_errors=False)
                except OSError as exc:
                    raise HTTPException(
                        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                        detail="Could not completely remove stored project files. Retry deletion shortly.",
                    ) from exc

            try:
                self.db.projects.delete_one({"project_id": valid_repo, "owner_id": valid_owner})
                self.db.jobs.delete_many({"repo_id": valid_repo, "owner_id": valid_owner})
            except PyMongoError as exc:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Stored files were removed, but project metadata cleanup failed. Retry deletion.",
                ) from exc

    def _is_job_stale_or_foreign(self, doc: dict[str, Any]) -> bool:
        if doc.get("status") not in ("queued", "running"):
            return False
        doc_worker = str(doc.get("worker_instance_id") or "")
        if doc_worker and doc_worker != self.worker_instance_id:
            return True
        hb_raw = (
            doc.get("heartbeat_at")
            or doc.get("updated_at")
            or doc.get("started_at")
            or doc.get("created_at")
        )
        if not hb_raw:
            return False
        try:
            dt = datetime.fromisoformat(str(hb_raw))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            age = (datetime.now(timezone.utc) - dt.astimezone(timezone.utc)).total_seconds()
            return age > float(self.config.stale_job_seconds)
        except Exception:
            return False

    def _mark_job_interrupted(self, job: JobRecord, owner_id: str, reason: str) -> JobRecord:
        now = utc_now_iso()
        job.status = "failed"
        job.current_stage = "failed"
        job.updated_at = now
        job.finished_at = now
        job.error = reason
        if not job.stage_history or job.stage_history[-1].stage != "failed":
            job.stage_history.append(
                JobStageProgress(
                    stage="failed",
                    progress_percent=job.progress_percent,
                    message=reason,
                )
            )
        self.save_job(job, owner_id)
        try:
            self.db.projects.update_one(
                {"project_id": job.repo_id, "owner_id": owner_id, "status": "analyzing"},
                {"$set": {"status": "failed", "error_message": reason, "updated_at": now}},
            )
        except PyMongoError:
            pass
        return job

    def save_job(
        self,
        job: JobRecord,
        owner_id: str,
        *,
        worker_instance_id: str | None = None,
    ) -> JobRecord:
        valid_owner = validate_user_id(owner_id)
        valid_repo = validate_repo_id(job.repo_id)
        valid_job = validate_job_id(job.job_id)
        now = utc_now_iso()
        job.updated_at = now
        if job.status in ("queued", "running") and not job.heartbeat_at:
            job.heartbeat_at = now

        payload = job.model_dump()
        payload["owner_id"] = valid_owner
        payload["worker_instance_id"] = worker_instance_id or self.worker_instance_id

        with self._lock:
            try:
                self.db.jobs.update_one(
                    {"job_id": valid_job, "owner_id": valid_owner},
                    {"$set": payload},
                    upsert=True,
                )
            except PyMongoError:
                pass
            try:
                pdir = self.repo_dir(valid_repo, valid_owner)
                if pdir.exists():
                    path = self._job_path(valid_repo, valid_owner, valid_job)
                    path.write_text(job.model_dump_json(), encoding="utf-8")
            except OSError:
                pass
            return job

    def get_job(self, job_id: str, owner_id: str) -> JobRecord:
        valid_job = validate_job_id(job_id)
        valid_owner = validate_user_id(owner_id)
        with self._lock:
            try:
                doc = self.db.jobs.find_one({"job_id": valid_job, "owner_id": valid_owner})
                if doc:
                    clean = {k: v for k, v in doc.items() if k != "_id"}
                    job = JobRecord.model_validate(clean)
                    if self._is_job_stale_or_foreign(doc):
                        reason = (
                            "Analysis job was interrupted by a server restart or memory limit. "
                            "Retry analysis to run again."
                        )
                        return self._mark_job_interrupted(job, valid_owner, reason)
                    return job
            except PyMongoError:
                pass

            projects_dir = self.users_dir / valid_owner / "projects"
            if projects_dir.is_dir():
                for pdir in projects_dir.iterdir():
                    jfile = pdir / "temporary" / "jobs" / f"{valid_job}.json"
                    if jfile.is_file():
                        return JobRecord.model_validate_json(jfile.read_text(encoding="utf-8"))
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Analysis job '{valid_job}' not found.",
        )

    def list_jobs_for_repo(self, repo_id: str, owner_id: str) -> list[JobRecord]:
        valid_repo = validate_repo_id(repo_id)
        valid_owner = validate_user_id(owner_id)
        self.get_repository(valid_repo, owner_id)
        with self._lock:
            jobs_by_id: dict[str, JobRecord] = {}
            try:
                docs = list(
                    self.db.jobs.find({"repo_id": valid_repo, "owner_id": valid_owner}).sort(
                        "created_at", -1
                    )
                )
                for doc in docs:
                    clean = {k: v for k, v in doc.items() if k != "_id"}
                    try:
                        job = JobRecord.model_validate(clean)
                    except Exception:
                        continue
                    if self._is_job_stale_or_foreign(doc):
                        job = self._mark_job_interrupted(
                            job,
                            valid_owner,
                            "Analysis job was interrupted by a server restart or memory limit. Retry analysis to run again.",
                        )
                    jobs_by_id[job.job_id] = job
            except PyMongoError:
                pass

            jobs_dir = self.project_paths(valid_repo, valid_owner)["temporary"] / "jobs"
            if jobs_dir.is_dir():
                for jfile in jobs_dir.glob("*.json"):
                    try:
                        disk_job = JobRecord.model_validate_json(jfile.read_text(encoding="utf-8"))
                        jobs_by_id.setdefault(disk_job.job_id, disk_job)
                    except Exception:
                        continue
            jobs = list(jobs_by_id.values())
            jobs.sort(key=lambda j: j.created_at, reverse=True)
            return jobs

    def recover_interrupted_jobs(self) -> int:
        """Mark any leftover queued/running MongoDB or disk jobs from prior processes as failed."""
        recovered = 0
        reason = "Analysis job interrupted by server restart; please retry analysis."
        with self._lock:
            try:
                stale_docs = list(
                    self.db.jobs.find(
                        {
                            "status": {"$in": ["queued", "running"]},
                            "worker_instance_id": {"$ne": self.worker_instance_id},
                        }
                    )
                )
                for doc in stale_docs:
                    owner_id = str(doc.get("owner_id") or "")
                    if not owner_id:
                        continue
                    clean = {k: v for k, v in doc.items() if k != "_id"}
                    try:
                        job = JobRecord.model_validate(clean)
                        self._mark_job_interrupted(job, owner_id, reason)
                        recovered += 1
                    except Exception:
                        continue

                analyzing_docs = list(self.db.projects.find({"status": "analyzing"}))
                for pdoc in analyzing_docs:
                    pid = str(pdoc.get("project_id") or "")
                    oid = str(pdoc.get("owner_id") or "")
                    last_jid = pdoc.get("last_job_id")
                    active_job = (
                        self.db.jobs.find_one(
                            {
                                "job_id": last_jid,
                                "owner_id": oid,
                                "status": {"$in": ["queued", "running"]},
                                "worker_instance_id": self.worker_instance_id,
                            }
                        )
                        if last_jid
                        else None
                    )
                    if active_job is None and pid and oid:
                        self.db.projects.update_one(
                            {"project_id": pid, "owner_id": oid, "status": "analyzing"},
                            {
                                "$set": {
                                    "status": "failed",
                                    "error_message": reason,
                                    "updated_at": utc_now_iso(),
                                }
                            },
                        )
                        recovered += 1
            except PyMongoError:
                pass

            if self.users_dir.is_dir():
                for jfile in self.users_dir.glob("*/projects/*/temporary/jobs/*.json"):
                    try:
                        job = JobRecord.model_validate_json(jfile.read_text(encoding="utf-8"))
                    except Exception:
                        continue
                    if job.status not in ("queued", "running"):
                        continue
                    owner_id = jfile.parents[4].name
                    self._mark_job_interrupted(job, owner_id, reason)
                    recovered += 1
        return recovered

    def require_ready_repo(self, repo_id: str, owner_id: str) -> RepositoryRecord:
        rec = self.get_repository(repo_id, owner_id)
        if rec.status != "ready":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Project '{rec.name}' has not completed analysis yet.",
            )
        if not rec.artifacts_available:
            if rec.source_type == "github":
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        f"Local analysis files for '{rec.name}' were cleared after a server restart. "
                        "Restore and reanalyze from GitHub to continue."
                    ),
                )
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Uploaded files and local artifacts for '{rec.name}' were cleared after a server restart. "
                    "Please re-upload your .zip archive to reanalyze."
                ),
            )
        return rec

    def load_scanned_files(self, repo_id: str, owner_id: str) -> list[dict[str, Any]]:
        path = self.project_paths(repo_id, owner_id)["analysis"] / "scanned_files.json"
        if not path.is_file():
            return []
        data = json.loads(path.read_text(encoding="utf-8"))
        return list(data) if isinstance(data, list) else []

    def load_analysis_payload(self, repo_id: str, owner_id: str) -> dict[str, Any]:
        path = self.project_paths(repo_id, owner_id)["analysis"] / "analysis.json"
        if not path.is_file():
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Analysis artifact missing for '{repo_id}'.",
            )
        return json.loads(path.read_text(encoding="utf-8"))

    def load_quality_payload(self, repo_id: str, owner_id: str) -> dict[str, Any]:
        path = self.project_paths(repo_id, owner_id)["quality"] / "quality.json"
        if not path.is_file():
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Code health artifact missing for '{repo_id}'.",
            )
        return json.loads(path.read_text(encoding="utf-8"))

    def load_artifacts(
        self, repo_id: str, owner_id: str
    ) -> tuple[
        RepositoryRecord,
        BatchParseResult | None,
        DependencyGraph,
        QualityAnalysisResult | None,
        SemanticSearchEngine | None,
    ]:
        """Load and cache runtime Module 2–6 artifacts for an owner's ready project."""
        rec = self.require_ready_repo(repo_id, owner_id)
        cache_key = (owner_id, repo_id)
        with self._lock:
            cached = self._artifact_cache.get(cache_key)
            if cached and cached.get("snapshot_hash") == rec.snapshot_hash:
                self._artifact_cache.move_to_end(cache_key)
                return (
                    rec,
                    cached.get("parse_result"),
                    cached["graph"],
                    cached.get("quality_report"),
                    cached.get("search_engine"),
                )

            paths = self.project_paths(repo_id, owner_id)
            graph = load_graph_from_json_file(paths["graphs"] / "graph.json")

            parse_result: BatchParseResult | None = None
            analysis_file = paths["analysis"] / "analysis.json"
            if analysis_file.is_file():
                parse_result, _ = load_analysis_from_json_file(analysis_file)

            quality_report: QualityAnalysisResult | None = None
            quality_file = paths["quality"] / "quality.json"
            if quality_file.is_file():
                quality_report = load_quality_report_from_json_file(quality_file)

            search_engine: SemanticSearchEngine | None = None
            idx_dir = paths["indexes"]
            manifest_file = idx_dir / "manifest.json"
            if manifest_file.is_file():
                try:
                    manifest_meta = json.loads(manifest_file.read_text(encoding="utf-8"))
                    idx_backend = str(manifest_meta.get("index_backend", "numpy"))
                    use_emb = (
                        idx_backend != "lexical"
                        and (self._embedder_override is not None or self.config.retrieval_mode == "semantic")
                    )
                    search_engine = SemanticSearchEngine.from_saved_index(
                        "indexes",
                        index_root=self.repo_dir(repo_id, owner_id),
                        embedder=self.get_embedder() if use_emb else None,
                        enable_embeddings=use_emb,
                    )
                    search_engine.attach_enrichment(
                        dependency_graph=graph,
                        quality_report=quality_report,
                    )
                except (VectorStoreError, EmbeddingError, OSError, json.JSONDecodeError):
                    search_engine = None

            self._artifact_cache[cache_key] = {
                "snapshot_hash": rec.snapshot_hash,
                "parse_result": parse_result,
                "graph": graph,
                "quality_report": quality_report,
                "search_engine": search_engine,
            }
            self._artifact_cache.move_to_end(cache_key)
            max_cached = max(1, int(self.config.max_cached_repos))
            while len(self._artifact_cache) > max_cached:
                self._artifact_cache.popitem(last=False)
                gc.collect()
            return rec, parse_result, graph, quality_report, search_engine

    def get_user_storage_summary(self, owner_id: str) -> StorageSummaryResponse:
        repos = self.list_repositories(owner_id)
        total_files = sum(int(r.stats.total_python_files) for r in repos)
        repo_bytes = 0
        artifact_bytes = 0
        for rec in repos:
            paths = self.project_paths(rec.repo_id, owner_id)
            repo_bytes += _dir_size_bytes(paths["repository"])
            artifact_bytes += (
                _dir_size_bytes(paths["analysis"])
                + _dir_size_bytes(paths["graphs"])
                + _dir_size_bytes(paths["quality"])
                + _dir_size_bytes(paths["indexes"])
            )
        return StorageSummaryResponse(
            total_projects=len(repos),
            total_analyzed_files=total_files,
            repository_storage_bytes=repo_bytes,
            artifact_storage_bytes=artifact_bytes,
            total_storage_bytes=repo_bytes + artifact_bytes,
        )
