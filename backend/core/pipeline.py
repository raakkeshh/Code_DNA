"""End-to-end orchestration connecting Modules 1, 2, 3, 4, 5, 6, and 7."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from core.code_chunker import compute_source_snapshot_hash
from core.embedding_engine import EmbedderProtocol
from core.graph_builder import (
    DEFAULT_MAX_JSON_INPUT_BYTES,
    DependencyGraph,
    DependencyGraphBuilder,
    load_analysis_from_json_file,
    load_graph_from_json_file,
)
from core.impact_analyzer import ImpactAnalyzer, ImpactConfig
from core.llm_provider import LLMProvider, load_dotenv_into_mapping
from core.models import (
    ArchitectureHotspot,
    BatchParseResult,
    ChunkingConfig,
    CircularDependencyFinding,
    ComplexityMetric,
    EmbeddingConfig,
    ImpactAnalysisResult,
    IndexBuildResult,
    LLMConfig,
    QualityAnalysisResult,
    QualityConfig,
    QualityFinding,
    RAGEvaluationResult,
    RAGResponse,
    RepositoryAnalysisResult,
    RepositoryInfo,
    ScanResult,
    SearchEvaluationResult,
    SearchQuery,
    SearchResponse,
)
from core.parser import CodeParser
from core.quality_analyzer import QualityAnalyzer
from core.rag_engine import RAGConfig, RAGEngine
from core.rag_evaluator import evaluate_rag_dataset
from core.repository import RepositoryManager
from core.risk_analyzer import RiskThresholds
from core.scanner import RepositoryScanner
from core.semantic_search import (
    SearchConfig,
    SemanticSearchEngine,
    evaluate_search_dataset,
)
from core.vector_store import DEFAULT_INDEX_ROOT, resolve_index_dir


def _build_analysis_result(
    repo_info: RepositoryInfo,
    scan_result: ScanResult,
    parser: CodeParser,
) -> RepositoryAnalysisResult:
    """Run Module 2 AST parsing on scanned files and assemble the final report."""
    repo_info.scanned_file_count = scan_result.collected_files
    repo_info.total_source_bytes = scan_result.total_source_bytes
    repo_info.source_snapshot_hash = compute_source_snapshot_hash(scan_result.files)

    ast_analysis = parser.parse_files(scan_result.files)

    if scan_result.status == "partial" or ast_analysis.failed_files > 0:
        overall_status = "partial"
    else:
        overall_status = "success"

    return RepositoryAnalysisResult(
        repository=repo_info,
        scan_result=scan_result,
        ast_analysis=ast_analysis,
        status=overall_status,
    )


def scan_remote_repository(
    github_url: str,
    *,
    repository_manager: RepositoryManager | None = None,
    scanner: RepositoryScanner | None = None,
) -> tuple[RepositoryInfo, ScanResult]:
    """Validate, temporarily clone, and scan a public GitHub repository."""
    manager = repository_manager or RepositoryManager()
    active_scanner = scanner or RepositoryScanner()

    with manager.temporary_clone(github_url) as (repo_dir, repo_info):
        scan_result = active_scanner.scan_directory(repo_dir)
        repo_info.scanned_file_count = scan_result.collected_files
        repo_info.total_source_bytes = scan_result.total_source_bytes
        repo_info.source_snapshot_hash = compute_source_snapshot_hash(scan_result.files)
        return repo_info, scan_result


def analyze_remote_repository(
    github_url: str,
    *,
    repository_manager: RepositoryManager | None = None,
    scanner: RepositoryScanner | None = None,
    parser: CodeParser | None = None,
) -> RepositoryAnalysisResult:
    """Execute the complete Module 1 + Module 2 pipeline on a GitHub repository."""
    manager = repository_manager or RepositoryManager()
    active_scanner = scanner or RepositoryScanner()
    active_parser = parser or CodeParser()

    with manager.temporary_clone(github_url) as (repo_dir, repo_info):
        scan_result = active_scanner.scan_directory(repo_dir)
        return _build_analysis_result(repo_info, scan_result, active_parser)


def analyze_local_repository(
    local_path: str | Path,
    *,
    repository_manager: RepositoryManager | None = None,
    scanner: RepositoryScanner | None = None,
    parser: CodeParser | None = None,
) -> RepositoryAnalysisResult:
    """Execute Module 1 scanning and Module 2 AST parsing on a local directory."""
    manager = repository_manager or RepositoryManager()
    active_scanner = scanner or RepositoryScanner()
    active_parser = parser or CodeParser()

    repo_dir, repo_info = manager.inspect_local_repository(local_path)
    scan_result = active_scanner.scan_directory(repo_dir)
    return _build_analysis_result(repo_info, scan_result, active_parser)


def build_remote_dependency_graph(
    github_url: str,
    *,
    repository_manager: RepositoryManager | None = None,
    scanner: RepositoryScanner | None = None,
    parser: CodeParser | None = None,
    graph_builder: DependencyGraphBuilder | None = None,
) -> DependencyGraph:
    """Execute Modules 1, 2, and 3 on a public GitHub repository."""
    analysis = analyze_remote_repository(
        github_url,
        repository_manager=repository_manager,
        scanner=scanner,
        parser=parser,
    )
    builder = graph_builder or DependencyGraphBuilder()
    return builder.build_from_analysis(analysis)


def build_local_dependency_graph(
    local_path: str | Path,
    *,
    repository_manager: RepositoryManager | None = None,
    scanner: RepositoryScanner | None = None,
    parser: CodeParser | None = None,
    graph_builder: DependencyGraphBuilder | None = None,
) -> DependencyGraph:
    """Execute Modules 1, 2, and 3 on a local directory (offline)."""
    analysis = analyze_local_repository(
        local_path,
        repository_manager=repository_manager,
        scanner=scanner,
        parser=parser,
    )
    builder = graph_builder or DependencyGraphBuilder()
    return builder.build_from_analysis(analysis)


def build_dependency_graph_from_json(
    json_path: str | Path,
    *,
    graph_builder: DependencyGraphBuilder | None = None,
    max_json_bytes: int = DEFAULT_MAX_JSON_INPUT_BYTES,
) -> DependencyGraph:
    """Validate an existing Module 2 / Module 1+2 JSON file and build its graph."""
    batch, repo_info = load_analysis_from_json_file(
        json_path, max_json_bytes=max_json_bytes
    )
    builder = graph_builder or DependencyGraphBuilder()
    return builder.build(batch=batch, repository_info=repo_info)


def analyze_remote_change_impact(
    github_url: str,
    targets: str | list[str],
    *,
    impact_config: ImpactConfig | None = None,
    risk_thresholds: RiskThresholds | None = None,
    repository_manager: RepositoryManager | None = None,
    scanner: RepositoryScanner | None = None,
    parser: CodeParser | None = None,
    graph_builder: DependencyGraphBuilder | None = None,
) -> ImpactAnalysisResult:
    """Execute Modules 1, 2, 3, and 4 on a public GitHub repository."""
    graph = build_remote_dependency_graph(
        github_url,
        repository_manager=repository_manager,
        scanner=scanner,
        parser=parser,
        graph_builder=graph_builder,
    )
    return ImpactAnalyzer(
        config=impact_config, risk_thresholds=risk_thresholds
    ).analyze(graph, targets)


def analyze_local_change_impact(
    local_path: str | Path,
    targets: str | list[str],
    *,
    impact_config: ImpactConfig | None = None,
    risk_thresholds: RiskThresholds | None = None,
    repository_manager: RepositoryManager | None = None,
    scanner: RepositoryScanner | None = None,
    parser: CodeParser | None = None,
    graph_builder: DependencyGraphBuilder | None = None,
) -> ImpactAnalysisResult:
    """Execute Modules 1, 2, 3, and 4 on a local directory (offline)."""
    graph = build_local_dependency_graph(
        local_path,
        repository_manager=repository_manager,
        scanner=scanner,
        parser=parser,
        graph_builder=graph_builder,
    )
    return ImpactAnalyzer(
        config=impact_config, risk_thresholds=risk_thresholds
    ).analyze(graph, targets)


def analyze_change_impact_from_graph(
    graph_json_path: str | Path,
    targets: str | list[str],
    *,
    impact_config: ImpactConfig | None = None,
    risk_thresholds: RiskThresholds | None = None,
    max_json_bytes: int = DEFAULT_MAX_JSON_INPUT_BYTES,
) -> ImpactAnalysisResult:
    """Load and validate an existing Module 3 graph JSON and run Module 4 impact analysis."""
    graph = load_graph_from_json_file(
        graph_json_path, max_json_bytes=max_json_bytes
    )
    return ImpactAnalyzer(
        config=impact_config, risk_thresholds=risk_thresholds
    ).analyze(graph, targets)


def analyze_remote_quality(
    github_url: str,
    *,
    quality_config: QualityConfig | None = None,
    repository_manager: RepositoryManager | None = None,
    scanner: RepositoryScanner | None = None,
    parser: CodeParser | None = None,
    graph_builder: DependencyGraphBuilder | None = None,
) -> QualityAnalysisResult:
    """Execute Modules 1, 2, 3, and 5 on a public GitHub repository."""
    analysis = analyze_remote_repository(
        github_url,
        repository_manager=repository_manager,
        scanner=scanner,
        parser=parser,
    )
    builder = graph_builder or DependencyGraphBuilder()
    graph = builder.build_from_analysis(analysis)
    return QualityAnalyzer(config=quality_config).analyze(
        graph,
        batch_parse_result=analysis.ast_analysis,
        scanned_files=analysis.scan_result.files,
        repository_info=analysis.repository,
    )


def analyze_local_quality(
    local_path: str | Path,
    *,
    quality_config: QualityConfig | None = None,
    repository_manager: RepositoryManager | None = None,
    scanner: RepositoryScanner | None = None,
    parser: CodeParser | None = None,
    graph_builder: DependencyGraphBuilder | None = None,
) -> QualityAnalysisResult:
    """Execute Modules 1, 2, 3, and 5 on a local directory (offline)."""
    analysis = analyze_local_repository(
        local_path,
        repository_manager=repository_manager,
        scanner=scanner,
        parser=parser,
    )
    builder = graph_builder or DependencyGraphBuilder()
    graph = builder.build_from_analysis(analysis)
    return QualityAnalyzer(config=quality_config).analyze(
        graph,
        batch_parse_result=analysis.ast_analysis,
        scanned_files=analysis.scan_result.files,
        repository_info=analysis.repository,
    )


def analyze_quality_from_graph(
    graph_json_path: str | Path,
    *,
    quality_config: QualityConfig | None = None,
    max_json_bytes: int = DEFAULT_MAX_JSON_INPUT_BYTES,
) -> QualityAnalysisResult:
    """Run graph-only Module 5 architecture analysis on an existing Module 3 JSON."""
    graph = load_graph_from_json_file(
        graph_json_path, max_json_bytes=max_json_bytes
    )
    return QualityAnalyzer(config=quality_config).analyze(graph)


def index_remote_repository(
    github_url: str,
    *,
    index_name: str | None = None,
    index_root: str | Path = DEFAULT_INDEX_ROOT,
    embedding_config: EmbeddingConfig | None = None,
    chunking_config: ChunkingConfig | None = None,
    search_config: SearchConfig | None = None,
    embedder: EmbedderProtocol | None = None,
    use_cache: bool = True,
    repository_manager: RepositoryManager | None = None,
    scanner: RepositoryScanner | None = None,
) -> IndexBuildResult:
    """Execute Module 1 + Module 6 chunking/embedding/indexing on a GitHub repository."""
    manager = repository_manager or RepositoryManager()
    active_scanner = scanner or RepositoryScanner()
    engine = SemanticSearchEngine(
        embedder=embedder,
        embedding_config=embedding_config,
        chunking_config=chunking_config,
        search_config=search_config,
    )

    with manager.temporary_clone(github_url) as (repo_dir, repo_info):
        scan_result = active_scanner.scan_directory(repo_dir)
        repo_info.scanned_file_count = scan_result.collected_files
        repo_info.total_source_bytes = scan_result.total_source_bytes
        repo_info.source_snapshot_hash = compute_source_snapshot_hash(scan_result.files)
        resolved_name = (index_name or repo_info.name).strip()
        persist_dir = resolve_index_dir(resolved_name, index_root=index_root)
        return engine.build_index(
            scan_result.files,
            repository_info=repo_info,
            index_name=resolved_name,
            persist_dir=persist_dir,
            use_cache=use_cache,
        )


def index_local_repository(
    local_path: str | Path,
    *,
    index_name: str | None = None,
    index_root: str | Path = DEFAULT_INDEX_ROOT,
    embedding_config: EmbeddingConfig | None = None,
    chunking_config: ChunkingConfig | None = None,
    search_config: SearchConfig | None = None,
    embedder: EmbedderProtocol | None = None,
    use_cache: bool = True,
    repository_manager: RepositoryManager | None = None,
    scanner: RepositoryScanner | None = None,
) -> IndexBuildResult:
    """Execute Module 1 scanning + Module 6 indexing on a local directory."""
    manager = repository_manager or RepositoryManager()
    active_scanner = scanner or RepositoryScanner()
    repo_dir, repo_info = manager.inspect_local_repository(local_path)
    scan_result = active_scanner.scan_directory(repo_dir)
    repo_info.scanned_file_count = scan_result.collected_files
    repo_info.total_source_bytes = scan_result.total_source_bytes
    repo_info.source_snapshot_hash = compute_source_snapshot_hash(scan_result.files)

    resolved_name = (index_name or repo_info.name).strip()
    persist_dir = resolve_index_dir(resolved_name, index_root=index_root)
    engine = SemanticSearchEngine(
        embedder=embedder,
        embedding_config=embedding_config,
        chunking_config=chunking_config,
        search_config=search_config,
    )
    return engine.build_index(
        scan_result.files,
        repository_info=repo_info,
        index_name=resolved_name,
        persist_dir=persist_dir,
        use_cache=use_cache,
    )


def search_saved_index(
    index_name: str,
    query: str | SearchQuery,
    *,
    index_root: str | Path = DEFAULT_INDEX_ROOT,
    top_k: int = 5,
    mode: str = "hybrid",
    min_similarity: float | None = None,
    file_path_prefix: str | None = None,
    symbol_type: str | None = None,
    qualified_name_prefix: str | None = None,
    exclude_tests: bool = False,
    embedding_config: EmbeddingConfig | None = None,
    search_config: SearchConfig | None = None,
    embedder: EmbedderProtocol | None = None,
) -> SearchResponse:
    """Load a saved search index and run semantic, lexical, or hybrid retrieval."""
    engine = SemanticSearchEngine.from_saved_index(
        index_name,
        index_root=index_root,
        embedder=embedder,
        embedding_config=embedding_config,
        search_config=search_config,
    )
    if isinstance(query, SearchQuery):
        return engine.search(query)
    return engine.search(
        query,
        top_k=top_k,
        mode=mode,
        min_similarity=min_similarity,
        file_path_prefix=file_path_prefix,
        symbol_type=symbol_type,
        qualified_name_prefix=qualified_name_prefix,
        exclude_tests=exclude_tests,
    )


def evaluate_saved_index(
    index_name: str,
    dataset: list[dict[str, Any]],
    *,
    index_root: str | Path = DEFAULT_INDEX_ROOT,
    modes: tuple[str, ...] = ("semantic", "lexical", "hybrid"),
    eval_top_k: int = 5,
    indexing_duration_seconds: float = 0.0,
    embedding_config: EmbeddingConfig | None = None,
    search_config: SearchConfig | None = None,
    embedder: EmbedderProtocol | None = None,
) -> SearchEvaluationResult:
    """Evaluate retrieval quality across search modes on a saved index."""
    engine = SemanticSearchEngine.from_saved_index(
        index_name,
        index_root=index_root,
        embedder=embedder,
        embedding_config=embedding_config,
        search_config=search_config,
    )
    return evaluate_search_dataset(
        engine,
        dataset,
        index_name=index_name,
        indexing_duration_seconds=indexing_duration_seconds,
        modes=modes,
        eval_top_k=eval_top_k,
    )


def load_quality_report_from_json_file(
    quality_json_path: str | Path,
    *,
    max_json_bytes: int = DEFAULT_MAX_JSON_INPUT_BYTES,
) -> QualityAnalysisResult:
    """Safely deserialize relevant Module 5 metrics from a saved quality report JSON."""
    path = Path(quality_json_path)
    if not path.is_file():
        raise ValueError(f"Quality report JSON file not found: {path}")
    if path.stat().st_size > max_json_bytes:
        raise ValueError(f"Quality report JSON exceeds max limit ({max_json_bytes} bytes).")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "schema_version" not in data:
        raise ValueError("Invalid Module 5 quality report JSON structure.")

    repo_raw = data.get("repository")
    repo_obj: RepositoryInfo | None = None
    if isinstance(repo_raw, dict):
        repo_obj = RepositoryInfo(
            name=str(repo_raw.get("name", "")),
            owner=str(repo_raw.get("owner", "")),
            url=str(repo_raw.get("url", "")),
            commit_sha=repo_raw.get("commit_sha"),
            branch=repo_raw.get("branch"),
            ingested_at=str(repo_raw.get("ingested_at", "")),
            scanned_file_count=int(repo_raw.get("scanned_file_count", 0)),
            total_source_bytes=int(repo_raw.get("total_source_bytes", 0)),
            language=str(repo_raw.get("language", "Python")),
            source_snapshot_hash=str(repo_raw.get("source_snapshot_hash", "")),
        )

    cycles = [
        CircularDependencyFinding(
            cycle_id=str(c.get("cycle_id", "")),
            cycle_type=str(c.get("cycle_type", "module_import_cycle")),
            components=list(c.get("components", [])),
            component_ids=list(c.get("component_ids", [])),
            cycle_path=list(c.get("cycle_path", [])),
            relationships=list(c.get("relationships", [])),
            evidence=list(c.get("evidence", [])),
            confidence_category=str(c.get("confidence_category", "resolved")),
            severity=str(c.get("severity", "high")),
            recommendation=str(c.get("recommendation", "")),
        )
        for c in (data.get("circular_dependencies") or [])
        if isinstance(c, dict)
    ]

    complexity = [
        ComplexityMetric(
            name=str(m.get("name", "")),
            qualified_name=str(m.get("qualified_name", "")),
            file_path=str(m.get("file_path", "")),
            start_line=int(m.get("start_line", 1)),
            end_line=int(m.get("end_line", 1)),
            cyclomatic_complexity=int(m.get("cyclomatic_complexity", 1)),
            complexity_category=str(m.get("complexity_category", "low")),
            max_nesting_depth=int(m.get("max_nesting_depth", 0)),
            parameter_count=int(m.get("parameter_count", 0)),
            raw_parameter_count=int(m.get("raw_parameter_count", 0)),
            statement_count=int(m.get("statement_count", 0)),
            line_span=int(m.get("line_span", 1)),
            decision_breakdown=dict(m.get("decision_breakdown", {})),
        )
        for m in (data.get("complexity_metrics") or [])
        if isinstance(m, dict)
    ]

    hotspots = [
        ArchitectureHotspot(
            node_id=str(h.get("node_id", "")),
            name=str(h.get("name", "")),
            qualified_name=str(h.get("qualified_name", "")),
            node_type=str(h.get("node_type", "")),
            file_path=h.get("file_path"),
            hotspot_score=float(h.get("hotspot_score", 0.0)),
            indicators=list(h.get("indicators", [])),
            metrics=dict(h.get("metrics", {})),
            classification=str(h.get("classification", "multi_indicator_hotspot")),
            explanation=str(h.get("explanation", "")),
            recommendation=str(h.get("recommendation", "")),
        )
        for h in (data.get("architecture_hotspots") or [])
        if isinstance(h, dict)
    ]

    findings = [
        QualityFinding(
            finding_id=str(f.get("finding_id", "")),
            rule_id=str(f.get("rule_id", "")),
            category=str(f.get("category", "")),
            severity=str(f.get("severity", "low")),
            confidence=str(f.get("confidence", "static_metric")),
            component=str(f.get("component", "")),
            qualified_name=str(f.get("qualified_name", "")),
            file_path=f.get("file_path"),
            start_line=f.get("start_line"),
            end_line=f.get("end_line"),
            metric_value=f.get("metric_value", 0),
            threshold=f.get("threshold", 0),
            message=str(f.get("message", "")),
            evidence=list(f.get("evidence", [])),
            recommendation=str(f.get("recommendation", "")),
        )
        for f in (data.get("findings") or [])
        if isinstance(f, dict)
    ]

    return QualityAnalysisResult(
        schema_version=str(data.get("schema_version", "1.0.0")),
        status=str(data.get("status", "success")),
        repository=repo_obj,
        coverage=dict(data.get("coverage", {})),
        complexity_metrics=complexity,
        circular_dependencies=cycles,
        architecture_hotspots=hotspots,
        findings=findings,
        warnings=list(data.get("warnings", [])),
        limitations=list(data.get("limitations", [])),
    )


def build_rag_engine_from_saved_index(
    index_name: str,
    *,
    index_root: str | Path = DEFAULT_INDEX_ROOT,
    graph_json_path: str | Path | None = None,
    analysis_json_path: str | Path | None = None,
    quality_json_path: str | Path | None = None,
    provider: str | None = None,
    model_name: str | None = None,
    base_url: str | None = None,
    allow_remote: bool | None = None,
    retrieval_only: bool = False,
    rag_config: RAGConfig | None = None,
    llm_provider: LLMProvider | None = None,
    embedding_config: EmbeddingConfig | None = None,
    embedder: EmbedderProtocol | None = None,
    dotenv_path: str | Path = ".env",
) -> RAGEngine:
    """Assemble a ``RAGEngine`` from persisted index and optional M2/M3/M5 JSON artifacts."""
    search_engine = SemanticSearchEngine.from_saved_index(
        index_name,
        index_root=index_root,
        embedder=embedder,
        embedding_config=embedding_config,
    )

    graph: DependencyGraph | None = None
    if graph_json_path is not None:
        graph = load_graph_from_json_file(graph_json_path)
    elif analysis_json_path is not None:
        graph = build_dependency_graph_from_json(analysis_json_path)

    parse_result: BatchParseResult | None = None
    if analysis_json_path is not None:
        parse_result, _analysis_repo = load_analysis_from_json_file(analysis_json_path)

    quality_report: QualityAnalysisResult | None = None
    if quality_json_path is not None:
        quality_report = load_quality_report_from_json_file(quality_json_path)

    dotenv = load_dotenv_into_mapping(dotenv_path)

    def _env_or_cfg(key: str, explicit: str | None) -> str | None:
        if explicit is not None:
            return explicit
        return os.environ.get(key) or dotenv.get(key)

    eff_provider = (
        "retrieval_only"
        if retrieval_only
        else (provider or "mock")
    )
    default_models = {
        "mock": "mock-codedna-v1",
        "ollama": "qwen2.5-coder:7b",
        "openai_compatible": "gpt-4o-mini",
        "retrieval_only": "none",
    }
    eff_model = (
        model_name
        or (os.environ.get("CODEDNA_LLM_MODEL") if provider in ("ollama", "openai_compatible") else None)
        or (dotenv.get("CODEDNA_LLM_MODEL") if provider in ("ollama", "openai_compatible") else None)
        or default_models.get(eff_provider, "mock-codedna-v1")
    )
    eff_base_url = base_url
    if eff_base_url is None:
        if eff_provider == "ollama":
            eff_base_url = _env_or_cfg("CODEDNA_OLLAMA_BASE_URL", None)
        elif eff_provider == "openai_compatible":
            eff_base_url = _env_or_cfg("CODEDNA_OPENAI_BASE_URL", None)

    env_allow = (os.environ.get("CODEDNA_ALLOW_REMOTE") or dotenv.get("CODEDNA_ALLOW_REMOTE") or "false").lower() == "true"
    eff_allow_remote = allow_remote if allow_remote is not None else env_allow

    llm_cfg = LLMConfig(
        provider=eff_provider,
        model_name=eff_model,
        base_url=eff_base_url,
        allow_remote=bool(eff_allow_remote),
    )

    return RAGEngine(
        search_engine=search_engine,
        dependency_graph=graph,
        quality_report=quality_report,
        parse_result=parse_result,
        llm_provider=llm_provider,
        llm_config=llm_cfg,
        rag_config=rag_config or RAGConfig(),
    )


def ask_repository_question(
    index_name: str,
    question: str,
    *,
    index_root: str | Path = DEFAULT_INDEX_ROOT,
    graph_json_path: str | Path | None = None,
    analysis_json_path: str | Path | None = None,
    quality_json_path: str | Path | None = None,
    provider: str | None = None,
    model_name: str | None = None,
    base_url: str | None = None,
    allow_remote: bool | None = None,
    retrieval_only: bool = False,
    top_k: int | None = None,
    search_mode: str | None = None,
    rag_config: RAGConfig | None = None,
    llm_provider: LLMProvider | None = None,
    embedding_config: EmbeddingConfig | None = None,
    embedder: EmbedderProtocol | None = None,
    dotenv_path: str | Path = ".env",
) -> RAGResponse:
    """Ask a natural-language question grounded in persisted CodeDNA evidence."""
    engine = build_rag_engine_from_saved_index(
        index_name,
        index_root=index_root,
        graph_json_path=graph_json_path,
        analysis_json_path=analysis_json_path,
        quality_json_path=quality_json_path,
        provider=provider,
        model_name=model_name,
        base_url=base_url,
        allow_remote=allow_remote,
        retrieval_only=retrieval_only,
        rag_config=rag_config,
        llm_provider=llm_provider,
        embedding_config=embedding_config,
        embedder=embedder,
        dotenv_path=dotenv_path,
    )
    return engine.ask(
        question,
        retrieval_only=retrieval_only,
        top_k=top_k,
        search_mode=search_mode,
    )


def evaluate_rag_on_index(
    index_name: str,
    dataset: list[dict[str, Any]],
    *,
    index_root: str | Path = DEFAULT_INDEX_ROOT,
    graph_json_path: str | Path | None = None,
    analysis_json_path: str | Path | None = None,
    quality_json_path: str | Path | None = None,
    provider: str | None = None,
    model_name: str | None = None,
    base_url: str | None = None,
    allow_remote: bool | None = None,
    retrieval_only: bool = False,
    rag_config: RAGConfig | None = None,
    llm_provider: LLMProvider | None = None,
    embedding_config: EmbeddingConfig | None = None,
    embedder: EmbedderProtocol | None = None,
    dotenv_path: str | Path = ".env",
) -> RAGEvaluationResult:
    """Evaluate Module 7 retrieval, provenance citation, and sufficiency on a saved index."""
    engine = build_rag_engine_from_saved_index(
        index_name,
        index_root=index_root,
        graph_json_path=graph_json_path,
        analysis_json_path=analysis_json_path,
        quality_json_path=quality_json_path,
        provider=provider,
        model_name=model_name,
        base_url=base_url,
        allow_remote=allow_remote,
        retrieval_only=retrieval_only,
        rag_config=rag_config,
        llm_provider=llm_provider,
        embedding_config=embedding_config,
        embedder=embedder,
        dotenv_path=dotenv_path,
    )
    return evaluate_rag_dataset(
        engine,
        dataset,
        index_name=index_name,
        retrieval_only=retrieval_only,
    )
