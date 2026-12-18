"""Graph-based software architecture analysis (Module 5).

Computes file-level and symbol-level projections from Module 3's
``DependencyGraph``, detects circular dependencies using Tarjan's Strongly
Connected Components (SCC) algorithm, calculates fan-in/fan-out coupling and
NetworkX centrality metrics, and conservatively flags unreferenced components.
"""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import networkx as nx

from core.graph_builder import DependencyGraph
from core.models import (
    CircularDependencyFinding,
    CouplingMetric,
    QualityConfig,
)
from core.risk_analyzer import is_test_file_path

_ENTRY_POINT_NAMES: frozenset[str] = frozenset(
    {"main", "cli", "app", "run", "build_cli", "entrypoint"}
)


@dataclass(slots=True)
class UnreferencedCandidate:
    """Internal class, function, or method with zero resolved incoming edges."""

    node_id: str
    name: str
    qualified_name: str
    node_type: str
    file_path: str
    start_line: int | None
    end_line: int | None
    reason: str


@dataclass(slots=True)
class ArchitectureAnalysisResult:
    """Aggregated structural graph metrics produced by ``ArchitectureAnalyzer``."""

    coupling_metrics: list[CouplingMetric] = field(default_factory=list)
    circular_dependencies: list[CircularDependencyFinding] = field(default_factory=list)
    unreferenced_components: list[UnreferencedCandidate] = field(default_factory=list)
    symbol_fan_in: dict[str, int] = field(default_factory=dict)
    symbol_fan_out: dict[str, int] = field(default_factory=dict)
    symbol_pagerank: dict[str, float] = field(default_factory=dict)
    self_recursive_node_ids: set[str] = field(default_factory=set)
    dependency_density: float = 0.0
    heuristic_edges_excluded: int = 0
    warnings: list[str] = field(default_factory=list)


def _compute_pagerank(
    graph: nx.DiGraph,
    *,
    alpha: float = 0.85,
    max_iter: int = 100,
    tol: float = 1e-6,
) -> dict[str, float]:
    """Compute PageRank without requiring optional NumPy/SciPy dependencies."""
    n = graph.number_of_nodes()
    if n == 0:
        return {}
    if graph.number_of_edges() == 0:
        uniform = 1.0 / n
        return {node: uniform for node in graph.nodes()}

    try:
        return {k: float(v) for k, v in nx.pagerank(graph, alpha=alpha).items()}
    except (ImportError, ModuleNotFoundError, nx.PowerIterationFailedConvergence):
        pass

    nodes = list(graph.nodes())
    rank = {node: 1.0 / n for node in nodes}
    out_deg = {node: graph.out_degree(node) for node in nodes}
    dangling_nodes = [node for node in nodes if out_deg[node] == 0]
    base = (1.0 - alpha) / n

    for _ in range(max_iter):
        dangling_sum = alpha * sum(rank[node] for node in dangling_nodes) / n
        next_rank = {node: base + dangling_sum for node in nodes}

        for src in nodes:
            deg = out_deg[src]
            if deg > 0:
                share = alpha * rank[src] / deg
                for dst in graph.successors(src):
                    next_rank[dst] += share

        err = sum(abs(next_rank[node] - rank[node]) for node in nodes)
        rank = next_rank
        if err < n * tol:
            break

    return rank


def _find_shortest_cycle_in_scc(
    subgraph: nx.DiGraph,
    start_node: str,
) -> list[str]:
    """Return a shortest directed cycle ``[start_node, ..., start_node]`` via BFS."""
    queue: deque[list[str]] = deque([[start_node]])
    visited_intermediates: set[str] = set()

    while queue:
        path = queue.popleft()
        curr = path[-1]
        for nxt in sorted(subgraph.successors(curr)):
            if nxt == start_node and len(path) >= 2:
                return path + [start_node]
            if nxt not in visited_intermediates and nxt != start_node:
                visited_intermediates.add(nxt)
                queue.append(path + [nxt])
    return [start_node]


