"""NetworkX-based dependency graph builder, query interface, and serializer (Module 3).

Why ``networkx.MultiDiGraph``?
    Multiple distinct relationships can exist between the same pair of Python
    components (for example, File A ``IMPORTS`` File B and also ``CALLS`` a
    function or Class A ``INHERITS`` Class B while calling ``Class B.__init__``).
    A standard ``DiGraph`` permits only one edge per ``(source, target)`` pair,
    whereas ``MultiDiGraph`` preserves each relationship type cleanly.

Edge Direction Convention:
    All dependency edges follow ``dependent -> dependency``:
        - File A imports File B: ``file:A --IMPORTS--> file:B``
        - Function A calls Function B: ``func:A --CALLS--> func:B``
        - Class A inherits Class B: ``class:A --INHERITS--> class:B``
    Structural containment uses ``CONTAINS`` (``parent --CONTAINS--> child``)
    and is strictly excluded from dependency queries and file projections unless
    explicitly requested.
"""

from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
from typing import Any, Iterable

import networkx as nx

from core.models import (
    BatchParseResult,
    ClassInfo,
    FileDependencyEdge,
    FunctionCallInfo,
    FunctionInfo,
    GraphStatistics,
    ImportInfo,
    ParameterInfo,
    ParseErrorInfo,
    ParsedFileResult,
    RepositoryAnalysisResult,
    RepositoryInfo,
    UnresolvedDependency,
    VariableInfo,
)
from core.symbol_resolver import (
    ResolvedDependency,
    SymbolDefinition,
    SymbolResolver,
    SymbolTable,
)

GRAPH_SCHEMA_VERSION = "1.0.0"
SUPPORTED_GRAPH_SCHEMA_VERSIONS: frozenset[str] = frozenset({"1.0.0"})
VALID_NODE_TYPES: frozenset[str] = frozenset(
    {
        "repository",
        "file",
        "class",
        "function",
        "method",
        "nested_function",
        "external_module",
        "external_symbol",
    }
)
VALID_RELATIONSHIPS: frozenset[str] = frozenset(
    {"CONTAINS", "IMPORTS", "CALLS", "INHERITS"}
)
VALID_EDGE_RESOLUTION_STATUSES: frozenset[str] = frozenset(
    {"resolved", "heuristic", "external"}
)
DEFAULT_MAX_GRAPH_NODES = 50_000
DEFAULT_MAX_GRAPH_EDGES = 200_000
DEFAULT_MAX_JSON_INPUT_BYTES = 50 * 1024 * 1024  # 50 MiB
DEFAULT_MAX_CANDIDATES = 25
_MAX_EVIDENCE_DETAILS = 20


class GraphBuilderError(Exception):
    """Base exception for Module 3 dependency graph errors."""


class GraphLimitError(GraphBuilderError):
    """Raised when configured graph node, edge, or input size limits are exceeded."""


class GraphInputValidationError(GraphBuilderError, ValueError):
    """Raised when serialized analysis JSON fails schema validation."""


def _node_sort_key(node: dict[str, Any]) -> tuple[str, str]:
    return (str(node.get("type", "")), str(node.get("id", "")))


def _edge_sort_key(edge: dict[str, Any]) -> tuple[str, str, str]:
    return (
        str(edge.get("source", "")),
        str(edge.get("target", "")),
        str(edge.get("relationship", "")),
    )


