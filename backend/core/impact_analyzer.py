"""Graph-based reverse-BFS Change Impact Analysis Engine (Module 4).

Reverse Traversal Model:
    Module 3 stores dependency edges in ``dependent -> dependency`` direction
    (for example, ``main -> login -> validate_user``). When ``validate_user``
    changes, Module 4 traverses incoming dependency edges (``in_edges``) via
    Breadth-First Search using ``collections.deque``:
        - Depth 0: Changed target (plus optional conservative containment seeds)
        - Depth 1: Direct dependents
        - Depth >= 2: Indirect (transitive) dependents

    Structural ``CONTAINS`` edges are never traversed during dependency
    propagation; they are only used when ``expand_container_targets=True`` to
    identify the Depth-0 components owned by a modified file or class.
"""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass
import time
from typing import Any

from core.graph_builder import DependencyGraph
from core.models import (
    ImpactAnalysisResult,
    ImpactPath,
    ImpactTarget,
    ImpactedComponent,
    IndividualTargetSummary,
)
from core.risk_analyzer import (
    RiskAnalyzer,
    RiskThresholds,
    compute_impact_summary,
    identify_relevant_tests,
)

DEFAULT_MAX_IMPACT_DEPTH = 50
DEFAULT_MAX_IMPACTED_NODES = 10_000
DEFAULT_MAX_PATHS_PER_COMPONENT = 3
DEFAULT_MAX_ANALYSIS_SECONDS = 30.0
DEFAULT_DEPENDENCY_RELATIONSHIPS: tuple[str, ...] = ("IMPORTS", "CALLS", "INHERITS")


class ImpactAnalysisError(Exception):
    """Base exception for Module 4 change impact analysis failures."""


class TargetNotFoundError(ImpactAnalysisError):
    """Raised when a requested change target does not exist in the graph."""


class AmbiguousTargetError(ImpactAnalysisError):
    """Raised when a target query matches multiple distinct graph nodes."""

    def __init__(self, query: str, candidates: list[dict[str, Any]]) -> None:
        self.query = query
        self.candidates = candidates
        candidate_lines = "\n".join(
            f"  - {c.get('id')} (qualified_name={c.get('qualified_name')}, "
            f"file={c.get('file_path')}, line={c.get('start_line')})"
            for c in candidates
        )
        super().__init__(
            f"Target '{query}' is ambiguous and matches {len(candidates)} components. "
            f"Please specify an exact node ID or qualified name:\n{candidate_lines}"
        )


@dataclass(frozen=True, slots=True)
class ImpactConfig:
    """Configurable traversal, filtering, and resource limits for Module 4."""

    max_depth: int = DEFAULT_MAX_IMPACT_DEPTH
    max_impacted_nodes: int = DEFAULT_MAX_IMPACTED_NODES
    max_paths_per_component: int = DEFAULT_MAX_PATHS_PER_COMPONENT
    max_duration_seconds: float | None = DEFAULT_MAX_ANALYSIS_SECONDS
    allowed_relationships: tuple[str, ...] = DEFAULT_DEPENDENCY_RELATIONSHIPS
    include_heuristic: bool = False
    expand_container_targets: bool = True
    include_external_components: bool = False

    def __post_init__(self) -> None:
        if self.max_depth < 0:
            raise ValueError("max_depth must be non-negative.")
        if self.max_impacted_nodes <= 0:
            raise ValueError("max_impacted_nodes must be positive.")
        if self.max_paths_per_component <= 0:
            raise ValueError("max_paths_per_component must be positive.")
        if self.max_duration_seconds is not None and self.max_duration_seconds <= 0:
            raise ValueError("max_duration_seconds must be positive when set.")
        if "CONTAINS" in self.allowed_relationships:
            raise ValueError(
                "'CONTAINS' describes structural ownership and cannot be used as a "
                "dependency traversal relationship."
            )


@dataclass(slots=True)
class _BFSState:
    """Internal result of a single reverse-BFS pass."""

    dist: dict[str, int]
    parents: dict[str, list[tuple[str, dict[str, Any]]]]
    impacted_ids: set[str]
    is_partial: bool
    warnings: list[str]
    skipped_heuristics: list[dict[str, Any]]


