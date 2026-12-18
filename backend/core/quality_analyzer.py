"""Rule-based code quality, smell, hotspot, and maintainability engine (Module 5).

Combines graph-level architectural metrics (``ArchitectureAnalyzer``) with
source-level AST metrics (``ComplexityAnalyzer``) when source code is
available, or runs in graph-only mode with explicit coverage disclosures when
only a serialized Module 3 graph is supplied.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any, Iterable

from core.architecture_analyzer import ArchitectureAnalysisResult, ArchitectureAnalyzer
from core.complexity_analyzer import ComplexityAnalyzer, SourceQualityResult
from core.graph_builder import DependencyGraph
from core.impact_analyzer import ImpactAnalysisError, ImpactAnalyzer, ImpactConfig
from core.models import (
    ArchitectureHotspot,
    BatchParseResult,
    ClassMetric,
    ComplexityMetric,
    CouplingMetric,
    QualityAnalysisResult,
    QualityConfig,
    QualityFinding,
    QualitySummary,
    RepositoryInfo,
)


def _compute_inheritance_depth(
    graph: DependencyGraph,
    class_node_id: str,
    visited: set[str] | None = None,
) -> int:
    """Compute longest statically resolvable ``INHERITS`` depth from ``class_node_id``."""
    seen = set(visited) if visited is not None else set()
    if class_node_id in seen or class_node_id not in graph.nx_graph:
        return 0
    seen.add(class_node_id)

    max_parent_depth = 0
    has_base = False
    for _, target_id, _key, attrs in graph.nx_graph.out_edges(
        class_node_id, keys=True, data=True
    ):
        if attrs.get("relationship") != "INHERITS":
            continue
        has_base = True
        target_node = graph.nx_graph.nodes[target_id]
        if target_node.get("is_internal", True):
            parent_depth = 1 + _compute_inheritance_depth(graph, target_id, seen)
        else:
            parent_depth = 1
        if parent_depth > max_parent_depth:
            max_parent_depth = parent_depth

    return max_parent_depth if has_base else 0


class QualityAnalyzer:
    """Orchestrates Module 5 architecture, complexity, smell, and hotspot analysis."""

    def __init__(self, config: QualityConfig | None = None) -> None:
        self.config = config or QualityConfig()
        self.complexity_analyzer = ComplexityAnalyzer(config=self.config)
        self.architecture_analyzer = ArchitectureAnalyzer(config=self.config)

    def analyze(
        self,
        graph: DependencyGraph,
        *,
        batch_parse_result: BatchParseResult | None = None,
        scanned_files: Iterable[object] | None = None,
        repository_info: RepositoryInfo | None = None,
    ) -> QualityAnalysisResult:
        """Run full source + architecture quality analysis (or graph-only if no source)."""
        repo_meta = repository_info or graph.repository_info
        warnings: list[str] = []
        limitations: list[str] = []

        source_result: SourceQualityResult | None = None
        if scanned_files is not None:
            source_result = self.complexity_analyzer.analyze_files(scanned_files)
            warnings.extend(source_result.warnings)

        has_source_metrics = source_result is not None
        source_partial = bool(source_result and source_result.failed_files)
        batch_partial = bool(batch_parse_result and batch_parse_result.failed_files > 0)

        arch_result = self.architecture_analyzer.analyze(
            graph,
            exported_symbols_by_file=(
                source_result.exported_symbols_by_file if source_result else None
            ),
            decorated_symbols_by_file=(
                source_result.decorated_symbols_by_file if source_result else None
            ),
        )
        warnings.extend(arch_result.warnings)

        if arch_result.heuristic_edges_excluded > 0:
            limitations.append(
                f"Excluded {arch_result.heuristic_edges_excluded} heuristic dependency edge(s) "
                "from cycle and coupling analysis (include_heuristic_edges=False)."
            )

        if not has_source_metrics:
            limitations.append(
                "Source code was not provided (graph-only mode); AST cyclomatic complexity, "
                "function size/nesting, class size, and unused-import checks are unavailable."
            )

        # Class metrics (only when Module 2 BatchParseResult + source complexity are available)
        complexity_metrics = source_result.complexity_metrics if source_result else []
        class_metrics: list[ClassMetric] = []
        if has_source_metrics and batch_parse_result is not None:
            class_metrics = self._build_class_metrics(
                graph, batch_parse_result, complexity_metrics
            )

        # Generate findings
        findings = self._generate_findings(
            graph=graph,
            complexity_metrics=complexity_metrics,
            class_metrics=class_metrics,
            arch_result=arch_result,
            source_result=source_result,
        )

        # Detect architectural hotspots (with bounded Module 4 impact reuse on top candidates)
        hotspots = self._detect_hotspots(
            graph=graph,
            complexity_metrics=complexity_metrics,
            arch_result=arch_result,
        )

        # Coverage & status determination
        analyzed_files_count = (
            source_result.analyzed_file_count
            if source_result is not None
            else graph.analyzed_files_count
        )
        if not has_source_metrics:
            source_coverage = "unavailable"
        elif source_partial or batch_partial:
            source_coverage = "partial"
        else:
            source_coverage = "complete"

        arch_coverage = (
            "empty" if graph.analyzed_files_count == 0 else "complete"
        )

        # Maintainability quality score (only computed when complete source evidence exists)
        quality_score: float | None = None
        quality_score_status = "insufficient_evidence"
        score_breakdown: dict[str, Any] = {}

        if (
            has_source_metrics
            and source_coverage == "complete"
            and analyzed_files_count > 0
        ):
            quality_score, score_breakdown = self._compute_quality_score(
                analyzed_files=analyzed_files_count,
                complexity_metrics=complexity_metrics,
                class_metrics=class_metrics,
                findings=findings,
                arch_result=arch_result,
                unused_count=(len(source_result.unused_imports) if source_result else 0),
            )
            quality_score_status = "computed"
        else:
            score_breakdown = {
                "status": "insufficient_evidence",
                "reason": (
                    "Quality score is not computed when repository is empty, partially parsed, "
                    "or analyzed in graph-only mode."
                ),
            }

        # Apply optional severity filter after computing score & full summaries,
        # while keeping summary finding counts aligned with returned `findings`.
        if self.config.severity_filter is not None:
            filtered_findings = [
                f for f in findings if f.severity == self.config.severity_filter
            ]
            warnings.append(
                f"Findings filtered to severity '{self.config.severity_filter}' "
                f"({len(filtered_findings)} of {len(findings)} shown)."
            )
        else:
            filtered_findings = findings

        sev_counts: Counter[str] = Counter(f.severity for f in filtered_findings)

        avg_comp: float | None = None
        max_comp: int | None = None
        high_comp_count = 0
        if has_source_metrics and complexity_metrics:
            total_comp = sum(m.cyclomatic_complexity for m in complexity_metrics)
            avg_comp = round(total_comp / len(complexity_metrics), 2)
            max_comp = max(m.cyclomatic_complexity for m in complexity_metrics)
            high_comp_count = sum(
                1
                for m in complexity_metrics
                if m.cyclomatic_complexity > self.config.moderate_complexity_max
            )
        elif has_source_metrics:
            avg_comp = 0.0
            max_comp = 0

        highly_coupled = sum(
            1
            for c in arch_result.coupling_metrics
            if c.internal_fan_out > self.config.max_file_fan_out
        )

        analyzed_functions = (
            len(complexity_metrics)
            if has_source_metrics
            else sum(
                1
                for _, attrs in graph.nx_graph.nodes(data=True)
                if attrs.get("is_internal", True)
                and attrs.get("type") in ("function", "method", "nested_function")
            )
        )
        analyzed_classes = (
            len(class_metrics)
            if has_source_metrics and batch_parse_result is not None
            else sum(
                1
                for _, attrs in graph.nx_graph.nodes(data=True)
                if attrs.get("is_internal", True) and attrs.get("type") == "class"
            )
        )

        summary = QualitySummary(
            analyzed_files=analyzed_files_count,
            analyzed_functions=analyzed_functions,
            analyzed_classes=analyzed_classes,
            average_complexity=avg_comp,
            maximum_complexity=max_comp,
            high_complexity_functions=high_comp_count,
            circular_dependency_groups=len(arch_result.circular_dependencies),
            highly_coupled_modules=highly_coupled,
            dependency_density=arch_result.dependency_density,
            potentially_unused_imports=(
                len(source_result.unused_imports) if source_result else 0
            ),
            potentially_unreferenced_components=len(arch_result.unreferenced_components),
            architecture_hotspots=len(hotspots),
            total_findings=len(filtered_findings),
            findings_by_severity=dict(sorted(sev_counts.items())),
            quality_score=quality_score,
            quality_score_status=quality_score_status,
        )

        overall_status = (
            "partial"
            if (source_partial or batch_partial or not has_source_metrics)
            else "success"
        )

        return QualityAnalysisResult(
            schema_version="1.0.0",
            status=overall_status,
            repository=repo_meta,
            coverage={
                "architecture_analysis": arch_coverage,
                "source_quality_analysis": source_coverage,
            },
            summary=summary,
            complexity_metrics=complexity_metrics,
            class_metrics=class_metrics,
            coupling_metrics=arch_result.coupling_metrics,
            circular_dependencies=arch_result.circular_dependencies,
            architecture_hotspots=hotspots,
            findings=filtered_findings,
            quality_score_breakdown=score_breakdown,
            warnings=warnings,
            limitations=limitations,
        )

    def _build_class_metrics(
        self,
        graph: DependencyGraph,
        batch: BatchParseResult,
        complexity_metrics: list[ComplexityMetric],
    ) -> list[ClassMetric]:
        methods_by_class_file: dict[tuple[str, str], list[ComplexityMetric]] = defaultdict(
            list
        )
        for m in complexity_metrics:
            if "." in m.qualified_name:
                parent_qname = m.qualified_name.rsplit(".", 1)[0]
                methods_by_class_file[(m.file_path, parent_qname)].append(m)

        class_node_lookup: dict[tuple[str, str, int], str] = {}
        for node_id, attrs in graph.nx_graph.nodes(data=True):
            if attrs.get("type") == "class":
                key = (
                    str(attrs.get("file_path") or ""),
                    str(attrs.get("qualified_name") or ""),
                    int(attrs.get("start_line") or 0),
                )
                class_node_lookup[key] = node_id

        metrics: list[ClassMetric] = []
        for parsed_file in batch.files:
            for cls in parsed_file.classes:
                class_methods = methods_by_class_file.get(
                    (parsed_file.file_path, cls.qualified_name), []
                )
                max_method_comp = max(
                    (m.cyclomatic_complexity for m in class_methods), default=0
                )
                node_id = class_node_lookup.get(
                    (parsed_file.file_path, cls.qualified_name, cls.start_line), ""
                )
                inh_depth = (
                    _compute_inheritance_depth(graph, node_id) if node_id else 0
                )
                line_span = max(1, (cls.end_line - cls.start_line) + 1)

                metrics.append(
                    ClassMetric(
                        name=cls.name,
                        qualified_name=cls.qualified_name,
                        file_path=parsed_file.file_path,
                        start_line=cls.start_line,
                        end_line=cls.end_line,
                        line_span=line_span,
                        method_count=len(cls.methods),
                        class_attribute_count=len(cls.class_attributes),
                        max_method_complexity=max_method_comp,
                        inheritance_depth=inh_depth,
                        parent_classes=list(cls.parent_classes),
                    )
                )

        metrics.sort(
            key=lambda c: (-c.method_count, -c.max_method_complexity, c.file_path, c.start_line)
        )
        return metrics

    def _generate_findings(
        self,
        *,
        graph: DependencyGraph,
        complexity_metrics: list[ComplexityMetric],
        class_metrics: list[ClassMetric],
        arch_result: ArchitectureAnalysisResult,
        source_result: SourceQualityResult | None,
    ) -> list[QualityFinding]:
        cfg = self.config
        findings: list[QualityFinding] = []
        seen_ids: set[str] = set()

        def _alloc_id(base: str) -> str:
            if base not in seen_ids:
                seen_ids.add(base)
                return base
            idx = 2
            while f"{base}#{idx}" in seen_ids:
                idx += 1
            uid = f"{base}#{idx}"
            seen_ids.add(uid)
            return uid

        # 1. Function complexity, size, nesting, and parameters
        for m in complexity_metrics:
            if m.cyclomatic_complexity > cfg.moderate_complexity_max:
                sev = (
                    "critical"
                    if m.cyclomatic_complexity > cfg.high_complexity_max
                    else "high"
                )
                findings.append(
                    QualityFinding(
                        finding_id=_alloc_id(
                            f"HIGH_COMPLEXITY:{m.file_path}:{m.qualified_name}@L{m.start_line}"
                        ),
                        rule_id="HIGH_COMPLEXITY",
                        category="complexity",
                        severity=sev,
                        confidence="static_metric",
                        component=m.name,
                        qualified_name=m.qualified_name,
                        file_path=m.file_path,
                        start_line=m.start_line,
                        end_line=m.end_line,
                        metric_value=m.cyclomatic_complexity,
                        threshold=cfg.moderate_complexity_max,
                        message=(
                            f"Function '{m.qualified_name}' has cyclomatic complexity "
                            f"{m.cyclomatic_complexity} (> {cfg.moderate_complexity_max})."
                        ),
                        evidence=[
                            f"Decision breakdown: {m.decision_breakdown}",
                            f"Line span: {m.start_line}-{m.end_line}",
                        ],
                        recommendation=(
                            "Extract cohesive sub-steps or early-return guards to reduce "
                            "branching paths inside this function."
                        ),
                    )
                )

            if m.line_span > cfg.max_function_lines:
                sev = "high" if m.line_span > cfg.max_function_lines * 2 else "medium"
                findings.append(
                    QualityFinding(
                        finding_id=_alloc_id(
                            f"LONG_FUNCTION:{m.file_path}:{m.qualified_name}@L{m.start_line}"
                        ),
                        rule_id="LONG_FUNCTION",
                        category="size",
                        severity=sev,
                        confidence="static_metric",
                        component=m.name,
                        qualified_name=m.qualified_name,
                        file_path=m.file_path,
                        start_line=m.start_line,
                        end_line=m.end_line,
                        metric_value=m.line_span,
                        threshold=cfg.max_function_lines,
                        message=(
                            f"Function '{m.qualified_name}' spans {m.line_span} lines "
                            f"(> {cfg.max_function_lines})."
                        ),
                        evidence=[f"Statements: {m.statement_count}"],
                        recommendation=(
                            "Consider splitting long sequential blocks into focused helper functions."
                        ),
                    )
                )

            if m.max_nesting_depth > cfg.max_nesting_depth:
                sev = (
                    "high"
                    if m.max_nesting_depth >= cfg.max_nesting_depth + 3
                    else "medium"
                )
                findings.append(
                    QualityFinding(
                        finding_id=_alloc_id(
                            f"DEEP_NESTING:{m.file_path}:{m.qualified_name}@L{m.start_line}"
                        ),
                        rule_id="DEEP_NESTING",
                        category="nesting",
                        severity=sev,
                        confidence="static_metric",
                        component=m.name,
                        qualified_name=m.qualified_name,
                        file_path=m.file_path,
                        start_line=m.start_line,
                        end_line=m.end_line,
                        metric_value=m.max_nesting_depth,
                        threshold=cfg.max_nesting_depth,
                        message=(
                            f"Function '{m.qualified_name}' reaches control-flow nesting depth "
                            f"{m.max_nesting_depth} (> {cfg.max_nesting_depth})."
                        ),
                        evidence=[f"Cyclomatic complexity: {m.cyclomatic_complexity}"],
                        recommendation=(
                            "Flatten nested blocks using guard clauses, early returns, or helper extraction."
                        ),
                    )
                )

            if m.parameter_count > cfg.max_function_parameters:
                findings.append(
                    QualityFinding(
                        finding_id=_alloc_id(
                            f"EXCESSIVE_PARAMETERS:{m.file_path}:{m.qualified_name}@L{m.start_line}"
                        ),
                        rule_id="EXCESSIVE_PARAMETERS",
                        category="signature",
                        severity="medium",
                        confidence="static_metric",
                        component=m.name,
                        qualified_name=m.qualified_name,
                        file_path=m.file_path,
                        start_line=m.start_line,
                        end_line=m.end_line,
                        metric_value=m.parameter_count,
                        threshold=cfg.max_function_parameters,
                        message=(
                            f"Function '{m.qualified_name}' accepts {m.parameter_count} parameters "
                            f"(excluding self/cls, > {cfg.max_function_parameters})."
                        ),
                        evidence=[f"Raw parameter count: {m.raw_parameter_count}"],
                        recommendation=(
                            "Group related parameters into a typed configuration dataclass or model."
                        ),
                    )
                )

        # 2. Class size and inheritance depth
        for cm in class_metrics:
            oversized_reasons: list[str] = []
            if cm.method_count > cfg.max_class_methods:
                oversized_reasons.append(
                    f"methods={cm.method_count} (> {cfg.max_class_methods})"
                )
            if cm.class_attribute_count > cfg.max_class_attributes:
                oversized_reasons.append(
                    f"class_attributes={cm.class_attribute_count} (> {cfg.max_class_attributes})"
                )
            if cm.line_span > cfg.max_class_lines:
                oversized_reasons.append(
                    f"line_span={cm.line_span} (> {cfg.max_class_lines})"
                )

            if oversized_reasons:
                findings.append(
                    QualityFinding(
                        finding_id=_alloc_id(
                            f"LARGE_CLASS:{cm.file_path}:{cm.qualified_name}@L{cm.start_line}"
                        ),
                        rule_id="LARGE_CLASS",
                        category="class_structure",
                        severity="medium",
                        confidence="static_metric",
                        component=cm.name,
                        qualified_name=cm.qualified_name,
                        file_path=cm.file_path,
                        start_line=cm.start_line,
                        end_line=cm.end_line,
                        metric_value=", ".join(oversized_reasons),
                        threshold=(
                            f"methods<={cfg.max_class_methods}, "
                            f"attrs<={cfg.max_class_attributes}, lines<={cfg.max_class_lines}"
                        ),
                        message=(
                            f"Class '{cm.qualified_name}' exceeds size indicators: "
                            f"{', '.join(oversized_reasons)}."
                        ),
                        evidence=[
                            f"Max internal method complexity: {cm.max_method_complexity}"
                        ],
                        recommendation=(
                            "Review class cohesion to check whether distinct responsibilities "
                            "can be separated into smaller collaborating classes."
                        ),
                    )
                )

            if cm.inheritance_depth > cfg.max_inheritance_depth:
                findings.append(
                    QualityFinding(
                        finding_id=_alloc_id(
                            f"DEEP_INHERITANCE:{cm.file_path}:{cm.qualified_name}@L{cm.start_line}"
                        ),
                        rule_id="DEEP_INHERITANCE",
                        category="inheritance",
                        severity="medium",
                        confidence="static_metric",
                        component=cm.name,
                        qualified_name=cm.qualified_name,
                        file_path=cm.file_path,
                        start_line=cm.start_line,
                        end_line=cm.end_line,
                        metric_value=cm.inheritance_depth,
                        threshold=cfg.max_inheritance_depth,
                        message=(
                            f"Class '{cm.qualified_name}' has statically resolved inheritance "
                            f"depth {cm.inheritance_depth} (> {cfg.max_inheritance_depth})."
                        ),
                        evidence=[f"Direct base classes: {cm.parent_classes}"],
                        recommendation=(
                            "Consider favoring composition over deep multi-level inheritance hierarchies."
                        ),
                    )
                )

        # 3. Circular dependencies
        for cyc in arch_result.circular_dependencies:
            primary_comp = cyc.components[0] if cyc.components else cyc.cycle_id
            findings.append(
                QualityFinding(
                    finding_id=_alloc_id(f"CIRCULAR_DEPENDENCY:{cyc.cycle_id}"),
                    rule_id="CIRCULAR_DEPENDENCY",
                    category="architecture",
                    severity=cyc.severity,
                    confidence=(
                        "conservative_heuristic"
                        if cyc.confidence_category == "heuristic"
                        else "graph_structure"
                    ),
                    component=primary_comp,
                    qualified_name=" -> ".join(cyc.cycle_path),
                    file_path=primary_comp if primary_comp.endswith(".py") else None,
                    start_line=None,
                    end_line=None,
                    metric_value=len(cyc.components),
                    threshold=1,
                    message=(
                        f"Detected {cyc.cycle_type} involving {len(cyc.components)} components: "
                        f"{' -> '.join(cyc.cycle_path)}."
                    ),
                    evidence=list(cyc.evidence),
                    recommendation=cyc.recommendation,
                )
            )

        # 4. High outgoing coupling (file fan-out)
        for cm in arch_result.coupling_metrics:
            if cm.internal_fan_out > cfg.max_file_fan_out:
                sev = "high" if cm.internal_fan_out > cfg.max_file_fan_out * 2 else "medium"
                findings.append(
                    QualityFinding(
                        finding_id=_alloc_id(f"HIGH_COUPLING:{cm.file_path}"),
                        rule_id="HIGH_COUPLING",
                        category="coupling",
                        severity=sev,
                        confidence="graph_structure",
                        component=cm.file_path,
                        qualified_name=cm.module_name or cm.file_path,
                        file_path=cm.file_path,
                        start_line=1,
                        end_line=None,
                        metric_value=cm.internal_fan_out,
                        threshold=cfg.max_file_fan_out,
                        message=(
                            f"Module '{cm.file_path}' depends on {cm.internal_fan_out} unique "
                            f"internal modules (> {cfg.max_file_fan_out})."
                        ),
                        evidence=[
                            f"Internal fan-in: {cm.internal_fan_in}",
                            f"External fan-out: {cm.external_fan_out}",
                            f"PageRank: {cm.pagerank}",
                        ],
                        recommendation=(
                            "Introduce a facade or split orchestration responsibilities to reduce "
                            "the number of direct internal module dependencies."
                        ),
                    )
                )

        # 5. Potentially unused imports
        if source_result is not None and cfg.detect_unused_imports:
            for u in source_result.unused_imports:
                findings.append(
                    QualityFinding(
                        finding_id=_alloc_id(
                            f"POTENTIALLY_UNUSED_IMPORT:{u.file_path}:{u.bound_name}@L{u.line_number}"
                        ),
                        rule_id="POTENTIALLY_UNUSED_IMPORT",
                        category="unused_import",
                        severity="low",
                        confidence="conservative_heuristic",
                        component=u.bound_name,
                        qualified_name=f"{u.scope}.{u.bound_name}",
                        file_path=u.file_path,
                        start_line=u.line_number,
                        end_line=u.line_number,
                        metric_value=1,
                        threshold=0,
                        message=(
                            f"Import '{u.import_expression}' appears unused in '{u.file_path}'."
                        ),
                        evidence=[u.reason],
                        recommendation=(
                            "Remove the import if it is genuinely unused and not required for "
                            "registration or module-import side effects."
                        ),
                    )
                )

        # 6. Potentially unreferenced internal components
        for cand in arch_result.unreferenced_components:
            findings.append(
                QualityFinding(
                    finding_id=_alloc_id(
                        f"POTENTIALLY_UNREFERENCED_COMPONENT:{cand.file_path}:{cand.qualified_name}@L{cand.start_line or 0}"
                    ),
                    rule_id="POTENTIALLY_UNREFERENCED_COMPONENT",
                    category="unreferenced_component",
                    severity="low",
                    confidence="conservative_heuristic",
                    component=cand.name,
                    qualified_name=cand.qualified_name,
                    file_path=cand.file_path,
                    start_line=cand.start_line,
                    end_line=cand.end_line,
                    metric_value=0,
                    threshold=1,
                    message=(
                        f"Component '{cand.qualified_name}' has no resolved incoming dependencies."
                    ),
                    evidence=[cand.reason],
                    recommendation=(
                        "Verify whether this symbol is a public API, CLI callback, or dynamically "
                        "invoked component before considering deprecation or removal."
                    ),
                )
            )

        sev_order = {"critical": 0, "high": 1, "medium": 2, "low": 3}
        findings.sort(
            key=lambda f: (
                sev_order.get(f.severity, 9),
                f.rule_id,
                f.file_path or "",
                f.start_line or 0,
                f.qualified_name,
            )
        )
        return findings

    def _detect_hotspots(
        self,
        *,
        graph: DependencyGraph,
        complexity_metrics: list[ComplexityMetric],
        arch_result: ArchitectureAnalysisResult,
    ) -> list[ArchitectureHotspot]:
        cfg = self.config

        # Group file-level complexity stats
        max_comp_by_file: dict[str, int] = defaultdict(int)
        for m in complexity_metrics:
            if m.cyclomatic_complexity > max_comp_by_file[m.file_path]:
                max_comp_by_file[m.file_path] = m.cyclomatic_complexity

        cycle_node_ids: set[str] = set()
        cycle_files: set[str] = set()
        for cyc in arch_result.circular_dependencies:
            cycle_node_ids.update(cyc.component_ids)
            cycle_files.update(c for c in cyc.components if c.endswith(".py"))

        coupling_by_file = {c.file_path: c for c in arch_result.coupling_metrics}

        # Evaluate candidate nodes across independent architectural dimensions.
        candidates: list[tuple[float, str, list[str], dict[str, Any]]] = []

        for file_path, cmetric in coupling_by_file.items():
            indicators: list[str] = []
            score = 0.0
            max_comp = max_comp_by_file.get(file_path, 0)

            if max_comp > cfg.high_complexity_max:
                indicators.append("very_high_complexity")
                score += 2.0
            elif max_comp > cfg.moderate_complexity_max:
                indicators.append("high_complexity")
                score += 1.0

            if cmetric.internal_fan_in >= 3 or cmetric.pagerank >= 0.15:
                indicators.append("high_fan_in_or_centrality")
                score += 1.5 if cmetric.internal_fan_in >= 6 else 1.0

            if cmetric.internal_fan_out > cfg.max_file_fan_out:
                indicators.append("high_coupling_fan_out")
                score += 1.5
            elif cmetric.internal_fan_out >= max(3, cfg.max_file_fan_out // 2):
                indicators.append("elevated_fan_out")
                score += 1.0

            if file_path in cycle_files or cmetric.node_id in cycle_node_ids:
                indicators.append("circular_dependency")
                score += 2.0

            if len(indicators) >= 2 or (
                max_comp > cfg.high_complexity_max and cmetric.internal_fan_in > 0
            ):
                candidates.append(
                    (
                        score,
                        cmetric.node_id,
                        indicators,
                        {
                            "max_function_complexity": max_comp,
                            "internal_fan_in": cmetric.internal_fan_in,
                            "internal_fan_out": cmetric.internal_fan_out,
                            "external_fan_out": cmetric.external_fan_out,
                            "pagerank": cmetric.pagerank,
                            "in_cycle": file_path in cycle_files,
                        },
                    )
                )

        # Also evaluate complex individual functions/methods with fan-in or cycles.
        comp_by_loc = {
            (m.file_path, m.qualified_name, m.start_line): m
            for m in complexity_metrics
        }
        for node_id, attrs in graph.nx_graph.nodes(data=True):
            ntype = str(attrs.get("type", ""))
            if ntype not in ("function", "method", "nested_function"):
                continue
            file_path = str(attrs.get("file_path") or "")
            qname = str(attrs.get("qualified_name") or "")
            start_line = int(attrs.get("start_line") or 0)
            cm = comp_by_loc.get((file_path, qname, start_line))
            comp_val = cm.cyclomatic_complexity if cm else 0
            fan_in = arch_result.symbol_fan_in.get(node_id, 0)
            fan_out = arch_result.symbol_fan_out.get(node_id, 0)
            in_cycle = node_id in cycle_node_ids

            indicators = []
            score = 0.0
            if comp_val > cfg.high_complexity_max:
                indicators.append("very_high_complexity")
                score += 2.0
            elif comp_val > cfg.moderate_complexity_max:
                indicators.append("high_complexity")
                score += 1.0

            if fan_in >= 3:
                indicators.append("high_fan_in")
                score += 1.5 if fan_in >= 6 else 1.0

            if fan_out >= 5:
                indicators.append("high_fan_out")
                score += 1.0

            if in_cycle:
                indicators.append("circular_dependency")
                score += 2.0

            if len(indicators) >= 2 or (
                comp_val > cfg.high_complexity_max and fan_in > 0
            ):
                candidates.append(
                    (
                        score,
                        node_id,
                        indicators,
                        {
                            "cyclomatic_complexity": comp_val,
                            "symbol_fan_in": fan_in,
                            "symbol_fan_out": fan_out,
                            "in_cycle": in_cycle,
                        },
                    )
                )

        candidates.sort(key=lambda item: (-item[0], item[1]))

        # Bounded Module 4 impact check ONLY on top hotspot candidates (never unrestricted).
        bounded_impact = ImpactAnalyzer(
            ImpactConfig(
                max_depth=5,
                max_impacted_nodes=200,
                max_paths_per_component=1,
                expand_container_targets=False,
            )
        )

        hotspots: list[ArchitectureHotspot] = []
        for idx, (base_score, node_id, indicators, metrics) in enumerate(
            candidates[: cfg.hotspot_top_k]
        ):
            attrs = graph.nx_graph.nodes[node_id]
            score = base_score
            final_indicators = list(indicators)
            final_metrics = dict(metrics)

            if idx < cfg.hotspot_impact_candidates:
                try:
                    impact_res = bounded_impact.analyze(graph, node_id)
                    reach = impact_res.summary.total_impacted_components
                    final_metrics["bounded_impact_reach"] = reach
                    if reach >= 4:
                        final_indicators.append("wide_change_impact_reach")
                        score += 1.0
                except ImpactAnalysisError:
                    pass

            classification = self._classify_hotspot(final_indicators)
            explanation = (
                f"Flagged due to {', '.join(final_indicators)} "
                f"(score={round(score, 2)})."
            )
            recommendation = self._recommend_for_hotspot(classification)

            hotspots.append(
                ArchitectureHotspot(
                    node_id=node_id,
                    name=str(attrs.get("name", "")),
                    qualified_name=str(attrs.get("qualified_name", "")),
                    node_type=str(attrs.get("type", "")),
                    file_path=attrs.get("file_path"),
                    hotspot_score=round(score, 2),
                    indicators=final_indicators,
                    metrics=final_metrics,
                    classification=classification,
                    explanation=explanation,
                    recommendation=recommendation,
                )
            )

        hotspots.sort(
            key=lambda h: (-h.hotspot_score, h.file_path or "", h.qualified_name)
        )
        return hotspots

    @staticmethod
    def _classify_hotspot(indicators: list[str]) -> str:
        has_comp = any("complexity" in i for i in indicators)
        has_fan_in = any("fan_in" in i or "centrality" in i for i in indicators)
        has_fan_out = any("fan_out" in i or "coupling" in i for i in indicators)
        has_cycle = "circular_dependency" in indicators

        active = sum([has_comp, has_fan_in, has_fan_out, has_cycle])
        if active >= 2:
            return "multi_indicator_hotspot"
        if has_cycle:
            return "circular_dependency_participant"
        if has_comp:
            return "complex_to_maintain"
        if has_fan_in:
            return "highly_depended_upon"
        if has_fan_out:
            return "highly_coupled"
        return "multi_indicator_hotspot"

    @staticmethod
    def _recommend_for_hotspot(classification: str) -> str:
        if classification == "circular_dependency_participant":
            return "Decouple cyclic dependencies by extracting shared interfaces or models."
        if classification == "complex_to_maintain":
            return "Refactor complex control flow into smaller, independently testable helpers."
        if classification == "highly_depended_upon":
            return "Protect this shared core component with clear contracts and regression tests."
        if classification == "highly_coupled":
            return "Reduce outgoing dependencies by delegating or introducing cleaner boundaries."
        return (
            "Prioritize refactoring and test coverage: this component combines multiple "
            "structural risks (complexity, coupling, centrality, or cycles)."
        )

    def _compute_quality_score(
        self,
        *,
        analyzed_files: int,
        complexity_metrics: list[ComplexityMetric],
        class_metrics: list[ClassMetric],
        findings: list[QualityFinding],
        arch_result: ArchitectureAnalysisResult,
        unused_count: int,
    ) -> tuple[float, dict[str, Any]]:
        """Compute normalized rule-based quality score (0-100) with transparent math."""
        cfg = self.config
        fn_count = len(complexity_metrics)
        high_comp = sum(
            1
            for m in complexity_metrics
            if m.cyclomatic_complexity > cfg.moderate_complexity_max
        )
        avg_comp = (
            sum(m.cyclomatic_complexity for m in complexity_metrics) / fn_count
            if fn_count > 0
            else 0.0
        )

        # 1. Complexity penalty (normalized by function count)
        high_comp_ratio = high_comp / max(1, fn_count)
        raw_comp_pen = high_comp_ratio * 60.0 + max(0.0, avg_comp - 3.0) * 2.0
        comp_penalty = min(cfg.weight_complexity, raw_comp_pen)

        # 2. Size & nesting smell density penalty (normalized by functions + classes)
        size_nesting_rules = {
            "LONG_FUNCTION",
            "DEEP_NESTING",
            "EXCESSIVE_PARAMETERS",
            "LARGE_CLASS",
            "DEEP_INHERITANCE",
        }
        size_smell_count = sum(1 for f in findings if f.rule_id in size_nesting_rules)
        smell_denom = max(1, fn_count + len(class_metrics))
        smell_penalty = min(
            cfg.weight_smell_density, (size_smell_count / smell_denom) * 50.0
        )

        # 3. Circular dependency penalty (normalized by analyzed files)
        files_in_cycles: set[str] = set()
        for cyc in arch_result.circular_dependencies:
            for c in cyc.components:
                if c.endswith(".py"):
                    files_in_cycles.add(c)
        cycle_ratio = (
            len(files_in_cycles) / max(1, analyzed_files)
            if files_in_cycles
            else min(1.0, len(arch_result.circular_dependencies) * 0.25)
        )
        cycle_penalty = min(cfg.weight_cycles, cycle_ratio * 40.0)

        # 4. High coupling penalty (normalized by analyzed files)
        coupled_count = sum(
            1
            for c in arch_result.coupling_metrics
            if c.internal_fan_out > cfg.max_file_fan_out
        )
        coupling_penalty = min(
            cfg.weight_coupling, (coupled_count / max(1, analyzed_files)) * 30.0
        )

        # 5. Hygiene penalty (potentially unused imports per file)
        hygiene_penalty = min(
            cfg.weight_hygiene, (unused_count / max(1, analyzed_files)) * 10.0
        )

        total_penalty = (
            comp_penalty
            + smell_penalty
            + cycle_penalty
            + coupling_penalty
            + hygiene_penalty
        )
        score = round(max(0.0, min(100.0, 100.0 - total_penalty)), 2)

        breakdown = {
            "status": "computed",
            "formula": "100 - (complexity_penalty + smell_density_penalty + cycle_penalty + coupling_penalty + hygiene_penalty)",
            "note": (
                "Rule-based CodeDNA quality indicator normalized by repository size; "
                "not an industry-standard Halstead Maintainability Index."
            ),
            "weights": {
                "complexity": cfg.weight_complexity,
                "smell_density": cfg.weight_smell_density,
                "cycles": cfg.weight_cycles,
                "coupling": cfg.weight_coupling,
                "hygiene": cfg.weight_hygiene,
            },
            "penalties": {
                "complexity_penalty": round(comp_penalty, 2),
                "smell_density_penalty": round(smell_penalty, 2),
                "cycle_penalty": round(cycle_penalty, 2),
                "coupling_penalty": round(coupling_penalty, 2),
                "hygiene_penalty": round(hygiene_penalty, 2),
                "total_penalty": round(total_penalty, 2),
            },
            "final_score": score,
        }
        return score, breakdown
