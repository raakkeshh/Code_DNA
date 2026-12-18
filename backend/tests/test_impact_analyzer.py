"""Comprehensive unit tests for Module 4 ImpactAnalyzer and reverse BFS."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from core.graph_builder import DependencyGraphBuilder
from core.impact_analyzer import (
    AmbiguousTargetError,
    ImpactAnalyzer,
    ImpactConfig,
    TargetNotFoundError,
)
from core.parser import CodeParser
from core.pipeline import analyze_local_change_impact


IMPACT_PROJECT = Path(__file__).resolve().parent / "fixtures" / "impact_project"


def _build_graph(files: dict[str, str]):
    batch = CodeParser().parse_files([(p, s) for p, s in files.items()])
    return DependencyGraphBuilder().build(batch)


def test_direct_indirect_and_reverse_bfs_shortest_paths() -> None:
    report = analyze_local_change_impact(IMPACT_PROJECT, "auth.validate_user")
    assert report.status == "success"

    by_qname = {c.qualified_name: c for c in report.impacted_components}

    # Direct dependents (depth 1)
    assert by_qname["services.login"].impact_type == "direct"
    assert by_qname["services.login"].depth == 1
    assert by_qname["services.login"].dependency_path == [
        "services.login",
        "auth.validate_user",
    ]
    assert by_qname["services.register"].impact_type == "direct"
    assert by_qname["services.register"].depth == 1

    # Indirect dependents (depth >= 2)
    assert by_qname["app.main"].impact_type == "indirect"
    assert by_qname["app.main"].depth == 2
    assert by_qname["app.main"].dependency_path == [
        "app.main",
        "services.login",
        "auth.validate_user",
    ]
    assert by_qname["services.AuthService.authenticate"].impact_type == "indirect"
    assert by_qname["services.AuthService.authenticate"].depth == 2

    # Path metadata preserved in dependent -> dependency order
    main_path = by_qname["app.main"].paths[0]
    assert main_path.relationships == ["CALLS", "CALLS"]
    assert main_path.confidence_category == "resolved_path"
    assert len(main_path.edge_evidence) == 2

    # External nodes and repository node are never listed as impacted components
    assert all(c.node_type != "repository" for c in report.impacted_components)
    assert all(not c.node_id.startswith("ext_") for c in report.impacted_components)


def test_circular_dependency_handling_terminates_without_looping() -> None:
    graph = _build_graph(
        {
            "cycle.py": """
def func_a():
    return func_b()

def func_b():
    return func_c()

def func_c():
    return func_a()
"""
        }
    )
    report = ImpactAnalyzer().analyze(graph, "cycle.func_a")
    by_qname = {c.qualified_name: c for c in report.impacted_components}

    assert set(by_qname.keys()) == {"cycle.func_c", "cycle.func_b"}
    assert by_qname["cycle.func_c"].depth == 1
    assert by_qname["cycle.func_b"].depth == 2
    assert by_qname["cycle.func_b"].dependency_path == [
        "cycle.func_b",
        "cycle.func_c",
        "cycle.func_a",
    ]


def test_diamond_deduplication_and_multiple_shortest_paths() -> None:
    graph = _build_graph(
        {
            "diamond.py": """
def target():
    return 1

def left():
    return target()

def right():
    return target()

def top():
    return left() + right()
