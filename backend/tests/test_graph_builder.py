"""Unit tests for Module 3 DependencyGraphBuilder, queries, projection, and limits."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from core.graph_builder import (
    GRAPH_SCHEMA_VERSION,
    DependencyGraphBuilder,
    GraphInputValidationError,
    GraphLimitError,
    load_analysis_payload,
    load_graph_payload,
)
from core.models import BatchParseResult, RepositoryInfo
from core.parser import CodeParser
from core.pipeline import build_local_dependency_graph


FIXTURE_PROJECT = Path(__file__).resolve().parent / "fixtures" / "dependency_project"


def test_dependency_project_nodes_edges_inheritance_and_queries() -> None:
    graph = build_local_dependency_graph(FIXTURE_PROJECT)
    stats = graph.get_statistics()

    assert stats.analyzed_files == 5
    assert stats.nodes_by_type["repository"] == 1
    assert stats.nodes_by_type["file"] == 5
    assert stats.nodes_by_type["class"] == 3
    assert stats.nodes_by_type["function"] == 2
    assert stats.nodes_by_type["method"] == 3
    assert stats.nodes_by_type["nested_function"] == 1

    # Verify exact node lookup and containing file
    user_service = graph.find_nodes(qualified_name="pkg.service.UserService", node_type="class")
    assert len(user_service) == 1
    us_id = user_service[0]["id"]
    containing = graph.get_containing_file(us_id)
    assert containing is not None
    assert containing["file_path"] == "pkg/service.py"

    # Verify multiple inheritance edges (UserService -> BaseEntity, AuditMixin)
    inherits = graph.get_outgoing_dependencies(us_id, relationships=["INHERITS"])
    inherited_targets = {graph.get_node(e["target"])["qualified_name"] for e in inherits}
    assert inherited_targets == {"pkg.base.BaseEntity", "pkg.base.AuditMixin"}

    # Verify containment edges are excluded by default from outgoing dependencies
    assert all(e["relationship"] != "CONTAINS" for e in graph.get_outgoing_dependencies(us_id))
    with_containment = graph.get_outgoing_dependencies(us_id, include_containment=True)
    assert any(e["relationship"] == "CONTAINS" for e in with_containment)

    # Verify incoming dependents on format_name
    fmt_node = graph.find_nodes(qualified_name="pkg.utils.format_name", node_type="function")[0]
    incoming = graph.get_incoming_dependents(fmt_node["id"])
    incoming_rels = {(e["source"], e["relationship"]) for e in incoming}
    assert any(rel == "IMPORTS" and src == "file:app.py" for src, rel in incoming_rels)
    assert any(rel == "IMPORTS" and src == "file:pkg/service.py" for src, rel in incoming_rels)
    assert any(rel == "CALLS" and "app.bootstrap" in src for src, rel in incoming_rels)
    assert any(rel == "CALLS" and "pkg.service.UserService.process.clean" in src for src, rel in incoming_rels)

    # Dynamic call `handlers[cleaned]()` recorded in unresolved_dependencies
    unresolved = graph.get_unresolved_dependencies()
    assert any(
        u["target_expression"] == "handlers[cleaned]" and u["resolution_status"] == "dynamic"
        for u in unresolved
    )
    assert stats.dynamic_dependencies >= 1


def test_multiple_relationship_types_and_multiple_call_sites_evidence() -> None:
    parser = CodeParser()
    batch = parser.parse_files(
        [
            (
                "base_mod.py",
                """
class Base:
    def __init__(self):
        pass

def ping():
    pass
""",
            ),
            (
                "user_mod.py",
                """
from base_mod import Base, ping

class Child(Base):
    def __init__(self):
        Base.__init__(self)

def work():
    ping()
    ping()
