"""Structured data models for CodeDNA (Modules 1, 2, 3, and 4).

All models are implemented as standard library dataclasses and provide clean
JSON-serializable dictionary conversion via ``to_dict()``.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
from typing import Any


@dataclass(slots=True)
class ParameterInfo:
    """Represents a single parameter in a function or method signature."""

    name: str
    type_annotation: str | None = None
    default_value: str | None = None
    kind: str = "positional_or_keyword"

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)


@dataclass(slots=True)
class FunctionInfo:
    """Represents a standalone function, class method, or nested function."""

    name: str
    qualified_name: str
    file_path: str
    start_line: int
    end_line: int
    parameters: list[ParameterInfo] = field(default_factory=list)
    return_type: str | None = None
    decorators: list[str] = field(default_factory=list)
    docstring: str | None = None
    parent_scope: str = ""
    is_async: bool = False
    method_kind: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)


@dataclass(slots=True)
class ClassInfo:
    """Represents a Python class definition and its structural metadata."""

    name: str
    qualified_name: str
    file_path: str
    start_line: int
    end_line: int
    parent_classes: list[str] = field(default_factory=list)
    decorators: list[str] = field(default_factory=list)
    methods: list[str] = field(default_factory=list)
    class_attributes: list[str] = field(default_factory=list)
    docstring: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)


@dataclass(slots=True)
class ImportInfo:
    """Represents an ``import`` or ``from ... import ...`` statement."""

    module: str | None
    symbol: str | None
    alias: str | None
    import_type: str
    relative_level: int
    file_path: str
    line_number: int
    scope: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)


@dataclass(slots=True)
class FunctionCallInfo:
    """Represents a syntactic call expression extracted from the AST."""

    caller_qualified_name: str
    callee_name: str
    file_path: str
    line_number: int
    call_type: str
    resolution_status: str

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)


@dataclass(slots=True)
class VariableInfo:
    """Represents a variable or attribute assignment in a lexical scope."""

    name: str
    qualified_name: str
    scope: str
    scope_type: str
    file_path: str
    line_number: int
    type_annotation: str | None = None
    is_constant: bool = False
    is_annotated: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)


@dataclass(slots=True)
class ParseErrorInfo:
    """Represents a non-fatal error encountered while parsing a file."""

    error_type: str
    message: str
    file_path: str
    line_number: int | None = None
    column_offset: int | None = None

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)


@dataclass(slots=True)
class ParsedFileResult:
    """Complete structured AST extraction result for a single Python file."""

    file_path: str
    module_name: str
    status: str = "success"
    functions: list[FunctionInfo] = field(default_factory=list)
    classes: list[ClassInfo] = field(default_factory=list)
    imports: list[ImportInfo] = field(default_factory=list)
    function_calls: list[FunctionCallInfo] = field(default_factory=list)
    variables: list[VariableInfo] = field(default_factory=list)
    errors: list[ParseErrorInfo] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary matching the CodeDNA schema."""
        return asdict(self)

    def to_json(self, indent: int = 2) -> str:
        """Serialize the parsed result into a formatted JSON string."""
        return json.dumps(self.to_dict(), indent=indent)


@dataclass(slots=True)
class BatchParseResult:
    """Aggregated parsing result across multiple repository files."""

    total_files: int
    succeeded_files: int
    failed_files: int
    files: list[ParsedFileResult] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)

    def to_json(self, indent: int = 2) -> str:
        """Serialize the batch result into a formatted JSON string."""
        return json.dumps(self.to_dict(), indent=indent)


