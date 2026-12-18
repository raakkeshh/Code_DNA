"""AST-based static Python code parser for CodeDNA (Module 2).

This module parses Python source code using Python's built-in ``ast`` module
without executing or importing any target repository code. It produces
structured, JSON-serializable models ready for Module 3 (Dependency Graph
Engine).

Module 1 Integration Contract:
    Module 1 (``core/scanner.py``) is currently incomplete in this workspace.
    Once implemented, Module 1 should expose scanned Python files as either:
      1. ``(relative_path, source_code)`` tuples passed to
         ``CodeParser.parse_files(...)``, or
      2. Relative/absolute file paths passed with ``root_dir`` to
         ``CodeParser.parse_files(..., root_dir=...)``.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Protocol, Sequence

from core.models import (
    BatchParseResult,
    ClassInfo,
    FunctionCallInfo,
    FunctionInfo,
    ImportInfo,
    ParameterInfo,
    ParseErrorInfo,
    ParsedFileResult,
    VariableInfo,
)

DEFAULT_MAX_FILE_SIZE_BYTES = 1_048_576  # 1 MiB
DEFAULT_MAX_AST_NODES = 100_000
DEFAULT_MAX_AST_DEPTH = 300


class ScannerFileProtocol(Protocol):
    """Expected interface for scanned file objects produced by Module 1."""

    relative_path: str
    content: str


class ASTComplexityError(Exception):
    """Raised when an AST exceeds configured node count or nesting limits."""


@dataclass(frozen=True, slots=True)
class _ScopeFrame:
    """Internal lexical scope entry tracked during AST traversal."""

    scope_type: str  # "module" | "class" | "function"
    name: str
    qualified_name: str


def normalize_relative_path(file_path: str) -> str:
    """Normalize a file path to forward-slash relative format."""
    normalized = file_path.replace("\\", "/").strip()
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized.lstrip("/") or normalized


def derive_module_name(file_path: str) -> str:
    """Convert a relative Python file path into a dotted module name."""
    normalized = normalize_relative_path(file_path)
    if normalized.endswith(".py"):
        normalized = normalized[:-3]
    parts = [part for part in normalized.split("/") if part]
    if len(parts) > 1 and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts) if parts else "__module__"


def _safe_unparse(node: ast.AST | None) -> str | None:
    """Convert an AST expression node back to source text safely."""
    if node is None:
        return None
    try:
        return ast.unparse(node)
    except Exception:
        return None


def _is_constant_name(name: str) -> bool:
    """Return True if a variable name follows Python's UPPER_CASE convention."""
    return bool(name) and name.isupper() and any(ch.isalpha() for ch in name)


def _check_ast_limits(tree: ast.AST, max_nodes: int, max_depth: int) -> None:
    """Verify AST node count and depth iteratively to avoid recursion crashes."""
    stack: list[tuple[ast.AST, int]] = [(tree, 1)]
    node_count = 0

    while stack:
        current, depth = stack.pop()
        node_count += 1
        if node_count > max_nodes:
            raise ASTComplexityError(
                f"AST node count exceeded limit of {max_nodes} nodes."
            )
        if depth > max_depth:
            raise ASTComplexityError(
                f"AST nesting depth exceeded limit of {max_depth} levels."
            )
        for child in ast.iter_child_nodes(current):
            stack.append((child, depth + 1))


def _decorator_base_name(decorator: ast.AST) -> str | None:
    """Extract the simple identifier of a decorator node if static."""
    if isinstance(decorator, ast.Name):
        return decorator.id
    if isinstance(decorator, ast.Attribute):
        return decorator.attr
    if isinstance(decorator, ast.Call):
        return _decorator_base_name(decorator.func)
    return None