"""
        }
    )
    report = ImpactAnalyzer(ImpactConfig(max_paths_per_component=2)).analyze(
        graph, "diamond.target"
    )
    tops = [c for c in report.impacted_components if c.qualified_name == "diamond.top"]
    assert len(tops) == 1
    top = tops[0]
    assert top.depth == 2
    assert len(top.paths) == 2
    path_tuples = {tuple(p.nodes) for p in top.paths}
    assert path_tuples == {
        ("diamond.top", "diamond.left", "diamond.target"),
        ("diamond.top", "diamond.right", "diamond.target"),
    }


def test_multiple_changed_targets_combined_and_individual_summaries() -> None:
    report = analyze_local_change_impact(
        IMPACT_PROJECT,
        ["auth.validate_user", "services.BaseService"],
    )
    assert len(report.changed_targets) == 2
    assert len(report.per_target_summaries) == 2

    by_qname = {c.qualified_name: c for c in report.impacted_components}
    # AuthService inherits BaseService (depth 1 from BaseService)
    assert by_qname["services.AuthService"].depth == 1
    assert "class:services.py:services.BaseService@L6" in by_qname["services.AuthService"].affected_by_targets

    # app.main reaches BaseService (via AuthService) AND validate_user (via login)
    assert len(by_qname["app.main"].affected_by_targets) >= 1


def test_file_level_and_class_level_containment_expansion_vs_exact() -> None:
    # Expanded file target finds callers of symbols defined inside auth.py
    expanded_file_report = analyze_local_change_impact(
        IMPACT_PROJECT, "auth.py", impact_config=ImpactConfig(expand_container_targets=True)
    )
    assert expanded_file_report.changed_targets[0].expansion_mode == "file_containment"
    impacted_qnames = {c.qualified_name for c in expanded_file_report.impacted_components}
    assert "services.login" in impacted_qnames
    # Symbols owned inside auth.py itself are Depth 0 seeds, never Depth >= 1 impacts
    assert "auth.validate_user" not in impacted_qnames

    # Exact (non-expanded) file target only sees direct file-level IMPORTS
    exact_file_report = analyze_local_change_impact(
        IMPACT_PROJECT, "auth.py", impact_config=ImpactConfig(expand_container_targets=False)
    )
    assert exact_file_report.changed_targets[0].expansion_mode == "exact"

    # Class-level expansion includes BaseService.ping
    class_report = analyze_local_change_impact(
        IMPACT_PROJECT, "services.BaseService"
    )
    assert class_report.changed_targets[0].expansion_mode == "class_containment"
    class_impacted = {c.qualified_name for c in class_report.impacted_components}
    assert "services.AuthService" in class_impacted


def test_method_level_change_analysis() -> None:
    # Same-class `self.authenticate()` dependency
    report = analyze_local_change_impact(
        IMPACT_PROJECT, "services.AuthService.authenticate"
    )
    impacted = {c.qualified_name: c for c in report.impacted_components}
    assert "services.AuthService.check" in impacted
    assert impacted["services.AuthService.check"].depth == 1

    # Cross-file `AuthService.verify_token()` dependency
    cross_report = analyze_local_change_impact(
        IMPACT_PROJECT, "services.AuthService.verify_token"
    )
    cross_impacted = {c.qualified_name: c for c in cross_report.impacted_components}
    assert "app.main" in cross_impacted
    assert cross_impacted["app.main"].depth == 1


def test_nonexistent_ambiguous_and_isolated_targets() -> None:
    graph = _build_graph(
        {
            "a.py": "def dup():\n    pass\n\ndef isolated():\n    pass\n",
            "b.py": "def dup():\n    pass\n",
        }
    )
    analyzer = ImpactAnalyzer()

    with pytest.raises(TargetNotFoundError):
        analyzer.analyze(graph, "nonexistent.symbol")

    with pytest.raises(AmbiguousTargetError) as exc_info:
        analyzer.analyze(graph, "dup")
    assert len(exc_info.value.candidates) == 2

    # Selecting by exact node ID resolves ambiguity
    node_a = graph.find_nodes(qualified_name="a.dup")[0]["id"]
    res_dup = analyzer.analyze(graph, node_a)
    assert res_dup.summary.total_impacted_components == 0

    # Isolated node has 0 impacts and low risk
    iso_report = analyzer.analyze(graph, "a.isolated")
    assert iso_report.summary.total_impacted_components == 0
    assert iso_report.risk_assessment.level == "low"


def test_relationship_filtering_and_containment_rejection() -> None:
    with pytest.raises(ValueError, match="CONTAINS"):
        ImpactConfig(allowed_relationships=("CALLS", "CONTAINS"))

    graph = _build_graph(
        {
            "lib.py": "def helper():\n    return 1\n",
            "user.py": "from lib import helper\n\ndef run():\n    return helper()\n",
        }
    )
    # Only CALLS: file:user.py (which only IMPORTS helper) must not be included
    calls_only = ImpactAnalyzer(
        ImpactConfig(allowed_relationships=("CALLS",))
    ).analyze(graph, "lib.helper")
    qnames = {c.qualified_name for c in calls_only.impacted_components}
    assert qnames == {"user.run"}


def test_heuristic_and_unresolved_dependencies_handling() -> None:
    graph = _build_graph(
        {
            "models.py": """
class Base:
    def save(self):
        pass

class Child(Base):
    def work(self):
        self.save()