# ---------------------------------------------------------------------------
# Module 1 — Repository Ingestion & Scanning Models
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class RepositoryInfo:
    """Metadata describing an ingested remote or local repository."""

    name: str
    owner: str
    url: str
    commit_sha: str | None = None
    branch: str | None = None
    ingested_at: str = ""
    scanned_file_count: int = 0
    total_source_bytes: int = 0
    cloned_disk_bytes: int = 0
    language: str = "Python"
    source_snapshot_hash: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary without temporary local paths."""
        return asdict(self)


@dataclass(slots=True)
class ScannedFile:
    """Extracted Python source file and metadata produced by Module 1."""

    file_name: str
    relative_path: str
    extension: str
    size_bytes: int
    content: str
    line_count: int
    sha256: str
    encoding: str = "utf-8"

    def to_metadata_dict(self) -> dict[str, Any]:
        """Return file metadata without raw source code."""
        return {
            "file_name": self.file_name,
            "relative_path": self.relative_path,
            "extension": self.extension,
            "size_bytes": self.size_bytes,
            "line_count": self.line_count,
            "sha256": self.sha256,
            "encoding": self.encoding,
        }

    def to_dict(self) -> dict[str, Any]:
        """Return full dictionary representation including source content."""
        return asdict(self)


@dataclass(slots=True)
class ScanError:
    """Represents a non-fatal file-level error during repository scanning."""

    relative_path: str
    error_type: str
    message: str

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)


@dataclass(slots=True)
class ScanResult:
    """Aggregated outcome of scanning a repository workspace."""

    files: list[ScannedFile] = field(default_factory=list)
    errors: list[ScanError] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    total_python_files: int = 0
    collected_files: int = 0
    skipped_files: int = 0
    discovered_total_files: int = 0
    skipped_non_python_files: int = 0
    total_source_bytes: int = 0
    status: str = "complete"

    def to_summary_dict(self) -> dict[str, Any]:
        """Return scan summary excluding raw source code and local paths."""
        return {
            "total_python_files": self.total_python_files,
            "collected_files": self.collected_files,
            "skipped_files": self.skipped_files,
            "discovered_total_files": self.discovered_total_files,
            "skipped_non_python_files": self.skipped_non_python_files,
            "total_source_bytes": self.total_source_bytes,
            "status": self.status,
            "warnings": list(self.warnings),
            "errors": [err.to_dict() for err in self.errors],
            "files_metadata": [f.to_metadata_dict() for f in self.files],
        }

    def to_json(self, indent: int = 2) -> str:
        """Serialize the scan summary into a formatted JSON string."""
        return json.dumps(self.to_summary_dict(), indent=indent)


@dataclass(slots=True)
class RepositoryAnalysisResult:
    """Combined Module 1 (ingestion/scan) + Module 2 (AST) analysis result."""

    repository: RepositoryInfo
    scan_result: ScanResult
    ast_analysis: BatchParseResult
    status: str = "success"

    def to_dict(self) -> dict[str, Any]:
        """Return JSON-serializable report omitting raw source and temp paths."""
        return {
            "status": self.status,
            "repository": self.repository.to_dict(),
            "scan_summary": self.scan_result.to_summary_dict(),
            "ast_analysis": self.ast_analysis.to_dict(),
        }

    def to_json(self, indent: int = 2) -> str:
        """Serialize the combined analysis report into formatted JSON."""
        return json.dumps(self.to_dict(), indent=indent)


# ---------------------------------------------------------------------------
# Module 3 — Dependency Graph Models
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class UnresolvedDependency:
    """Represents a dependency that could not be confirmed statically."""

    source_id: str
    source_qualified_name: str
    dependency_kind: str  # "import" | "call" | "inheritance"
    target_expression: str
    file_path: str
    line_number: int
    resolution_status: str  # "unresolved" | "dynamic" | "ambiguous"
    reason: str
    candidates: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)


@dataclass(slots=True)
class FileDependencyEdge:
    """Aggregated file-to-file dependency projection edge."""

    source_file: str
    target_file: str
    dependency_kinds: list[str] = field(default_factory=list)
    direct_import_count: int = 0
    inferred_call_count: int = 0
    inferred_inheritance_count: int = 0
    total_relationships: int = 0
    evidence: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)


@dataclass(slots=True)
class GraphStatistics:
    """Summary metrics computed directly from the constructed NetworkX graph."""

    total_nodes: int
    total_edges: int
    nodes_by_type: dict[str, int] = field(default_factory=dict)
    edges_by_relationship: dict[str, int] = field(default_factory=dict)
    internal_nodes: int = 0
    external_nodes: int = 0
    resolved_dependencies: int = 0
    heuristic_dependencies: int = 0
    external_dependencies: int = 0
    unresolved_dependencies: int = 0
    ambiguous_dependencies: int = 0
    dynamic_dependencies: int = 0
    analyzed_files: int = 0

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)


# ---------------------------------------------------------------------------
# Module 4 — Change Impact Analysis Models
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class ImpactTarget:
    """Represents a user-selected changed target (Depth 0)."""

    query: str
    node_id: str
    name: str
    qualified_name: str
    node_type: str
    file_path: str | None = None
    start_line: int | None = None
    end_line: int | None = None
    expanded_seed_ids: list[str] = field(default_factory=list)
    expansion_mode: str = "exact"  # "exact" | "file_containment" | "class_containment"

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)


@dataclass(slots=True)
class ImpactPath:
    """Shortest dependency path explaining how a target impacts a component."""

    nodes: list[str] = field(default_factory=list)
    node_ids: list[str] = field(default_factory=list)
    relationships: list[str] = field(default_factory=list)
    file_locations: list[str] = field(default_factory=list)
    edge_evidence: list[str] = field(default_factory=list)
    confidence_category: str = "resolved_path"  # "resolved_path" | "heuristic_path"

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)


@dataclass(slots=True)
class ImpactedComponent:
    """Represents an internal component potentially affected by a change."""

    node_id: str
    name: str
    qualified_name: str
    node_type: str
    file_path: str | None
    start_line: int | None
    end_line: int | None
    impact_type: str  # "direct" | "indirect"
    depth: int
    dependency_path: list[str] = field(default_factory=list)
    paths: list[ImpactPath] = field(default_factory=list)
    confidence_category: str = "resolved_path"
    affected_by_targets: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)


@dataclass(slots=True)
class RelevantTest:
    """Potentially relevant Python test file or test function."""

    test_file: str
    test_function: str | None = None
    test_node_id: str | None = None
    reason: str = ""
    dependency_path: list[str] = field(default_factory=list)
    evidence_category: str = "graph_dependency_path"

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)


@dataclass(slots=True)
class RiskAssessment:
    """Transparent rule-based structural risk classification."""

    level: str  # "low" | "medium" | "high" | "critical" | "unknown"
    score: int = 0
    reasons: list[str] = field(default_factory=list)
    factors: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)


@dataclass(slots=True)
class ImpactSummary:
    """Blast radius and summary counts for a change impact analysis."""

    changed_targets_count: int = 0
    expanded_seeds_count: int = 0
    direct_impacts: int = 0
    indirect_impacts: int = 0
    total_impacted_components: int = 0
    affected_files: int = 0
    affected_functions: int = 0
    affected_classes: int = 0
    affected_methods: int = 0
    maximum_depth: int = 0
    eligible_internal_components: int = 0
    blast_radius_denominator: int = 0
    blast_radius_percentage: float = 0.0
    risk_level: str = "low"

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)


@dataclass(slots=True)
class IndividualTargetSummary:
    """Per-target impact summary when analyzing multiple changes together."""

    target_node_id: str
    target_qualified_name: str
    direct_impacts: int = 0
    indirect_impacts: int = 0
    total_impacted_components: int = 0
    affected_files: int = 0
    maximum_depth: int = 0

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)


@dataclass(slots=True)
class ImpactAnalysisResult:
    """Complete JSON-serializable Module 4 change impact analysis report."""

    schema_version: str = "1.0.0"
    status: str = "success"  # "success" | "partial"
    repository: RepositoryInfo | None = None
    changed_targets: list[ImpactTarget] = field(default_factory=list)
    summary: ImpactSummary = field(default_factory=ImpactSummary)
    impacted_components: list[ImpactedComponent] = field(default_factory=list)
    per_target_summaries: list[IndividualTargetSummary] = field(default_factory=list)
    risk_assessment: RiskAssessment = field(default_factory=lambda: RiskAssessment(level="low"))
    relevant_tests: list[RelevantTest] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    limitations: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Return a deterministic JSON-serializable dictionary representation."""
        return asdict(self)

    def to_json(self, indent: int = 2) -> str:
        """Serialize the impact analysis report into formatted JSON."""
        return json.dumps(self.to_dict(), indent=indent)