def _extract_parameters(args: ast.arguments) -> list[ParameterInfo]:
    """Extract parameters, type annotations, defaults, and kinds from AST args."""
    parameters: list[ParameterInfo] = []

    positional = list(args.posonlyargs) + list(args.args)
    num_positional = len(positional)
    num_defaults = len(args.defaults)
    default_offset = num_positional - num_defaults

    for index, arg in enumerate(positional):
        kind = (
            "positional_only"
            if index < len(args.posonlyargs)
            else "positional_or_keyword"
        )
        default_node = (
            args.defaults[index - default_offset] if index >= default_offset else None
        )
        parameters.append(
            ParameterInfo(
                name=arg.arg,
                type_annotation=_safe_unparse(arg.annotation),
                default_value=_safe_unparse(default_node),
                kind=kind,
            )
        )

    if args.vararg is not None:
        parameters.append(
            ParameterInfo(
                name=args.vararg.arg,
                type_annotation=_safe_unparse(args.vararg.annotation),
                default_value=None,
                kind="var_positional",
            )
        )

    for arg, default_node in zip(args.kwonlyargs, args.kw_defaults):
        parameters.append(
            ParameterInfo(
                name=arg.arg,
                type_annotation=_safe_unparse(arg.annotation),
                default_value=_safe_unparse(default_node),
                kind="keyword_only",
            )
        )

    if args.kwarg is not None:
        parameters.append(
            ParameterInfo(
                name=args.kwarg.arg,
                type_annotation=_safe_unparse(args.kwarg.annotation),
                default_value=None,
                kind="var_keyword",
            )
        )

    return parameters


