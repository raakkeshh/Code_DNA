"""Unit tests for Module 5 ArchitectureAnalyzer (SCC, coupling, centrality)."""

from __future__ import annotations

from core.architecture_analyzer import ArchitectureAnalyzer
from core.graph_builder import DependencyGraphBuilder
from core.models import QualityConfig
from core.parser import CodeParser


def _build_graph(files: dict[str, str]):
    batch = CodeParser().parse_files([(p, s) for p, s in files.items()])
    return DependencyGraphBuilder().build(batch)


def test_circular_dependency_detection_and_multiple_independent_cycles() -> None:
    graph = _build_graph(
        {
            # Cycle 1: a <-> b
            "a.py": "from b import fb\n\ndef fa():\n    return fb()\n",
            "b.py": "from a import fa\n\ndef fb():\n    return fa()\n",
            # Cycle 2: x -> y -> z -> x
            "x.py": "from y import fy\n\ndef fx():\n    return fy()\n",
            "y.py": "from z import fz\n\ndef fy():\n    return fz()\n",
            "z.py": "from x import fx\n\ndef fz():\n    return fx()\n",
            # Acyclic leaf
            "leaf.py": "def helper():\n    return 1\n",
        }
    )
    arch = ArchitectureAnalyzer().analyze(graph)
    assert len(arch.circular_dependencies) == 2

    cycle_sets = [set(c.components) for c in arch.circular_dependencies]
    assert {"a.py", "b.py"} in cycle_sets
    assert {"x.py", "y.py", "z.py"} in cycle_sets

    for cyc in arch.circular_dependencies:
        assert cyc.cycle_type == "module_import_cycle"
        assert cyc.cycle_path[0] == cyc.cycle_path[-1]
        assert len(cyc.cycle_path) >= 3


def test_acyclic_repository_and_self_recursion_not_flagged_as_cycle() -> None:
    graph = _build_graph(
        {
            "fact.py": """
def factorial(n: int) -> int:
    if n <= 1:
        return 1
    return n * factorial(n - 1)
""",
            "main_app.py": """
from fact import factorial

def main():
    return factorial(5)
""",
        }
    )
    arch = ArchitectureAnalyzer().analyze(graph)
    assert arch.circular_dependencies == []
    assert "func:fact.py:fact.factorial@L2" in arch.self_recursive_node_ids


def test_coupling_fan_in_fan_out_and_centrality_metrics() -> None:
    graph = _build_graph(
        {
            "database.py": "import sqlite3\n\ndef query():\n    return []\n",
            "users.py": "from database import query\n\ndef get_users():\n    query()\n    query()\n",
            "main_mod.py": "from database import query\nfrom users import get_users\n\ndef run():\n    query()\n    get_users()\n",
        }
    )
    arch = ArchitectureAnalyzer().analyze(graph)
    by_file = {c.file_path: c for c in arch.coupling_metrics}

    # Unique neighbor file counts: `database.py` has fan-in = 2 (`users.py`, `main_mod.py`)
    # even though multiple calls/imports exist!
    assert by_file["database.py"].internal_fan_in == 2
    assert by_file["database.py"].internal_fan_out == 0
    assert by_file["database.py"].external_fan_out == 1  # sqlite3

    assert by_file["main_mod.py"].internal_fan_in == 0
    assert by_file["main_mod.py"].internal_fan_out == 2
    assert by_file["users.py"].internal_fan_in == 1
    assert by_file["users.py"].internal_fan_out == 1

    # Centrality metrics populated cleanly
    assert by_file["database.py"].in_degree_centrality == 1.0
    assert by_file["database.py"].pagerank > by_file["main_mod.py"].pagerank
    assert by_file["users.py"].betweenness_centrality is not None


def test_betweenness_centrality_limit_and_conservative_unreferenced_components() -> None:
    graph = _build_graph(
        {
            "api.py": """
def route(path):
    return lambda fn: fn

@route("/health")
def health():
    return "ok"

def main():
    return True

def never_referenced_fn():
    return 42
""",
            "tests/test_api.py": "def test_smoke():\n    assert True\n",
        }
    )
    # Force betweenness skip by setting betweenness_max_nodes=1
    arch = ArchitectureAnalyzer(QualityConfig(betweenness_max_nodes=1)).analyze(graph)
    assert all(c.betweenness_centrality is None for c in arch.coupling_metrics)
    assert any("Skipped betweenness centrality" in w for w in arch.warnings)

    # Decorated `health`, entrypoint `main`, and `test_smoke` are exempted;
    # only `never_referenced_fn` is conservatively flagged.
    unreferenced_names = [u.name for u in arch.unreferenced_components]
    assert unreferenced_names == ["never_referenced_fn"]
