"""AST-based cyclomatic complexity, size, nesting, and unused-import analysis (Module 5).

Cyclomatic Complexity Counting Convention (Baseline = 1):
    Every function, method, or async function starts at complexity 1 (the main
    execution path). Each independent branching/decision construct inside that
    function's own body (excluding nested functions and nested classes) adds:
        - ``if`` and each ``elif`` (``ast.If``): +1
        - ``for`` / ``async for`` / ``while`` loop: +1
        - Conditional expression (``a if cond else b`` / ``ast.IfExp``): +1
        - Boolean operator (``and`` / ``or``): +(len(values) - 1)
        - Exception handler (``except ...:``): +1
        - Comprehension filter (each ``if`` clause in a comprehension): +1
        - Pattern matching ``match/case``: +1 per conditional/pattern case
          (an unconditional wildcard ``case _:`` adds 0)

    Nested functions and methods are scored independently so enclosing functions
    do not inherit inner branch counts.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
from typing import Iterable

from core.models import ComplexityMetric, QualityConfig
from core.parser import (
    ASTComplexityError,
    DEFAULT_MAX_AST_DEPTH,
    DEFAULT_MAX_AST_NODES,
    DEFAULT_MAX_FILE_SIZE_BYTES,
    _check_ast_limits,
    derive_module_name,
    normalize_relative_path,
)


@dataclass(slots=True)
class UnusedImportCandidate:
    """Represents a potentially unused import identified via scope-aware AST analysis."""

    bound_name: str
    import_expression: str
    file_path: str
    line_number: int
    scope: str
    reason: str

    def to_dict(self) -> dict[str, object]:
        return {
            "bound_name": self.bound_name,
            "import_expression": self.import_expression,
            "file_path": self.file_path,
            "line_number": self.line_number,
            "scope": self.scope,
            "reason": self.reason,
        }


@dataclass(slots=True)
class SourceQualityResult:
    """Combined AST complexity and unused-import output across scanned files."""

    complexity_metrics: list[ComplexityMetric] = field(default_factory=list)
    unused_imports: list[UnusedImportCandidate] = field(default_factory=list)
    exported_symbols_by_file: dict[str, set[str]] = field(default_factory=dict)
    decorated_symbols_by_file: dict[str, set[str]] = field(default_factory=dict)
    analyzed_file_count: int = 0
    failed_files: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _categorize_complexity(score: int, config: QualityConfig) -> str:
    if score <= config.low_complexity_max:
        return "low"
    if score <= config.moderate_complexity_max:
        return "moderate"
    if score <= config.high_complexity_max:
        return "high"
    return "very_high"


def _decorator_simple_name(decorator: ast.AST) -> str | None:
    if isinstance(decorator, ast.Name):
        return decorator.id
    if isinstance(decorator, ast.Attribute):
        return decorator.attr
    if isinstance(decorator, ast.Call):
        return _decorator_simple_name(decorator.func)
    return None


def _count_parameters(
    args: ast.arguments,
    method_kind: str | None,
) -> tuple[int, int]:
    """Return ``(effective_parameter_count, raw_parameter_count)``."""
    raw_count = (
        len(args.posonlyargs)
        + len(args.args)
        + len(args.kwonlyargs)
        + (1 if args.vararg is not None else 0)
        + (1 if args.kwarg is not None else 0)
    )
    first_positional = (
        args.posonlyargs[0].arg
        if args.posonlyargs
        else (args.args[0].arg if args.args else None)
    )
    effective = raw_count
    if method_kind == "instance" and first_positional == "self":
        effective = max(0, effective - 1)
    elif method_kind == "classmethod" and first_positional == "cls":
        effective = max(0, effective - 1)
    return effective, raw_count


def _is_irrefutable_wildcard_case(case_node: ast.match_case) -> bool:
    """Return True if ``case _:`` has no guard and matches unconditionally."""
    if case_node.guard is not None:
        return False
    pattern = case_node.pattern
    return isinstance(pattern, ast.MatchAs) and pattern.pattern is None and pattern.name is None


class _FunctionBodyAnalyzer(ast.NodeVisitor):
    """Analyzes a single function body without descending into nested defs/classes."""

    def __init__(self) -> None:
        self.decision_breakdown: dict[str, int] = {
            "if_elif": 0,
            "for_while": 0,
            "if_exp": 0,
            "bool_op": 0,
            "except_handler": 0,
            "comprehension_if": 0,
            "match_case": 0,
        }
        self.statement_count = 0
        self.max_nesting_depth = 0
        self._current_depth = 0

    def analyze_body(self, body: list[ast.stmt]) -> None:
        for stmt in body:
            self.visit(stmt)

    def _enter_block(self, stmts: list[ast.stmt]) -> None:
        self._current_depth += 1
        if self._current_depth > self.max_nesting_depth:
            self.max_nesting_depth = self._current_depth
        try:
            for stmt in stmts:
                self.visit(stmt)
        finally:
            self._current_depth -= 1

    def visit(self, node: ast.AST) -> None:
        if isinstance(node, ast.stmt):
            self.statement_count += 1
        super().visit(node)

    # Stop at nested boundaries so inner complexity stays isolated.
    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        return

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        return

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        return

    def visit_If(self, node: ast.If) -> None:
        self.decision_breakdown["if_elif"] += 1
        self.visit(node.test)
        self._enter_block(node.body)

        if node.orelse:
            if len(node.orelse) == 1 and isinstance(node.orelse[0], ast.If):
                # `elif` stays at the same nesting level as its parent `if`.
                self.visit(node.orelse[0])
            else:
                self._enter_block(node.orelse)

    def visit_For(self, node: ast.For) -> None:
        self.decision_breakdown["for_while"] += 1
        self.visit(node.target)
        self.visit(node.iter)
        self._enter_block(node.body)
        if node.orelse:
            self._enter_block(node.orelse)

    def visit_AsyncFor(self, node: ast.AsyncFor) -> None:
        self.decision_breakdown["for_while"] += 1
        self.visit(node.target)
        self.visit(node.iter)
        self._enter_block(node.body)
        if node.orelse:
            self._enter_block(node.orelse)

    def visit_While(self, node: ast.While) -> None:
        self.decision_breakdown["for_while"] += 1
        self.visit(node.test)
        self._enter_block(node.body)
        if node.orelse:
            self._enter_block(node.orelse)

    def visit_With(self, node: ast.With) -> None:
        for item in node.items:
            self.visit(item)
        self._enter_block(node.body)

    def visit_AsyncWith(self, node: ast.AsyncWith) -> None:
        for item in node.items:
            self.visit(item)
        self._enter_block(node.body)

    def visit_Try(self, node: ast.Try) -> None:
        self._enter_block(node.body)
        for handler in node.handlers:
            self.visit(handler)
        if node.orelse:
            self._enter_block(node.orelse)
        if node.finalbody:
            self._enter_block(node.finalbody)

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        self.decision_breakdown["except_handler"] += 1
        if node.type is not None:
            self.visit(node.type)
        self._enter_block(node.body)

    def visit_IfExp(self, node: ast.IfExp) -> None:
        self.decision_breakdown["if_exp"] += 1
        self.generic_visit(node)

    def visit_BoolOp(self, node: ast.BoolOp) -> None:
        if len(node.values) > 1:
            self.decision_breakdown["bool_op"] += len(node.values) - 1
        self.generic_visit(node)

    def visit_comprehension(self, node: ast.comprehension) -> None:
        if node.ifs:
            self.decision_breakdown["comprehension_if"] += len(node.ifs)
        self.generic_visit(node)

    def visit_Match(self, node: ast.Match) -> None:
        self.visit(node.subject)
        for case_node in node.cases:
            if not _is_irrefutable_wildcard_case(case_node):
                self.decision_breakdown["match_case"] += 1
            if case_node.guard is not None:
                self.visit(case_node.guard)
            self._enter_block(case_node.body)


# Support Python 3.11 ExceptionGroup ``try ... except*`` (`ast.TryStar`) if present.
if hasattr(ast, "TryStar"):
    def _visit_TryStar(self: _FunctionBodyAnalyzer, node: ast.AST) -> None:
        self._enter_block(getattr(node, "body", []))
        for handler in getattr(node, "handlers", []):
            self.visit(handler)
        if getattr(node, "orelse", None):
            self._enter_block(getattr(node, "orelse"))
        if getattr(node, "finalbody", None):
            self._enter_block(getattr(node, "finalbody"))

    _FunctionBodyAnalyzer.visit_TryStar = _visit_TryStar  # type: ignore[attr-defined]


class _ModuleQualityVisitor(ast.NodeVisitor):
    """Collects per-function complexity metrics and module metadata in one pass."""

    def __init__(
        self,
        file_path: str,
        module_name: str,
        config: QualityConfig,
    ) -> None:
        self.file_path = file_path
        self.module_name = module_name
        self.config = config
        self.complexity_metrics: list[ComplexityMetric] = []
        self.decorated_symbols: set[str] = set()
        self.exported_symbols: set[str] = set()
        self._scope_stack: list[tuple[str, str]] = [("module", module_name)]

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        parent_qname = self._scope_stack[-1][1]
        qname = f"{parent_qname}.{node.name}"
        if node.decorator_list:
            self.decorated_symbols.add(qname)

        self._scope_stack.append(("class", qname))
        try:
            for stmt in node.body:
                self.visit(stmt)
        finally:
            self._scope_stack.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._handle_function(node, is_async=False)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._handle_function(node, is_async=True)

    def _handle_function(
        self,
        node: ast.FunctionDef | ast.AsyncFunctionDef,
        *,
        is_async: bool,
    ) -> None:
        parent_type, parent_qname = self._scope_stack[-1]
        qname = f"{parent_qname}.{node.name}"
        if node.decorator_list:
            self.decorated_symbols.add(qname)

        method_kind: str | None = None
        if parent_type == "class":
            dec_names = {
                n for d in node.decorator_list if (n := _decorator_simple_name(d)) is not None
            }
            if "staticmethod" in dec_names:
                method_kind = "staticmethod"
            elif "classmethod" in dec_names:
                method_kind = "classmethod"
            else:
                method_kind = "instance"

        body_analyzer = _FunctionBodyAnalyzer()
        body_analyzer.analyze_body(node.body)

        cyclomatic = 1 + sum(body_analyzer.decision_breakdown.values())
        eff_params, raw_params = _count_parameters(node.args, method_kind)
        end_line = node.end_lineno or node.lineno
        line_span = max(1, (end_line - node.lineno) + 1)

        self.complexity_metrics.append(
            ComplexityMetric(
                name=node.name,
                qualified_name=qname,
                file_path=self.file_path,
                start_line=node.lineno,
                end_line=end_line,
                line_span=line_span,
                statement_count=body_analyzer.statement_count,
                parameter_count=eff_params,
                raw_parameter_count=raw_params,
                max_nesting_depth=body_analyzer.max_nesting_depth,
                cyclomatic_complexity=cyclomatic,
                complexity_category=_categorize_complexity(cyclomatic, self.config),
                decision_breakdown=dict(body_analyzer.decision_breakdown),
                is_async=is_async,
                method_kind=method_kind,
            )
        )

        # Recurse to discover nested functions/classes independently.
        self._scope_stack.append(("function", qname))
        try:
            for stmt in node.body:
                self.visit(stmt)
        finally:
            self._scope_stack.pop()

    def visit_Assign(self, node: ast.Assign) -> None:
        for target in node.targets:
            if isinstance(target, ast.Name) and target.id == "__all__":
                self._extract_all_strings(node.value)
        self.generic_visit(node)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        if isinstance(node.target, ast.Name) and node.target.id == "__all__":
            self._extract_all_strings(node.value)
        self.generic_visit(node)

    def _extract_all_strings(self, expr: ast.AST) -> None:
        if isinstance(expr, (ast.List, ast.Tuple, ast.Set)):
            for elt in expr.elts:
                if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                    self.exported_symbols.add(elt.value)


@dataclass(slots=True)
class _TrackedImport:
    bound_name: str
    import_expression: str
    line_number: int
    scope_qname: str
    used: bool = False


@dataclass(slots=True)
class _ImportScopeFrame:
    scope_qname: str
    scope_type: str  # "module" | "class" | "function"
    imports_by_name: dict[str, list[_TrackedImport]] = field(default_factory=dict)
    shadowed_names: set[str] = field(default_factory=set)


class _UnusedImportVisitor(ast.NodeVisitor):
    """Scope-aware conservative visitor detecting potentially unused imports."""

    def __init__(
        self,
        file_path: str,
        module_name: str,
        exported_symbols: set[str],
    ) -> None:
        self.file_path = file_path
        self.module_name = module_name
        self.exported_symbols = exported_symbols
        self._is_init_file = (
            file_path == "__init__.py" or file_path.endswith("/__init__.py")
        )
        self._scopes: list[_ImportScopeFrame] = [
            _ImportScopeFrame(scope_qname=module_name, scope_type="module")
        ]
        self._all_tracked: list[_TrackedImport] = []
        self._in_import_error_try = False

    def _mark_name_used(self, name: str) -> None:
        for frame in reversed(self._scopes):
            if name in frame.imports_by_name:
                for imp in frame.imports_by_name[name]:
                    imp.used = True
                return
            # Local parameter/variable/definition shadows outer imports of the same name.
            if frame.scope_type != "module" and name in frame.shadowed_names:
                return

    def _record_import(self, bound_name: str, expr: str, line_number: int) -> None:
        if not bound_name or bound_name == "_":
            return
        frame = self._scopes[-1]
        if frame.scope_type == "module" and bound_name in self.exported_symbols:
            return
        tracked = _TrackedImport(
            bound_name=bound_name,
            import_expression=expr,
            line_number=line_number,
            scope_qname=frame.scope_qname,
        )
        frame.imports_by_name.setdefault(bound_name, []).append(tracked)
        self._all_tracked.append(tracked)

    def _visit_string_annotation(self, text: str) -> None:
        """Safely parse string forward-reference type annotations for symbol usage."""
        stripped = text.strip()
        if not stripped:
            return
        try:
            expr_tree = ast.parse(stripped, mode="eval")
        except SyntaxError:
            return
        for node in ast.walk(expr_tree):
            if isinstance(node, ast.Name):
                self._mark_name_used(node.id)

    def _visit_annotation(self, annotation: ast.AST | None) -> None:
        if annotation is None:
            return
        if isinstance(annotation, ast.Constant) and isinstance(annotation.value, str):
            self._visit_string_annotation(annotation.value)
        else:
            self.visit(annotation)

    def visit_Try(self, node: ast.Try) -> None:
        # Imports inside `try ... except (ImportError, ModuleNotFoundError)` are
        # frequently optional dependency probes or side-effect checks.
        is_import_probe = any(
            isinstance(h.type, ast.Name)
            and h.type.id in ("ImportError", "ModuleNotFoundError")
            or (
                isinstance(h.type, ast.Tuple)
                and any(
                    isinstance(e, ast.Name)
                    and e.id in ("ImportError", "ModuleNotFoundError")
                    for e in h.type.elts
                )
            )
            for h in node.handlers
        )
        prev = self._in_import_error_try
        if is_import_probe:
            self._in_import_error_try = True
        try:
            for stmt in node.body:
                self.visit(stmt)
        finally:
            self._in_import_error_try = prev

        for handler in node.handlers:
            self.visit(handler)
        for stmt in node.orelse:
            self.visit(stmt)
        for stmt in node.finalbody:
            self.visit(stmt)

    def visit_Import(self, node: ast.Import) -> None:
        if self._is_init_file or self._in_import_error_try:
            return
        for alias in node.names:
            bound = alias.asname or alias.name.split(".", 1)[0]
            expr = (
                f"import {alias.name} as {alias.asname}"
                if alias.asname
                else f"import {alias.name}"
            )
            self._record_import(bound, expr, node.lineno)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if self._is_init_file or self._in_import_error_try:
            return
        if node.module == "__future__" and node.level == 0:
            return
        dots = "." * node.level
        mod = node.module or ""
        for alias in node.names:
            if alias.name == "*":
                continue
            # PEP 484 redundant alias (`from x import y as y`) signals explicit re-export.
            if alias.asname == alias.name:
                continue
            bound = alias.asname or alias.name
            expr = (
                f"from {dots}{mod} import {alias.name} as {alias.asname}"
                if alias.asname
                else f"from {dots}{mod} import {alias.name}"
            )
            self._record_import(bound, expr, node.lineno)

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, ast.Load):
            self._mark_name_used(node.id)
        elif isinstance(node.ctx, ast.Store):
            self._scopes[-1].shadowed_names.add(node.id)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._scopes[-1].shadowed_names.add(node.name)
        for dec in node.decorator_list:
            self.visit(dec)
        for base in node.bases:
            self.visit(base)
        for kw in node.keywords:
            self.visit(kw.value)

        qname = f"{self._scopes[-1].scope_qname}.{node.name}"
        self._scopes.append(_ImportScopeFrame(scope_qname=qname, scope_type="class"))
        try:
            for stmt in node.body:
                self.visit(stmt)
        finally:
            self._scopes.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._handle_func(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._handle_func(node)

    def _handle_func(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        self._scopes[-1].shadowed_names.add(node.name)
        for dec in node.decorator_list:
            self.visit(dec)
        for d in node.args.defaults:
            self.visit(d)
        for kd in node.args.kw_defaults:
            if kd is not None:
                self.visit(kd)

        # Annotations are evaluated in enclosing scope (unless `from __future__ import annotations`).
        for arg in (
            list(node.args.posonlyargs)
            + list(node.args.args)
            + list(node.args.kwonlyargs)
        ):
            self._visit_annotation(arg.annotation)
        if node.args.vararg:
            self._visit_annotation(node.args.vararg.annotation)
        if node.args.kwarg:
            self._visit_annotation(node.args.kwarg.annotation)
        self._visit_annotation(node.returns)

        qname = f"{self._scopes[-1].scope_qname}.{node.name}"
        frame = _ImportScopeFrame(scope_qname=qname, scope_type="function")
        for arg in (
            list(node.args.posonlyargs)
            + list(node.args.args)
            + list(node.args.kwonlyargs)
        ):
            frame.shadowed_names.add(arg.arg)
        if node.args.vararg:
            frame.shadowed_names.add(node.args.vararg.arg)
        if node.args.kwarg:
            frame.shadowed_names.add(node.args.kwarg.arg)

        self._scopes.append(frame)
        try:
            for stmt in node.body:
                self.visit(stmt)
        finally:
            self._scopes.pop()

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self._visit_annotation(node.annotation)
        if node.value is not None:
            self.visit(node.value)
        if isinstance(node.target, ast.Name):
            self._scopes[-1].shadowed_names.add(node.target.id)
        else:
            self.visit(node.target)

    def get_unused_candidates(self) -> list[UnusedImportCandidate]:
        candidates: list[UnusedImportCandidate] = []
        for tracked in self._all_tracked:
            if tracked.used:
                continue
            candidates.append(
                UnusedImportCandidate(
                    bound_name=tracked.bound_name,
                    import_expression=tracked.import_expression,
                    file_path=self.file_path,
                    line_number=tracked.line_number,
                    scope=tracked.scope_qname,
                    reason=(
                        f"Imported binding '{tracked.bound_name}' has no observed unshadowed "
                        f"references in '{self.file_path}'. Verify whether it is needed for side effects."
                    ),
                )
            )
        return candidates


class ComplexityAnalyzer:
    """Computes AST-based complexity, size, nesting, and unused-import metrics."""

    def __init__(
        self,
        config: QualityConfig | None = None,
        *,
        max_file_size_bytes: int = DEFAULT_MAX_FILE_SIZE_BYTES,
        max_ast_nodes: int = DEFAULT_MAX_AST_NODES,
        max_ast_depth: int = DEFAULT_MAX_AST_DEPTH,
    ) -> None:
        self.config = config or QualityConfig()
        self.max_file_size_bytes = max_file_size_bytes
        self.max_ast_nodes = max_ast_nodes
        self.max_ast_depth = max_ast_depth

    def analyze_source(self, source: str, file_path: str) -> SourceQualityResult:
        """Analyze a single Python source string without executing or importing it."""
        return self.analyze_files([(file_path, source)])

    def analyze_files(self, items: Iterable[object]) -> SourceQualityResult:
        """Analyze multiple scanned files (``ScannedFile`` or ``(path, source)`` tuples)."""
        result = SourceQualityResult()

        for item in items:
            if isinstance(item, tuple) and len(item) == 2:
                raw_path, source = str(item[0]), str(item[1])
            elif hasattr(item, "relative_path") and hasattr(item, "content"):
                raw_path = str(getattr(item, "relative_path"))
                source = str(getattr(item, "content"))
            else:
                continue

            file_path = normalize_relative_path(raw_path)
            module_name = derive_module_name(file_path)

            source_bytes = len(source.encode("utf-8", errors="replace"))
            if source_bytes > self.max_file_size_bytes:
                result.failed_files.append(file_path)
                result.warnings.append(
                    f"Skipped source quality analysis for '{file_path}': exceeds {self.max_file_size_bytes} bytes."
                )
                continue

            if not source.strip():
                result.analyzed_file_count += 1
                result.exported_symbols_by_file[file_path] = set()
                result.decorated_symbols_by_file[file_path] = set()
                continue

            try:
                tree = ast.parse(source, filename=file_path, type_comments=False)
                _check_ast_limits(
                    tree,
                    max_nodes=self.max_ast_nodes,
                    max_depth=self.max_ast_depth,
                )
            except (SyntaxError, ASTComplexityError, RecursionError, ValueError) as exc:
                result.failed_files.append(file_path)
                result.warnings.append(
                    f"Skipped source quality analysis for '{file_path}': {exc}"
                )
                continue

            quality_visitor = _ModuleQualityVisitor(
                file_path=file_path,
                module_name=module_name,
                config=self.config,
            )
            quality_visitor.visit(tree)

            result.complexity_metrics.extend(quality_visitor.complexity_metrics)
            result.exported_symbols_by_file[file_path] = quality_visitor.exported_symbols
            result.decorated_symbols_by_file[file_path] = quality_visitor.decorated_symbols

            if self.config.detect_unused_imports:
                unused_visitor = _UnusedImportVisitor(
                    file_path=file_path,
                    module_name=module_name,
                    exported_symbols=quality_visitor.exported_symbols,
                )
                unused_visitor.visit(tree)
                result.unused_imports.extend(unused_visitor.get_unused_candidates())

            result.analyzed_file_count += 1

        result.complexity_metrics.sort(
            key=lambda m: (-m.cyclomatic_complexity, m.file_path, m.start_line, m.qualified_name)
        )
        result.unused_imports.sort(
            key=lambda u: (u.file_path, u.line_number, u.bound_name)
        )
        return result