class _PythonASTVisitor(ast.NodeVisitor):
    """Single-pass AST visitor extracting CodeDNA entities with scope tracking."""

    def __init__(self, file_path: str, module_name: str) -> None:
        self.file_path = file_path
        self.module_name = module_name

        self.functions: list[FunctionInfo] = []
        self.classes: list[ClassInfo] = []
        self.imports: list[ImportInfo] = []
        self.function_calls: list[FunctionCallInfo] = []
        self.variables: list[VariableInfo] = []

        self._scope_stack: list[_ScopeFrame] = [
            _ScopeFrame(
                scope_type="module",
                name=module_name,
                qualified_name=module_name,
            )
        ]
        self._class_stack: list[ClassInfo] = []

    @property
    def _current_scope(self) -> _ScopeFrame:
        return self._scope_stack[-1]

    def _enclosing_class_scope(self) -> _ScopeFrame | None:
        for frame in reversed(self._scope_stack):
            if frame.scope_type == "class":
                return frame
        return None

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        parent_scope = self._current_scope.qualified_name
        qualified_name = f"{parent_scope}.{node.name}"

        # Decorators, base classes, and keyword args evaluate in enclosing scope.
        for decorator in node.decorator_list:
            self.visit(decorator)
        for base in node.bases:
            self.visit(base)
        for keyword in node.keywords:
            self.visit(keyword.value)

        class_info = ClassInfo(
            name=node.name,
            qualified_name=qualified_name,
            file_path=self.file_path,
            start_line=node.lineno,
            end_line=node.end_lineno or node.lineno,
            parent_classes=[
                text for base in node.bases if (text := _safe_unparse(base)) is not None
            ],
            decorators=[
                text
                for dec in node.decorator_list
                if (text := _safe_unparse(dec)) is not None
            ],
            methods=[],
            class_attributes=[],
            docstring=ast.get_docstring(node),
        )
        self.classes.append(class_info)

        self._scope_stack.append(
            _ScopeFrame(
                scope_type="class",
                name=node.name,
                qualified_name=qualified_name,
            )
        )
        self._class_stack.append(class_info)
        try:
            for stmt in node.body:
                self.visit(stmt)
        finally:
            self._class_stack.pop()
            self._scope_stack.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._handle_function(node, is_async=False)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._handle_function(node, is_async=True)

    def _handle_function(
        self, node: ast.FunctionDef | ast.AsyncFunctionDef, *, is_async: bool
    ) -> None:
        parent_frame = self._current_scope
        parent_scope = parent_frame.qualified_name
        qualified_name = f"{parent_scope}.{node.name}"

        # Decorators and default values evaluate in the enclosing scope.
        for decorator in node.decorator_list:
            self.visit(decorator)
        for default_node in node.args.defaults:
            self.visit(default_node)
        for kw_default in node.args.kw_defaults:
            if kw_default is not None:
                self.visit(kw_default)

        decorator_texts = [
            text
            for dec in node.decorator_list
            if (text := _safe_unparse(dec)) is not None
        ]

        method_kind: str | None = None
        if parent_frame.scope_type == "class":
            simple_decorators = {
                name
                for dec in node.decorator_list
                if (name := _decorator_base_name(dec)) is not None
            }
            if "staticmethod" in simple_decorators:
                method_kind = "staticmethod"
            elif "classmethod" in simple_decorators:
                method_kind = "classmethod"
            else:
                method_kind = "instance"

            if self._class_stack:
                self._class_stack[-1].methods.append(qualified_name)

        func_info = FunctionInfo(
            name=node.name,
            qualified_name=qualified_name,
            file_path=self.file_path,
            start_line=node.lineno,
            end_line=node.end_lineno or node.lineno,
            parameters=_extract_parameters(node.args),
            return_type=_safe_unparse(node.returns),
            decorators=decorator_texts,
            docstring=ast.get_docstring(node),
            parent_scope=parent_scope,
            is_async=is_async,
            method_kind=method_kind,
        )
        self.functions.append(func_info)

        self._scope_stack.append(
            _ScopeFrame(
                scope_type="function",
                name=node.name,
                qualified_name=qualified_name,
            )
        )
        try:
            for stmt in node.body:
                self.visit(stmt)
        finally:
            self._scope_stack.pop()

    def visit_Import(self, node: ast.Import) -> None:
        current_scope = self._current_scope.qualified_name
        for alias in node.names:
            self.imports.append(
                ImportInfo(
                    module=alias.name,
                    symbol=None,
                    alias=alias.asname,
                    import_type="import",
                    relative_level=0,
                    file_path=self.file_path,
                    line_number=node.lineno,
                    scope=current_scope,
                )
            )

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        current_scope = self._current_scope.qualified_name
        for alias in node.names:
            self.imports.append(
                ImportInfo(
                    module=node.module,
                    symbol=alias.name,
                    alias=alias.asname,
                    import_type="from_import",
                    relative_level=node.level,
                    file_path=self.file_path,
                    line_number=node.lineno,
                    scope=current_scope,
                )
            )

    def visit_Call(self, node: ast.Call) -> None:
        caller_qname = self._current_scope.qualified_name
        callee_name, call_type, resolution_status = self._classify_call(node.func)

        self.function_calls.append(
            FunctionCallInfo(
                caller_qualified_name=caller_qname,
                callee_name=callee_name,
                file_path=self.file_path,
                line_number=node.lineno,
                call_type=call_type,
                resolution_status=resolution_status,
            )
        )
        # Continue visiting chained base calls and call arguments.
        self.generic_visit(node)

    def _classify_call(self, func_node: ast.AST) -> tuple[str, str, str]:
        if isinstance(func_node, ast.Name):
            return func_node.id, "function_call", "unresolved"

        if isinstance(func_node, ast.Attribute):
            callee_text = _safe_unparse(func_node) or f"<attr>.{func_node.attr}"
            value = func_node.value
            if (
                isinstance(value, ast.Name)
                and value.id in ("self", "cls")
                and self._enclosing_class_scope() is not None
            ):
                return callee_text, "method_call", "unresolved"
            if isinstance(value, (ast.Name, ast.Attribute)):
                return callee_text, "attribute_call", "unresolved"
            if isinstance(value, ast.Call):
                return callee_text, "chained_call", "dynamic"
            return callee_text, "dynamic_call", "dynamic"

        callee_text = _safe_unparse(func_node) or "<dynamic>"
        return callee_text, "dynamic_call", "dynamic"

    def visit_Assign(self, node: ast.Assign) -> None:
        for target in node.targets:
            self._record_assignment_target(
                target=target,
                line_number=node.lineno,
                type_annotation=None,
                is_annotated=False,
            )
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self._record_assignment_target(
            target=node.target,
            line_number=node.lineno,
            type_annotation=_safe_unparse(node.annotation),
            is_annotated=True,
        )
        self.generic_visit(node)

    def _record_assignment_target(
        self,
        target: ast.AST,
        line_number: int,
        type_annotation: str | None,
        is_annotated: bool,
    ) -> None:
        if isinstance(target, ast.Name):
            scope_frame = self._current_scope
            is_constant = (
                scope_frame.scope_type in ("module", "class")
                and _is_constant_name(target.id)
            )
            if (
                scope_frame.scope_type == "class"
                and self._class_stack
                and target.id not in self._class_stack[-1].class_attributes
            ):
                self._class_stack[-1].class_attributes.append(target.id)

            self.variables.append(
                VariableInfo(
                    name=target.id,
                    qualified_name=f"{scope_frame.qualified_name}.{target.id}",
                    scope=scope_frame.qualified_name,
                    scope_type=scope_frame.scope_type,
                    file_path=self.file_path,
                    line_number=line_number,
                    type_annotation=type_annotation,
                    is_constant=is_constant,
                    is_annotated=is_annotated,
                )
            )
            return

        if isinstance(target, ast.Attribute):
            if (
                isinstance(target.value, ast.Name)
                and target.value.id == "self"
                and (class_frame := self._enclosing_class_scope()) is not None
            ):
                self.variables.append(
                    VariableInfo(
                        name=target.attr,
                        qualified_name=f"{class_frame.qualified_name}.{target.attr}",
                        scope=class_frame.qualified_name,
                        scope_type="instance",
                        file_path=self.file_path,
                        line_number=line_number,
                        type_annotation=type_annotation,
                        is_constant=False,
                        is_annotated=is_annotated,
                    )
                )
            return

        if isinstance(target, (ast.Tuple, ast.List)):
            for element in target.elts:
                self._record_assignment_target(
                    target=element,
                    line_number=line_number,
                    type_annotation=None,
                    is_annotated=False,
                )