# ---------------------------------------------------------------------------
# Module 5 — Architecture & Code Quality Analysis Models
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class QualityConfig:
    """Configurable thresholds and limits for Module 5 architecture & quality checks."""

    low_complexity_max: int = 5
    moderate_complexity_max: int = 10
    high_complexity_max: int = 20

    max_function_lines: int = 50
    max_function_parameters: int = 5
    max_nesting_depth: int = 4

    max_class_methods: int = 15
    max_class_attributes: int = 15
    max_class_lines: int = 300
    max_inheritance_depth: int = 4

    max_file_fan_out: int = 10
    max_file_fan_in: int = 15
    max_scc_cycles: int = 20
    betweenness_max_nodes: int = 500
    hotspot_top_k: int = 15
    hotspot_impact_candidates: int = 5

    include_heuristic_edges: bool = False
    detect_unused_imports: bool = True
    detect_unreferenced_components: bool = True
    severity_filter: str | None = None

    weight_complexity: float = 30.0
    weight_smell_density: float = 25.0
    weight_cycles: float = 20.0
    weight_coupling: float = 15.0
    weight_hygiene: float = 10.0

    def __post_init__(self) -> None:
        if self.low_complexity_max < 1:
            raise ValueError("low_complexity_max must be >= 1.")
        if self.moderate_complexity_max < self.low_complexity_max:
            raise ValueError("moderate_complexity_max must be >= low_complexity_max.")
        if self.high_complexity_max < self.moderate_complexity_max:
            raise ValueError("high_complexity_max must be >= moderate_complexity_max.")
        if self.max_function_lines <= 0 or self.max_function_parameters < 0 or self.max_nesting_depth < 0:
            raise ValueError("Function size and nesting thresholds must be non-negative.")
        if self.max_scc_cycles <= 0 or self.betweenness_max_nodes < 0:
            raise ValueError("Graph limits must be valid positive/non-negative integers.")
        if self.severity_filter is not None:
            normalized = self.severity_filter.lower().strip()
            if normalized not in ("low", "medium", "high", "critical"):
                raise ValueError(
                    "severity_filter must be one of: low, medium, high, critical."
                )
            self.severity_filter = normalized

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)