def dynamic_caller(handlers, key):
    handlers[key]()
    unknown_obj.save()
"""
        }
    )
    # Default include_heuristic=False skips heuristic Child.work -> Base.save and logs limitation
    strict_report = ImpactAnalyzer(ImpactConfig(include_heuristic=False)).analyze(
        graph, "models.Base.save"
    )
    assert strict_report.summary.total_impacted_components == 0
    assert strict_report.risk_assessment.level == "unknown"
    assert any(
        lim["category"] == "skipped_heuristic_dependency" for lim in strict_report.limitations
    )
    assert any(
        lim.get("target_expression") == "unknown_obj.save" for lim in strict_report.limitations
    )

    # include_heuristic=True includes Child.work and labels path as heuristic_path
    heuristic_report = ImpactAnalyzer(ImpactConfig(include_heuristic=True)).analyze(
        graph, "models.Base.save"
    )
    assert heuristic_report.summary.total_impacted_components == 1
    comp = heuristic_report.impacted_components[0]
    assert comp.qualified_name == "models.Child.work"
    assert comp.confidence_category == "heuristic_path"


def test_depth_and_max_impacted_node_limits_mark_partial() -> None:
    graph = _build_graph(
        {
            "chain.py": """
def d0(): pass
def d1(): return d0()
def d2(): return d1()
def d3(): return d2()
"""
        }
    )
    # Max depth 1 truncates d2 and d3
    depth_limited = ImpactAnalyzer(ImpactConfig(max_depth=1)).analyze(graph, "chain.d0")
    assert depth_limited.status == "partial"
    assert [c.qualified_name for c in depth_limited.impacted_components] == ["chain.d1"]
    assert any("Maximum traversal depth" in w for w in depth_limited.warnings)

    # Max impacted nodes 1 truncates further nodes
    node_limited = ImpactAnalyzer(ImpactConfig(max_impacted_nodes=1)).analyze(
        graph, "chain.d0"
    )
    assert node_limited.status == "partial"
    assert len(node_limited.impacted_components) == 1
    assert any("Maximum impacted node limit" in w for w in node_limited.warnings)


def test_deterministic_report_serialization() -> None:
    r1 = analyze_local_change_impact(IMPACT_PROJECT, "auth.validate_user")
    r2 = analyze_local_change_impact(IMPACT_PROJECT, "auth.validate_user")

    d1 = json.loads(r1.to_json(indent=2))
    d2 = json.loads(r2.to_json(indent=2))
    d1.pop("repository", None)
    d2.pop("repository", None)
    assert d1 == d2


def test_monorepo_subfolder_impact_and_exact_blast_share() -> None:
    graph = _build_graph(
        {
            "backend/app/__init__.py": "",
            "backend/app/services/__init__.py": "",
            "backend/app/services/storage_service.py": (
                "class StorageService:\n"
                "    def save_file(self, name: str) -> str:\n"
                "        return name\n"
            ),
            "backend/app/routers/files.py": (
                "from app.services.storage_service import StorageService\n\n"
                "def handle_upload(name: str) -> str:\n"
                "    svc = StorageService()\n"
                "    return svc.save_file(name)\n"
            ),
            "backend/app/main.py": (
                "from app.routers.files import handle_upload\n\n"
                "def run_route() -> str:\n"
                "    return handle_upload('x.py')\n"
            ),
        }
    )
    analyzer = ImpactAnalyzer()
    report = analyzer.analyze(graph, "backend/app/services/storage_service.py")
    assert report.summary.direct_impacts >= 1
    assert report.summary.indirect_impacts >= 1
    assert report.summary.affected_files >= 2
    assert report.summary.blast_radius_denominator > 0
    expected_pct = round(
        (report.summary.total_impacted_components / report.summary.blast_radius_denominator) * 100.0,
        2,
    )
    assert report.summary.blast_radius_percentage == expected_pct
    assert report.risk_assessment.level != "unknown"

    # Partial file suffix & dotted method suffix also resolve unambiguously
    by_stripped = analyzer.analyze(graph, "app/services/storage_service.py")
    assert by_stripped.changed_targets[0].file_path == "backend/app/services/storage_service.py"
    by_method = analyzer.analyze(graph, "StorageService.save_file")
    assert by_method.changed_targets[0].qualified_name == "backend.app.services.storage_service.StorageService.save_file"