class CodeParser:
    """Static Python AST parser with resource limits and fault isolation."""

    def __init__(
        self,
        max_file_size_bytes: int = DEFAULT_MAX_FILE_SIZE_BYTES,
        max_ast_nodes: int = DEFAULT_MAX_AST_NODES,
        max_ast_depth: int = DEFAULT_MAX_AST_DEPTH,
    ) -> None:
        if max_file_size_bytes <= 0:
            raise ValueError("max_file_size_bytes must be a positive integer.")
        if max_ast_nodes <= 0:
            raise ValueError("max_ast_nodes must be a positive integer.")
        if max_ast_depth <= 0:
            raise ValueError("max_ast_depth must be a positive integer.")

        self.max_file_size_bytes = max_file_size_bytes
        self.max_ast_nodes = max_ast_nodes
        self.max_ast_depth = max_ast_depth

    def parse_source(self, source: str, file_path: str) -> ParsedFileResult:
        """Parse raw Python source code without executing or importing it."""
        normalized_path = normalize_relative_path(file_path)
        module_name = derive_module_name(normalized_path)

        source_bytes = len(source.encode("utf-8", errors="replace"))
        if source_bytes > self.max_file_size_bytes:
            return self._error_result(
                file_path=normalized_path,
                module_name=module_name,
                error_type="FileSizeLimitError",
                message=(
                    f"Source size ({source_bytes} bytes) exceeds limit of "
                    f"{self.max_file_size_bytes} bytes."
                ),
            )

        if not source.strip():
            return ParsedFileResult(
                file_path=normalized_path,
                module_name=module_name,
                status="success",
            )

        try:
            tree = ast.parse(source, filename=normalized_path, type_comments=False)
            _check_ast_limits(
                tree,
                max_nodes=self.max_ast_nodes,
                max_depth=self.max_ast_depth,
            )
            visitor = _PythonASTVisitor(
                file_path=normalized_path,
                module_name=module_name,
            )
            visitor.visit(tree)
        except SyntaxError as exc:
            return self._error_result(
                file_path=normalized_path,
                module_name=module_name,
                error_type="SyntaxError",
                message=exc.msg or str(exc),
                line_number=exc.lineno,
                column_offset=exc.offset,
            )
        except ASTComplexityError as exc:
            return self._error_result(
                file_path=normalized_path,
                module_name=module_name,
                error_type="ASTComplexityError",
                message=str(exc),
            )
        except RecursionError:
            return self._error_result(
                file_path=normalized_path,
                module_name=module_name,
                error_type="RecursionError",
                message="Source nesting exceeded Python AST recursion limit.",
            )
        except ValueError as exc:
            return self._error_result(
                file_path=normalized_path,
                module_name=module_name,
                error_type="ValueError",
                message=str(exc),
            )

        return ParsedFileResult(
            file_path=normalized_path,
            module_name=module_name,
            status="success",
            functions=visitor.functions,
            classes=visitor.classes,
            imports=visitor.imports,
            function_calls=visitor.function_calls,
            variables=visitor.variables,
            errors=[],
        )

    def parse_file(
        self,
        file_path: str | Path,
        root_dir: str | Path | None = None,
    ) -> ParsedFileResult:
        """Read and parse a Python file from disk safely."""
        target = Path(file_path)
        if root_dir is not None:
            resolved_root = Path(root_dir).resolve()
            candidate = target if target.is_absolute() else (resolved_root / target)
            try:
                resolved_target = candidate.resolve()
                rel_path = resolved_target.relative_to(resolved_root)
            except (OSError, ValueError):
                unsafe_display = normalize_relative_path(str(target))
                return self._error_result(
                    file_path=unsafe_display,
                    module_name=derive_module_name(unsafe_display),
                    error_type="PathTraversalError",
                    message=(
                        f"Access denied: '{file_path}' resolves outside root directory '{root_dir}'."
                    ),
                )
            display_path = normalize_relative_path(str(rel_path))
            target_to_read = resolved_target
        else:
            display_path = normalize_relative_path(str(target))
            target_to_read = target

        module_name = derive_module_name(display_path)

        try:
            file_size = target_to_read.stat().st_size
            if file_size > self.max_file_size_bytes:
                return self._error_result(
                    file_path=display_path,
                    module_name=module_name,
                    error_type="FileSizeLimitError",
                    message=(
                        f"File size ({file_size} bytes) exceeds limit of "
                        f"{self.max_file_size_bytes} bytes."
                    ),
                )
            source = target_to_read.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            return self._error_result(
                file_path=display_path,
                module_name=module_name,
                error_type="UnicodeDecodeError",
                message=f"File is not valid UTF-8 text: {exc}",
            )
        except OSError as exc:
            return self._error_result(
                file_path=display_path,
                module_name=module_name,
                error_type=type(exc).__name__,
                message=str(exc),
            )

        return self.parse_source(source=source, file_path=display_path)

    def parse_files(
        self,
        items: Iterable[tuple[str, str] | str | Path | ScannerFileProtocol],
        root_dir: str | Path | None = None,
    ) -> BatchParseResult:
        """Parse multiple files sequentially, isolating errors per file."""
        results: list[ParsedFileResult] = []
        succeeded = 0
        failed = 0

        for item in items:
            if isinstance(item, tuple) and len(item) == 2:
                rel_path, source = item
                result = self.parse_source(source=source, file_path=rel_path)
            elif hasattr(item, "relative_path") and hasattr(item, "content"):
                result = self.parse_source(
                    source=item.content,
                    file_path=item.relative_path,
                )
            else:
                result = self.parse_file(file_path=item, root_dir=root_dir)

            results.append(result)
            if result.status == "success":
                succeeded += 1
            else:
                failed += 1

        return BatchParseResult(
            total_files=len(results),
            succeeded_files=succeeded,
            failed_files=failed,
            files=results,
        )

    @staticmethod
    def _error_result(
        *,
        file_path: str,
        module_name: str,
        error_type: str,
        message: str,
        line_number: int | None = None,
        column_offset: int | None = None,
    ) -> ParsedFileResult:
        return ParsedFileResult(
            file_path=file_path,
            module_name=module_name,
            status="error",
            errors=[
                ParseErrorInfo(
                    error_type=error_type,
                    message=message,
                    file_path=file_path,
                    line_number=line_number,
                    column_offset=column_offset,
                )
            ],
        )


def parse_source(
    source: str,
    file_path: str,
    *,
    max_file_size_bytes: int = DEFAULT_MAX_FILE_SIZE_BYTES,
) -> ParsedFileResult:
    """Convenience function to parse Python source text with default settings."""
    return CodeParser(max_file_size_bytes=max_file_size_bytes).parse_source(
        source=source,
        file_path=file_path,
    )


def parse_file(
    file_path: str | Path,
    root_dir: str | Path | None = None,
    *,
    max_file_size_bytes: int = DEFAULT_MAX_FILE_SIZE_BYTES,
) -> ParsedFileResult:
    """Convenience function to parse a Python file from disk with default settings."""
    return CodeParser(max_file_size_bytes=max_file_size_bytes).parse_file(
        file_path=file_path,
        root_dir=root_dir,
    )
