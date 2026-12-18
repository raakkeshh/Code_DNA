"""Comprehensive unit tests for Module 2 (AST-based code parser)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from core.parser import CodeParser, derive_module_name, parse_file, parse_source


FIXTURE_PATH = Path(__file__).resolve().parent / "fixtures" / "sample_code.py"


def test_simple_function_extraction() -> None:
    source = """
def greet():
    return "hello"
"""
    result = parse_source(source, "utils/helpers.py")

    assert result.status == "success"
    assert result.errors == []
    assert len(result.functions) == 1

    fn = result.functions[0]
    assert fn.name == "greet"
    assert fn.qualified_name == "utils.helpers.greet"
    assert fn.file_path == "utils/helpers.py"
    assert fn.start_line == 2
    assert fn.end_line == 3
    assert fn.parameters == []
    assert fn.return_type is None
    assert fn.is_async is False
    assert fn.method_kind is None
    assert fn.parent_scope == "utils.helpers"


def test_function_parameters_defaults_and_return_annotations() -> None:
    source = """
def connect(
    host: str,
    /,
    port: int = 5432,
    *args: str,
    timeout: float = 5.0,
    retries: int,
    **kwargs: object,
) -> dict[str, int] | None:
    return None
"""
    result = parse_source(source, "db/client.py")
    assert result.status == "success"
    fn = result.functions[0]

    assert fn.return_type == "dict[str, int] | None"
    params = {p.name: p for p in fn.parameters}

    assert params["host"].kind == "positional_only"
    assert params["host"].type_annotation == "str"
    assert params["host"].default_value is None

    assert params["port"].kind == "positional_or_keyword"
    assert params["port"].type_annotation == "int"
    assert params["port"].default_value == "5432"

    assert params["args"].kind == "var_positional"
    assert params["args"].type_annotation == "str"

    assert params["timeout"].kind == "keyword_only"
    assert params["timeout"].default_value == "5.0"

    assert params["retries"].kind == "keyword_only"
    assert params["retries"].default_value is None

    assert params["kwargs"].kind == "var_keyword"
    assert params["kwargs"].type_annotation == "object"


def test_classes_and_method_kinds() -> None:
    source = """
class UserManager:
    \"\"\"Manages user lifecycle.\"\"\"
    role = "member"

    def login(self, username: str) -> bool:
        return True

    @classmethod
    def from_config(cls, cfg: dict) -> "UserManager":
        return cls()

    @staticmethod
    def hash_password(raw: str) -> str:
        return raw
"""
    result = parse_source(source, "services/users.py")
    assert result.status == "success"
    assert len(result.classes) == 1

    cls = result.classes[0]
    assert cls.name == "UserManager"
    assert cls.qualified_name == "services.users.UserManager"
    assert cls.docstring == "Manages user lifecycle."
    assert cls.class_attributes == ["role"]
    assert cls.methods == [
        "services.users.UserManager.login",
        "services.users.UserManager.from_config",
        "services.users.UserManager.hash_password",
    ]

    methods_by_name = {fn.name: fn for fn in result.functions}
    assert methods_by_name["login"].method_kind == "instance"
    assert methods_by_name["from_config"].method_kind == "classmethod"
    assert methods_by_name["hash_password"].method_kind == "staticmethod"


def test_class_inheritance() -> None:
    source = """
class Mixin:
    pass

class BaseRepo:
    pass

class GitHubRepo(BaseRepo, Mixin):
    pass
"""
    result = parse_source(source, "core/models_demo.py")
    assert result.status == "success"
    classes = {c.name: c for c in result.classes}
    assert classes["GitHubRepo"].parent_classes == ["BaseRepo", "Mixin"]
    assert classes["BaseRepo"].parent_classes == []


def test_standard_and_aliased_imports() -> None:
    source = """