@dataclass(slots=True)
class ComplexityMetric:
    """AST-derived complexity, size, and nesting metrics for a function or method."""

    name: str
    qualified_name: str
    file_path: str
    start_line: int
    end_line: int
    line_span: int
    statement_count: int
    parameter_count: int
    raw_parameter_count: int
    max_nesting_depth: int
    cyclomatic_complexity: int
    complexity_category: str  # "low" | "moderate" | "high" | "very_high"
    decision_breakdown: dict[str, int] = field(default_factory=dict)
    is_async: bool = False
    method_kind: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)


@dataclass(slots=True)
class ClassMetric:
    """Size, complexity, and inheritance depth metrics for a Python class."""

    name: str
    qualified_name: str
    file_path: str
    start_line: int
    end_line: int
    line_span: int
    method_count: int
    class_attribute_count: int
    max_method_complexity: int
    inheritance_depth: int
    parent_classes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)


@dataclass(slots=True)
class CouplingMetric:
    """File-level coupling, fan-in/fan-out, and NetworkX centrality metrics."""

    node_id: str
    file_path: str
    module_name: str
    internal_fan_in: int = 0
    internal_fan_out: int = 0
    external_fan_out: int = 0
    total_outgoing_dependencies: int = 0
    in_degree_centrality: float = 0.0
    out_degree_centrality: float = 0.0
    pagerank: float = 0.0
    betweenness_centrality: float | None = None

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)


@dataclass(slots=True)
class CircularDependencyFinding:
    """Represents a strongly connected dependency cycle of 2 or more components."""

    cycle_id: str
    cycle_type: str  # "module_import_cycle" | "cross_component_cycle"
    components: list[str] = field(default_factory=list)
    component_ids: list[str] = field(default_factory=list)
    cycle_path: list[str] = field(default_factory=list)
    relationships: list[str] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)
    confidence_category: str = "resolved"  # "resolved" | "heuristic"
    severity: str = "high"
    recommendation: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)


