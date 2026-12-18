"""Unit tests for Module 4 RiskAnalyzer, blast radius, and test identification."""

from __future__ import annotations

from pathlib import Path

from core.models import ImpactTarget, ImpactedComponent
from core.parser import CodeParser
from core.pipeline import analyze_local_change_impact, build_local_dependency_graph
from core.risk_analyzer import (
    RiskAnalyzer,
    RiskThresholds,
    compute_impact_summary,
    identify_relevant_tests,
)
from core.graph_builder import DependencyGraphBuilder


IMPACT_PROJECT = Path(__file__).resolve().parent / "fixtures" / "impact_project"


def test_blast_radius_denominator_and_counts() -> None:
    graph = build_local_dependency_graph(IMPACT_PROJECT)
    report = analyze_local_change_impact(IMPACT_PROJECT, "auth.validate_user")

    stats = graph.get_statistics()
    expected_eligible = stats.internal_nodes - stats.nodes_by_type.get("repository", 0)
    assert report.summary.eligible_internal_components == expected_eligible
    assert report.summary.blast_radius_denominator == expected_eligible - 1
    assert report.summary.blast_radius_percentage == round(
        (report.summary.total_impacted_components / report.summary.blast_radius_denominator)
        * 100.0,
        2,
    )
    assert report.summary.direct_impacts >= 3  # login, register, file:services, test_validate_user, file:tests/test_auth
    assert report.summary.indirect_impacts >= 1  # main, AuthService.authenticate, file:app


def test_risk_classification_levels_and_unknown() -> None:
    batch = CodeParser().parse_files(
        [
            ("a.py", "def target():\n    pass\n"),
            ("b.py", "def other():\n    pass\n"),
        ]
    )
    graph = DependencyGraphBuilder().build(batch)
    target = ImpactTarget(
        query="a.target",
        node_id="func:a.py:a.target@L1",
        name="target",
        qualified_name="a.target",
        node_type="function",
        file_path="a.py",
        expanded_seed_ids=["func:a.py:a.target@L1"],
    )

    analyzer = RiskAnalyzer()

    # 0 impacted + no uncertainty -> low
    empty_summary = compute_impact_summary(graph, [target], {"func:a.py:a.target@L1"}, [])
    low_risk = analyzer.assess(
        graph, empty_summary, {"func:a.py:a.target@L1"}, [], [], is_partial=False, uncertainty_count=0
    )
    assert low_risk.level == "low"

    # 0 impacted + partial/uncertainty -> unknown
    unknown_risk = analyzer.assess(
        graph, empty_summary, {"func:a.py:a.target@L1"}, [], [], is_partial=True, uncertainty_count=1
    )
    assert unknown_risk.level == "unknown"

    # Synthetic critical impact with configurable thresholds
    many_comps = [
        ImpactedComponent(
            node_id=f"n{i}",
            name=f"fn{i}",
            qualified_name=f"m{i}.fn{i}",
            node_type="function",
            file_path=f"m{i}.py",
            start_line=1,
            end_line=2,
            impact_type="direct" if i < 10 else "indirect",
            depth=1 if i < 10 else 4,
        )
        for i in range(20)
    ]
    high_summary = compute_impact_summary(
        graph, [target], {"func:a.py:a.target@L1"}, many_comps
    )
    high_summary.blast_radius_percentage = 50.0
    critical_risk = RiskAnalyzer(RiskThresholds()).assess(
        graph, high_summary, {"func:a.py:a.target@L1"}, many_comps, []
    )
    assert critical_risk.level == "critical"
    assert critical_risk.score >= RiskThresholds().critical_score
    assert len(critical_risk.reasons) >= 5


def test_relevant_test_identification_graph_and_heuristic() -> None:
    report = analyze_local_change_impact(IMPACT_PROJECT, "auth.validate_user")
    by_cat = {(t.test_file, t.evidence_category): t for t in report.relevant_tests}

    # Graph-backed test function in tests/test_auth.py
    assert ("tests/test_auth.py", "graph_dependency_path") in by_cat
    auth_test = by_cat[("tests/test_auth.py", "graph_dependency_path")]
    assert auth_test.test_function == "tests.test_auth.test_validate_user"
    assert auth_test.dependency_path[-1] == "auth.validate_user"

    # Heuristic-matched test file tests/test_services.py (because services.py is impacted)
    assert ("tests/test_services.py", "naming_heuristic") in by_cat

    # Graph-backed tests must appear before heuristic suggestions
    categories = [t.evidence_category for t in report.relevant_tests]
    if "naming_heuristic" in categories and "graph_dependency_path" in categories:
        assert categories.index("graph_dependency_path") < categories.index("naming_heuristic")


def test_identify_relevant_tests_supports_suffix_test_convention() -> None:
    batch = CodeParser().parse_files(
        [
            ("billing.py", "def charge():\n    return 1\n"),
            ("billing_test.py", "def test_charge_smoke():\n    assert True\n"),
        ]
    )
    graph = DependencyGraphBuilder().build(batch)
    target = ImpactTarget(
        query="billing.charge",
        node_id="func:billing.py:billing.charge@L1",
        name="charge",
        qualified_name="billing.charge",
        node_type="function",
        file_path="billing.py",
        expanded_seed_ids=["func:billing.py:billing.charge@L1"],
    )
    tests = identify_relevant_tests(graph, [target], [])
    assert len(tests) == 1
    assert tests[0].test_file == "billing_test.py"
    assert tests[0].evidence_category == "naming_heuristic"
