"""Unit tests for Module 3 SymbolTable and conservative SymbolResolver."""

from __future__ import annotations

from core.parser import CodeParser
from core.symbol_resolver import SymbolResolver, SymbolTable


def _parse_map(files: dict[str, str]):
    parser = CodeParser()
    return parser.parse_files([(path, src) for path, src in files.items()])


def test_symbol_table_indexes_and_handles_duplicate_definitions() -> None:
    batch = _parse_map(
        {
            "dup.py": """
if True:
    def compute(x: int) -> int:
        return x + 1
else:
    def compute(x: int) -> int:
        return x + 2
""",
        }
    )
    table = SymbolTable(batch)
    defs = table.functions_by_qname["dup.compute"]
    assert len(defs) == 2
    assert defs[0].node_id != defs[1].node_id
    assert defs[0].start_line != defs[1].start_line


def test_import_resolution_internal_relative_aliased_external_and_missing() -> None:
    batch = _parse_map(
        {
            "pkg/__init__.py": "from .helpers import greet\n",
            "pkg/helpers.py": "def greet(name: str) -> str:\n    return name\n",
            "pkg/sub/worker.py": """
import os
import networkx as nx
from ..helpers import greet as hi
from .missing_mod import nope
from ....too_far import x
""",
        }
    )
    table = SymbolTable(batch)
    resolver = SymbolResolver(table)
    deps = resolver.resolve_all_imports(batch)

    by_line = {(d.file_path, d.line_number): d for d in deps}

    assert by_line[("pkg/__init__.py", 1)].resolution_status == "resolved"
    assert by_line[("pkg/__init__.py", 1)].target_name == "pkg.helpers.greet"

    os_dep = by_line[("pkg/sub/worker.py", 2)]
    assert os_dep.resolution_status == "external"
    assert os_dep.external_kind == "stdlib"

    nx_dep = by_line[("pkg/sub/worker.py", 3)]
    assert nx_dep.resolution_status == "external"
    assert nx_dep.external_kind == "third_party"

    hi_dep = by_line[("pkg/sub/worker.py", 4)]
    assert hi_dep.resolution_status == "resolved"
    assert hi_dep.target_name == "pkg.helpers.greet"

    missing_dep = by_line[("pkg/sub/worker.py", 5)]
    assert missing_dep.resolution_status == "unresolved"
    assert missing_dep.unresolved_record is not None

    escaped_dep = by_line[("pkg/sub/worker.py", 6)]
    assert escaped_dep.resolution_status == "unresolved"
    assert "escapes repository root" in escaped_dep.unresolved_record.reason


def test_ambiguous_module_import_and_ambiguous_call_candidates() -> None:
    batch = _parse_map(
        {
            "pkg.py": "def run(): pass\n",
            "pkg/__init__.py": "def run(): pass\n",
            "caller.py": """
import pkg

def f():
    pass

def f():
    pass

def entry():
    f()
""",
        }
    )
    table = SymbolTable(batch)
    resolver = SymbolResolver(table)
    imp_deps = resolver.resolve_all_imports(batch)
    call_deps = resolver.resolve_all_calls(batch)

    pkg_imp = [d for d in imp_deps if d.file_path == "caller.py"][0]
    assert pkg_imp.resolution_status == "ambiguous"
    assert pkg_imp.unresolved_record is not None
    assert set(pkg_imp.unresolved_record.candidates) == {"pkg.py", "pkg/__init__.py"}

    f_call = [
        d
        for d in call_deps
        if d.file_path == "caller.py" and d.source_qualified_name == "caller.entry"
    ][0]
    assert f_call.resolution_status == "ambiguous"
    assert f_call.unresolved_record is not None
    assert len(f_call.unresolved_record.candidates) == 2