import os
import numpy as np
from pathlib import Path
from core.repository import clone_repository as clone_repo
"""
    result = parse_source(source, "app.py")
    assert result.status == "success"
    assert len(result.imports) == 4

    imp0, imp1, imp2, imp3 = result.imports
    assert (imp0.module, imp0.symbol, imp0.alias, imp0.import_type, imp0.relative_level) == (
        "os",
        None,
        None,
        "import",
        0,
    )
    assert (imp1.module, imp1.symbol, imp1.alias, imp1.import_type, imp1.relative_level) == (
        "numpy",
        None,
        "np",
        "import",
        0,
    )
    assert (imp2.module, imp2.symbol, imp2.alias, imp2.import_type, imp2.relative_level) == (
        "pathlib",
        "Path",
        None,
        "from_import",
        0,
    )
    assert (imp3.module, imp3.symbol, imp3.alias, imp3.import_type, imp3.relative_level) == (
        "core.repository",
        "clone_repository",
        "clone_repo",
        "from_import",
        0,
    )


def test_relative_imports() -> None:
    source = """
from .scanner import scan_files
from .. import config
from ...shared.utils import helper as h
"""
    result = parse_source(source, "core/sub/mod.py")
    assert result.status == "success"
    assert len(result.imports) == 3

    rel1, rel2, rel3 = result.imports
    assert (rel1.module, rel1.symbol, rel1.relative_level) == ("scanner", "scan_files", 1)
    assert (rel2.module, rel2.symbol, rel2.relative_level) == (None, "config", 2)
    assert (rel3.module, rel3.symbol, rel3.alias, rel3.relative_level) == (
        "shared.utils",
        "helper",
        "h",
        3,
    )


def test_function_and_method_calls() -> None:
    source = """
import os

class Service:
    def authenticate(self):
        return True

    def run(self):
        validate_user()
        self.authenticate()
        database.connect()
        os.path.exists("x")

validate_user()
"""
    result = parse_source(source, "services/auth.py")
    assert result.status == "success"

    calls = [(c.caller_qualified_name, c.callee_name, c.call_type, c.resolution_status) for c in result.function_calls]
    assert ("services.auth.Service.run", "validate_user", "function_call", "unresolved") in calls
    assert ("services.auth.Service.run", "self.authenticate", "method_call", "unresolved") in calls
    assert ("services.auth.Service.run", "database.connect", "attribute_call", "unresolved") in calls
    assert ("services.auth.Service.run", "os.path.exists", "attribute_call", "unresolved") in calls
    assert ("services.auth", "validate_user", "function_call", "unresolved") in calls


def test_nested_functions_and_scopes() -> None:
    source = """
def outer(x: int) -> int:
    local_var = x + 1

    def inner(y: int) -> int:
        inner_var = y * 2
        return inner_var + local_var

    return inner(3)
"""
    result = parse_source(source, "nested.py")
    assert result.status == "success"

    funcs = {f.qualified_name: f for f in result.functions}
    assert "nested.outer" in funcs
    assert "nested.outer.inner" in funcs
    assert funcs["nested.outer"].parent_scope == "nested"
    assert funcs["nested.outer.inner"].parent_scope == "nested.outer"

    vars_by_qname = {v.qualified_name: v for v in result.variables}
    assert vars_by_qname["nested.outer.local_var"].scope == "nested.outer"
    assert vars_by_qname["nested.outer.inner.inner_var"].scope == "nested.outer.inner"


def test_async_functions() -> None:
    source = """
async def fetch_data(url: str) -> bytes:
    return b""

class AsyncClient:
    async def get(self, path: str) -> str:
        return path
"""
    result = parse_source(source, "net/client.py")
    assert result.status == "success"

    funcs = {f.name: f for f in result.functions}
    assert funcs["fetch_data"].is_async is True
    assert funcs["fetch_data"].method_kind is None
    assert funcs["get"].is_async is True
    assert funcs["get"].method_kind == "instance"


def test_decorators_and_docstrings() -> None:
    source = """
@dataclass(frozen=True)
class Config:
    \"\"\"App configuration.\"\"\"
    debug: bool = False

@route("/health")
def health() -> str:
    \"\"\"Health endpoint.\"\"\"
    return "ok"