""",
            ),
        ]
    )
    graph = DependencyGraphBuilder().build(batch)

    # Multiple relationship types between Child and Base / files
    child_node = graph.find_nodes(qualified_name="user_mod.Child", node_type="class")[0]
    base_node = graph.find_nodes(qualified_name="base_mod.Base", node_type="class")[0]
    assert graph.nx_graph.has_edge(child_node["id"], base_node["id"], key="INHERITS")

    # Multiple call sites aggregated onto a single CALLS edge with evidence
    work_node = graph.find_nodes(qualified_name="user_mod.work", node_type="function")[0]
    ping_node = graph.find_nodes(qualified_name="base_mod.ping", node_type="function")[0]
    call_edges = graph.get_outgoing_dependencies(work_node["id"], relationships=["CALLS"])
    ping_edges = [e for e in call_edges if e["target"] == ping_node["id"]]
    assert len(ping_edges) == 1
    assert ping_edges[0]["occurrence_count"] == 2
    assert ping_edges[0]["line_numbers"] == [9, 10]


def test_multigraph_supports_parallel_relationships_between_same_nodes() -> None:
    parser = CodeParser()
    batch = parser.parse_files(
        [
            ("a.py", "def helper():\n    pass\n"),
            ("b.py", "from a import helper\n\nhelper()\n"),
        ]
    )
    graph = DependencyGraphBuilder().build(batch)
    helper_id = graph.find_nodes(qualified_name="a.helper", node_type="function")[0]["id"]

    # `file:b.py` both IMPORTS `helper` and CALLS `helper` at module level!
    out_edges = graph.get_outgoing_dependencies("file:b.py")
    rels_to_helper = {e["relationship"] for e in out_edges if e["target"] == helper_id}
    assert rels_to_helper == {"IMPORTS", "CALLS"}


def test_file_level_projection_and_deterministic_json() -> None:
    graph1 = build_local_dependency_graph(FIXTURE_PROJECT)
    graph2 = build_local_dependency_graph(FIXTURE_PROJECT)

    parsed = json.loads(graph1.to_json(indent=2))
    parsed2 = json.loads(graph2.to_json(indent=2))
    for key in (
        "schema_version",
        "graph_type",
        "edge_direction",
        "summary",
        "nodes",
        "edges",
        "file_dependencies",
        "unresolved_dependencies",
    ):
        assert parsed[key] == parsed2[key]

    assert parsed["schema_version"] == GRAPH_SCHEMA_VERSION
    assert parsed["graph_type"] == "directed_multigraph"
    assert parsed["edge_direction"] == "dependent_to_dependency"

    proj = parsed["file_dependencies"]
    edge_pairs = {(e["source_file"], e["target_file"]): e for e in proj["edges"]}

    assert ("app.py", "pkg/service.py") in edge_pairs
    assert "direct_import" in edge_pairs[("app.py", "pkg/service.py")]["dependency_kinds"]
    assert "inferred_call" in edge_pairs[("app.py", "pkg/service.py")]["dependency_kinds"]

    assert ("pkg/service.py", "pkg/base.py") in edge_pairs
    assert "inferred_inheritance" in edge_pairs[("pkg/service.py", "pkg/base.py")]["dependency_kinds"]


def test_graph_resource_limits_and_empty_partial_repos() -> None:
    empty_batch = BatchParseResult(total_files=0, succeeded_files=0, failed_files=0, files=[])
    empty_graph = DependencyGraphBuilder().build(
        empty_batch,
        repository_info=RepositoryInfo(name="empty", owner="local", url="local://empty"),
    )
    stats = empty_graph.get_statistics()
    assert stats.analyzed_files == 0
    assert stats.total_nodes == 1  # repository node only

    # Node limit
    batch = CodeParser().parse_files([("a.py", "def f1(): pass\ndef f2(): pass\n")])
    with pytest.raises(GraphLimitError, match="node count"):
        DependencyGraphBuilder(max_nodes=2).build(batch)

    # Edge limit
    with pytest.raises(GraphLimitError, match="edge count"):
        DependencyGraphBuilder(max_edges=1).build(batch)


def test_analysis_json_compatibility_and_validation() -> None:
    with pytest.raises(GraphInputValidationError):
        load_analysis_payload({"unexpected": True})

    # Minimal legacy Module 1+2 JSON payload without ImportInfo.scope
    legacy_payload = {
        "status": "success",
        "repository": {"name": "legacy", "owner": "u", "url": "https://github.com/u/legacy"},
        "ast_analysis": {
            "total_files": 2,
            "succeeded_files": 2,
            "failed_files": 0,
            "files": [
                {
                    "file_path": "b.py",
                    "module_name": "b",
                    "status": "success",
                    "functions": [
                        {
                            "name": "target_fn",
                            "qualified_name": "b.target_fn",
                            "file_path": "b.py",
                            "start_line": 1,
                            "end_line": 2,
                            "parameters": [],
                        }
                    ],
                    "classes": [],
                    "imports": [],
                    "function_calls": [],
                    "variables": [],
                    "errors": [],
                },
                {
                    "file_path": "a.py",
                    "module_name": "a",
                    "status": "success",
                    "functions": [],
                    "classes": [],
                    "imports": [
                        {
                            "module": "b",
                            "symbol": "target_fn",
                            "alias": None,
                            "import_type": "from_import",
                            "relative_level": 0,
                            "file_path": "a.py",
                            "line_number": 1,
                        }
                    ],
                    "function_calls": [
                        {
                            "caller_qualified_name": "a",
                            "callee_name": "target_fn",
                            "file_path": "a.py",
                            "line_number": 2,
                            "call_type": "function_call",
                            "resolution_status": "unresolved",
                        }
                    ],
                    "variables": [],
                    "errors": [],
                },
            ],
        },
    }
    batch, repo_info = load_analysis_payload(legacy_payload)
    graph = DependencyGraphBuilder().build(batch, repository_info=repo_info)
    assert graph.get_statistics().resolved_dependencies == 2  # IMPORTS + CALLS


def test_load_graph_payload_validates_schema_and_roundtrips() -> None:
    graph = build_local_dependency_graph(FIXTURE_PROJECT)
    raw = json.loads(graph.to_json())
    reconstructed = load_graph_payload(raw)
    assert reconstructed.get_statistics() == graph.get_statistics()

    # Reject wrong schema version, bad direction, duplicate node ID, and missing edge endpoint
    bad_ver = dict(raw, schema_version="9.9.9")
    with pytest.raises(GraphInputValidationError, match="schema_version"):
        load_graph_payload(bad_ver)

    bad_dir = dict(raw, edge_direction="dependency_to_dependent")
    with pytest.raises(GraphInputValidationError, match="edge_direction"):
        load_graph_payload(bad_dir)

    dup_nodes = dict(raw, nodes=raw["nodes"] + [raw["nodes"][0]])
    with pytest.raises(GraphInputValidationError, match="Duplicate"):
        load_graph_payload(dup_nodes)

    missing_endpoint = dict(
        raw,
        edges=[
            {
                "source": "nonexistent_src",
                "target": raw["nodes"][0]["id"],
                "relationship": "CALLS",
                "resolution_status": "resolved",
            }
        ],
    )
    with pytest.raises(GraphInputValidationError, match="missing or invalid source"):
        load_graph_payload(missing_endpoint)