class ImpactAnalyzer:
    """Performs reverse-BFS change impact, blast radius, risk, and test analysis."""

    def __init__(
        self,
        config: ImpactConfig | None = None,
        risk_thresholds: RiskThresholds | None = None,
    ) -> None:
        self.config = config or ImpactConfig()
        self.risk_analyzer = RiskAnalyzer(thresholds=risk_thresholds)

    def resolve_target(
        self,
        graph: DependencyGraph,
        query: str,
    ) -> ImpactTarget:
        """Resolve a user-supplied target string to an unambiguous graph node."""
        if not isinstance(query, str) or not query.strip():
            raise TargetNotFoundError("Change target query must be a non-empty string.")

        cleaned = query.strip()

        # 1. Exact unique node ID
        exact_node = graph.get_node(cleaned)
        if exact_node is not None:
            if exact_node.get("type") == "repository" or not exact_node.get("is_internal", True):
                raise TargetNotFoundError(
                    f"Target '{cleaned}' is not an analyzable internal code component."
                )
            return self._build_impact_target(graph, cleaned, exact_node)

        # 2. Repository-relative file path
        norm_path = cleaned.replace("\\", "/").lstrip("./")
        file_node = graph.get_node(f"file:{norm_path}")
        if file_node is not None:
            return self._build_impact_target(graph, cleaned, file_node)

        if norm_path.endswith(".py"):
            suffix = f"/{norm_path}"
            file_suffix_matches = [
                node
                for node in graph.find_nodes(node_type="file")
                if node.get("is_internal", True)
                and str(node.get("file_path", "")).replace("\\", "/").endswith(suffix)
            ]
            if len(file_suffix_matches) == 1:
                return self._build_impact_target(graph, cleaned, file_suffix_matches[0])
            if len(file_suffix_matches) > 1:
                raise AmbiguousTargetError(cleaned, file_suffix_matches)

        # 3. Exact qualified_name across internal non-repository nodes
        qname_matches = [
            node
            for node in graph.find_nodes(qualified_name=cleaned)
            if node.get("is_internal", True) and node.get("type") != "repository"
        ]
        if len(qname_matches) == 1:
            return self._build_impact_target(graph, cleaned, qname_matches[0])
        if len(qname_matches) > 1:
            raise AmbiguousTargetError(cleaned, qname_matches)

        # 3b. Unique partial qualified_name suffix (e.g. StorageService.save_file)
        if "." in cleaned:
            q_suffix = f".{cleaned}"
            suffix_matches = [
                node
                for node in graph.find_nodes()
                if node.get("is_internal", True)
                and node.get("type") not in ("repository", "file")
                and str(node.get("qualified_name", "")).endswith(q_suffix)
            ]
            if len(suffix_matches) == 1:
                return self._build_impact_target(graph, cleaned, suffix_matches[0])
            if len(suffix_matches) > 1:
                raise AmbiguousTargetError(cleaned, suffix_matches)

        # 4. Exact short name fallback (rejects ambiguity explicitly)
        name_matches = [
            node
            for node in graph.find_nodes(name=cleaned)
            if node.get("is_internal", True)
            and node.get("type") not in ("repository", "file")
        ]
        if len(name_matches) == 1:
            return self._build_impact_target(graph, cleaned, name_matches[0])
        if len(name_matches) > 1:
            raise AmbiguousTargetError(cleaned, name_matches)

        raise TargetNotFoundError(
            f"Change target '{cleaned}' was not found in the dependency graph. "
            "Provide a valid node ID, repository-relative file path, or qualified name."
        )

    def _build_impact_target(
        self,
        graph: DependencyGraph,
        query: str,
        node: dict[str, Any],
    ) -> ImpactTarget:
        node_id = str(node["id"])
        node_type = str(node.get("type", ""))
        seed_ids: list[str] = [node_id]
        expansion_mode = "exact"

        if self.config.expand_container_targets and node_type in ("file", "class"):
            expanded = self._expand_contained_nodes(graph, node_id)
            seed_ids = sorted(expanded)
            expansion_mode = (
                "file_containment" if node_type == "file" else "class_containment"
            )

        return ImpactTarget(
            query=query,
            node_id=node_id,
            name=str(node.get("name", "")),
            qualified_name=str(node.get("qualified_name", "")),
            node_type=node_type,
            file_path=node.get("file_path"),
            start_line=node.get("start_line"),
            end_line=node.get("end_line"),
            expanded_seed_ids=seed_ids,
            expansion_mode=expansion_mode,
        )

    @staticmethod
    def _expand_contained_nodes(graph: DependencyGraph, root_id: str) -> set[str]:
        """Collect all internal descendants owned via ``CONTAINS`` edges (Depth 0)."""
        seeds: set[str] = {root_id}
        queue: deque[str] = deque([root_id])

        while queue:
            curr = queue.popleft()
            for _, child_id, _key, attrs in graph.nx_graph.out_edges(
                curr, keys=True, data=True
            ):
                if attrs.get("relationship") != "CONTAINS":
                    continue
                child_node = graph.nx_graph.nodes[child_id]
                if not child_node.get("is_internal", True):
                    continue
                if child_id not in seeds:
                    seeds.add(child_id)
                    queue.append(child_id)
        return seeds

    def analyze(
        self,
        graph: DependencyGraph,
        targets: str | list[str],
    ) -> ImpactAnalysisResult:
        """Analyze direct and indirect impact for one or multiple changed targets."""
        target_queries = [targets] if isinstance(targets, str) else list(targets)
        if not target_queries:
            raise TargetNotFoundError("At least one change target must be specified.")

        resolved_targets: list[ImpactTarget] = []
        seen_target_ids: set[str] = set()
        for query in target_queries:
            resolved = self.resolve_target(graph, query)
            if resolved.node_id not in seen_target_ids:
                seen_target_ids.add(resolved.node_id)
                resolved_targets.append(resolved)

        all_seed_ids: set[str] = set()
        for t in resolved_targets:
            all_seed_ids.update(t.expanded_seed_ids)

        started_at = time.monotonic()

        # Run per-target BFS to attribute reachability and build individual summaries.
        per_target_summaries: list[IndividualTargetSummary] = []
        node_to_reaching_targets: dict[str, set[str]] = defaultdict(set)
        all_warnings: list[str] = []
        all_skipped_heuristics: list[dict[str, Any]] = []
        is_partial = False

        if len(resolved_targets) == 1:
            combined_state = self._run_reverse_bfs(graph, all_seed_ids, started_at)
            for node_id in combined_state.impacted_ids:
                node_to_reaching_targets[node_id].add(resolved_targets[0].node_id)
            per_target_summaries.append(
                self._summarize_single_target(
                    graph, resolved_targets[0], combined_state
                )
            )
        else:
            combined_state = self._run_reverse_bfs(graph, all_seed_ids, started_at)
            for target in resolved_targets:
                single_state = self._run_reverse_bfs(
                    graph, set(target.expanded_seed_ids), started_at
                )
                if single_state.is_partial:
                    is_partial = True
                for w in single_state.warnings:
                    if w not in all_warnings:
                        all_warnings.append(w)
                per_target_summaries.append(
                    self._summarize_single_target(graph, target, single_state)
                )
                for node_id in single_state.impacted_ids:
                    if node_id in combined_state.impacted_ids:
                        node_to_reaching_targets[node_id].add(target.node_id)

        if combined_state.is_partial:
            is_partial = True
        for w in combined_state.warnings:
            if w not in all_warnings:
                all_warnings.append(w)
        all_skipped_heuristics.extend(combined_state.skipped_heuristics)

        # Build deduplicated ImpactedComponent objects with explainable shortest paths.
        impacted_components: list[ImpactedComponent] = []
        for node_id in combined_state.impacted_ids:
            node_attrs = graph.nx_graph.nodes[node_id]
            depth = combined_state.dist[node_id]
            impact_type = "direct" if depth == 1 else "indirect"

            paths = self._reconstruct_shortest_paths(
                graph=graph,
                start_node_id=node_id,
                seed_ids=all_seed_ids,
                parents=combined_state.parents,
            )
            primary_nodes = paths[0].nodes if paths else [str(node_attrs.get("qualified_name", node_id))]
            comp_confidence = (
                "resolved_path"
                if any(p.confidence_category == "resolved_path" for p in paths)
                else "heuristic_path"
            )
            reaching_targets = sorted(node_to_reaching_targets.get(node_id, set()))

            impacted_components.append(
                ImpactedComponent(
                    node_id=node_id,
                    name=str(node_attrs.get("name", "")),
                    qualified_name=str(node_attrs.get("qualified_name", "")),
                    node_type=str(node_attrs.get("type", "")),
                    file_path=node_attrs.get("file_path"),
                    start_line=node_attrs.get("start_line"),
                    end_line=node_attrs.get("end_line"),
                    impact_type=impact_type,
                    depth=depth,
                    dependency_path=primary_nodes,
                    paths=paths,
                    confidence_category=comp_confidence,
                    affected_by_targets=reaching_targets,
                )
            )

        impacted_components.sort(
            key=lambda c: (c.depth, c.file_path or "", c.qualified_name, c.node_id)
        )

        # Blast radius, relevant tests, uncertainty/limitations, and risk classification.
        summary = compute_impact_summary(
            graph=graph,
            changed_targets=resolved_targets,
            seed_ids=all_seed_ids,
            impacted_components=impacted_components,
        )
        relevant_tests = identify_relevant_tests(
            graph=graph,
            changed_targets=resolved_targets,
            impacted_components=impacted_components,
        )
        limitations = self._collect_limitations(
            graph=graph,
            seed_ids=all_seed_ids,
            impacted_ids=combined_state.impacted_ids,
            skipped_heuristics=all_skipped_heuristics,
            impacted_components=impacted_components,
        )

        risk = self.risk_analyzer.assess(
            graph=graph,
            summary=summary,
            seed_ids=all_seed_ids,
            impacted_components=impacted_components,
            relevant_tests=relevant_tests,
            is_partial=is_partial,
            uncertainty_count=len(limitations),
        )
        summary.risk_level = risk.level

        return ImpactAnalysisResult(
            schema_version="1.0.0",
            status="partial" if is_partial else "success",
            repository=graph.repository_info,
            changed_targets=resolved_targets,
            summary=summary,
            impacted_components=impacted_components,
            per_target_summaries=per_target_summaries,
            risk_assessment=risk,
            relevant_tests=relevant_tests,
            warnings=all_warnings,
            limitations=limitations,
        )

    def _run_reverse_bfs(
        self,
        graph: DependencyGraph,
        seed_ids: set[str],
        started_at: float,
    ) -> _BFSState:
        """Traverse incoming dependency edges from ``seed_ids`` via BFS."""
        cfg = self.config
        allowed_rels = set(cfg.allowed_relationships)

        dist: dict[str, int] = {seed: 0 for seed in sorted(seed_ids)}
        parents: dict[str, list[tuple[str, dict[str, Any]]]] = defaultdict(list)
        queue: deque[str] = deque(sorted(seed_ids))
        impacted_ids: set[str] = set()
        warnings: list[str] = []
        skipped_heuristics: list[dict[str, Any]] = []
        seen_heuristic_edges: set[tuple[str, str, str]] = set()

        is_partial = False
        depth_warned = False
        node_limit_warned = False
        timeout_warned = False
        max_parent_links = max(4, cfg.max_paths_per_component * 4)

        while queue:
            if (
                cfg.max_duration_seconds is not None
                and (time.monotonic() - started_at) > cfg.max_duration_seconds
            ):
                is_partial = True
                if not timeout_warned:
                    warnings.append(
                        f"Maximum impact analysis duration ({cfg.max_duration_seconds}s) exceeded; "
                        "result is partial."
                    )
                    timeout_warned = True
                break

            curr = queue.popleft()
            curr_depth = dist[curr]

            incoming = sorted(
                graph.nx_graph.in_edges(curr, keys=True, data=True),
                key=lambda item: (str(item[0]), str(item[3].get("relationship", ""))),
            )

            for dep_id, _target, _key, attrs in incoming:
                rel = attrs.get("relationship")
                if rel not in allowed_rels:
                    continue
                if dep_id in seed_ids:
                    continue

                dep_node = graph.nx_graph.nodes[dep_id]
                if not cfg.include_external_components and (
                    not dep_node.get("is_internal", True)
                    or dep_node.get("type") == "repository"
                ):
                    continue

                res_status = attrs.get("resolution_status", "resolved")
                if res_status == "heuristic":
                    if not cfg.include_heuristic:
                        edge_sig = (str(dep_id), str(curr), str(rel))
                        if edge_sig not in seen_heuristic_edges:
                            seen_heuristic_edges.add(edge_sig)
                            skipped_heuristics.append(
                                {
                                    "category": "skipped_heuristic_dependency",
                                    "source_id": dep_id,
                                    "target_id": curr,
                                    "relationship": rel,
                                    "file_path": attrs.get("source_file"),
                                    "line_number": attrs.get("source_line"),
                                    "reason": (
                                        "Heuristic dependency excluded because include_heuristic=False."
                                    ),
                                }
                            )
                        continue
                elif res_status != "resolved":
                    continue

                if curr_depth >= cfg.max_depth:
                    is_partial = True
                    if not depth_warned:
                        warnings.append(
                            f"Maximum traversal depth ({cfg.max_depth}) reached; deeper dependents were truncated."
                        )
                        depth_warned = True
                    continue

                if dep_id not in dist:
                    if len(impacted_ids) >= cfg.max_impacted_nodes:
                        is_partial = True
                        if not node_limit_warned:
                            warnings.append(
                                f"Maximum impacted node limit ({cfg.max_impacted_nodes}) reached; result is partial."
                            )
                            node_limit_warned = True
                        continue

                    dist[dep_id] = curr_depth + 1
                    impacted_ids.add(dep_id)
                    parents[dep_id].append((curr, dict(attrs)))
                    queue.append(dep_id)
                elif dist[dep_id] == curr_depth + 1:
                    if len(parents[dep_id]) < max_parent_links:
                        parents[dep_id].append((curr, dict(attrs)))

        return _BFSState(
            dist=dist,
            parents=parents,
            impacted_ids=impacted_ids,
            is_partial=is_partial,
            warnings=warnings,
            skipped_heuristics=skipped_heuristics,
        )

    def _reconstruct_shortest_paths(
        self,
        *,
        graph: DependencyGraph,
        start_node_id: str,
        seed_ids: set[str],
        parents: dict[str, list[tuple[str, dict[str, Any]]]],
    ) -> list[ImpactPath]:
        """Reconstruct up to ``max_paths_per_component`` shortest paths in dependent->dependency order."""
        limit = self.config.max_paths_per_component
        raw_chains: list[tuple[list[str], list[dict[str, Any]]]] = []

        # Iterative stack to enumerate shortest chains without deep recursion.
        stack: list[tuple[str, list[str], list[dict[str, Any]]]] = [
            (start_node_id, [start_node_id], [])
        ]

        while stack and len(raw_chains) < limit * 4:
            curr, node_chain, edge_chain = stack.pop()
            if curr in seed_ids:
                raw_chains.append((node_chain, edge_chain))
                continue

            next_hops = parents.get(curr, [])
            for next_id, edge_attrs in reversed(next_hops):
                if next_id in node_chain:
                    continue
                stack.append(
                    (next_id, node_chain + [next_id], edge_chain + [edge_attrs])
                )

        built_paths: list[ImpactPath] = []
        for node_chain, edge_chain in raw_chains:
            qnames = [
                str(graph.nx_graph.nodes[nid].get("qualified_name", nid))
                for nid in node_chain
            ]
            rels = [str(e.get("relationship", "")) for e in edge_chain]
            locations = [
                f"{e.get('source_file')}:{e.get('source_line')}"
                if e.get("source_file") and e.get("source_line")
                else str(e.get("source_file") or "")
                for e in edge_chain
            ]
            evidences = [str(e.get("resolution_evidence", "")) for e in edge_chain]
            has_heuristic = any(
                e.get("resolution_status") == "heuristic" for e in edge_chain
            )
            confidence = "heuristic_path" if has_heuristic else "resolved_path"

            built_paths.append(
                ImpactPath(
                    nodes=qnames,
                    node_ids=node_chain,
                    relationships=rels,
                    file_locations=locations,
                    edge_evidence=evidences,
                    confidence_category=confidence,
                )
            )

        built_paths.sort(
            key=lambda p: (
                0 if p.confidence_category == "resolved_path" else 1,
                tuple(p.node_ids),
                tuple(p.relationships),
            )
        )
        return built_paths[:limit]

    @staticmethod
    def _summarize_single_target(
        graph: DependencyGraph,
        target: ImpactTarget,
        state: _BFSState,
    ) -> IndividualTargetSummary:
        direct = sum(1 for nid in state.impacted_ids if state.dist[nid] == 1)
        indirect = sum(1 for nid in state.impacted_ids if state.dist[nid] >= 2)
        affected_files = {
            graph.nx_graph.nodes[nid].get("file_path")
            for nid in state.impacted_ids
            if graph.nx_graph.nodes[nid].get("file_path")
        }
        max_depth = max((state.dist[nid] for nid in state.impacted_ids), default=0)
        return IndividualTargetSummary(
            target_node_id=target.node_id,
            target_qualified_name=target.qualified_name,
            direct_impacts=direct,
            indirect_impacts=indirect,
            total_impacted_components=len(state.impacted_ids),
            affected_files=len(affected_files),
            maximum_depth=max_depth,
        )

    @staticmethod
    def _collect_limitations(
        *,
        graph: DependencyGraph,
        seed_ids: set[str],
        impacted_ids: set[str],
        skipped_heuristics: list[dict[str, Any]],
        impacted_components: list[ImpactedComponent],
    ) -> list[dict[str, Any]]:
        """Report relevant unresolved/dynamic/ambiguous items without fabricating impact."""
        limitations: list[dict[str, Any]] = list(skipped_heuristics)
        relevant_ids = seed_ids | impacted_ids
        seed_names = {
            str(graph.nx_graph.nodes[sid].get("name", ""))
            for sid in seed_ids
            if sid in graph.nx_graph
        }
        seed_names.discard("")

        seen_unresolved: set[tuple[str, str, int, str]] = set()
        for item in graph.unresolved_dependencies:
            is_candidate_hit = any(c in relevant_ids for c in item.candidates)
            is_name_hint = any(
                item.target_expression == name or item.target_expression.endswith(f".{name}")
                for name in seed_names
            )
            is_origin_hit = item.source_id in relevant_ids

            if not (is_candidate_hit or is_name_hint or is_origin_hit):
                continue

            sig = (
                item.source_id,
                item.target_expression,
                item.line_number,
                item.resolution_status,
            )
            if sig in seen_unresolved:
                continue
            seen_unresolved.add(sig)
            limitations.append(
                {
                    "category": f"{item.resolution_status}_{item.dependency_kind}",
                    "source_id": item.source_id,
                    "source_qualified_name": item.source_qualified_name,
                    "target_expression": item.target_expression,
                    "file_path": item.file_path,
                    "line_number": item.line_number,
                    "resolution_status": item.resolution_status,
                    "reason": item.reason,
                    "candidates": list(item.candidates),
                }
            )

        if any(c.confidence_category == "heuristic_path" for c in impacted_components):
            limitations.append(
                {
                    "category": "heuristic_paths_included",
                    "reason": (
                        "Some impacted components are linked through heuristic dependencies "
                        "(for example, base-class method lookup or src-layout fallback)."
                    ),
                }
            )

        limitations.sort(
            key=lambda entry: (
                str(entry.get("category", "")),
                str(entry.get("file_path", "")),
                int(entry.get("line_number") or 0),
                str(entry.get("target_expression", "")),
            )
        )
        return limitations