class ArchitectureAnalyzer:
    """Analyzes dependency graph structure, cycles, coupling, and centrality."""

    def __init__(self, config: QualityConfig | None = None) -> None:
        self.config = config or QualityConfig()

    def analyze(
        self,
        graph: DependencyGraph,
        *,
        exported_symbols_by_file: dict[str, set[str]] | None = None,
        decorated_symbols_by_file: dict[str, set[str]] | None = None,
    ) -> ArchitectureAnalysisResult:
        """Compute architectural metrics directly from ``DependencyGraph``."""
        result = ArchitectureAnalysisResult()
        exported_map = exported_symbols_by_file or {}
        decorated_map = decorated_symbols_by_file or {}

        file_graph, sym_graph, ext_by_file, self_rec, excluded_heuristics = (
            self._build_projections(graph)
        )
        result.self_recursive_node_ids = self_rec
        result.heuristic_edges_excluded = excluded_heuristics

        # 1. File-level coupling & centrality
        result.coupling_metrics = self._compute_coupling_and_centrality(
            graph, file_graph, ext_by_file, result.warnings
        )
        result.dependency_density = (
            round(float(nx.density(file_graph)), 4)
            if file_graph.number_of_nodes() > 1
            else 0.0
        )

        # 2. Symbol-level fan-in / fan-out / PageRank
        for node_id in sym_graph.nodes():
            result.symbol_fan_in[node_id] = int(sym_graph.in_degree(node_id))
            result.symbol_fan_out[node_id] = int(sym_graph.out_degree(node_id))

        if sym_graph.number_of_nodes() > 0:
            pr = _compute_pagerank(sym_graph)
            result.symbol_pagerank = {k: round(v, 6) for k, v in pr.items()}

        # 3. Circular dependency detection (SCC on file graph, then non-file symbol cycles)
        result.circular_dependencies = self._detect_circular_dependencies(
            graph, file_graph, sym_graph, result.warnings
        )

        # 4. Conservative unreferenced internal components
        if self.config.detect_unreferenced_components:
            result.unreferenced_components = self._detect_unreferenced_components(
                graph=graph,
                sym_graph=sym_graph,
                exported_map=exported_map,
                decorated_map=decorated_map,
            )

        return result

    def _build_projections(
        self,
        graph: DependencyGraph,
    ) -> tuple[nx.DiGraph, nx.DiGraph, dict[str, set[str]], set[str], int]:
        file_graph = nx.DiGraph()
        sym_graph = nx.DiGraph()
        ext_by_file: dict[str, set[str]] = defaultdict(set)
        self_recursive_ids: set[str] = set()
        heuristic_excluded = 0

        for node_id, attrs in graph.nx_graph.nodes(data=True):
            if not attrs.get("is_internal", True) or attrs.get("type") == "repository":
                continue
            if attrs.get("type") == "file":
                file_graph.add_node(node_id, **attrs)
            sym_graph.add_node(node_id, **attrs)

        for src_id, tgt_id, _key, attrs in graph.nx_graph.edges(keys=True, data=True):
            rel = attrs.get("relationship")
            if rel == "CONTAINS":
                continue

            res_status = attrs.get("resolution_status", "resolved")
            src_node = graph.nx_graph.nodes[src_id]
            tgt_node = graph.nx_graph.nodes[tgt_id]

            if not src_node.get("is_internal", True) or src_node.get("type") == "repository":
                continue

            # Track unique external dependencies per file
            if not tgt_node.get("is_internal", True):
                src_file = src_node.get("file_path")
                if src_file:
                    ext_by_file[src_file].add(tgt_id)
                continue

            if res_status == "heuristic" and not self.config.include_heuristic_edges:
                heuristic_excluded += 1
                continue

            if src_id == tgt_id:
                if rel == "CALLS":
                    self_recursive_ids.add(src_id)
                continue

            is_heur = res_status == "heuristic"
            evidence = str(attrs.get("resolution_evidence", ""))

            # Symbol-level edge
            if sym_graph.has_edge(src_id, tgt_id):
                edge_data = sym_graph[src_id][tgt_id]
                if rel not in edge_data["relationships"]:
                    edge_data["relationships"].append(rel)
                if evidence and evidence not in edge_data["evidence"]:
                    edge_data["evidence"].append(evidence)
                edge_data["has_heuristic"] = edge_data["has_heuristic"] or is_heur
            else:
                sym_graph.add_edge(
                    src_id,
                    tgt_id,
                    relationships=[rel],
                    evidence=[evidence] if evidence else [],
                    has_heuristic=is_heur,
                )

            # File-level projection edge (exclude intra-file edges)
            src_file = src_node.get("file_path")
            tgt_file = tgt_node.get("file_path")
            if src_file and tgt_file and src_file != tgt_file:
                src_file_id = f"file:{src_file}"
                tgt_file_id = f"file:{tgt_file}"
                if src_file_id in file_graph and tgt_file_id in file_graph:
                    if file_graph.has_edge(src_file_id, tgt_file_id):
                        fdata = file_graph[src_file_id][tgt_file_id]
                        if rel not in fdata["relationships"]:
                            fdata["relationships"].append(rel)
                        if evidence and evidence not in fdata["evidence"]:
                            fdata["evidence"].append(evidence)
                        fdata["has_heuristic"] = fdata["has_heuristic"] or is_heur
                    else:
                        file_graph.add_edge(
                            src_file_id,
                            tgt_file_id,
                            relationships=[rel],
                            evidence=[evidence] if evidence else [],
                            has_heuristic=is_heur,
                        )

        return file_graph, sym_graph, ext_by_file, self_recursive_ids, heuristic_excluded

    def _compute_coupling_and_centrality(
        self,
        graph: DependencyGraph,
        file_graph: nx.DiGraph,
        ext_by_file: dict[str, set[str]],
        warnings: list[str],
    ) -> list[CouplingMetric]:
        n = file_graph.number_of_nodes()
        if n == 0:
            return []

        in_cent = (
            nx.in_degree_centrality(file_graph)
            if n > 1
            else {nid: 0.0 for nid in file_graph.nodes()}
        )
        out_cent = (
            nx.out_degree_centrality(file_graph)
            if n > 1
            else {nid: 0.0 for nid in file_graph.nodes()}
        )

        pagerank = _compute_pagerank(file_graph)

        betweenness: dict[str, float] | None
        if n > self.config.betweenness_max_nodes:
            betweenness = None
            warnings.append(
                f"Skipped betweenness centrality because file node count ({n}) exceeds "
                f"configured limit ({self.config.betweenness_max_nodes})."
            )
        elif n > 2 and file_graph.number_of_edges() > 0:
            betweenness = nx.betweenness_centrality(file_graph, normalized=True)
        else:
            betweenness = {nid: 0.0 for nid in file_graph.nodes()}

        metrics: list[CouplingMetric] = []
        for file_id in sorted(file_graph.nodes()):
            attrs = file_graph.nodes[file_id]
            file_path = str(attrs.get("file_path") or attrs.get("name") or file_id)
            module_name = str(attrs.get("qualified_name") or "")
            fan_in = int(file_graph.in_degree(file_id))
            fan_out = int(file_graph.out_degree(file_id))
            ext_out = len(ext_by_file.get(file_path, set()))

            metrics.append(
                CouplingMetric(
                    node_id=file_id,
                    file_path=file_path,
                    module_name=module_name,
                    internal_fan_in=fan_in,
                    internal_fan_out=fan_out,
                    external_fan_out=ext_out,
                    total_outgoing_dependencies=fan_out + ext_out,
                    in_degree_centrality=round(float(in_cent.get(file_id, 0.0)), 4),
                    out_degree_centrality=round(float(out_cent.get(file_id, 0.0)), 4),
                    pagerank=round(float(pagerank.get(file_id, 0.0)), 4),
                    betweenness_centrality=(
                        round(float(betweenness.get(file_id, 0.0)), 4)
                        if betweenness is not None
                        else None
                    ),
                )
            )

        metrics.sort(
            key=lambda m: (
                -m.internal_fan_out,
                -m.internal_fan_in,
                m.file_path,
            )
        )
        return metrics

    def _detect_circular_dependencies(
        self,
        graph: DependencyGraph,
        file_graph: nx.DiGraph,
        sym_graph: nx.DiGraph,
        warnings: list[str],
    ) -> list[CircularDependencyFinding]:
        findings: list[CircularDependencyFinding] = []
        cycle_idx = 1
        max_cycles = self.config.max_scc_cycles

        # 1. File/module-level strongly connected components (len >= 2)
        file_sccs = [
            sorted(scc)
            for scc in nx.strongly_connected_components(file_graph)
            if len(scc) >= 2
        ]
        file_sccs.sort()
        files_in_file_cycles: set[str] = set()

        for scc_ids in file_sccs:
            if len(findings) >= max_cycles:
                warnings.append(
                    f"Cycle enumeration stopped at configured limit of {max_cycles} cycles."
                )
                break

            sub = file_graph.subgraph(scc_ids)
            cycle_ids = _find_shortest_cycle_in_scc(sub, scc_ids[0])
            rels: list[str] = []
            evidence: list[str] = []
            has_heuristic = False
            for u, v in zip(cycle_ids, cycle_ids[1:]):
                edata = sub[u][v]
                rels.extend(edata.get("relationships", []))
                evidence.extend(edata.get("evidence", [])[:2])
                if edata.get("has_heuristic"):
                    has_heuristic = True

            unique_rels = sorted(set(rels))
            cycle_type = (
                "module_import_cycle"
                if "IMPORTS" in unique_rels
                else "cross_component_cycle"
            )
            component_names = [
                str(file_graph.nodes[nid].get("file_path") or nid)
                for nid in scc_ids
            ]
            cycle_names = [
                str(file_graph.nodes[nid].get("file_path") or nid)
                for nid in cycle_ids
            ]
            files_in_file_cycles.update(component_names)

            severity = "high" if cycle_type == "module_import_cycle" else "medium"
            findings.append(
                CircularDependencyFinding(
                    cycle_id=f"cycle-{cycle_idx}",
                    cycle_type=cycle_type,
                    components=component_names,
                    component_ids=scc_ids,
                    cycle_path=cycle_names,
                    relationships=unique_rels,
                    evidence=evidence[:6],
                    confidence_category="heuristic" if has_heuristic else "resolved",
                    severity=severity,
                    recommendation=(
                        "Break the circular dependency by extracting shared abstractions or "
                        "models into a lower-level module, or moving runtime imports inside functions "
                        "only if decoupling is not feasible."
                    ),
                )
            )
            cycle_idx += 1

        # 2. Symbol-level cycles not already represented as file-level cycles
        # (e.g., mutual recursion between functions in the same module).
        sym_sccs = [
            sorted(scc)
            for scc in nx.strongly_connected_components(sym_graph)
            if len(scc) >= 2
        ]
        sym_sccs.sort()
        for scc_ids in sym_sccs:
            if len(findings) >= max_cycles:
                warnings.append(
                    f"Cycle enumeration stopped at configured limit of {max_cycles} cycles."
                )
                break

            scc_files = {
                str(sym_graph.nodes[nid].get("file_path") or "")
                for nid in scc_ids
            }
            if len(scc_files) > 1 and scc_files.issubset(files_in_file_cycles):
                continue

            # Skip trivial file+symbol cycle inside the same file where file calls its own func
            if len(scc_files) == 1 and any(
                sym_graph.nodes[nid].get("type") == "file" for nid in scc_ids
            ):
                continue

            sub = sym_graph.subgraph(scc_ids)
            cycle_ids = _find_shortest_cycle_in_scc(sub, scc_ids[0])
            rels = []
            evidence = []
            has_heuristic = False
            for u, v in zip(cycle_ids, cycle_ids[1:]):
                edata = sub[u][v]
                rels.extend(edata.get("relationships", []))
                evidence.extend(edata.get("evidence", [])[:2])
                if edata.get("has_heuristic"):
                    has_heuristic = True

            component_names = [
                str(sym_graph.nodes[nid].get("qualified_name") or nid)
                for nid in scc_ids
            ]
            cycle_names = [
                str(sym_graph.nodes[nid].get("qualified_name") or nid)
                for nid in cycle_ids
            ]
            findings.append(
                CircularDependencyFinding(
                    cycle_id=f"cycle-{cycle_idx}",
                    cycle_type="cross_component_cycle",
                    components=component_names,
                    component_ids=scc_ids,
                    cycle_path=cycle_names,
                    relationships=sorted(set(rels)),
                    evidence=evidence[:6],
                    confidence_category="heuristic" if has_heuristic else "resolved",
                    severity="medium",
                    recommendation=(
                        "Review mutually dependent symbols; consider decoupling shared state "
                        "or clarifying call hierarchy if mutual recursion is unintended."
                    ),
                )
            )
            cycle_idx += 1

        return findings

    def _detect_unreferenced_components(
        self,
        *,
        graph: DependencyGraph,
        sym_graph: nx.DiGraph,
        exported_map: dict[str, set[str]],
        decorated_map: dict[str, set[str]],
    ) -> list[UnreferencedCandidate]:
        """Conservatively identify internal symbols with zero incoming dependency edges."""
        # Collect names referenced in unresolved/dynamic calls so we avoid false positives.
        unresolved_names: set[str] = set()
        for item in graph.unresolved_dependencies:
            expr = item.target_expression.strip()
            if expr:
                unresolved_names.add(expr.rsplit(".", 1)[-1])

        # Collect methods defined on resolved base classes to exempt polymorphic overrides.
        base_method_names_by_class: dict[str, set[str]] = defaultdict(set)
        for src_id, tgt_id, _key, attrs in graph.nx_graph.edges(keys=True, data=True):
            if attrs.get("relationship") == "INHERITS":
                for _, child_id, _ck, cattrs in graph.nx_graph.out_edges(
                    tgt_id, keys=True, data=True
                ):
                    if cattrs.get("relationship") == "CONTAINS":
                        cnode = graph.nx_graph.nodes[child_id]
                        if cnode.get("type") == "method":
                            base_method_names_by_class[src_id].add(str(cnode.get("name", "")))

        candidates: list[UnreferencedCandidate] = []
        for node_id in sorted(sym_graph.nodes()):
            attrs = sym_graph.nodes[node_id]
            node_type = str(attrs.get("type", ""))
            if node_type not in ("class", "function", "method"):
                continue

            if sym_graph.in_degree(node_id) > 0:
                continue

            name = str(attrs.get("name", ""))
            qname = str(attrs.get("qualified_name", ""))
            file_path = str(attrs.get("file_path") or "")

            if is_test_file_path(file_path) or name.startswith("test_"):
                continue
            if file_path == "__init__.py" or file_path.endswith("/__init__.py"):
                continue
            if Path(file_path).name in ("main.py", "__main__.py"):
                continue
            if name in _ENTRY_POINT_NAMES:
                continue
            if name.startswith("__") and name.endswith("__"):
                continue
            if name.startswith("visit_") or name.startswith("leave_"):
                continue
            if attrs.get("decorators") or qname in decorated_map.get(file_path, set()):
                continue
            if name in exported_map.get(file_path, set()):
                continue
            if name in unresolved_names:
                continue

            # Skip method overrides of inherited base methods.
            if node_type == "method":
                parent_class_id = None
                for src_id, _t, _k, eattrs in graph.nx_graph.in_edges(
                    node_id, keys=True, data=True
                ):
                    if eattrs.get("relationship") == "CONTAINS":
                        if graph.nx_graph.nodes[src_id].get("type") == "class":
                            parent_class_id = src_id
                            break
                if parent_class_id and name in base_method_names_by_class.get(
                    parent_class_id, set()
                ):
                    continue

            candidates.append(
                UnreferencedCandidate(
                    node_id=node_id,
                    name=name,
                    qualified_name=qname,
                    node_type=node_type,
                    file_path=file_path,
                    start_line=attrs.get("start_line"),
                    end_line=attrs.get("end_line"),
                    reason=(
                        f"Component '{qname}' has no resolved incoming imports, calls, or "
                        "inheritance edges inside the repository. It may still be invoked "
                        "dynamically, via reflection, or by external consumers."
                    ),
                )
            )

        candidates.sort(key=lambda c: (c.file_path, c.start_line or 0, c.qualified_name))
        return candidates