"""
    result = parse_source(source, "api.py")
    assert result.status == "success"

    cls = result.classes[0]
    assert cls.decorators == ["dataclass(frozen=True)"]
    assert cls.docstring == "App configuration."

    fn = result.functions[0]
    assert fn.decorators == ["route('/health')"]
    assert fn.docstring == "Health endpoint."

    # Decorator call should be attributed to enclosing module scope, not inside health()
    calls = [(c.caller_qualified_name, c.callee_name) for c in result.function_calls]
    assert ("api", "dataclass") in calls
    assert ("api", "route") in calls


def test_variable_assignments() -> None:
    source = """
MAX_RETRIES: int = 5
TIMEOUT = 10
host = "localhost"
a, b = 1, 2

class Server:
    DEFAULT_PORT: int = 8080
    protocol = "http"

    def __init__(self, port: int) -> None:
        self.port: int = port
        self.started = False
        temp_flag = True
"""
    result = parse_source(source, "server.py")
    assert result.status == "success"

    by_key = {(v.qualified_name, v.scope_type): v for v in result.variables}

    max_retries = by_key[("server.MAX_RETRIES", "module")]
    assert max_retries.is_constant is True
    assert max_retries.is_annotated is True
    assert max_retries.type_annotation == "int"

    assert by_key[("server.TIMEOUT", "module")].is_constant is True
    assert by_key[("server.host", "module")].is_constant is False
    assert ("server.a", "module") in by_key
    assert ("server.b", "module") in by_key

    assert by_key[("server.Server.DEFAULT_PORT", "class")].is_constant is True
    assert by_key[("server.Server.protocol", "class")].is_constant is False

    inst_port = by_key[("server.Server.port", "instance")]
    assert inst_port.is_annotated is True
    assert inst_port.type_annotation == "int"
    assert ("server.Server.started", "instance") in by_key

    assert ("server.Server.__init__.temp_flag", "function") in by_key


def test_empty_and_comment_only_files() -> None:
    empty_res = parse_source("", "empty.py")
    assert empty_res.status == "success"
    assert empty_res.functions == []
    assert empty_res.classes == []
    assert empty_res.errors == []

    comment_res = parse_source("# just a comment\n\n", "comments.py")
    assert comment_res.status == "success"
    assert comment_res.errors == []


def test_invalid_syntax_and_batch_fault_isolation() -> None:
    parser = CodeParser()
    batch = parser.parse_files(
        [
            ("bad.py", "def broken(:\n    pass\n"),
            ("good.py", "def ok() -> int:\n    return 1\n"),
        ]
    )

    assert batch.total_files == 2
    assert batch.failed_files == 1
    assert batch.succeeded_files == 1

    bad, good = batch.files
    assert bad.status == "error"
    assert len(bad.errors) == 1
    assert bad.errors[0].error_type == "SyntaxError"
    assert bad.errors[0].line_number == 1

    assert good.status == "success"
    assert len(good.functions) == 1
    assert good.functions[0].name == "ok"


def test_duplicate_function_names_in_different_scopes() -> None:
    source = """
def process():
    def helper():
        pass
    helper()

class Alpha:
    def process(self):
        pass

class Beta:
    def process(self):
        pass
"""
    result = parse_source(source, "dup.py")
    assert result.status == "success"
    qnames = [f.qualified_name for f in result.functions]
    assert qnames == [
        "dup.process",
        "dup.process.helper",
        "dup.Alpha.process",
        "dup.Beta.process",
    ]
    assert len(set(qnames)) == 4


def test_unresolved_and_dynamic_function_calls() -> None:
    source = """
def dispatch(handlers, key):
    handlers[key]()
    get_factory()()
    get_client().fetch()
    (lambda x: x + 1)(5)