@dataclass(slots=True)
class QualityFinding:
    """Actionable code smell or architectural finding with supporting evidence."""

    finding_id: str
    rule_id: str
    category: str
    severity: str  # "low" | "medium" | "high" | "critical"
    confidence: str  # "static_metric" | "conservative_heuristic" | "graph_structure"
    component: str
    qualified_name: str
    file_path: str | None
    start_line: int | None
    end_line: int | None
    metric_value: int | float | str
    threshold: int | float | str
    message: str
    evidence: list[str] = field(default_factory=list)
    recommendation: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)


@dataclass(slots=True)
class ArchitectureHotspot:
    """Component exhibiting multiple overlapping structural and quality risks."""

    node_id: str
    name: str
    qualified_name: str
    node_type: str
    file_path: str | None
    hotspot_score: float
    indicators: list[str] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)
    classification: str = "multi_indicator_hotspot"
    explanation: str = ""
    recommendation: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)


@dataclass(slots=True)
class QualitySummary:
    """Repository-level architecture and maintainability summary indicators."""

    analyzed_files: int = 0
    analyzed_functions: int = 0
    analyzed_classes: int = 0
    average_complexity: float | None = None
    maximum_complexity: int | None = None
    high_complexity_functions: int = 0
    circular_dependency_groups: int = 0
    highly_coupled_modules: int = 0
    dependency_density: float = 0.0
    potentially_unused_imports: int = 0
    potentially_unreferenced_components: int = 0
    architecture_hotspots: int = 0
    total_findings: int = 0
    findings_by_severity: dict[str, int] = field(default_factory=dict)
    quality_score: float | None = None
    quality_score_status: str = "insufficient_evidence"

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)


