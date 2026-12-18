"""Bounded per-user background job manager executing Modules 1–6 analysis & indexing."""

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
import gc
import json
import logging
import os
from pathlib import Path
import re
import sys
import threading
import time
from typing import Iterator
import uuid

from fastapi import HTTPException, status

from api.config import APIConfig
from api.schemas import JobRecord, JobStageProgress, RepositoryRecord, RepositoryStatsSummary
from api.storage import RepositoryStore, utc_now_iso
from core.code_chunker import compute_source_snapshot_hash
from core.graph_builder import DependencyGraphBuilder
from core.models import ChunkingConfig, EmbeddingConfig, RepositoryAnalysisResult, RepositoryInfo, ScanResult
from core.parser import CodeParser
from core.quality_analyzer import QualityAnalyzer
from core.repository import RepositoryManager
from core.scanner import RepositoryScanner
from core.semantic_search import SemanticSearchEngine


logger = logging.getLogger(__name__)
_SECRET_RE = re.compile(r"(https?://)([^/@\s]+@)", re.IGNORECASE)


def _sanitize_error_text(text: str) -> str:
    return _SECRET_RE.sub(r"\1[redacted]@", (text or "").strip())


def _get_process_rss_mb() -> float:
    """Return current process RSS memory in MiB on Linux/Container or Windows."""
    try:
        statm = Path("/proc/self/statm")
        if statm.is_file():
            parts = statm.read_text(encoding="utf-8").split()
            if len(parts) >= 2:
                pages = int(parts[1])
                page_size = os.sysconf("SC_PAGE_SIZE")
                return round((pages * page_size) / (1024.0 * 1024.0), 2)
    except Exception:
        pass
    try:
        import ctypes
        from ctypes import wintypes

        class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        psapi = ctypes.WinDLL("psapi")
        k32 = ctypes.WinDLL("kernel32")
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        psapi.GetProcessMemoryInfo.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(_PROCESS_MEMORY_COUNTERS),
            wintypes.DWORD,
        ]
        psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
        pmc = _PROCESS_MEMORY_COUNTERS()
        pmc.cb = ctypes.sizeof(pmc)
        if psapi.GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
            return round(pmc.WorkingSetSize / (1024.0 * 1024.0), 2)
    except Exception:
        pass
    return -1.0


class AnalysisJobTimeoutError(RuntimeError):
    """Raised when a background analysis job exceeds configured wall-clock timeout."""


class AnalysisJobCancelledError(RuntimeError):
    """Raised when an analysis job is cancelled because its project was deleted."""


