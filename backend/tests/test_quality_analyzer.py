"""Unit tests for Module 5 QualityAnalyzer (smells, hotspots, score, graph-only)."""

from __future__ import annotations

import json
from pathlib import Path

from core.graph_builder import DependencyGraphBuilder
from core.models import BatchParseResult, QualityConfig, RepositoryInfo
from core.parser import CodeParser
from core.pipeline import analyze_local_quality, analyze_quality_from_graph
from core.quality_analyzer import QualityAnalyzer


QUALITY_PROJECT = Path(__file__).resolve().parent / "fixtures" / "quality_project"


def test_quality_project_smells_cycles_hotspots_and_score() -> None:
    report = analyze_local_quality(QUALITY_PROJECT)
    assert report.status == "success"
    assert report.coverage == {
        "architecture_analysis": "complete",
        "source_quality_analysis": "complete",
    }

    # Circular dependency cycle_a <-> cycle_b detected
    assert report.summary.circular_dependency_groups == 1
    assert set(report.circular_dependencies[0].components) == {"cycle_a.py", "cycle_b.py"}

    # Complex processor triggers HIGH_COMPLEXITY, DEEP_NESTING, EXCESSIVE_PARAMETERS
    rule_ids_for_complex = {
        f.rule_id for f in report.findings if f.component == "complex_processor"
    }
    assert {"HIGH_COMPLEXITY", "DEEP_NESTING", "EXCESSIVE_PARAMETERS"}.issubset(
        rule_ids_for_complex
    )

    # Unused `import json` in core_hub.py flagged conservatively
    assert any(
        f.rule_id == "POTENTIALLY_UNUSED_IMPORT" and f.component == "json"
        for f in report.findings
    )

    # `core_hub.py` combines complexity + fan-in -> ArchitectureHotspot
    hotspot_files = {h.file_path for h in report.architecture_hotspots}
    assert "core_hub.py" in hotspot_files

    # Quality score computed transparently in [0, 100]
    assert report.summary.quality_score_status == "computed"
    assert report.summary.quality_score is not None
    assert 0.0 <= report.summary.quality_score <= 100.0
    assert report.quality_score_breakdown["status"] == "computed"


def test_class_metrics_and_inheritance_depth() -> None:
    files = [
        (
            "hierarchy.py",
            """
class L0:
    attr1 = 1
    def m0(self): pass

class L1(L0):
    def m1(self): pass

class L2(L1):
    def m2(self): pass

class L3(L2):
    def m3(self):
        if True and False:
            return 1
        return 0
""",
        )
    ]
    batch = CodeParser().parse_files(files)
    graph = DependencyGraphBuilder().build(batch)

    report = QualityAnalyzer(
        QualityConfig(max_class_methods=0, max_inheritance_depth=2)
    ).analyze(graph, batch_parse_result=batch, scanned_files=files)

    by_class = {c.name: c for c in report.class_metrics}
    assert by_class["L0"].inheritance_depth == 0
    assert by_class["L1"].inheritance_depth == 1
    assert by_class["L2"].inheritance_depth == 2
    assert by_class["L3"].inheritance_depth == 3
    assert by_class["L3"].max_method_complexity == 3

    assert any(
        f.rule_id == "DEEP_INHERITANCE" and f.component == "L3"
        for f in report.findings
    )
    assert any(f.rule_id == "LARGE_CLASS" for f in report.findings)


def test_configurable_thresholds_and_severity_filtering() -> None:
    # Lower threshold to 2 so shared/branching functions trigger HIGH_COMPLEXITY
    strict_report = analyze_local_quality(
        QUALITY_PROJECT,
        quality_config=QualityConfig(
            low_complexity_max=1,
            moderate_complexity_max=2,
            high_complexity_max=5,
            severity_filter="high",
        ),
    )
    assert all(f.severity == "high" for f in strict_report.findings)
    assert strict_report.summary.total_findings == len(strict_report.findings)


def test_graph_only_analysis_reports_unavailable_source_metrics(tmp_path: Path) -> None:
    files = [
        ("a.py", "from b import fb\n\ndef fa():\n    return fb()\n"),
        ("b.py", "from a import fa\n\ndef fb():\n    return fa()\n"),
    ]
    batch = CodeParser().parse_files(files)
    graph = DependencyGraphBuilder().build(batch)
    graph_path = tmp_path / "g.json"
    graph_path.write_text(graph.to_json(), encoding="utf-8")

    report = analyze_quality_from_graph(graph_path)
    assert report.status == "partial"
    assert report.coverage == {
        "architecture_analysis": "complete",
        "source_quality_analysis": "unavailable",
    }
    assert report.complexity_metrics == []
    assert report.class_metrics == []
    assert report.summary.average_complexity is None
    assert report.summary.maximum_complexity is None
    assert report.summary.quality_score is None
    assert report.summary.quality_score_status == "insufficient_evidence"
    assert report.summary.circular_dependency_groups == 1
    assert any("Source code was not provided" in lim for lim in report.limitations)


def test_empty_and_partially_analyzed_repositories() -> None:
    empty_batch = BatchParseResult(total_files=0, succeeded_files=0, failed_files=0, files=[])
    empty_graph = DependencyGraphBuilder().build(
        empty_batch,
        repository_info=RepositoryInfo(name="empty", owner="local", url="local://empty"),
    )
    empty_report = QualityAnalyzer().analyze(
        empty_graph, batch_parse_result=empty_batch, scanned_files=[]
    )
    assert empty_report.summary.analyzed_files == 0
    assert empty_report.summary.quality_score is None
    assert empty_report.summary.quality_score_status == "insufficient_evidence"

    # Partially parsed repository (1 valid + 1 syntax error)
    partial_files = [
        ("good.py", "def ok():\n    return 1\n"),
        ("bad.py", "def broken(:\n    pass\n"),
    ]
    partial_batch = CodeParser().parse_files(partial_files)
    partial_graph = DependencyGraphBuilder().build(partial_batch)
    partial_report = QualityAnalyzer().analyze(
        partial_graph, batch_parse_result=partial_batch, scanned_files=partial_files
    )
    assert partial_report.status == "partial"
    assert partial_report.coverage["source_quality_analysis"] == "partial"
    assert partial_report.summary.quality_score is None


def test_deterministic_json_serialization() -> None:
    r1 = analyze_local_quality(QUALITY_PROJECT)
    r2 = analyze_local_quality(QUALITY_PROJECT)

    d1 = json.loads(r1.to_json(indent=2))
    d2 = json.loads(r2.to_json(indent=2))
    d1.pop("repository", None)
    d2.pop("repository", None)
    assert d1 == d2
