"""Rule-based risk classification, blast radius, and test identification (Module 4).

Risk levels are deterministic engineering indicators computed from structural
dependency metrics—never machine-learning predictions or runtime failure
probabilities.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.graph_builder import DependencyGraph
from core.models import (
    ImpactSummary,
    ImpactTarget,
    ImpactedComponent,
    RelevantTest,
    RiskAssessment,
)


@dataclass(frozen=True, slots=True)
class RiskThresholds:
    """Configurable thresholds for transparent rule-based risk scoring."""

    direct_medium: int = 1
    direct_high: int = 4
    direct_critical: int = 10

    total_medium: int = 3
    total_high: int = 8
    total_critical: int = 20

    files_medium: int = 2
    files_high: int = 4
    files_critical: int = 8

    depth_medium: int = 2
    depth_high: int = 4

    blast_medium_pct: float = 15.0
    blast_critical_pct: float = 40.0

    high_fan_in_threshold: int = 10

    medium_score: int = 2
    high_score: int = 5
    critical_score: int = 8


def is_test_file_path(file_path: str | None) -> bool:
    """Return True if ``file_path`` follows standard Python test conventions."""
    if not file_path:
        return False
    normalized = file_path.replace("\\", "/").lstrip("./")
    parts = normalized.split("/")
    filename = parts[-1]
    if filename.startswith("test_") and filename.endswith(".py"):
        return True
    if filename.endswith("_test.py"):
        return True
    if "tests" in parts[:-1] and filename.endswith(".py"):
        return True
    return False


def identify_relevant_tests(
    graph: DependencyGraph,
    changed_targets: list[ImpactTarget],
    impacted_components: list[ImpactedComponent],
) -> list[RelevantTest]:
    """Identify potentially relevant tests via graph paths first, then naming heuristics."""
    results: list[RelevantTest] = []
    seen_keys: set[tuple[str, str | None]] = set()

    # 1. Graph-backed test dependents (highest priority)
    graph_test_files_with_funcs: set[str] = set()
    for comp in impacted_components:
        if not is_test_file_path(comp.file_path):
            continue
        if comp.node_type in ("function", "method", "nested_function") and comp.name.startswith(
            "test_"
        ):
            key = (comp.file_path or "", comp.qualified_name)
            if key not in seen_keys:
                seen_keys.add(key)
                graph_test_files_with_funcs.add(comp.file_path or "")
                results.append(
                    RelevantTest(
                        test_file=comp.file_path or "",
                        test_function=comp.qualified_name,
                        test_node_id=comp.node_id,
                        reason=(
                            f"Graph dependency path (depth {comp.depth}) reaches changed target."
                        ),
                        dependency_path=list(comp.dependency_path),
                        evidence_category="graph_dependency_path",
                    )
                )

    for comp in impacted_components:
        if not is_test_file_path(comp.file_path):
            continue
        if comp.node_type == "file" and comp.file_path not in graph_test_files_with_funcs:
            key = (comp.file_path or "", None)
            if key not in seen_keys:
                seen_keys.add(key)
                results.append(
                    RelevantTest(
                        test_file=comp.file_path or "",
                        test_function=None,
                        test_node_id=comp.node_id,
                        reason=(
                            f"Test file has a graph dependency path (depth {comp.depth}) to changed target."
                        ),
                        dependency_path=list(comp.dependency_path),
                        evidence_category="graph_dependency_path",
                    )
                )

    # 2. Naming & directory heuristics for test files not directly linked by AST calls
    candidate_stems: set[str] = set()
    for target in changed_targets:
        if target.file_path:
            stem = Path(target.file_path).stem
            if stem and stem != "__init__":
                candidate_stems.add(stem.lower())
    for comp in impacted_components:
        if comp.file_path and not is_test_file_path(comp.file_path):
            stem = Path(comp.file_path).stem
            if stem and stem != "__init__":
                candidate_stems.add(stem.lower())

    covered_test_files = {item.test_file for item in results}
    for file_node in graph.list_nodes_by_type("file"):
        f_path = file_node.get("file_path")
        if not is_test_file_path(f_path) or f_path in covered_test_files:
            continue
        fname_stem = Path(f_path).stem.lower()
        matched_stem: str | None = None
        for stem in sorted(candidate_stems):
            if fname_stem in (f"test_{stem}", f"{stem}_test"):
                matched_stem = stem
                break
        if matched_stem is not None:
            key = (f_path, None)
            if key not in seen_keys:
                seen_keys.add(key)
                results.append(
                    RelevantTest(
                        test_file=f_path,
                        test_function=None,
                        test_node_id=file_node.get("id"),
                        reason=(
                            f"Heuristic match: test filename '{Path(f_path).name}' corresponds "
                            f"to module '{matched_stem}' (does not guarantee coverage)."
                        ),
                        dependency_path=[],
                        evidence_category="naming_heuristic",
                    )
                )

    results.sort(
        key=lambda item: (
            0 if item.evidence_category == "graph_dependency_path" else 1,
            item.test_file,
            item.test_function or "",
        )
    )
    return results


def compute_impact_summary(
    graph: DependencyGraph,
    changed_targets: list[ImpactTarget],
    seed_ids: set[str],
    impacted_components: list[ImpactedComponent],
) -> ImpactSummary:
    """Compute structural blast radius counts and denominator-aware percentages."""
    direct_impacts = sum(1 for c in impacted_components if c.depth == 1)
    indirect_impacts = sum(1 for c in impacted_components if c.depth >= 2)
    total_impacted = len(impacted_components)

    affected_file_set = {c.file_path for c in impacted_components if c.file_path}
    affected_functions = sum(
        1 for c in impacted_components if c.node_type in ("function", "nested_function")
    )
    affected_classes = sum(1 for c in impacted_components if c.node_type == "class")
    affected_methods = sum(1 for c in impacted_components if c.node_type == "method")
    maximum_depth = max((c.depth for c in impacted_components), default=0)

    eligible_internal = sum(
        1
        for _, attrs in graph.nx_graph.nodes(data=True)
        if attrs.get("is_internal", True) and attrs.get("type") != "repository"
    )
    denominator = max(0, eligible_internal - len(seed_ids))
    blast_pct = (
        round((total_impacted / denominator) * 100.0, 2) if denominator > 0 else 0.0
    )

    return ImpactSummary(
        changed_targets_count=len(changed_targets),
        expanded_seeds_count=len(seed_ids),
        direct_impacts=direct_impacts,
        indirect_impacts=indirect_impacts,
        total_impacted_components=total_impacted,
        affected_files=len(affected_file_set),
        affected_functions=affected_functions,
        affected_classes=affected_classes,
        affected_methods=affected_methods,
        maximum_depth=maximum_depth,
        eligible_internal_components=eligible_internal,
        blast_radius_denominator=denominator,
        blast_radius_percentage=blast_pct,
        risk_level="low",
    )


class RiskAnalyzer:
    """Evaluates structural change risk using documented, deterministic rules."""

    def __init__(self, thresholds: RiskThresholds | None = None) -> None:
        self.thresholds = thresholds or RiskThresholds()

    def assess(
        self,
        graph: DependencyGraph,
        summary: ImpactSummary,
        seed_ids: set[str],
        impacted_components: list[ImpactedComponent],
        relevant_tests: list[RelevantTest],
        *,
        is_partial: bool = False,
        uncertainty_count: int = 0,
    ) -> RiskAssessment:
        """Compute rule-based risk classification and transparent reasons."""
        t = self.thresholds
        reasons: list[str] = []

        uses_heuristic_paths = any(
            c.confidence_category == "heuristic_path" for c in impacted_components
        )

        # Compute max dependency fan-in across seeds and impacted components.
        max_fan_in = 0
        for node_id in list(seed_ids) + [c.node_id for c in impacted_components]:
            fan_in = len(graph.get_incoming_dependents(node_id))
            if fan_in > max_fan_in:
                max_fan_in = fan_in

        factors: dict[str, Any] = {
            "direct_impacts": summary.direct_impacts,
            "indirect_impacts": summary.indirect_impacts,
            "total_impacted_components": summary.total_impacted_components,
            "affected_files": summary.affected_files,
            "maximum_depth": summary.maximum_depth,
            "blast_radius_percentage": summary.blast_radius_percentage,
            "max_dependency_fan_in": max_fan_in,
            "relevant_tests_found": len(relevant_tests),
            "is_partial_analysis": is_partial,
            "uses_heuristic_paths": uses_heuristic_paths,
            "uncertainty_records_count": uncertainty_count,
        }

        if summary.total_impacted_components == 0:
            if is_partial or uncertainty_count > 0:
                reasons.append(
                    "No confirmed internal dependents found, but analysis is partial or has "
                    "unresolved/dynamic uncertainty; impact cannot be ruled out."
                )
                return RiskAssessment(
                    level="unknown",
                    score=0,
                    reasons=reasons,
                    factors=factors,
                )
            reasons.append("No internal dependents reference the changed target(s).")
            if not relevant_tests:
                reasons.append("No relevant tests identified for the changed target(s).")
            return RiskAssessment(
                level="low",
                score=0,
                reasons=reasons,
                factors=factors,
            )

        score = 0

        # 1. Direct impacts
        if summary.direct_impacts >= t.direct_critical:
            score += 3
            reasons.append(
                f"High direct fan-in: {summary.direct_impacts} direct dependents (>= {t.direct_critical}, +3)."
            )
        elif summary.direct_impacts >= t.direct_high:
            score += 2
            reasons.append(
                f"Moderate-high direct fan-in: {summary.direct_impacts} direct dependents (>= {t.direct_high}, +2)."
            )
        elif summary.direct_impacts >= t.direct_medium:
            score += 1
            reasons.append(
                f"{summary.direct_impacts} direct dependent(s) (>= {t.direct_medium}, +1)."
            )

        # 2. Total impacted components
        if summary.total_impacted_components >= t.total_critical:
            score += 3
            reasons.append(
                f"Large total blast radius: {summary.total_impacted_components} impacted components (>= {t.total_critical}, +3)."
            )
        elif summary.total_impacted_components >= t.total_high:
            score += 2
            reasons.append(
                f"Elevated total blast radius: {summary.total_impacted_components} impacted components (>= {t.total_high}, +2)."
            )
        elif summary.total_impacted_components >= t.total_medium:
            score += 1
            reasons.append(
                f"{summary.total_impacted_components} total impacted components (>= {t.total_medium}, +1)."
            )

        # 3. File spread
        if summary.affected_files >= t.files_critical:
            score += 3
            reasons.append(
                f"Cross-cutting file spread: {summary.affected_files} files affected (>= {t.files_critical}, +3)."
            )
        elif summary.affected_files >= t.files_high:
            score += 2
            reasons.append(
                f"Multi-file spread: {summary.affected_files} files affected (>= {t.files_high}, +2)."
            )
        elif summary.affected_files >= t.files_medium:
            score += 1
            reasons.append(
                f"Spans {summary.affected_files} files (>= {t.files_medium}, +1)."
            )

        # 4. Dependency depth
        if summary.maximum_depth >= t.depth_high:
            score += 2
            reasons.append(
                f"Deep dependency chain: max depth {summary.maximum_depth} (>= {t.depth_high}, +2)."
            )
        elif summary.maximum_depth >= t.depth_medium:
            score += 1
            reasons.append(
                f"Transitive impact reaches depth {summary.maximum_depth} (>= {t.depth_medium}, +1)."
            )

        # 5. Blast radius percentage
        if summary.blast_radius_percentage >= t.blast_critical_pct:
            score += 2
            reasons.append(
                f"Affects {summary.blast_radius_percentage}% of eligible internal components (>= {t.blast_critical_pct}%, +2)."
            )
        elif summary.blast_radius_percentage >= t.blast_medium_pct:
            score += 1
            reasons.append(
                f"Affects {summary.blast_radius_percentage}% of eligible internal components (>= {t.blast_medium_pct}%, +1)."
            )

        # 6. Centrality / hub fan-in
        if max_fan_in >= t.high_fan_in_threshold:
            score += 1
            reasons.append(
                f"Touches a high-centrality hub node (max incoming dependency degree {max_fan_in} >= {t.high_fan_in_threshold}, +1)."
            )

        # 7. Test visibility and uncertainty annotations
        if not relevant_tests:
            score += 1
            reasons.append("No relevant automated tests identified (+1).")
        else:
            reasons.append(f"{len(relevant_tests)} relevant test candidate(s) identified (0).")

        if uses_heuristic_paths:
            reasons.append(
                "One or more impact paths rely on heuristic dependency resolution."
            )
        if is_partial:
            reasons.append(
                "Analysis was truncated by configured limits; actual impact may be larger."
            )
        if uncertainty_count > 0:
            reasons.append(
                f"{uncertainty_count} unresolved/dynamic/ambiguous dependency record(s) exist near the change."
            )

        if score >= t.critical_score:
            level = "critical"
        elif score >= t.high_score:
            level = "high"
        elif score >= t.medium_score:
            level = "medium"
        else:
            level = "low"

        return RiskAssessment(
            level=level,
            score=score,
            reasons=reasons,
            factors=factors,
        )