"""
    result = parse_source(source, "dynamic.py")
    assert result.status == "success"

    calls = {(c.callee_name, c.call_type, c.resolution_status) for c in result.function_calls}
    assert ("handlers[key]", "dynamic_call", "dynamic") in calls
    assert ("get_factory()", "dynamic_call", "dynamic") in calls
    assert ("get_factory", "function_call", "unresolved") in calls
    assert ("get_client().fetch", "chained_call", "dynamic") in calls
    assert ("get_client", "function_call", "unresolved") in calls
    assert ("lambda x: x + 1", "dynamic_call", "dynamic") in calls


def test_json_serialization_and_fixture_file() -> None:
    root = FIXTURE_PATH.parents[2]
    result = parse_file(FIXTURE_PATH, root_dir=root)
    assert result.status == "success"
    assert result.file_path == "tests/fixtures/sample_code.py"

    raw_json = result.to_json(indent=2)
    decoded = json.loads(raw_json)
    expected_keys = {
        "file_path",
        "module_name",
        "status",
        "functions",
        "classes",
        "imports",
        "function_calls",
        "variables",
        "errors",
    }
    assert set(decoded.keys()) == expected_keys
    assert decoded["status"] == "success"
    assert any(fn["is_async"] for fn in decoded["functions"])


def test_safety_no_execution_and_resource_limits(tmp_path: Path) -> None:
    marker_file = tmp_path / "executed.txt"
    dangerous_source = f"""
import pathlib
pathlib.Path({str(marker_file)!r}).write_text("pwned")
eval("1 + 1")
exec("raise RuntimeError('should never run')")
"""
    res = parse_source(dangerous_source, "unsafe.py")
    assert res.status == "success"
    assert not marker_file.exists()

    # Enforce configurable byte size limit
    small_parser = CodeParser(max_file_size_bytes=20)
    oversized = small_parser.parse_source("x = 'this exceeds 20 bytes'\n", "big.py")
    assert oversized.status == "error"
    assert oversized.errors[0].error_type == "FileSizeLimitError"

    # Enforce AST depth and node-count limits without crashing with RecursionError
    shallow_parser = CodeParser(max_ast_depth=5)
    nested_expr = "x = " + "[1, " * 10 + "1" + "]" * 10
    too_deep = shallow_parser.parse_source(nested_expr, "deep.py")
    assert too_deep.status == "error"
    assert too_deep.errors[0].error_type == "ASTComplexityError"

    node_limited_parser = CodeParser(max_ast_nodes=10)
    many_nodes = "\n".join(f"x_{i} = {i}" for i in range(20))
    too_many_nodes = node_limited_parser.parse_source(many_nodes, "nodes.py")
    assert too_many_nodes.status == "error"
    assert too_many_nodes.errors[0].error_type == "ASTComplexityError"


def test_derive_module_name_handles_init_and_windows_paths() -> None:
    assert derive_module_name(r"core\__init__.py") == "core"
    assert derive_module_name("./services/auth.py") == "services.auth"


def test_parse_file_enforces_root_dir_containment(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    inside_file = repo_root / "pkg" / "valid.py"
    inside_file.parent.mkdir()
    inside_file.write_text("def ok() -> int:\n    return 1\n", encoding="utf-8")

    outside_file = tmp_path / "secret.py"
    outside_file.write_text("SECRET = 'leak'\n", encoding="utf-8")

    # Valid relative and absolute paths inside root_dir still succeed.
    rel_res = parse_file("pkg/valid.py", root_dir=repo_root)
    assert rel_res.status == "success"
    assert rel_res.file_path == "pkg/valid.py"

    abs_res = parse_file(inside_file, root_dir=repo_root)
    assert abs_res.status == "success"
    assert abs_res.file_path == "pkg/valid.py"

    # Traversal and outside absolute paths are rejected before reading.
    traversal_res = parse_file("../secret.py", root_dir=repo_root)
    assert traversal_res.status == "error"
    assert traversal_res.errors[0].error_type == "PathTraversalError"
    assert traversal_res.variables == []

    outside_abs_res = parse_file(outside_file, root_dir=repo_root)
    assert outside_abs_res.status == "error"
    assert outside_abs_res.errors[0].error_type == "PathTraversalError"
    assert outside_abs_res.variables == []


def test_import_scope_tracking_regression() -> None:
    source = """
import os

def helper():
    from pathlib import Path
    return Path(".")
"""
    result = parse_source(source, "mod.py")
    assert result.status == "success"
    assert len(result.imports) == 2
    assert result.imports[0].scope == "mod"
    assert result.imports[1].scope == "mod.helper"