class DependencyGraph:
    """Queryable, deterministic wrapper around a ``networkx.MultiDiGraph``."""

    def __init__(
        self,
        nx_graph: nx.MultiDiGraph,
        unresolved_dependencies: list[UnresolvedDependency],
        analyzed_files_count: int,
        repository_info: RepositoryInfo | None = None,
    ) -> None:
        self.nx_graph = nx_graph
        self.unresolved_dependencies = list(unresolved_dependencies)
        self.analyzed_files_count = analyzed_files_count
        self.repository_info = repository_info

    def get_node(self, node_id: str) -> dict[str, Any] | None:
        """Retrieve a single node attribute dictionary by its unique ``node_id``."""
        if node_id not in self.nx_graph:
            return None
        return dict(self.nx_graph.nodes[node_id])

    def find_nodes(
        self,
        *,
        name: str | None = None,
        qualified_name: str | None = None,
        node_type: str | None = None,
    ) -> list[dict[str, Any]]:
        """Find nodes matching any combination of name, qualified name, and type."""
        matches: list[dict[str, Any]] = []
        for _, attrs in self.nx_graph.nodes(data=True):
            if name is not None and attrs.get("name") != name:
                continue
            if qualified_name is not None and attrs.get("qualified_name") != qualified_name:
                continue
            if node_type is not None and attrs.get("type") != node_type:
                continue
            matches.append(dict(attrs))
        matches.sort(key=_node_sort_key)
        return matches

    def list_nodes_by_type(self, node_type: str) -> list[dict[str, Any]]:
        """Return all nodes of a given component type sorted deterministically."""
        return self.find_nodes(node_type=node_type)

    def get_outgoing_dependencies(
        self,
        node_id: str,
        *,
        relationships: Iterable[str] | None = None,
        include_containment: bool = False,
    ) -> list[dict[str, Any]]:
        """Return outgoing edges (dependencies) for ``node_id``."""
        if node_id not in self.nx_graph:
            return []
        allowed = set(relationships) if relationships is not None else None
        results: list[dict[str, Any]] = []

        for source, target, _key, attrs in self.nx_graph.out_edges(
            node_id, keys=True, data=True
        ):
            rel = attrs.get("relationship")
            if not include_containment and rel == "CONTAINS":
                continue
            if allowed is not None and rel not in allowed:
                continue
            edge_copy = dict(attrs)
            edge_copy.setdefault("source", source)
            edge_copy.setdefault("target", target)
            results.append(edge_copy)

        results.sort(key=_edge_sort_key)
        return results

    def get_incoming_dependents(
        self,
        node_id: str,
        *,
        relationships: Iterable[str] | None = None,
        include_containment: bool = False,
    ) -> list[dict[str, Any]]:
        """Return incoming edges (components that depend on ``node_id``)."""
        if node_id not in self.nx_graph:
            return []
        allowed = set(relationships) if relationships is not None else None
        results: list[dict[str, Any]] = []

        for source, target, _key, attrs in self.nx_graph.in_edges(
            node_id, keys=True, data=True
        ):
            rel = attrs.get("relationship")
            if not include_containment and rel == "CONTAINS":
                continue
            if allowed is not None and rel not in allowed:
                continue
            edge_copy = dict(attrs)
            edge_copy.setdefault("source", source)
            edge_copy.setdefault("target", target)
            results.append(edge_copy)

        results.sort(key=_edge_sort_key)
        return results

    def get_containing_file(self, node_id: str) -> dict[str, Any] | None:
        """Return the containing ``file`` node for ``node_id``, if internal."""
        node = self.get_node(node_id)
        if node is None:
            return None
        if node.get("type") == "file":
            return node
        file_path = node.get("file_path")
        if not file_path:
            return None
        return self.get_node(f"file:{file_path}")

    def filter_edges(
        self,
        *,
        relationship: str | None = None,
        resolution_status: str | None = None,
    ) -> list[dict[str, Any]]:
        """Return all graph edges matching optional relationship and status filters."""
        results: list[dict[str, Any]] = []
        for source, target, _key, attrs in self.nx_graph.edges(keys=True, data=True):
            if relationship is not None and attrs.get("relationship") != relationship:
                continue
            if (
                resolution_status is not None
                and attrs.get("resolution_status") != resolution_status
            ):
                continue
            edge_copy = dict(attrs)
            edge_copy.setdefault("source", source)
            edge_copy.setdefault("target", target)
            results.append(edge_copy)

        results.sort(key=_edge_sort_key)
        return results

    def get_unresolved_dependencies(self) -> list[dict[str, Any]]:
        """Return sorted list of unresolved, ambiguous, and dynamic dependencies."""
        records = [item.to_dict() for item in self.unresolved_dependencies]
        records.sort(
            key=lambda r: (
                r["file_path"],
                r["line_number"],
                r["dependency_kind"],
                r["target_expression"],
            )
        )
        return records

    def project_file_dependencies(self) -> dict[str, Any]:
        """Project internal cross-file dependencies into a file-level graph."""
        file_nodes = self.list_nodes_by_type("file")
        aggregated: dict[tuple[str, str], FileDependencyEdge] = {}

        for source_id, target_id, _key, attrs in self.nx_graph.edges(
            keys=True, data=True
        ):
            rel = attrs.get("relationship")
            if rel == "CONTAINS":
                continue

            source_node = self.nx_graph.nodes[source_id]
            target_node = self.nx_graph.nodes[target_id]
            if not source_node.get("is_internal") or not target_node.get("is_internal"):
                continue

            source_file = source_node.get("file_path")
            target_file = target_node.get("file_path")
            if not source_file or not target_file or source_file == target_file:
                continue

            pair = (source_file, target_file)
            if pair not in aggregated:
                aggregated[pair] = FileDependencyEdge(
                    source_file=source_file,
                    target_file=target_file,
                )
            proj = aggregated[pair]
            occ = int(attrs.get("occurrence_count", 1))
            proj.total_relationships += occ

            if rel == "IMPORTS":
                proj.direct_import_count += occ
                kind_label = "direct_import"
            elif rel == "CALLS":
                proj.inferred_call_count += occ
                kind_label = "inferred_call"
            elif rel == "INHERITS":
                proj.inferred_inheritance_count += occ
                kind_label = "inferred_inheritance"
            else:
                kind_label = str(rel).lower()

            if kind_label not in proj.dependency_kinds:
                proj.dependency_kinds.append(kind_label)

            evidence_text = attrs.get("resolution_evidence")
            if evidence_text and len(proj.evidence) < _MAX_EVIDENCE_DETAILS:
                if evidence_text not in proj.evidence:
                    proj.evidence.append(str(evidence_text))

        projected_edges = []
        for pair in sorted(aggregated.keys()):
            edge = aggregated[pair]
            edge.dependency_kinds.sort()
            projected_edges.append(edge.to_dict())

        return {
            "nodes": file_nodes,
            "edges": projected_edges,
        }

    def get_statistics(self) -> GraphStatistics:
        """Calculate summary statistics directly from the NetworkX graph."""
        nodes_by_type: Counter[str] = Counter()
        internal_nodes = 0
        external_nodes = 0

        for _, attrs in self.nx_graph.nodes(data=True):
            node_type = str(attrs.get("type", "unknown"))
            nodes_by_type[node_type] += 1
            if attrs.get("is_internal", True):
                internal_nodes += 1
            else:
                external_nodes += 1

        edges_by_rel: Counter[str] = Counter()
        resolved_deps = 0
        heuristic_deps = 0
        external_deps = 0

        for _, _, _, attrs in self.nx_graph.edges(keys=True, data=True):
            rel = str(attrs.get("relationship", "UNKNOWN"))
            edges_by_rel[rel] += 1
            if rel == "CONTAINS":
                continue
            status = attrs.get("resolution_status")
            if status == "resolved":
                resolved_deps += 1
            elif status == "heuristic":
                heuristic_deps += 1
            elif status == "external":
                external_deps += 1

        unresolved_count = 0
        ambiguous_count = 0
        dynamic_count = 0
        for item in self.unresolved_dependencies:
            if item.resolution_status == "ambiguous":
                ambiguous_count += 1
            elif item.resolution_status == "dynamic":
                dynamic_count += 1
            else:
                unresolved_count += 1

        return GraphStatistics(
            total_nodes=self.nx_graph.number_of_nodes(),
            total_edges=self.nx_graph.number_of_edges(),
            nodes_by_type=dict(sorted(nodes_by_type.items())),
            edges_by_relationship=dict(sorted(edges_by_rel.items())),
            internal_nodes=internal_nodes,
            external_nodes=external_nodes,
            resolved_dependencies=resolved_deps,
            heuristic_dependencies=heuristic_deps,
            external_dependencies=external_deps,
            unresolved_dependencies=unresolved_count,
            ambiguous_dependencies=ambiguous_count,
            dynamic_dependencies=dynamic_count,
            analyzed_files=self.analyzed_files_count,
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialize the graph deterministically into a JSON-compatible dictionary."""
        nodes = [dict(attrs) for _, attrs in self.nx_graph.nodes(data=True)]
        nodes.sort(key=_node_sort_key)

        edges: list[dict[str, Any]] = []
        for source, target, _key, attrs in self.nx_graph.edges(keys=True, data=True):
            edge_dict = dict(attrs)
            edge_dict["source"] = source
            edge_dict["target"] = target
            edges.append(edge_dict)
        edges.sort(key=_edge_sort_key)

        stats = self.get_statistics()
        return {
            "schema_version": GRAPH_SCHEMA_VERSION,
            "graph_type": "directed_multigraph",
            "edge_direction": "dependent_to_dependency",
            "repository": self.repository_info.to_dict() if self.repository_info else None,
            "summary": stats.to_dict(),
            "nodes": nodes,
            "edges": edges,
            "file_dependencies": self.project_file_dependencies(),
            "unresolved_dependencies": self.get_unresolved_dependencies(),
        }

    def to_json(self, indent: int = 2) -> str:
        """Serialize the dependency graph into a deterministic formatted JSON string."""
        return json.dumps(self.to_dict(), indent=indent)


class DependencyGraphBuilder:
    """Constructs a ``DependencyGraph`` from Module 2 AST parsing output."""

    def __init__(
        self,
        max_nodes: int = DEFAULT_MAX_GRAPH_NODES,
        max_edges: int = DEFAULT_MAX_GRAPH_EDGES,
        max_candidates: int = DEFAULT_MAX_CANDIDATES,
        include_external_nodes: bool = True,
    ) -> None:
        if max_nodes <= 0:
            raise ValueError("max_nodes must be a positive integer.")
        if max_edges <= 0:
            raise ValueError("max_edges must be a positive integer.")
        if max_candidates <= 0:
            raise ValueError("max_candidates must be a positive integer.")

        self.max_nodes = max_nodes
        self.max_edges = max_edges
        self.max_candidates = max_candidates
        self.include_external_nodes = include_external_nodes

    def _add_node_safe(
        self,
        graph: nx.MultiDiGraph,
        node_id: str,
        **attrs: Any,
    ) -> None:
        if node_id in graph:
            return
        if graph.number_of_nodes() >= self.max_nodes:
            raise GraphLimitError(
                f"Graph node count reached configured limit of {self.max_nodes}."
            )
        graph.add_node(node_id, id=node_id, **attrs)

    def _add_edge_safe(
        self,
        graph: nx.MultiDiGraph,
        *,
        source_id: str,
        target_id: str,
        relationship: str,
        source_file: str | None,
        source_line: int | None,
        resolution_status: str,
        resolution_evidence: str,
        confidence_category: str,
    ) -> None:
        if graph.has_edge(source_id, target_id, key=relationship):
            existing = graph[source_id][target_id][relationship]
            existing["occurrence_count"] = int(existing.get("occurrence_count", 1)) + 1
            if source_line is not None and source_line not in existing["line_numbers"]:
                existing["line_numbers"].append(source_line)
                existing["line_numbers"].sort()
            if (
                resolution_evidence
                and resolution_evidence not in existing["evidence_details"]
                and len(existing["evidence_details"]) < _MAX_EVIDENCE_DETAILS
            ):
                existing["evidence_details"].append(resolution_evidence)
            return

        if int(graph.graph.get("_edge_count", 0)) >= self.max_edges:
            raise GraphLimitError(
                f"Graph edge count reached configured limit of {self.max_edges}."
            )

        line_numbers = [source_line] if source_line is not None else []
        evidence_details = [resolution_evidence] if resolution_evidence else []
        graph.add_edge(
            source_id,
            target_id,
            key=relationship,
            source=source_id,
            target=target_id,
            relationship=relationship,
            source_file=source_file,
            source_line=source_line,
            line_numbers=line_numbers,
            occurrence_count=1,
            resolution_status=resolution_status,
            resolution_evidence=resolution_evidence,
            evidence_details=evidence_details,
            confidence_category=confidence_category,
        )
        graph.graph["_edge_count"] = int(graph.graph.get("_edge_count", 0)) + 1

    def build_from_analysis(
        self,
        analysis: RepositoryAnalysisResult,
    ) -> DependencyGraph:
        """Build a dependency graph from a combined Module 1 + Module 2 result."""
        return self.build(
            batch=analysis.ast_analysis,
            repository_info=analysis.repository,
        )

    def build(
        self,
        batch: BatchParseResult,
        repository_info: RepositoryInfo | None = None,
    ) -> DependencyGraph:
        """Build a dependency graph from Module 2 ``BatchParseResult``."""
        graph = nx.MultiDiGraph()
        symbol_table = SymbolTable(batch, max_candidates=self.max_candidates)
        resolver = SymbolResolver(symbol_table)

        # 1. Repository root node
        if repository_info is not None:
            repo_id = (
                f"repo:{repository_info.owner}/{repository_info.name}"
                if repository_info.owner
                else f"repo:{repository_info.name}"
            )
            self._add_node_safe(
                graph,
                repo_id,
                name=repository_info.name,
                qualified_name=repository_info.name,
                type="repository",
                file_path=None,
                start_line=None,
                end_line=None,
                parent_scope=None,
                is_internal=True,
                owner=repository_info.owner,
                url=repository_info.url,
                commit_sha=repository_info.commit_sha,
                branch=repository_info.branch,
            )
        else:
            repo_id = "repo:workspace"
            self._add_node_safe(
                graph,
                repo_id,
                name="workspace",
                qualified_name="workspace",
                type="repository",
                file_path=None,
                start_line=None,
                end_line=None,
                parent_scope=None,
                is_internal=True,
            )

        # 2. File / module nodes + CONTAINS from repository
        for parsed_file in batch.files:
            file_id = symbol_table.file_node_ids[parsed_file.file_path]
            file_name = Path(parsed_file.file_path).name or parsed_file.file_path
            self._add_node_safe(
                graph,
                file_id,
                name=file_name,
                qualified_name=parsed_file.module_name,
                type="file",
                file_path=parsed_file.file_path,
                start_line=1,
                end_line=None,
                parent_scope=repo_id,
                is_internal=True,
                module_name=parsed_file.module_name,
                parse_status=parsed_file.status,
            )
            self._add_edge_safe(
                graph,
                source_id=repo_id,
                target_id=file_id,
                relationship="CONTAINS",
                source_file=parsed_file.file_path,
                source_line=None,
                resolution_status="resolved",
                resolution_evidence=f"Repository contains file '{parsed_file.file_path}'.",
                confidence_category="exact_ast_match",
            )

        # 3. Class, function, method, and nested function nodes + CONTAINS edges
        for defn in symbol_table.definitions_by_id.values():
            self._add_node_safe(
                graph,
                defn.node_id,
                name=defn.name,
                qualified_name=defn.qualified_name,
                type=defn.node_type,
                file_path=defn.file_path,
                start_line=defn.start_line,
                end_line=defn.end_line,
                parent_scope=defn.parent_scope,
                is_internal=True,
                method_kind=defn.method_kind,
                is_async=defn.is_async,
                decorators=list(defn.decorators),
                parent_classes=list(defn.parent_classes),
            )

        for defn in symbol_table.definitions_by_id.values():
            parent_id = self._find_containment_parent_id(symbol_table, defn)
            self._add_edge_safe(
                graph,
                source_id=parent_id,
                target_id=defn.node_id,
                relationship="CONTAINS",
                source_file=defn.file_path,
                source_line=defn.start_line,
                resolution_status="resolved",
                resolution_evidence=f"'{parent_id}' contains '{defn.qualified_name}'.",
                confidence_category="exact_ast_match",
            )

        # 4. Resolve imports, inheritance, and calls in order
        unresolved: list[UnresolvedDependency] = []
        resolved_deps: list[ResolvedDependency] = []
        resolved_deps.extend(resolver.resolve_all_imports(batch))
        resolved_deps.extend(resolver.resolve_all_inheritance(batch))
        resolved_deps.extend(resolver.resolve_all_calls(batch))

        for dep in resolved_deps:
            if dep.unresolved_record is not None:
                unresolved.append(dep.unresolved_record)
                continue

            if dep.target_node_id is None:
                continue

            if dep.is_external:
                if not self.include_external_nodes:
                    continue
                self._add_node_safe(
                    graph,
                    dep.target_node_id,
                    name=dep.target_name or dep.target_node_id,
                    qualified_name=dep.target_name or dep.target_node_id,
                    type=dep.target_node_type or "external_symbol",
                    file_path=None,
                    start_line=None,
                    end_line=None,
                    parent_scope=None,
                    is_internal=False,
                    external_kind=dep.external_kind or "third_party",
                )

            if dep.target_node_id not in graph:
                continue

            self._add_edge_safe(
                graph,
                source_id=dep.source_id,
                target_id=dep.target_node_id,
                relationship=dep.relationship,
                source_file=dep.file_path,
                source_line=dep.line_number,
                resolution_status=dep.resolution_status,
                resolution_evidence=dep.evidence,
                confidence_category=dep.confidence_category,
            )

        return DependencyGraph(
            nx_graph=graph,
            unresolved_dependencies=unresolved,
            analyzed_files_count=len(batch.files),
            repository_info=repository_info,
        )

    @staticmethod
    def _find_containment_parent_id(
        table: SymbolTable,
        defn: SymbolDefinition,
    ) -> str:
        file_id = table.file_node_ids[defn.file_path]
        if not defn.parent_scope or defn.parent_scope == defn.module_name:
            return file_id

        parent_candidates = [
            cand
            for cand in (
                table.classes_by_qname.get(defn.parent_scope, [])
                + table.functions_by_qname.get(defn.parent_scope, [])
            )
            if cand.file_path == defn.file_path and cand.node_id != defn.node_id
        ]
        if not parent_candidates:
            return file_id

        enclosing = [
            cand
            for cand in parent_candidates
            if cand.start_line <= defn.start_line <= cand.end_line
        ]
        chosen = enclosing[-1] if enclosing else parent_candidates[0]
        return chosen.node_id


# ---------------------------------------------------------------------------
# JSON Schema Validation & Deserialization for Module 2 Analysis Inputs
# ---------------------------------------------------------------------------


def _parse_parsed_file_dict(raw: dict[str, Any]) -> ParsedFileResult:
    if not isinstance(raw, dict):
        raise GraphInputValidationError("Each file entry must be a JSON object.")

    for req in ("file_path", "module_name"):
        if req not in raw or not isinstance(raw[req], str):
            raise GraphInputValidationError(f"Parsed file entry missing valid string field '{req}'.")

    functions: list[FunctionInfo] = []
    for f in raw.get("functions", []):
        if not isinstance(f, dict) or "name" not in f or "qualified_name" not in f:
            raise GraphInputValidationError(f"Invalid function entry in '{raw['file_path']}'.")
        params = [
            ParameterInfo(
                name=p["name"],
                type_annotation=p.get("type_annotation"),
                default_value=p.get("default_value"),
                kind=p.get("kind", "positional_or_keyword"),
            )
            for p in f.get("parameters", [])
        ]
        functions.append(
            FunctionInfo(
                name=f["name"],
                qualified_name=f["qualified_name"],
                file_path=f.get("file_path", raw["file_path"]),
                start_line=int(f.get("start_line", 0)),
                end_line=int(f.get("end_line", 0)),
                parameters=params,
                return_type=f.get("return_type"),
                decorators=list(f.get("decorators", [])),
                docstring=f.get("docstring"),
                parent_scope=f.get("parent_scope", ""),
                is_async=bool(f.get("is_async", False)),
                method_kind=f.get("method_kind"),
            )
        )

    classes: list[ClassInfo] = []
    for c in raw.get("classes", []):
        if not isinstance(c, dict) or "name" not in c or "qualified_name" not in c:
            raise GraphInputValidationError(f"Invalid class entry in '{raw['file_path']}'.")
        classes.append(
            ClassInfo(
                name=c["name"],
                qualified_name=c["qualified_name"],
                file_path=c.get("file_path", raw["file_path"]),
                start_line=int(c.get("start_line", 0)),
                end_line=int(c.get("end_line", 0)),
                parent_classes=list(c.get("parent_classes", [])),
                decorators=list(c.get("decorators", [])),
                methods=list(c.get("methods", [])),
                class_attributes=list(c.get("class_attributes", [])),
                docstring=c.get("docstring"),
            )
        )

    imports: list[ImportInfo] = []
    for imp in raw.get("imports", []):
        if not isinstance(imp, dict) or "import_type" not in imp:
            raise GraphInputValidationError(f"Invalid import entry in '{raw['file_path']}'.")
        imports.append(
            ImportInfo(
                module=imp.get("module"),
                symbol=imp.get("symbol"),
                alias=imp.get("alias"),
                import_type=imp["import_type"],
                relative_level=int(imp.get("relative_level", 0)),
                file_path=imp.get("file_path", raw["file_path"]),
                line_number=int(imp.get("line_number", 0)),
                scope=imp.get("scope", ""),
            )
        )

    calls: list[FunctionCallInfo] = []
    for call in raw.get("function_calls", []):
        if not isinstance(call, dict) or "callee_name" not in call:
            raise GraphInputValidationError(f"Invalid function call entry in '{raw['file_path']}'.")
        calls.append(
            FunctionCallInfo(
                caller_qualified_name=call.get("caller_qualified_name", raw["module_name"]),
                callee_name=call["callee_name"],
                file_path=call.get("file_path", raw["file_path"]),
                line_number=int(call.get("line_number", 0)),
                call_type=call.get("call_type", "function_call"),
                resolution_status=call.get("resolution_status", "unresolved"),
            )
        )

    variables: list[VariableInfo] = []
    for var in raw.get("variables", []):
        if not isinstance(var, dict) or "name" not in var:
            raise GraphInputValidationError(f"Invalid variable entry in '{raw['file_path']}'.")
        variables.append(
            VariableInfo(
                name=var["name"],
                qualified_name=var.get("qualified_name", var["name"]),
                scope=var.get("scope", raw["module_name"]),
                scope_type=var.get("scope_type", "module"),
                file_path=var.get("file_path", raw["file_path"]),
                line_number=int(var.get("line_number", 0)),
                type_annotation=var.get("type_annotation"),
                is_constant=bool(var.get("is_constant", False)),
                is_annotated=bool(var.get("is_annotated", False)),
            )
        )

    errors: list[ParseErrorInfo] = []
    for err in raw.get("errors", []):
        if isinstance(err, dict):
            errors.append(
                ParseErrorInfo(
                    error_type=err.get("error_type", "ParseError"),
                    message=err.get("message", ""),
                    file_path=err.get("file_path", raw["file_path"]),
                    line_number=err.get("line_number"),
                    column_offset=err.get("column_offset"),
                )
            )

    return ParsedFileResult(
        file_path=raw["file_path"],
        module_name=raw["module_name"],
        status=raw.get("status", "success"),
        functions=functions,
        classes=classes,
        imports=imports,
        function_calls=calls,
        variables=variables,
        errors=errors,
    )


def load_analysis_payload(
    payload: dict[str, Any],
) -> tuple[BatchParseResult, RepositoryInfo | None]:
    """Validate and deserialize a Module 1+2 or Module 2 JSON dictionary."""
    if not isinstance(payload, dict):
        raise GraphInputValidationError("Analysis JSON root must be an object.")

    repo_info: RepositoryInfo | None = None
    if "ast_analysis" in payload:
        repo_raw = payload.get("repository")
        if repo_raw is not None:
            if not isinstance(repo_raw, dict) or "name" not in repo_raw:
                raise GraphInputValidationError("Invalid 'repository' block in analysis JSON.")
            repo_info = RepositoryInfo(
                name=repo_raw["name"],
                owner=repo_raw.get("owner", ""),
                url=repo_raw.get("url", ""),
                commit_sha=repo_raw.get("commit_sha"),
                branch=repo_raw.get("branch"),
                ingested_at=repo_raw.get("ingested_at", ""),
                scanned_file_count=int(repo_raw.get("scanned_file_count", 0)),
                total_source_bytes=int(repo_raw.get("total_source_bytes", 0)),
                language=repo_raw.get("language", "Python"),
                source_snapshot_hash=str(repo_raw.get("source_snapshot_hash", "")),
            )
        ast_raw = payload["ast_analysis"]
    elif "files" in payload:
        ast_raw = payload
    elif "file_path" in payload and "module_name" in payload:
        parsed_single = _parse_parsed_file_dict(payload)
        succeeded = 1 if parsed_single.status == "success" else 0
        return (
            BatchParseResult(
                total_files=1,
                succeeded_files=succeeded,
                failed_files=1 - succeeded,
                files=[parsed_single],
            ),
            None,
        )
    else:
        raise GraphInputValidationError(
            "Unrecognized analysis JSON schema: expected 'ast_analysis', 'files', or parsed file fields."
        )

    if not isinstance(ast_raw, dict) or not isinstance(ast_raw.get("files"), list):
        raise GraphInputValidationError("'ast_analysis.files' (or 'files') must be a list.")

    parsed_files = [_parse_parsed_file_dict(item) for item in ast_raw["files"]]
    succeeded = sum(1 for item in parsed_files if item.status == "success")
    failed = len(parsed_files) - succeeded
    batch = BatchParseResult(
        total_files=len(parsed_files),
        succeeded_files=succeeded,
        failed_files=failed,
        files=parsed_files,
    )
    return batch, repo_info


def load_analysis_from_json_file(
    json_path: str | Path,
    *,
    max_json_bytes: int = DEFAULT_MAX_JSON_INPUT_BYTES,
) -> tuple[BatchParseResult, RepositoryInfo | None]:
    """Safely read, size-check, and schema-validate an analysis JSON file."""
    target = Path(json_path)
    if not target.exists() or not target.is_file():
        raise GraphInputValidationError(f"Analysis JSON file not found: {json_path}")

    file_size = target.stat().st_size
    if file_size > max_json_bytes:
        raise GraphLimitError(
            f"Input JSON size ({file_size} bytes) exceeds limit of {max_json_bytes} bytes."
        )

    try:
        raw_text = target.read_text(encoding="utf-8")
        payload = json.loads(raw_text)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise GraphInputValidationError(f"Failed to parse JSON file '{json_path}': {exc}") from exc

    return load_analysis_payload(payload)


# ---------------------------------------------------------------------------
# Module 3 Graph JSON Validation & Deserialization (for Module 4)
# ---------------------------------------------------------------------------


def load_graph_payload(
    payload: dict[str, Any],
    *,
    max_nodes: int = DEFAULT_MAX_GRAPH_NODES,
    max_edges: int = DEFAULT_MAX_GRAPH_EDGES,
) -> DependencyGraph:
    """Validate and reconstruct a ``DependencyGraph`` from serialized Module 3 JSON."""
    if not isinstance(payload, dict):
        raise GraphInputValidationError("Graph JSON root must be an object.")

    schema_version = payload.get("schema_version")
    if schema_version not in SUPPORTED_GRAPH_SCHEMA_VERSIONS:
        raise GraphInputValidationError(
            f"Unsupported or missing graph schema_version: {schema_version!r}."
        )

    if payload.get("graph_type") != "directed_multigraph":
        raise GraphInputValidationError(
            f"Unsupported graph_type: {payload.get('graph_type')!r}. Expected 'directed_multigraph'."
        )

    if payload.get("edge_direction") != "dependent_to_dependency":
        raise GraphInputValidationError(
            f"Unsupported edge_direction: {payload.get('edge_direction')!r}. Expected 'dependent_to_dependency'."
        )

    raw_nodes = payload.get("nodes")
    raw_edges = payload.get("edges")
    if not isinstance(raw_nodes, list) or not isinstance(raw_edges, list):
        raise GraphInputValidationError("Graph JSON must contain list fields 'nodes' and 'edges'.")

    if len(raw_nodes) > max_nodes:
        raise GraphLimitError(
            f"Graph node count ({len(raw_nodes)}) exceeds limit of {max_nodes}."
        )
    if len(raw_edges) > max_edges:
        raise GraphLimitError(
            f"Graph edge count ({len(raw_edges)}) exceeds limit of {max_edges}."
        )

    nx_graph = nx.MultiDiGraph()
    for node_raw in raw_nodes:
        if not isinstance(node_raw, dict):
            raise GraphInputValidationError("Each graph node entry must be a JSON object.")
        node_id = node_raw.get("id")
        node_name = node_raw.get("name")
        node_type = node_raw.get("type")
        if not isinstance(node_id, str) or not node_id:
            raise GraphInputValidationError("Graph node missing non-empty string 'id'.")
        if not isinstance(node_name, str):
            raise GraphInputValidationError(f"Graph node '{node_id}' missing string 'name'.")
        if node_type not in VALID_NODE_TYPES:
            raise GraphInputValidationError(
                f"Graph node '{node_id}' has unsupported type: {node_type!r}."
            )
        if node_id in nx_graph:
            raise GraphInputValidationError(f"Duplicate graph node ID detected: '{node_id}'.")

        attrs = dict(node_raw)
        attrs["id"] = node_id
        nx_graph.add_node(node_id, **attrs)

    for edge_raw in raw_edges:
        if not isinstance(edge_raw, dict):
            raise GraphInputValidationError("Each graph edge entry must be a JSON object.")
        source = edge_raw.get("source")
        target = edge_raw.get("target")
        relationship = edge_raw.get("relationship")
        resolution_status = edge_raw.get("resolution_status")

        if not isinstance(source, str) or source not in nx_graph:
            raise GraphInputValidationError(
                f"Graph edge references missing or invalid source node: {source!r}."
            )
        if not isinstance(target, str) or target not in nx_graph:
            raise GraphInputValidationError(
                f"Graph edge references missing or invalid target node: {target!r}."
            )
        if relationship not in VALID_RELATIONSHIPS:
            raise GraphInputValidationError(
                f"Graph edge ({source!r} -> {target!r}) has invalid relationship: {relationship!r}."
            )
        if resolution_status not in VALID_EDGE_RESOLUTION_STATUSES:
            raise GraphInputValidationError(
                f"Graph edge ({source!r} -> {target!r}) has invalid resolution_status: {resolution_status!r}."
            )

        edge_attrs = dict(edge_raw)
        edge_attrs["source"] = source
        edge_attrs["target"] = target
        edge_attrs.setdefault("occurrence_count", 1)
        edge_attrs.setdefault("line_numbers", [])
        edge_attrs.setdefault("evidence_details", [])
        nx_graph.add_edge(source, target, key=relationship, **edge_attrs)

    raw_unresolved = payload.get("unresolved_dependencies", [])
    if not isinstance(raw_unresolved, list):
        raise GraphInputValidationError("'unresolved_dependencies' must be a list when present.")

    unresolved: list[UnresolvedDependency] = []
    for item in raw_unresolved:
        if not isinstance(item, dict):
            raise GraphInputValidationError("Each unresolved_dependencies item must be an object.")
        for req in ("source_id", "dependency_kind", "target_expression", "file_path", "resolution_status"):
            if req not in item:
                raise GraphInputValidationError(
                    f"Unresolved dependency entry missing required field '{req}'."
                )
        unresolved.append(
            UnresolvedDependency(
                source_id=str(item["source_id"]),
                source_qualified_name=str(item.get("source_qualified_name", "")),
                dependency_kind=str(item["dependency_kind"]),
                target_expression=str(item["target_expression"]),
                file_path=str(item["file_path"]),
                line_number=int(item.get("line_number", 0)),
                resolution_status=str(item["resolution_status"]),
                reason=str(item.get("reason", "")),
                candidates=list(item.get("candidates", [])),
            )
        )

    repo_info: RepositoryInfo | None = None
    repo_raw = payload.get("repository")
    if repo_raw is not None:
        if not isinstance(repo_raw, dict) or "name" not in repo_raw:
            raise GraphInputValidationError("Invalid 'repository' object in graph JSON.")
        repo_info = RepositoryInfo(
            name=str(repo_raw["name"]),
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

    # Recompute actual analyzed file count from graph nodes (never trust summary blindly).
    analyzed_files_count = sum(
        1 for _, attrs in nx_graph.nodes(data=True) if attrs.get("type") == "file"
    )

    return DependencyGraph(
        nx_graph=nx_graph,
        unresolved_dependencies=unresolved,
        analyzed_files_count=analyzed_files_count,
        repository_info=repo_info,
    )


def load_graph_from_json_file(
    json_path: str | Path,
    *,
    max_json_bytes: int = DEFAULT_MAX_JSON_INPUT_BYTES,
    max_nodes: int = DEFAULT_MAX_GRAPH_NODES,
    max_edges: int = DEFAULT_MAX_GRAPH_EDGES,
) -> DependencyGraph:
    """Safely read, size-check, and validate a serialized Module 3 graph JSON file."""
    target = Path(json_path)
    if not target.exists() or not target.is_file():
        raise GraphInputValidationError(f"Graph JSON file not found: {json_path}")

    file_size = target.stat().st_size
    if file_size > max_json_bytes:
        raise GraphLimitError(
            f"Input graph JSON size ({file_size} bytes) exceeds limit of {max_json_bytes} bytes."
        )

    try:
        raw_text = target.read_text(encoding="utf-8")
        payload = json.loads(raw_text)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise GraphInputValidationError(f"Failed to parse graph JSON '{json_path}': {exc}") from exc

    return load_graph_payload(payload, max_nodes=max_nodes, max_edges=max_edges)