@dataclass(slots=True)
class QualityAnalysisResult:
    """Complete JSON-serializable Module 5 architecture & quality report."""

    schema_version: str = "1.0.0"
    status: str = "success"  # "success" | "partial"
    repository: RepositoryInfo | None = None
    coverage: dict[str, str] = field(default_factory=dict)
    summary: QualitySummary = field(default_factory=QualitySummary)
    complexity_metrics: list[ComplexityMetric] = field(default_factory=list)
    class_metrics: list[ClassMetric] = field(default_factory=list)
    coupling_metrics: list[CouplingMetric] = field(default_factory=list)
    circular_dependencies: list[CircularDependencyFinding] = field(default_factory=list)
    architecture_hotspots: list[ArchitectureHotspot] = field(default_factory=list)
    findings: list[QualityFinding] = field(default_factory=list)
    quality_score_breakdown: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Return a deterministic JSON-serializable dictionary representation."""
        return asdict(self)

    def to_json(self, indent: int = 2) -> str:
        """Serialize the quality report into formatted JSON."""
        return json.dumps(self.to_dict(), indent=indent)


# ---------------------------------------------------------------------------
# Module 6 — Semantic Code Search Models
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class EmbeddingConfig:
    """Configuration for local SentenceTransformer embedding generation."""

    model_name: str = "sentence-transformers/all-MiniLM-L6-v2"
    model_revision: str | None = None
    query_prefix: str = ""
    document_prefix: str = ""
    device: str = "cpu"
    batch_size: int = 32
    max_seq_length: int = 256
    local_files_only: bool = False
    normalize_embeddings: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.model_name, str) or not self.model_name.strip():
            raise ValueError("model_name must be a non-empty string.")
        if self.batch_size <= 0:
            raise ValueError("batch_size must be a positive integer.")
        if self.max_seq_length <= 0:
            raise ValueError("max_seq_length must be a positive integer.")

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)


@dataclass(slots=True)
class ChunkingConfig:
    """Configuration for AST-aware source code chunking and splitting."""

    max_chunk_tokens: int = 220
    overlap_statements: int = 1
    max_chunks: int = 20_000
    include_module_chunk: bool = True
    include_class_summary: bool = True

    def __post_init__(self) -> None:
        if self.max_chunk_tokens <= 0:
            raise ValueError("max_chunk_tokens must be positive.")
        if self.overlap_statements < 0:
            raise ValueError("overlap_statements must be non-negative.")
        if self.max_chunks <= 0:
            raise ValueError("max_chunks must be positive.")

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)


@dataclass(slots=True)
class CodeChunk:
    """Searchable AST-aligned code unit with normalized identifiers and metadata."""

    chunk_id: str
    repository_name: str
    snapshot_id: str
    file_path: str
    qualified_name: str
    symbol_type: str  # "function" | "async_function" | "method" | "nested_function" | "class" | "module"
    start_line: int
    end_line: int
    code_excerpt: str
    docstring: str | None = None
    signature: str | None = None
    parent_context: str | None = None
    normalized_identifiers: str = ""
    embedding_text: str = ""
    content_hash: str = ""
    graph_node_id: str | None = None
    is_split: bool = False
    part_index: int = 1
    total_parts: int = 1
    truncation_note: str | None = None
    estimated_tokens: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)


@dataclass(slots=True)
class IndexManifest:
    """Integrity and provenance metadata for a persisted vector search index."""

    schema_version: str = "1.2.0"
    repository_name: str = ""
    repository_url: str = ""
    snapshot_id: str = ""
    source_snapshot_hash: str = ""
    commit_sha: str | None = None
    model_name: str = "sentence-transformers/all-MiniLM-L6-v2"
    model_revision: str | None = None
    embedding_dimension: int = 0
    normalization: str = "l2"
    embedding_config: dict[str, Any] = field(default_factory=dict)
    chunking_config: dict[str, Any] = field(default_factory=dict)
    chunk_count: int = 0
    index_backend: str = "numpy"
    created_at: str = ""
    integrity_sha256: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)

    def to_json(self, indent: int = 2) -> str:
        """Serialize manifest metadata to formatted JSON."""
        return json.dumps(self.to_dict(), indent=indent)


@dataclass(slots=True)
class IndexBuildResult:
    """Summary returned after building or incrementally updating a search index."""

    status: str = "success"  # "success" | "partial"
    index_name: str = ""
    index_dir: str | None = None
    index_backend: str = "numpy"
    model_name: str = ""
    embedding_dimension: int = 0
    total_chunks: int = 0
    cached_chunks_reused: int = 0
    newly_embedded_chunks: int = 0
    removed_chunks: int = 0
    indexing_duration_seconds: float = 0.0
    warnings: list[str] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)


@dataclass(slots=True)
class SearchQuery:
    """Structured search query and metadata filters."""

    query: str
    top_k: int = 5
    mode: str = "hybrid"  # "semantic" | "lexical" | "hybrid"
    min_similarity: float | None = None
    file_path_prefix: str | None = None
    symbol_type: str | None = None
    qualified_name_prefix: str | None = None
    repository_name: str | None = None
    exclude_tests: bool = False
    deduplicate_components: bool = True

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)


@dataclass(slots=True)
class SearchResult:
    """Ranked code chunk returned by semantic, lexical, or hybrid retrieval."""

    rank: int
    chunk_id: str
    qualified_name: str
    file_path: str
    symbol_type: str
    start_line: int
    end_line: int
    semantic_similarity: float | None = None
    lexical_score: float | None = None
    semantic_rank: int | None = None
    lexical_rank: int | None = None
    retrieval_score: float = 0.0
    source_excerpt: str = ""
    docstring: str | None = None
    graph_node_id: str | None = None
    explanation: str = ""
    enrichment: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)


@dataclass(slots=True)
class SearchResponse:
    """Complete JSON-serializable retrieval response ready for CLI or Module 7 RAG."""

    schema_version: str = "1.0.0"
    status: str = "success"  # "success" | "partial" | "empty"
    query: str = ""
    search_mode: str = "hybrid"
    index_backend: str = "numpy"
    repository: dict[str, Any] = field(default_factory=dict)
    top_k: int = 5
    total_candidates_considered: int = 0
    latency_ms: float = 0.0
    results: list[SearchResult] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)

    def to_json(self, indent: int = 2) -> str:
        """Serialize the search response into formatted JSON."""
        return json.dumps(self.to_dict(), indent=indent)


@dataclass(slots=True)
class SearchEvaluationResult:
    """Retrieval evaluation benchmark comparing semantic, lexical, and hybrid modes."""

    schema_version: str = "1.0.0"
    index_name: str = ""
    index_backend: str = "numpy"
    model_name: str = ""
    dataset_size: int = 0
    indexing_duration_seconds: float = 0.0
    mode_metrics: dict[str, dict[str, Any]] = field(default_factory=dict)
    per_query_details: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)

    def to_json(self, indent: int = 2) -> str:
        """Serialize the evaluation benchmark into formatted JSON."""
        return json.dumps(self.to_dict(), indent=indent)


# ---------------------------------------------------------------------------
# Module 7 — Retrieval-Augmented Generation (RAG) & Code Intelligence Models
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class QueryAnalysis:
    """Structured intent, entity extraction, and retrieval plan for a developer query."""

    original_question: str
    normalized_question: str
    intent: str
    explicit_files: list[str] = field(default_factory=list)
    explicit_symbols: list[str] = field(default_factory=list)
    keywords: list[str] = field(default_factory=list)
    confidence_category: str = "medium"  # "high" | "medium" | "low"
    is_ambiguous: bool = False
    ambiguity_notes: list[str] = field(default_factory=list)
    retrieval_strategy: str = "hybrid"  # "hybrid" | "lexical" | "semantic" | "graph_primary" | "reject"
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)


@dataclass(slots=True)
class EvidenceItem:
    """Single traceable repository evidence unit cited as ``E1``, ``E2``, etc."""

    evidence_id: str
    source_module: str  # "module2_ast" | "module3_graph" | "module4_impact" | "module5_quality" | "module6_search"
    evidence_type: str  # "source_code" | "ast_metadata" | "dependency" | "impact" | "architecture" | "quality" | "test_hint"
    file_path: str
    qualified_name: str
    symbol_type: str = ""
    start_line: int = 1
    end_line: int = 1
    excerpt: str = ""
    signature: str | None = None
    docstring: str | None = None
    retrieval_score: float | None = None
    semantic_similarity: float | None = None
    summary_facts: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)


@dataclass(slots=True)
class BuiltContext:
    """Budgeted, deduplicated multi-source evidence context prepared for generation."""

    repository_name: str = ""
    snapshot_id: str = ""
    source_snapshot_hash: str = ""
    commit_sha: str | None = None
    evidence_items: list[EvidenceItem] = field(default_factory=list)
    formatted_context: str = ""
    estimated_tokens: int = 0
    token_budget: int = 2600
    token_count_method: str = "estimated"  # "generation_tokenizer" | "embedding_tokenizer" | "estimated"
    available_sources: list[str] = field(default_factory=list)
    missing_sources: list[str] = field(default_factory=list)
    deduplicated_count: int = 0
    truncated_count: int = 0
    warnings: list[str] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)


@dataclass(slots=True)
class LLMConfig:
    """Provider configuration (never stores raw API secrets in serialized fields)."""

    provider: str = "mock"  # "mock" | "ollama" | "openai_compatible" | "retrieval_only"
    model_name: str = "mock-codedna-v1"
    base_url: str | None = None
    temperature: float = 0.0
    max_tokens: int = 800
    timeout_seconds: float = 30.0
    max_retries: int = 2
    allow_remote: bool = False
    env_api_key_var: str = "CODEDNA_LLM_API_KEY"

    def __post_init__(self) -> None:
        if self.provider not in ("mock", "ollama", "openai_compatible", "retrieval_only"):
            raise ValueError(
                f"Unsupported LLM provider {self.provider!r}. "
                "Use 'mock', 'ollama', 'openai_compatible', or 'retrieval_only'."
            )
        if not isinstance(self.model_name, str) or not self.model_name.strip():
            raise ValueError("LLM model_name must be non-empty.")
        if self.temperature < 0.0 or self.temperature > 2.0:
            raise ValueError("temperature must be between 0.0 and 2.0.")
        if self.max_tokens <= 0:
            raise ValueError("max_tokens must be positive.")
        if self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive.")
        if self.max_retries < 0:
            raise ValueError("max_retries must be non-negative.")

    def to_dict(self) -> dict[str, Any]:
        """Return a secret-safe JSON-serializable dictionary representation."""
        return asdict(self)


@dataclass(slots=True)
class LLMResponse:
    """Normalized generation output returned by an ``LLMProvider`` implementation."""

    text: str
    provider: str
    model_name: str
    finish_reason: str = "stop"
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    latency_ms: float = 0.0
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)


@dataclass(slots=True)
class EvidenceCitation:
    """Verified link from a generated claim to an extracted evidence item."""

    evidence_id: str
    file_path: str
    qualified_name: str
    start_line: int
    end_line: int
    claim_snippet: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)


@dataclass(slots=True)
class CitationValidationResult:
    """Audit result verifying whether answer citations match real retrieved evidence."""

    is_valid: bool = True
    status: str = "verified"  # "verified" | "unverified" | "repaired" | "not_applicable"
    valid_citations: list[EvidenceCitation] = field(default_factory=list)
    invalid_evidence_ids: list[str] = field(default_factory=list)
    uncited_file_mentions: list[str] = field(default_factory=list)
    invalid_line_references: list[str] = field(default_factory=list)
    mismatched_symbols: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)


@dataclass(slots=True)
class RAGResponse:
    """Complete evidence-grounded RAG response returned by ``RAGEngine``."""

    schema_version: str = "1.0.0"
    status: str = "success"  # "success" | "partial" | "insufficient_evidence" | "retrieval_only" | "unverified" | "error"
    question: str = ""
    detected_intent: str = "general_understanding"
    query_analysis: QueryAnalysis | None = None
    answer: str = ""
    citations: list[EvidenceCitation] = field(default_factory=list)
    relevant_files: list[str] = field(default_factory=list)
    relevant_symbols: list[str] = field(default_factory=list)
    verified_findings: list[str] = field(default_factory=list)
    recommendations: list[str] = field(default_factory=list)
    evidence_sufficiency: str = "sufficient"  # "sufficient" | "partial" | "insufficient"
    available_sources: list[str] = field(default_factory=list)
    missing_sources: list[str] = field(default_factory=list)
    evidence_items: list[EvidenceItem] = field(default_factory=list)
    citation_validation: CitationValidationResult | None = None
    provider_metadata: dict[str, Any] = field(default_factory=dict)
    retrieval_latency_ms: float = 0.0
    generation_latency_ms: float = 0.0
    warnings: list[str] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)

    def to_json(self, indent: int = 2) -> str:
        """Serialize the RAG response into formatted JSON."""
        return json.dumps(self.to_dict(), indent=indent)


@dataclass(slots=True)
class RAGEvaluationResult:
    """Deterministic retrieval and citation evaluation metrics for Module 7."""

    schema_version: str = "1.1.0"
    index_name: str = ""
    provider: str = ""
    model_name: str = ""
    dataset_size: int = 0
    retrieval_recall_at_5: float | None = None
    retrieval_mrr: float | None = None
    symbol_metrics: dict[str, Any] = field(default_factory=dict)
    retrieval_symbol_metrics: dict[str, Any] = field(default_factory=dict)
    file_metrics: dict[str, Any] = field(default_factory=dict)
    retrieval_file_metrics: dict[str, Any] = field(default_factory=dict)
    intent_accuracy: float | None = None
    intent_evaluated_queries: int = 0
    citation_validity_rate: float | None = None
    citation_coverage_rate: float | None = None
    component_hit_rate: float | None = None
    out_of_scope_rejection_rate: float | None = None
    sufficiency_accuracy: float = 0.0
    avg_retrieval_latency_ms: float = 0.0
    avg_generation_latency_ms: float = 0.0
    provider_failure_count: int = 0
    per_question_results: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)

    def to_json(self, indent: int = 2) -> str:
        """Serialize the RAG evaluation report into formatted JSON."""
        return json.dumps(self.to_dict(), indent=indent)