def test_call_resolution_same_module_cross_module_alias_nested_and_shadowing() -> None:
    batch = _parse_map(
        {
            "utils.py": "def normalize(v: str) -> str:\n    return v\n",
            "app.py": """
from utils import normalize as norm
import utils

def local_helper() -> None:
    pass

def outer(local_helper) -> None:
    def inner() -> None:
        norm("a")
        utils.normalize("b")
    inner()
    local_helper()

def real_caller() -> None:
    local_helper()
""",
        }
    )
    table = SymbolTable(batch)
    resolver = SymbolResolver(table)
    resolver.resolve_all_imports(batch)
    calls = resolver.resolve_all_calls(batch)

    by_caller_line = {(c.source_qualified_name, c.line_number): c for c in calls}

    # Inside nested function `inner`
    norm_call = by_caller_line[("app.outer.inner", 10)]
    assert norm_call.resolution_status == "resolved"
    assert norm_call.target_name == "utils.normalize"

    mod_attr_call = by_caller_line[("app.outer.inner", 11)]
    assert mod_attr_call.resolution_status == "resolved"
    assert mod_attr_call.target_name == "utils.normalize"

    # Outer calls nested function `inner`
    inner_call = by_caller_line[("app.outer", 12)]
    assert inner_call.resolution_status == "resolved"
    assert inner_call.target_name == "app.outer.inner"

    # Parameter `local_helper` shadows module function `local_helper`!
    shadowed = by_caller_line[("app.outer", 13)]
    assert shadowed.resolution_status == "unresolved"
    assert "shadowed" in shadowed.unresolved_record.reason.lower()

    # Unshadowed call resolves cleanly
    real_call = by_caller_line[("app.real_caller", 16)]
    assert real_call.resolution_status == "resolved"
    assert real_call.target_name == "app.local_helper"


def test_self_cls_and_conservative_method_resolution() -> None:
    batch = _parse_map(
        {
            "models.py": """
class Base:
    def save(self) -> None:
        pass

class Child(Base):
    def validate(self) -> None:
        pass

    @classmethod
    def build(cls) -> "Child":
        return cls()

    def run(self) -> None:
        self.validate()
        self.save()
        Child.build()
        unknown_obj.validate()
""",
        }
    )
    table = SymbolTable(batch)
    resolver = SymbolResolver(table)
    resolver.resolve_all_imports(batch)
    resolver.resolve_all_inheritance(batch)
    calls = resolver.resolve_all_calls(batch)

    by_line = {c.line_number: c for c in calls}
    assert by_line[15].resolution_status == "resolved"
    assert by_line[15].target_name == "models.Child.validate"

    # Inherited method resolution via Base
    assert by_line[16].resolution_status == "heuristic"
    assert by_line[16].confidence_category == "class_hierarchy_match"
    assert by_line[16].target_name == "models.Base.save"

    assert by_line[17].resolution_status == "resolved"
    assert by_line[17].target_name == "models.Child.build"

    # Do NOT resolve `unknown_obj.validate()` merely because a method named `validate` exists!
    assert by_line[18].resolution_status == "unresolved"
    assert by_line[18].target_node_id is None


def test_dynamic_calls_are_explicitly_classified() -> None:
    batch = _parse_map(
        {
            "dyn.py": """
def dispatch(obj, method_name, handlers, key):
    getattr(obj, method_name)()
    handlers[key]()
    factory().run()
""",
        }
    )
    table = SymbolTable(batch)
    resolver = SymbolResolver(table)
    calls = resolver.resolve_all_calls(batch)

    dyn_targets = {
        c.unresolved_record.target_expression: c.resolution_status
        for c in calls
        if c.unresolved_record is not None
    }
    assert dyn_targets["getattr(obj, method_name)"] == "dynamic"
    assert dyn_targets["handlers[key]"] == "dynamic"
    assert dyn_targets["factory().run"] == "dynamic"


def test_monorepo_source_root_imports_resolve_cleanly() -> None:
    batch = _parse_map(
        {
            "backend/app/__init__.py": "",
            "backend/app/services/__init__.py": "",
            "backend/app/services/storage_service.py": (
                "class StorageService:\n"
                "    def save_file(self, path: str) -> str:\n"
                "        return path\n"
            ),
            "backend/app/routers/files.py": (
                "from app.services.storage_service import StorageService\n\n"
                "def upload_endpoint(path: str, svc: StorageService) -> str:\n"
                "    tmp = StorageService()\n"
                "    return svc.save_file(path)\n"
            ),
        }
    )
    table = SymbolTable(batch)
    resolver = SymbolResolver(table)
    imp_deps = resolver.resolve_all_imports(batch)
    call_deps = resolver.resolve_all_calls(batch)

    router_imp = [d for d in imp_deps if d.file_path == "backend/app/routers/files.py"][0]
    assert router_imp.resolution_status == "resolved"
    assert router_imp.is_external is False
    assert router_imp.target_name == "backend.app.services.storage_service.StorageService"

    call_targets = {(d.file_path, d.target_name): d.resolution_status for d in call_deps}
    assert call_targets[("backend/app/routers/files.py", "backend.app.services.storage_service.StorageService")] == "resolved"
    assert call_targets[("backend/app/routers/files.py", "backend.app.services.storage_service.StorageService.save_file")] == "heuristic"
