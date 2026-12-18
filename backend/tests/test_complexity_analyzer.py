"""Unit tests for Module 5 ComplexityAnalyzer and unused-import detection."""

from __future__ import annotations

from core.complexity_analyzer import ComplexityAnalyzer
from core.models import QualityConfig


def test_simple_function_complexity_and_size() -> None:
    src = """
def add(a: int, b: int) -> int:
    return a + b
"""
    res = ComplexityAnalyzer().analyze_source(src, "math_ops.py")
    assert len(res.complexity_metrics) == 1
    m = res.complexity_metrics[0]
    assert m.name == "add"
    assert m.cyclomatic_complexity == 1
    assert m.complexity_category == "low"
    assert m.max_nesting_depth == 0
    assert m.parameter_count == 2
    assert m.line_span == 2
    assert m.statement_count == 1


def test_conditionals_loops_booleans_exceptions_and_comprehensions() -> None:
    src = """
def evaluate(items, flag_a, flag_b):
    if flag_a and flag_b:
        for x in items:
            if x > 0:
                pass
            elif x < 0:
                pass
    while False:
        pass
    try:
        vals = [y for y in items if y > 1 if y < 10]
    except ValueError:
        vals = []
    return vals if vals else None
"""
    # Breakdown:
    # base = 1
    # if (flag_a and flag_b): if_elif +1, bool_op +1
    # for: for_while +1
    # if x > 0: if_elif +1
    # elif x < 0: if_elif +1
    # while: for_while +1
    # comprehension ifs: +2
    # except ValueError: except_handler +1
    # return vals if vals else None: if_exp +1
    # Total = 1 + 1 + 1 + 1 + 1 + 1 + 1 + 2 + 1 + 1 = 11
    res = ComplexityAnalyzer().analyze_source(src, "eval_mod.py")
    m = res.complexity_metrics[0]
    assert m.cyclomatic_complexity == 11
    assert m.complexity_category == "high"
    assert m.decision_breakdown == {
        "if_elif": 3,
        "for_while": 2,
        "if_exp": 1,
        "bool_op": 1,
        "except_handler": 1,
        "comprehension_if": 2,
        "match_case": 0,
    }
    # Nesting: if(1) -> for(2) -> if/elif(3), while/try at depth 1
    assert m.max_nesting_depth == 3


def test_nested_function_complexity_isolation_and_async_functions() -> None:
    src = """
async def outer(items):
    if not items:
        return []

    def inner(val):
        if val > 0:
            for i in range(val):
                if i % 2 == 0:
                    return i
        return 0

    return [inner(x) for x in items]
"""
    res = ComplexityAnalyzer().analyze_source(src, "async_mod.py")
    by_name = {m.name: m for m in res.complexity_metrics}

    outer_m = by_name["outer"]
    inner_m = by_name["inner"]

    assert outer_m.is_async is True
    # outer only has `if not items` (+1) -> total 2, NOT inner's branches!
    assert outer_m.cyclomatic_complexity == 2
    assert outer_m.max_nesting_depth == 1

    # inner has `if val > 0` (+1), `for` (+1), `if i % 2 == 0` (+1) -> total 4
    assert inner_m.cyclomatic_complexity == 4
    assert inner_m.max_nesting_depth == 3


def test_method_parameter_counting_excludes_self_and_cls() -> None:
    src = """
class Svc:
    def inst_method(self, a, b, c, d, e, f):
        pass

    @classmethod
    def cls_method(cls, a, b):
        pass

    @staticmethod
    def stat_method(a, b, c):
        pass
"""
    res = ComplexityAnalyzer().analyze_source(src, "svc.py")
    by_name = {m.name: m for m in res.complexity_metrics}
    assert by_name["inst_method"].parameter_count == 6
    assert by_name["inst_method"].raw_parameter_count == 7
    assert by_name["cls_method"].parameter_count == 2
    assert by_name["cls_method"].raw_parameter_count == 3
    assert by_name["stat_method"].parameter_count == 3


def test_unused_imports_aliases_reexports_all_shadowing_and_init() -> None:
    # 1. Standard, aliased, annotation-used, shadowed, __all__, redundant alias, future
    src = """
from __future__ import annotations
import os
import json as json_lib
import sys
from pathlib import Path
from typing import Dict
from core.models import FunctionInfo as FunctionInfo
from core.parser import CodeParser

__all__ = ["CodeParser"]

def check(os):
    # `os` parameter shadows module `import os`, so module `os` remains unused!
    return os

def build(p: "Path") -> Dict[str, int]:
    return {}
"""
    res = ComplexityAnalyzer().analyze_source(src, "mod.py")
    unused_names = {u.bound_name for u in res.unused_imports}
    # Used/exempt: __future__, Path (string annotation), Dict (annotation),
    # FunctionInfo as FunctionInfo (PEP 484 re-export), CodeParser (__all__)
    # Unused: os (shadowed in check), json_lib, sys
    assert unused_names == {"os", "json_lib", "sys"}

    # 2. __init__.py files exempt re-exports conservatively
    init_res = ComplexityAnalyzer().analyze_source(
        "from .sub import helper\n", "pkg/__init__.py"
    )
    assert init_res.unused_imports == []

    # 3. try/except ImportError probes exempt conservatively
    probe_res = ComplexityAnalyzer().analyze_source(
        "try:\n    import ujson\nexcept ImportError:\n    pass\n", "probe.py"
    )
    assert probe_res.unused_imports == []


def test_complexity_resource_limits_and_syntax_error_isolation() -> None:
    analyzer = ComplexityAnalyzer(QualityConfig(), max_file_size_bytes=25)
    res = analyzer.analyze_files(
        [
            ("big.py", "def f():\n    x = 'more than twenty bytes'\n"),
            ("bad.py", "def broken(:\n    pass\n"),
            ("ok.py", "def ok():\n    return 1\n"),
        ]
    )
    assert res.analyzed_file_count == 1
    assert set(res.failed_files) == {"big.py", "bad.py"}
    assert len(res.complexity_metrics) == 1