class AnalysisJobManager:
    """Runs bounded asynchronous Modules 1–6 repository analysis and indexing jobs."""

    def __init__(self, store: RepositoryStore, config: APIConfig) -> None:
        self.store = store
        self.config = config
        self._executor = ThreadPoolExecutor(
            max_workers=config.max_concurrent_jobs,
            thread_name_prefix="codedna-job",
        )
        self._lock = threading.Lock()
        self._cancel_events: dict[tuple[str, str], threading.Event] = {}
        self._active_futures: dict[tuple[str, str], Future] = {}

    def shutdown(self) -> None:
        with self._lock:
            for ev in self._cancel_events.values():
                ev.set()
        self._executor.shutdown(wait=False, cancel_futures=False)

    def cancel_project_jobs(self, owner_id: str, repo_id: str) -> None:
        """Signal any active job for ``(owner_id, repo_id)`` to stop and wait briefly."""
        key = (owner_id, repo_id)
        with self._lock:
            ev = self._cancel_events.get(key)
            if ev is not None:
                ev.set()
            fut = self._active_futures.get(key)
        if fut is not None:
            try:
                fut.result(timeout=10.0)
            except Exception:
                pass

    def submit_analysis(
        self,
        repo_id: str,
        owner_id: str,
        *,
        rebuild_index: bool = True,
        max_chunk_tokens: int = 220,
    ) -> JobRecord:
        """Queue a new background analysis job for an existing user-owned project."""
        rec = self.store.get_repository(repo_id, owner_id)
        if rec.status == "deleting":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Project '{rec.name}' is being deleted.",
            )
        if rec.source_type == "archive" and not rec.source_available:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Uploaded source files for '{rec.name}' were cleared after a server restart. "
                    "Please re-upload your .zip archive to reanalyze."
                ),
            )
        if rec.status == "analyzing" and rec.last_job_id:
            try:
                existing = self.store.get_job(rec.last_job_id, owner_id)
                if existing.status in ("queued", "running"):
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=f"Project '{rec.name}' already has an active analysis job.",
                    )
            except HTTPException as exc:
                if exc.status_code == status.HTTP_409_CONFLICT:
                    raise

        job_id = f"job-{uuid.uuid4().hex[:12]}"
        now = utc_now_iso()
        job = JobRecord(
            job_id=job_id,
            repo_id=repo_id,
            status="queued",
            current_stage="queued",
            progress_percent=0,
            stage_history=[
                JobStageProgress(
                    stage="queued",
                    progress_percent=0,
                    message="Job queued for analysis pipeline.",
                )
            ],
            created_at=now,
            updated_at=now,
            heartbeat_at=now,
        )
        self.store.save_job(job, owner_id)

        rec.status = "analyzing"
        rec.last_job_id = job_id
        rec.error_message = None
        self.store.save_repository(rec)

        key = (owner_id, repo_id)
        cancel_event = threading.Event()
        with self._lock:
            self._cancel_events[key] = cancel_event
            fut = self._executor.submit(
                self._run_job,
                job_id,
                repo_id,
                owner_id,
                rebuild_index,
                max_chunk_tokens,
                cancel_event,
            )
            self._active_futures[key] = fut
        return job

    def _update_stage(
        self,
        job: JobRecord,
        owner_id: str,
        stage: str,
        progress: int,
        message: str,
        *,
        job_status: str = "running",
    ) -> None:
        now = utc_now_iso()
        job.status = job_status  # type: ignore[assignment]
        job.current_stage = stage
        job.progress_percent = progress
        job.updated_at = now
        if job_status in ("queued", "running"):
            job.heartbeat_at = now
        if job.started_at is None and job_status == "running":
            job.started_at = now
        job.stage_history.append(
            JobStageProgress(stage=stage, progress_percent=progress, message=message)  # type: ignore[arg-type]
        )
        self.store.save_job(job, owner_id)

    @contextmanager
    def _heartbeat_during_step(
        self,
        job: JobRecord,
        owner_id: str,
        cancel_event: threading.Event,
        *,
        interval_seconds: float = 15.0,
    ) -> Iterator[None]:
        """Keep ``heartbeat_at`` fresh during blocking Git subprocesses."""
        stop_ev = threading.Event()

        def _beat() -> None:
            while not stop_ev.wait(interval_seconds):
                if cancel_event.is_set():
                    break
                try:
                    now = utc_now_iso()
                    job.heartbeat_at = now
                    job.updated_at = now
                    self.store.save_job(job, owner_id)
                except Exception:
                    break

        th = threading.Thread(target=_beat, daemon=True, name=f"heartbeat-{job.job_id[:8]}")
        th.start()
        try:
            yield
        finally:
            stop_ev.set()
            th.join(timeout=1.0)

    def _check_guards(self, started_mono: float, cancel_event: threading.Event, owner_id: str, repo_id: str) -> None:
        if cancel_event.is_set():
            raise AnalysisJobCancelledError("Analysis cancelled due to project deletion.")
        try:
            rec = self.store.get_repository(repo_id, owner_id)
            if rec.status == "deleting":
                raise AnalysisJobCancelledError("Analysis cancelled due to project deletion.")
        except HTTPException as exc:
            if exc.status_code == status.HTTP_404_NOT_FOUND:
                raise AnalysisJobCancelledError("Analysis cancelled; project removed.") from exc
        if (time.monotonic() - started_mono) > self.config.job_timeout_seconds:
            raise AnalysisJobTimeoutError(
                f"Analysis job exceeded timeout of {self.config.job_timeout_seconds} seconds."
            )

    def _run_job(
        self,
        job_id: str,
        repo_id: str,
        owner_id: str,
        rebuild_index: bool,
        max_chunk_tokens: int,
        cancel_event: threading.Event,
    ) -> None:
        started_mono = time.monotonic()
        job = self.store.get_job(job_id, owner_id)
        rec = self.store.get_repository(repo_id, owner_id)
        pdir = self.store.repo_dir(repo_id, owner_id)
        paths = self.store.project_paths(repo_id, owner_id)
        for sub in paths.values():
            sub.mkdir(parents=True, exist_ok=True)
        warnings: list[str] = []

        try:
            clone_timeout_s = min(120, max(15, self.config.job_timeout_seconds // 2))
            scanner = RepositoryScanner(
                max_file_size_bytes=self.config.max_file_bytes,
                max_files=self.config.max_extract_files,
                max_total_bytes=self.config.max_extract_bytes,
            )
            repo_manager = RepositoryManager(
                clone_timeout_seconds=clone_timeout_s,
                python_only_sparse=True,
            )

            repo_info: RepositoryInfo
            scan_result: ScanResult

            # Stage 1 & 2: Cloning / Source preparation + Scanning
            rss_start = _get_process_rss_mb()
            logger.info(
                "Analysis started: job_id=%s repo_id=%s source_type=%s retrieval_mode=%s rss_mb=%.2f",
                job_id,
                repo_id,
                rec.source_type,
                self.config.retrieval_mode,
                rss_start,
            )

            if rec.source_type == "github":
                self._update_stage(job, owner_id, "cloning", 12, f"Shallow-cloning {rec.url} safely...")
                self._check_guards(started_mono, cancel_event, owner_id, repo_id)
                clone_t0 = time.perf_counter()
                rss_clone_before = _get_process_rss_mb()
                logger.info(
                    "Clone started: job_id=%s repo_id=%s url=%s timeout_s=%d rss_mb=%.2f",
                    job_id,
                    repo_id,
                    _sanitize_error_text(rec.url or ""),
                    clone_timeout_s,
                    rss_clone_before,
                )
                with self._heartbeat_during_step(job, owner_id, cancel_event):
                    with repo_manager.temporary_clone(rec.url) as (clone_dir, cloned_info):
                        clone_dur = round(time.perf_counter() - clone_t0, 3)
                        rss_clone_after = _get_process_rss_mb()
                        logger.info(
                            "Clone completed: job_id=%s repo_id=%s duration_s=%.3f cloned_mb=%.2f sha=%s rss_before_mb=%.2f rss_after_mb=%.2f",
                            job_id,
                            repo_id,
                            clone_dur,
                            round(cloned_info.cloned_disk_bytes / (1024.0 * 1024.0), 3),
                            cloned_info.commit_sha or "none",
                            rss_clone_before,
                            rss_clone_after,
                        )
                        self._update_stage(job, owner_id, "scanning", 26, "Recursively scanning Python files...")
                        self._check_guards(started_mono, cancel_event, owner_id, repo_id)
                        scan_t0 = time.perf_counter()
                        rss_scan_before = _get_process_rss_mb()
                        scan_result = scanner.scan_directory(clone_dir)
                        scan_dur = round(time.perf_counter() - scan_t0, 3)
                        rss_scan_after = _get_process_rss_mb()
                        logger.info(
                            "Scan completed: job_id=%s repo_id=%s duration_s=%.3f discovered=%d py_analyzed=%d py_skipped=%d non_py_skipped=%d source_mb=%.3f rss_before_mb=%.2f rss_after_mb=%.2f",
                            job_id,
                            repo_id,
                            scan_dur,
                            scan_result.discovered_total_files,
                            scan_result.collected_files,
                            scan_result.skipped_files,
                            scan_result.skipped_non_python_files,
                            round(scan_result.total_source_bytes / (1024.0 * 1024.0), 3),
                            rss_scan_before,
                            rss_scan_after,
                        )
                        repo_info = cloned_info
            else:
                source_dir = paths["repository"]
                if not source_dir.is_dir():
                    raise RuntimeError("Stored project repository directory is missing.")
                self._update_stage(job, owner_id, "cloning", 12, "Preparing isolated source workspace...")
                self._check_guards(started_mono, cancel_event, owner_id, repo_id)
                self._update_stage(job, owner_id, "scanning", 26, "Scanning Python files in uploaded snapshot...")
                self._check_guards(started_mono, cancel_event, owner_id, repo_id)
                _, repo_info = repo_manager.inspect_local_repository(source_dir)
                repo_info.name = rec.name
                repo_info.owner = rec.owner
                repo_info.url = rec.url or f"{rec.source_type}://{rec.repo_id}"
                scan_t0 = time.perf_counter()
                rss_scan_before = _get_process_rss_mb()
                scan_result = scanner.scan_directory(source_dir)
                scan_dur = round(time.perf_counter() - scan_t0, 3)
                logger.info(
                    "Scan completed (archive): job_id=%s repo_id=%s duration_s=%.3f discovered=%d py_analyzed=%d py_skipped=%d non_py_skipped=%d source_mb=%.3f rss_before_mb=%.2f rss_after_mb=%.2f",
                    job_id,
                    repo_id,
                    scan_dur,
                    scan_result.discovered_total_files,
                    scan_result.collected_files,
                    scan_result.skipped_files,
                    scan_result.skipped_non_python_files,
                    round(scan_result.total_source_bytes / (1024.0 * 1024.0), 3),
                    rss_scan_before,
                    _get_process_rss_mb(),
                )

            self._check_guards(started_mono, cancel_event, owner_id, repo_id)
            source_hash = compute_source_snapshot_hash(scan_result.files)
            repo_info.scanned_file_count = scan_result.collected_files
            repo_info.total_source_bytes = scan_result.total_source_bytes
            repo_info.source_snapshot_hash = source_hash
            warnings.extend(scan_result.warnings)

            scanned_payload = [
                {
                    "file_name": sf.file_name,
                    "relative_path": sf.relative_path,
                    "extension": sf.extension,
                    "size_bytes": sf.size_bytes,
                    "line_count": sf.line_count,
                    "sha256": sf.sha256,
                    "content": sf.content,
                }
                for sf in scan_result.files
            ]
            (paths["analysis"] / "scanned_files.json").write_text(
                json.dumps(scanned_payload, separators=(",", ":")),
                encoding="utf-8",
            )
            del scanned_payload

            # Stage 3: AST Parsing (Module 2)
            self._update_stage(
                job,
                owner_id,
                "parsing",
                42,
                f"Parsing AST structures for {scan_result.collected_files} Python file(s)...",
            )
            self._check_guards(started_mono, cancel_event, owner_id, repo_id)
            parse_t0 = time.perf_counter()
            rss_parse_before = _get_process_rss_mb()
            parser = CodeParser(max_file_size_bytes=self.config.max_file_bytes)
            batch_parse = parser.parse_files(scan_result.files)
            parse_dur = round(time.perf_counter() - parse_t0, 3)
            fn_count = sum(len(f.functions) for f in batch_parse.files)
            cls_count = sum(len(f.classes) for f in batch_parse.files)
            method_count = sum(
                1
                for pf in batch_parse.files
                for fn in pf.functions
                if fn.method_kind is not None
            )
            logger.info(
                "AST parsing completed: job_id=%s repo_id=%s duration_s=%.3f files=%d failed=%d functions=%d classes=%d rss_before_mb=%.2f rss_after_mb=%.2f",
                job_id,
                repo_id,
                parse_dur,
                len(batch_parse.files),
                batch_parse.failed_files,
                fn_count,
                cls_count,
                rss_parse_before,
                _get_process_rss_mb(),
            )
            analysis_status = (
                "partial"
                if (scan_result.status == "partial" or batch_parse.failed_files > 0)
                else "success"
            )
            analysis_result = RepositoryAnalysisResult(
                repository=repo_info,
                scan_result=scan_result,
                ast_analysis=batch_parse,
                status=analysis_status,
            )
            (paths["analysis"] / "analysis.json").write_text(
                analysis_result.to_json(indent=None),  # type: ignore[arg-type]
                encoding="utf-8",
            )

            # Stage 4: Dependency Graph Construction (Module 3)
            self._update_stage(job, owner_id, "graph_construction", 60, "Resolving symbols and building dependency graph...")
            self._check_guards(started_mono, cancel_event, owner_id, repo_id)
            graph_t0 = time.perf_counter()
            rss_graph_before = _get_process_rss_mb()
            graph = DependencyGraphBuilder().build_from_analysis(analysis_result)
            graph_dur = round(time.perf_counter() - graph_t0, 3)
            graph_stats = graph.get_statistics()
            del analysis_result
            logger.info(
                "Dependency graph completed: job_id=%s repo_id=%s duration_s=%.3f nodes=%d edges=%d rss_before_mb=%.2f rss_after_mb=%.2f",
                job_id,
                repo_id,
                graph_dur,
                graph_stats.total_nodes,
                graph_stats.total_edges,
                rss_graph_before,
                _get_process_rss_mb(),
            )
            (paths["graphs"] / "graph.json").write_text(
                graph.to_json(indent=None),  # type: ignore[arg-type]
                encoding="utf-8",
            )

            # Stage 5: Architecture & Quality Analysis (Module 5)
            self._update_stage(job, owner_id, "quality_analysis", 76, "Computing complexity, coupling, cycles, and hotspots...")
            self._check_guards(started_mono, cancel_event, owner_id, repo_id)
            quality_t0 = time.perf_counter()
            rss_quality_before = _get_process_rss_mb()
            quality_report = QualityAnalyzer().analyze(
                graph,
                batch_parse_result=batch_parse,
                scanned_files=scan_result.files,
                repository_info=repo_info,
            )
            quality_dur = round(time.perf_counter() - quality_t0, 3)
            del batch_parse
            warnings.extend(quality_report.warnings)
            circular_count = len(quality_report.circular_dependencies)
            hotspots_count = len(quality_report.architecture_hotspots)
            quality_score = quality_report.summary.quality_score
            coverage_status = quality_report.summary.quality_score_status
            logger.info(
                "Quality analysis completed: job_id=%s repo_id=%s duration_s=%.3f score=%s cycles=%d hotspots=%d rss_before_mb=%.2f rss_after_mb=%.2f",
                job_id,
                repo_id,
                quality_dur,
                quality_score,
                circular_count,
                hotspots_count,
                rss_quality_before,
                _get_process_rss_mb(),
            )
            (paths["quality"] / "quality.json").write_text(
                quality_report.to_json(indent=None),  # type: ignore[arg-type]
                encoding="utf-8",
            )
            gc.collect()

            # Stage 6: Independent Search Chunking & Indexing (Module 6)
            # Failure here NEVER discards completed static analysis (M1-M5).
            chunk_cfg = ChunkingConfig(max_chunk_tokens=max_chunk_tokens)
            indexed_chunks_count = 0
            search_mode = "lexical_only" if self.config.retrieval_mode == "lexical" else "semantic_hybrid"
            search_status_message: str | None = None

            if self.config.retrieval_mode == "lexical":
                self._update_stage(
                    job,
                    owner_id,
                    "indexing",
                    90,
                    "Building lightweight BM25 lexical search index...",
                )
            else:
                self._update_stage(
                    job,
                    owner_id,
                    "indexing",
                    90,
                    "Generating AST chunks and vector/BM25 search index...",
                )
            self._check_guards(started_mono, cancel_event, owner_id, repo_id)

            try:
                idx_t0 = time.perf_counter()
                rss_idx_before = _get_process_rss_mb()
                if self.config.retrieval_mode == "lexical":
                    search_engine = SemanticSearchEngine(
                        embedder=None,
                        embedding_config=EmbeddingConfig(model_name="bm25-lexical"),
                        chunking_config=chunk_cfg,
                        enable_embeddings=False,
                    )
                    search_engine.attach_enrichment(
                        dependency_graph=graph,
                        quality_report=quality_report,
                    )
                    index_res = search_engine.build_index(
                        scan_result.files,
                        repository_info=repo_info,
                        index_name=repo_id,
                        persist_dir=paths["indexes"],
                        use_cache=False,
                    )
                    indexed_chunks_count = index_res.total_chunks
                    warnings.extend(index_res.warnings)
                    search_mode = "lexical_only"
                    search_status_message = (
                        "Lexical BM25 code search active (lightweight memory-optimized mode)."
                    )
                    heavy_loaded = [
                        mod
                        for mod in ("torch", "sentence_transformers", "transformers", "faiss")
                        if mod in sys.modules
                    ]
                    logger.info(
                        "BM25 lexical indexing completed: job_id=%s repo_id=%s duration_s=%.3f chunks=%d heavy_ml_loaded=%s rss_before_mb=%.2f rss_after_mb=%.2f",
                        job_id,
                        repo_id,
                        round(time.perf_counter() - idx_t0, 3),
                        indexed_chunks_count,
                        heavy_loaded,
                        rss_idx_before,
                        _get_process_rss_mb(),
                    )
                else:
                    try:
                        embedder = self.store.get_embedder()
                        emb_cfg = EmbeddingConfig(
                            model_name=embedder.model_name,
                            model_revision=embedder.model_revision,
                            device=self.config.embedding_device,
                        )
                        search_engine = SemanticSearchEngine(
                            embedder=embedder,
                            embedding_config=emb_cfg,
                            chunking_config=chunk_cfg,
                            enable_embeddings=True,
                        )
                        search_engine.attach_enrichment(
                            dependency_graph=graph,
                            quality_report=quality_report,
                        )
                        index_res = search_engine.build_index(
                            scan_result.files,
                            repository_info=repo_info,
                            index_name=repo_id,
                            persist_dir=paths["indexes"],
                            use_cache=not rebuild_index,
                        )
                        indexed_chunks_count = index_res.total_chunks
                        warnings.extend(index_res.warnings)
                        search_mode = "semantic_hybrid"
                        search_status_message = (
                            f"Semantic + lexical hybrid search active ({embedder.model_name})."
                        )
                        logger.info(
                            "Semantic indexing completed: job_id=%s repo_id=%s duration_s=%.3f chunks=%d rss_before_mb=%.2f rss_after_mb=%.2f",
                            job_id,
                            repo_id,
                            round(time.perf_counter() - idx_t0, 3),
                            indexed_chunks_count,
                            rss_idx_before,
                            _get_process_rss_mb(),
                        )
                    except Exception as emb_exc:
                        logger.warning(
                            "Semantic embedding indexing failed (falling back to BM25): job_id=%s repo_id=%s error=%s",
                            job_id,
                            repo_id,
                            _sanitize_error_text(str(emb_exc)),
                        )
                        fallback_warn = (
                            f"Semantic embedding indexing skipped due to error ({emb_exc}); "
                            "using lightweight BM25 lexical search while preserving all static analysis."
                        )
                        warnings.append(fallback_warn)
                        search_engine = SemanticSearchEngine(
                            embedder=None,
                            embedding_config=EmbeddingConfig(model_name="bm25-lexical"),
                            chunking_config=chunk_cfg,
                            enable_embeddings=False,
                        )
                        search_engine.attach_enrichment(
                            dependency_graph=graph,
                            quality_report=quality_report,
                        )
                        index_res = search_engine.build_index(
                            scan_result.files,
                            repository_info=repo_info,
                            index_name=repo_id,
                            persist_dir=paths["indexes"],
                            use_cache=False,
                        )
                        indexed_chunks_count = index_res.total_chunks
                        search_mode = "lexical_fallback"
                        search_status_message = fallback_warn
            except Exception as idx_exc:
                logger.warning(
                    "Search indexing failed (preserving M1-M5 static analysis): job_id=%s repo_id=%s error=%s",
                    job_id,
                    repo_id,
                    _sanitize_error_text(str(idx_exc)),
                )
                warnings.append(
                    f"Search indexing failed ({idx_exc}); core AST, graph, impact, and quality views remain available."
                )
                search_mode = "unavailable"
                search_status_message = f"Search indexing unavailable: {idx_exc}"
            finally:
                del graph, quality_report
                gc.collect()

            # Final guard right before marking ready
            self._check_guards(started_mono, cancel_event, owner_id, repo_id)

            dedup_warnings = list(dict.fromkeys(warnings))

            rec.name = repo_info.name or rec.name
            rec.owner = repo_info.owner or rec.owner
            rec.status = "ready"
            rec.snapshot_hash = source_hash
            rec.commit_sha = repo_info.commit_sha
            rec.branch = repo_info.branch
            rec.last_analyzed_at = utc_now_iso()
            rec.error_message = None
            rec.warnings = dedup_warnings
            rec.stats = RepositoryStatsSummary(
                total_python_files=scan_result.collected_files,
                total_source_bytes=scan_result.total_source_bytes,
                functions_count=fn_count,
                classes_count=cls_count,
                methods_count=method_count,
                graph_nodes=graph_stats.total_nodes,
                graph_edges=graph_stats.total_edges,
                circular_dependencies_count=circular_count,
                quality_score=quality_score,
                hotspots_count=hotspots_count,
                indexed_chunks_count=indexed_chunks_count,
                coverage_status=coverage_status,
                search_mode=search_mode,
                search_status_message=search_status_message,
            )
            self.store.invalidate_cache(repo_id, owner_id)
            self.store.save_repository(rec)

            job.finished_at = utc_now_iso()
            job.warnings = dedup_warnings
            self._update_stage(
                job,
                owner_id,
                "ready",
                100,
                f"Analysis complete: {scan_result.collected_files} files, {indexed_chunks_count} indexed chunks ({search_mode}).",
                job_status="completed",
            )
        except AnalysisJobCancelledError:
            logger.info("Analysis job cancelled: job_id=%s repo_id=%s", job_id, repo_id)
            return
        except Exception as exc:
            err_msg = _sanitize_error_text(str(exc) or exc.__class__.__name__)
            logger.warning(
                "Analysis job failed: job_id=%s repo_id=%s stage=%s total_duration_s=%.3f rss_mb=%.2f error_type=%s detail=%s",
                job_id,
                repo_id,
                job.current_stage,
                round(time.monotonic() - started_mono, 3),
                _get_process_rss_mb(),
                type(exc).__name__,
                err_msg,
            )
            try:
                job.error = err_msg
                job.finished_at = utc_now_iso()
                job.warnings = list(dict.fromkeys(warnings))
                self._update_stage(job, owner_id, "failed", job.progress_percent, err_msg, job_status="failed")

                cur_rec = self.store.get_repository(repo_id, owner_id)
                if cur_rec.status != "deleting":
                    cur_rec.status = "failed"
                    cur_rec.error_message = err_msg
                    self.store.save_repository(cur_rec)
            except Exception:
                pass
            finally:
                gc.collect()
        finally:
            with self._lock:
                self._cancel_events.pop((owner_id, repo_id), None)
                self._active_futures.pop((owner_id, repo_id), None)
