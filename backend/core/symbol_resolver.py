"""Repository-wide symbol table and conservative static dependency resolver (Module 3).

Package-Root Assumptions:
    - The scanned repository root is treated as the primary Python import root
      (for example, ``core/parser.py`` corresponds to module ``core.parser``).
    - If a repository uses a ``src/`` layout and an absolute import fails at
      the root, ``src.<module>`` is checked as a lower-confidence heuristic
      fallback.
    - Relative imports resolve strictly from the importing file's package
      location and are marked ``unresolved`` if they escape the repository root.
    - Unresolved, ambiguous, and dynamic expressions are never coerced into
      confirmed internal dependency edges.
"""

from __future__ import annotations

import builtins
from collections import defaultdict, deque
from dataclasses import dataclass, field
import sys
from typing import Iterable

from core.models import (
    BatchParseResult,
    ClassInfo,
    FunctionCallInfo,
    FunctionInfo,
    ImportInfo,
    ParsedFileResult,
    UnresolvedDependency,
)

_BUILTIN_NAMES: frozenset[str] = frozenset(dir(builtins))
_STDLIB_MODULES: frozenset[str] = frozenset(getattr(sys, "stdlib_module_names", ()))
_MAX_INHERITANCE_DEPTH = 10
_MAX_REEXPORT_HOPS = 2


@dataclass(frozen=True, slots=True)
class SymbolDefinition:
    """Indexed software component definition with a deterministic unique node ID."""

    node_id: str
    name: str
    qualified_name: str
    node_type: str  # "class" | "function" | "method" | "nested_function"
    file_path: str
    module_name: str
    start_line: int
    end_line: int
    parent_scope: str
    method_kind: str | None = None
    is_async: bool = False
    decorators: tuple[str, ...] = ()
    parent_classes: tuple[str, ...] = ()


@dataclass(slots=True)
class ImportBinding:
    """Resolved or external import binding recorded within a single file."""

    bound_name: str
    import_info: ImportInfo
    resolution_status: str  # "resolved" | "heuristic" | "external" | "unresolved" | "ambiguous"
    confidence_category: str
    target_node_id: str | None = None
    target_file_path: str | None = None
    target_module_name: str | None = None
    target_symbol_name: str | None = None
    is_external: bool = False
    external_kind: str | None = None  # "stdlib" | "third_party" | "builtin"
    reason: str = ""
    candidates: list[str] = field(default_factory=list)


@dataclass(slots=True)
class ResolvedDependency:
    """Outcome of resolving an import, call, or inheritance relationship."""

    relationship: str  # "IMPORTS" | "CALLS" | "INHERITS"
    source_id: str
    source_qualified_name: str
    file_path: str
    line_number: int
    resolution_status: str
    confidence_category: str
    evidence: str
    target_node_id: str | None = None
    target_name: str | None = None
    target_node_type: str | None = None
    is_external: bool = False
    external_kind: str | None = None
    unresolved_record: UnresolvedDependency | None = None


def _strip_generic_base(base_expr: str) -> str:
    """Extract the base class reference from expressions like ``Generic[T]``."""
    stripped = base_expr.strip()
    if "[" in stripped:
        stripped = stripped.split("[", 1)[0].strip()
    if "(" in stripped:
        stripped = stripped.split("(", 1)[0].strip()
    return stripped


def _package_parts_for_file(file_path: str) -> list[str]:
    """Return package hierarchy segments for a repository-relative file path."""
    normalized = file_path.replace("\\", "/").lstrip("/")
    parts = [p for p in normalized.split("/") if p]
    if not parts:
        return []
    if parts[-1] == "__init__.py":
        return parts[:-1]
    return parts[:-1]


class SymbolTable:
    """Repository-wide index of modules, classes, functions, methods, and locals."""

    def __init__(self, batch: BatchParseResult, max_candidates: int = 25) -> None:
        self.max_candidates = max_candidates
        self.files_by_path: dict[str, ParsedFileResult] = {}
        self.file_node_ids: dict[str, str] = {}
        self.modules_by_name: dict[str, list[str]] = defaultdict(list)
        self.source_root_modules: dict[str, list[tuple[str, str]]] = defaultdict(list)
        self.internal_top_packages: set[str] = set()

        self.definitions_by_id: dict[str, SymbolDefinition] = {}
        self.definitions_by_file: dict[str, list[SymbolDefinition]] = defaultdict(list)
        self.functions_by_qname: dict[str, list[SymbolDefinition]] = defaultdict(list)
        self.classes_by_qname: dict[str, list[SymbolDefinition]] = defaultdict(list)
        self.definitions_by_parent_and_name: dict[
            tuple[str, str, str], list[SymbolDefinition]
        ] = defaultdict(list)
        self.class_methods_by_name: dict[
            tuple[str, str, str], list[SymbolDefinition]
        ] = defaultdict(list)
        self.module_variables_by_file: dict[str, set[str]] = defaultdict(set)
        self.local_bindings_by_scope: dict[tuple[str, str], set[str]] = defaultdict(set)
        self.typed_locals_by_scope: dict[
            tuple[str, str], dict[str, str]
        ] = defaultdict(dict)

        self._used_node_ids: set[str] = set()
        self._build_index(batch)

    def _allocate_node_id(self, base_id: str) -> str:
        if base_id not in self._used_node_ids:
            self._used_node_ids.add(base_id)
            return base_id
        suffix = 2
        while f"{base_id}#{suffix}" in self._used_node_ids:
            suffix += 1
        unique_id = f"{base_id}#{suffix}"
        self._used_node_ids.add(unique_id)
        return unique_id

    def _build_index(self, batch: BatchParseResult) -> None:
        all_file_paths = {pf.file_path for pf in batch.files}
        package_dirs: set[str] = set()
        for fp in all_file_paths:
            norm = fp.replace("\\", "/").lstrip("/")
            if norm.endswith("/__init__.py"):
                package_dirs.add(norm[: -len("/__init__.py")])

        for parsed_file in batch.files:
            file_path = parsed_file.file_path
            self.files_by_path[file_path] = parsed_file
            self.file_node_ids[file_path] = f"file:{file_path}"

            if parsed_file.module_name:
                self.modules_by_name[parsed_file.module_name].append(file_path)
                top_pkg = parsed_file.module_name.split(".", 1)[0]
                if top_pkg:
                    self.internal_top_packages.add(top_pkg)
                self._index_source_root_variants(
                    file_path=file_path,
                    module_name=parsed_file.module_name,
                    package_dirs=package_dirs,
                )

            for cls in parsed_file.classes:
                self._index_class(parsed_file, cls)

            for fn in parsed_file.functions:
                self._index_function(parsed_file, fn)

            for var in parsed_file.variables:
                if var.scope_type == "module":
                    self.module_variables_by_file[file_path].add(var.name)
                elif var.scope_type == "function":
                    self.local_bindings_by_scope[(file_path, var.scope)].add(var.name)
                    if var.type_annotation:
                        self.typed_locals_by_scope[(file_path, var.scope)][var.name] = (
                            _strip_generic_base(var.type_annotation)
                        )

    def _index_class(self, parsed_file: ParsedFileResult, cls: ClassInfo) -> None:
        file_path = parsed_file.file_path
        node_id = self._allocate_node_id(
            f"class:{file_path}:{cls.qualified_name}@L{cls.start_line}"
        )
        parent_scope = cls.qualified_name.rsplit(".", 1)[0] if "." in cls.qualified_name else parsed_file.module_name
        defn = SymbolDefinition(
            node_id=node_id,
            name=cls.name,
            qualified_name=cls.qualified_name,
            node_type="class",
            file_path=file_path,
            module_name=parsed_file.module_name,
            start_line=cls.start_line,
            end_line=cls.end_line,
            parent_scope=parent_scope,
            decorators=tuple(cls.decorators),
            parent_classes=tuple(cls.parent_classes),
        )
        self.definitions_by_id[node_id] = defn
        self.definitions_by_file[file_path].append(defn)
        self.classes_by_qname[cls.qualified_name].append(defn)
        self.definitions_by_parent_and_name[
            (file_path, parent_scope, cls.name)
        ].append(defn)

    def _index_function(self, parsed_file: ParsedFileResult, fn: FunctionInfo) -> None:
        file_path = parsed_file.file_path
        if fn.method_kind is not None:
            node_type = "method"
        elif fn.parent_scope and fn.parent_scope != parsed_file.module_name:
            node_type = "nested_function"
        else:
            node_type = "function"

        node_id = self._allocate_node_id(
            f"func:{file_path}:{fn.qualified_name}@L{fn.start_line}"
        )
        defn = SymbolDefinition(
            node_id=node_id,
            name=fn.name,
            qualified_name=fn.qualified_name,
            node_type=node_type,
            file_path=file_path,
            module_name=parsed_file.module_name,
            start_line=fn.start_line,
            end_line=fn.end_line,
            parent_scope=fn.parent_scope or parsed_file.module_name,
            method_kind=fn.method_kind,
            is_async=fn.is_async,
            decorators=tuple(fn.decorators),
        )
        self.definitions_by_id[node_id] = defn
        self.definitions_by_file[file_path].append(defn)
        self.functions_by_qname[fn.qualified_name].append(defn)
        self.definitions_by_parent_and_name[
            (file_path, defn.parent_scope, fn.name)
        ].append(defn)

        if node_type == "method":
            self.class_methods_by_name[(file_path, defn.parent_scope, fn.name)].append(defn)

        for param in fn.parameters:
            self.local_bindings_by_scope[(file_path, fn.qualified_name)].add(param.name)
            if param.type_annotation and param.name not in ("self", "cls"):
                self.typed_locals_by_scope[(file_path, fn.qualified_name)][param.name] = (
                    _strip_generic_base(param.type_annotation)
                )

    def _index_source_root_variants(
        self,
        *,
        file_path: str,
        module_name: str,
        package_dirs: set[str],
    ) -> None:
        """Index stripped module names for monorepo/source-root folders lacking ``__init__.py``.

        For example, ``backend/app/services/storage_service.py`` (where ``backend/``
        has no ``__init__.py``) is indexed under source root ``backend`` as
        ``app.services.storage_service``.
        """
        norm = file_path.replace("\\", "/").lstrip("/")
        dir_parts = [p for p in norm.split("/")[:-1] if p]
        mod_parts = module_name.split(".")
        common_roots = {"src", "backend", "server", "api", "app", "lib", "python", "worker", "workers"}

        for k in range(1, len(dir_parts) + 1):
            prefix = "/".join(dir_parts[:k])
            if prefix in package_dirs:
                break
            if k > 1 and dir_parts[k - 1] not in common_roots:
                continue
            if len(mod_parts) <= k:
                continue
            stripped_mod = ".".join(mod_parts[k:])
            if not stripped_mod:
                continue
            self.source_root_modules[stripped_mod].append((prefix, file_path))
            stripped_top = stripped_mod.split(".", 1)[0]
            if stripped_top and (k == 1 or dir_parts[k - 1] in common_roots):
                if stripped_top not in _STDLIB_MODULES or "." in stripped_mod:
                    self.internal_top_packages.add(stripped_top)

    def resolve_module_files(
        self,
        module_name: str,
        *,
        caller_file: str | None = None,
    ) -> tuple[list[str], bool]:
        """Return matching internal file paths and whether a heuristic fallback was used."""
        direct = self.modules_by_name.get(module_name, [])
        if direct:
            return direct[: self.max_candidates], False

        root_entries = self.source_root_modules.get(module_name, [])
        if root_entries:
            norm_caller = caller_file.replace("\\", "/").lstrip("/") if caller_file else ""
            if norm_caller:
                same_root: list[str] = []
                seen_same: set[str] = set()
                for prefix, fp in root_entries:
                    if norm_caller.startswith(f"{prefix}/") and fp not in seen_same:
                        seen_same.add(fp)
                        same_root.append(fp)
                if same_root:
                    return same_root[: self.max_candidates], False

            all_files: list[str] = []
            seen_all: set[str] = set()
            roots: set[str] = set()
            for prefix, fp in root_entries:
                roots.add(prefix)
                if fp not in seen_all:
                    seen_all.add(fp)
                    all_files.append(fp)
            standard_roots = {"src", "backend", "server", "api", "app"}
            if len(all_files) == 1 and next(iter(roots)) in standard_roots:
                return all_files, False
            return all_files[: self.max_candidates], True

        src_prefixed = self.modules_by_name.get(f"src.{module_name}", [])
        if src_prefixed:
            return src_prefixed[: self.max_candidates], True

        return [], False

    def lookup_module_symbol(self, target_file: str, symbol_name: str) -> list[SymbolDefinition]:
        """Look up a top-level class or function defined inside ``target_file``."""
        parsed = self.files_by_path.get(target_file)
        if parsed is None:
            return []
        return list(
            self.definitions_by_parent_and_name.get(
                (target_file, parsed.module_name, symbol_name), []
            )
        )[: self.max_candidates]


class SymbolResolver:
    """Resolves imports, function calls, and class inheritance conservatively."""

    def __init__(self, symbol_table: SymbolTable) -> None:
        self.table = symbol_table
        self.import_bindings_by_file: dict[str, dict[str, list[ImportBinding]]] = defaultdict(
            lambda: defaultdict(list)
        )
        self.wildcard_imports_by_file: dict[str, list[ImportBinding]] = defaultdict(list)
        self.class_inheritance_map: dict[str, list[SymbolDefinition]] = defaultdict(list)

    def resolve_all_imports(self, batch: BatchParseResult) -> list[ResolvedDependency]:
        """Resolve all imports across all parsed files and populate import bindings."""
        results: list[ResolvedDependency] = []
        for parsed_file in batch.files:
            for imp in parsed_file.imports:
                binding, dep = self._resolve_single_import(parsed_file, imp)
                if binding.bound_name == "*":
                    self.wildcard_imports_by_file[parsed_file.file_path].append(binding)
                elif binding.bound_name:
                    self.import_bindings_by_file[parsed_file.file_path][
                        binding.bound_name
                    ].append(binding)
                results.append(dep)
        return results

    def resolve_all_inheritance(self, batch: BatchParseResult) -> list[ResolvedDependency]:
        """Resolve base classes for every class definition."""
        results: list[ResolvedDependency] = []
        for parsed_file in batch.files:
            for cls in parsed_file.classes:
                class_defs = [
                    d
                    for d in self.table.classes_by_qname.get(cls.qualified_name, [])
                    if d.file_path == parsed_file.file_path and d.start_line == cls.start_line
                ]
                if not class_defs:
                    continue
                class_def = class_defs[0]
                for base_expr in cls.parent_classes:
                    dep, resolved_base = self._resolve_base_class(
                        parsed_file, class_def, base_expr
                    )
                    if resolved_base is not None:
                        self.class_inheritance_map[class_def.node_id].append(resolved_base)
                    results.append(dep)
        return results

    def resolve_all_calls(self, batch: BatchParseResult) -> list[ResolvedDependency]:
        """Resolve function and method call expressions conservatively."""
        results: list[ResolvedDependency] = []
        for parsed_file in batch.files:
            for call in parsed_file.function_calls:
                results.append(self._resolve_single_call(parsed_file, call))
        return results

    def _resolve_single_import(
        self,
        parsed_file: ParsedFileResult,
        imp: ImportInfo,
    ) -> tuple[ImportBinding, ResolvedDependency]:
        source_file = parsed_file.file_path
        source_id = self.table.file_node_ids[source_file]
        caller_scope = imp.scope or parsed_file.module_name

        # Determine target module name (handling relative imports).
        if imp.relative_level > 0:
            pkg_parts = _package_parts_for_file(source_file)
            up = imp.relative_level - 1
            if up > len(pkg_parts):
                reason = (
                    f"Relative import level {imp.relative_level} escapes repository root "
                    f"from '{source_file}'."
                )
                binding = ImportBinding(
                    bound_name=(imp.alias or imp.symbol or ""),
                    import_info=imp,
                    resolution_status="unresolved",
                    confidence_category="unresolved_static",
                    reason=reason,
                )
                return binding, self._make_unresolved_import_dep(
                    source_id, caller_scope, source_file, imp, "unresolved", reason
                )

            base_parts = pkg_parts[: len(pkg_parts) - up]
            module_parts = imp.module.split(".") if imp.module else []
            target_module = ".".join(base_parts + module_parts)
        else:
            target_module = imp.module or ""

        if imp.import_type == "import":
            bound_name = imp.alias or (target_module.split(".", 1)[0] if target_module else "")
            return self._resolve_import_module(
                source_id=source_id,
                caller_scope=caller_scope,
                source_file=source_file,
                imp=imp,
                target_module=target_module,
                bound_name=bound_name,
            )

        # from ... import ...
        symbol = imp.symbol or ""
        bound_name = imp.alias or symbol

        if symbol == "*":
            return self._resolve_wildcard_import(
                source_id=source_id,
                caller_scope=caller_scope,
                source_file=source_file,
                imp=imp,
                target_module=target_module,
            )

        return self._resolve_from_import(
            source_id=source_id,
            caller_scope=caller_scope,
            source_file=source_file,
            imp=imp,
            target_module=target_module,
            symbol=symbol,
            bound_name=bound_name,
        )

    def _classify_external_module(self, module_name: str) -> str:
        top_pkg = module_name.split(".", 1)[0]
        if top_pkg in _STDLIB_MODULES:
            return "stdlib"
        return "third_party"

    def _resolve_import_module(
        self,
        *,
        source_id: str,
        caller_scope: str,
        source_file: str,
        imp: ImportInfo,
        target_module: str,
        bound_name: str,
    ) -> tuple[ImportBinding, ResolvedDependency]:
        matched_files, used_src = self.table.resolve_module_files(
            target_module, caller_file=source_file
        )

        if len(matched_files) == 1:
            target_file = matched_files[0]
            target_id = self.table.file_node_ids[target_file]
            status = "heuristic" if used_src else "resolved"
            category = "import_binding_match" if used_src else "exact_ast_match"
            evidence = f"Imported internal module '{target_module}' -> '{target_file}'."
            binding = ImportBinding(
                bound_name=bound_name,
                import_info=imp,
                resolution_status=status,
                confidence_category=category,
                target_node_id=target_id,
                target_file_path=target_file,
                target_module_name=target_module,
            )
            return binding, ResolvedDependency(
                relationship="IMPORTS",
                source_id=source_id,
                source_qualified_name=caller_scope,
                file_path=source_file,
                line_number=imp.line_number,
                resolution_status=status,
                confidence_category=category,
                evidence=evidence,
                target_node_id=target_id,
                target_name=target_module,
                target_node_type="file",
            )

        if len(matched_files) > 1:
            reason = f"Multiple repository files match module '{target_module}'."
            binding = ImportBinding(
                bound_name=bound_name,
                import_info=imp,
                resolution_status="ambiguous",
                confidence_category="ambiguous_candidates",
                reason=reason,
                candidates=matched_files,
            )
            return binding, self._make_unresolved_import_dep(
                source_id,
                caller_scope,
                source_file,
                imp,
                "ambiguous",
                reason,
                candidates=matched_files,
            )

        top_pkg = target_module.split(".", 1)[0] if target_module else ""
        if imp.relative_level > 0 or top_pkg in self.table.internal_top_packages:
            reason = f"Internal module '{target_module}' not found in repository."
            binding = ImportBinding(
                bound_name=bound_name,
                import_info=imp,
                resolution_status="unresolved",
                confidence_category="unresolved_static",
                reason=reason,
            )
            return binding, self._make_unresolved_import_dep(
                source_id, caller_scope, source_file, imp, "unresolved", reason
            )

        ext_kind = self._classify_external_module(target_module)
        ext_id = f"ext_mod:{target_module}"
        category = "external_stdlib" if ext_kind == "stdlib" else "external_third_party"
        binding = ImportBinding(
            bound_name=bound_name,
            import_info=imp,
            resolution_status="external",
            confidence_category=category,
            target_node_id=ext_id,
            target_module_name=target_module,
            is_external=True,
            external_kind=ext_kind,
        )
        return binding, ResolvedDependency(
            relationship="IMPORTS",
            source_id=source_id,
            source_qualified_name=caller_scope,
            file_path=source_file,
            line_number=imp.line_number,
            resolution_status="external",
            confidence_category=category,
            evidence=f"External {ext_kind} module import '{target_module}'.",
            target_node_id=ext_id,
            target_name=target_module,
            target_node_type="external_module",
            is_external=True,
            external_kind=ext_kind,
        )

    def _resolve_wildcard_import(
        self,
        *,
        source_id: str,
        caller_scope: str,
        source_file: str,
        imp: ImportInfo,
        target_module: str,
    ) -> tuple[ImportBinding, ResolvedDependency]:
        matched_files, _ = self.table.resolve_module_files(
            target_module, caller_file=source_file
        )
        if len(matched_files) == 1:
            target_file = matched_files[0]
            target_id = self.table.file_node_ids[target_file]
            binding = ImportBinding(
                bound_name="*",
                import_info=imp,
                resolution_status="heuristic",
                confidence_category="import_binding_match",
                target_node_id=target_id,
                target_file_path=target_file,
                target_module_name=target_module,
            )
            return binding, ResolvedDependency(
                relationship="IMPORTS",
                source_id=source_id,
                source_qualified_name=caller_scope,
                file_path=source_file,
                line_number=imp.line_number,
                resolution_status="heuristic",
                confidence_category="import_binding_match",
                evidence=f"Wildcard import 'from {target_module} import *' linked conservatively to module file.",
                target_node_id=target_id,
                target_name=target_module,
                target_node_type="file",
            )

        top_pkg = target_module.split(".", 1)[0] if target_module else ""
        if imp.relative_level > 0 or top_pkg in self.table.internal_top_packages:
            reason = f"Wildcard import module '{target_module}' could not be uniquely resolved."
            binding = ImportBinding(
                bound_name="*",
                import_info=imp,
                resolution_status="unresolved",
                confidence_category="unresolved_static",
                reason=reason,
                candidates=matched_files,
            )
            return binding, self._make_unresolved_import_dep(
                source_id, caller_scope, source_file, imp, "unresolved", reason, matched_files
            )

        ext_kind = self._classify_external_module(target_module)
        ext_id = f"ext_mod:{target_module}"
        category = "external_stdlib" if ext_kind == "stdlib" else "external_third_party"
        binding = ImportBinding(
            bound_name="*",
            import_info=imp,
            resolution_status="external",
            confidence_category=category,
            target_node_id=ext_id,
            target_module_name=target_module,
            is_external=True,
            external_kind=ext_kind,
        )
        return binding, ResolvedDependency(
            relationship="IMPORTS",
            source_id=source_id,
            source_qualified_name=caller_scope,
            file_path=source_file,
            line_number=imp.line_number,
            resolution_status="external",
            confidence_category=category,
            evidence=f"External wildcard import '{target_module}.*'.",
            target_node_id=ext_id,
            target_name=f"{target_module}.*",
            target_node_type="external_module",
            is_external=True,
            external_kind=ext_kind,
        )

    def _resolve_from_import(
        self,
        *,
        source_id: str,
        caller_scope: str,
        source_file: str,
        imp: ImportInfo,
        target_module: str,
        symbol: str,
        bound_name: str,
    ) -> tuple[ImportBinding, ResolvedDependency]:
        matched_files, used_src = self.table.resolve_module_files(
            target_module, caller_file=source_file
        )

        # Case A: ``from pkg import submod`` where submod is itself an internal module.
        submod_name = f"{target_module}.{symbol}" if target_module else symbol
        submod_files, submod_src = self.table.resolve_module_files(
            submod_name, caller_file=source_file
        )

        if len(matched_files) == 1:
            target_file = matched_files[0]
            symbol_defs = self.table.lookup_module_symbol(target_file, symbol)
            if len(symbol_defs) == 1:
                defn = symbol_defs[0]
                status = "heuristic" if used_src else "resolved"
                category = "import_binding_match" if used_src else "exact_ast_match"
                binding = ImportBinding(
                    bound_name=bound_name,
                    import_info=imp,
                    resolution_status=status,
                    confidence_category=category,
                    target_node_id=defn.node_id,
                    target_file_path=target_file,
                    target_module_name=target_module,
                    target_symbol_name=symbol,
                )
                return binding, ResolvedDependency(
                    relationship="IMPORTS",
                    source_id=source_id,
                    source_qualified_name=caller_scope,
                    file_path=source_file,
                    line_number=imp.line_number,
                    resolution_status=status,
                    confidence_category=category,
                    evidence=f"Imported symbol '{symbol}' from '{target_file}'.",
                    target_node_id=defn.node_id,
                    target_name=defn.qualified_name,
                    target_node_type=defn.node_type,
                )

            if len(symbol_defs) > 1:
                candidates = [d.node_id for d in symbol_defs]
                reason = f"Multiple definitions of '{symbol}' in '{target_file}'."
                binding = ImportBinding(
                    bound_name=bound_name,
                    import_info=imp,
                    resolution_status="ambiguous",
                    confidence_category="ambiguous_candidates",
                    target_file_path=target_file,
                    target_module_name=target_module,
                    target_symbol_name=symbol,
                    reason=reason,
                    candidates=candidates,
                )
                return binding, self._make_unresolved_import_dep(
                    source_id, caller_scope, source_file, imp, "ambiguous", reason, candidates
                )

            # Check if imported name is a submodule of package `target_module`.
            if len(submod_files) == 1:
                sub_file = submod_files[0]
                sub_id = self.table.file_node_ids[sub_file]
                status = "heuristic" if submod_src else "resolved"
                category = "import_binding_match" if submod_src else "exact_ast_match"
                binding = ImportBinding(
                    bound_name=bound_name,
                    import_info=imp,
                    resolution_status=status,
                    confidence_category=category,
                    target_node_id=sub_id,
                    target_file_path=sub_file,
                    target_module_name=submod_name,
                )
                return binding, ResolvedDependency(
                    relationship="IMPORTS",
                    source_id=source_id,
                    source_qualified_name=caller_scope,
                    file_path=source_file,
                    line_number=imp.line_number,
                    resolution_status=status,
                    confidence_category=category,
                    evidence=f"Imported submodule '{submod_name}' -> '{sub_file}'.",
                    target_node_id=sub_id,
                    target_name=submod_name,
                    target_node_type="file",
                )

            # Check module-level variable/constant defined in target_file.
            if symbol in self.table.module_variables_by_file.get(target_file, set()):
                target_id = self.table.file_node_ids[target_file]
                status = "heuristic" if used_src else "resolved"
                category = "import_binding_match"
                binding = ImportBinding(
                    bound_name=bound_name,
                    import_info=imp,
                    resolution_status=status,
                    confidence_category=category,
                    target_node_id=target_id,
                    target_file_path=target_file,
                    target_module_name=target_module,
                    target_symbol_name=symbol,
                )
                return binding, ResolvedDependency(
                    relationship="IMPORTS",
                    source_id=source_id,
                    source_qualified_name=caller_scope,
                    file_path=source_file,
                    line_number=imp.line_number,
                    resolution_status=status,
                    confidence_category=category,
                    evidence=f"Imported module-level variable '{symbol}' from '{target_file}'.",
                    target_node_id=target_id,
                    target_name=f"{target_module}.{symbol}",
                    target_node_type="file",
                )

            # Check bounded re-export inside __init__.py if applicable.
            reexported = self._follow_reexport(target_file, symbol)
            if reexported is not None:
                binding = ImportBinding(
                    bound_name=bound_name,
                    import_info=imp,
                    resolution_status="heuristic",
                    confidence_category="import_binding_match",
                    target_node_id=reexported.node_id,
                    target_file_path=reexported.file_path,
                    target_module_name=reexported.module_name,
                    target_symbol_name=reexported.name,
                )
                return binding, ResolvedDependency(
                    relationship="IMPORTS",
                    source_id=source_id,
                    source_qualified_name=caller_scope,
                    file_path=source_file,
                    line_number=imp.line_number,
                    resolution_status="heuristic",
                    confidence_category="import_binding_match",
                    evidence=f"Resolved '{symbol}' via package re-export in '{target_file}' -> '{reexported.file_path}'.",
                    target_node_id=reexported.node_id,
                    target_name=reexported.qualified_name,
                    target_node_type=reexported.node_type,
                )

            reason = f"Symbol '{symbol}' not found in internal module '{target_file}'."
            binding = ImportBinding(
                bound_name=bound_name,
                import_info=imp,
                resolution_status="unresolved",
                confidence_category="unresolved_static",
                target_file_path=target_file,
                target_module_name=target_module,
                target_symbol_name=symbol,
                reason=reason,
                candidates=[self.table.file_node_ids[target_file]],
            )
            return binding, self._make_unresolved_import_dep(
                source_id,
                caller_scope,
                source_file,
                imp,
                "unresolved",
                reason,
                candidates=[self.table.file_node_ids[target_file]],
            )

        if len(matched_files) > 1:
            reason = f"Multiple internal files match module '{target_module}'."
            binding = ImportBinding(
                bound_name=bound_name,
                import_info=imp,
                resolution_status="ambiguous",
                confidence_category="ambiguous_candidates",
                reason=reason,
                candidates=matched_files,
            )
            return binding, self._make_unresolved_import_dep(
                source_id, caller_scope, source_file, imp, "ambiguous", reason, matched_files
            )

        # Even if `target_module` itself has no file (e.g. namespace package), check submodule.
        if len(submod_files) == 1:
            sub_file = submod_files[0]
            sub_id = self.table.file_node_ids[sub_file]
            status = "heuristic" if submod_src else "resolved"
            category = "import_binding_match" if submod_src else "exact_ast_match"
            binding = ImportBinding(
                bound_name=bound_name,
                import_info=imp,
                resolution_status=status,
                confidence_category=category,
                target_node_id=sub_id,
                target_file_path=sub_file,
                target_module_name=submod_name,
            )
            return binding, ResolvedDependency(
                relationship="IMPORTS",
                source_id=source_id,
                source_qualified_name=caller_scope,
                file_path=source_file,
                line_number=imp.line_number,
                resolution_status=status,
                confidence_category=category,
                evidence=f"Imported submodule '{submod_name}' -> '{sub_file}'.",
                target_node_id=sub_id,
                target_name=submod_name,
                target_node_type="file",
            )

        top_pkg = target_module.split(".", 1)[0] if target_module else ""
        if imp.relative_level > 0 or top_pkg in self.table.internal_top_packages:
            reason = f"Internal module '{target_module}' (symbol '{symbol}') not found."
            binding = ImportBinding(
                bound_name=bound_name,
                import_info=imp,
                resolution_status="unresolved",
                confidence_category="unresolved_static",
                reason=reason,
            )
            return binding, self._make_unresolved_import_dep(
                source_id, caller_scope, source_file, imp, "unresolved", reason
            )

        ext_kind = self._classify_external_module(target_module)
        full_sym = f"{target_module}.{symbol}" if target_module else symbol
        ext_id = f"ext_sym:{full_sym}"
        category = "external_stdlib" if ext_kind == "stdlib" else "external_third_party"
        binding = ImportBinding(
            bound_name=bound_name,
            import_info=imp,
            resolution_status="external",
            confidence_category=category,
            target_node_id=ext_id,
            target_module_name=target_module,
            target_symbol_name=symbol,
            is_external=True,
            external_kind=ext_kind,
        )
        return binding, ResolvedDependency(
            relationship="IMPORTS",
            source_id=source_id,
            source_qualified_name=caller_scope,
            file_path=source_file,
            line_number=imp.line_number,
            resolution_status="external",
            confidence_category=category,
            evidence=f"External {ext_kind} symbol import '{full_sym}'.",
            target_node_id=ext_id,
            target_name=full_sym,
            target_node_type="external_symbol",
            is_external=True,
            external_kind=ext_kind,
        )

    def _follow_reexport(
        self,
        package_file: str,
        symbol: str,
        *,
        depth: int = 0,
        visited: set[tuple[str, str]] | None = None,
    ) -> SymbolDefinition | None:
        if depth >= _MAX_REEXPORT_HOPS:
            return None
        seen = visited if visited is not None else set()
        if (package_file, symbol) in seen:
            return None
        seen.add((package_file, symbol))

        parsed = self.table.files_by_path.get(package_file)
        if parsed is None:
            return None

        for imp in parsed.imports:
            if imp.import_type != "from_import":
                continue
            bound = imp.alias or (imp.symbol or "")
            if bound != symbol or not imp.symbol:
                continue

            if imp.relative_level > 0:
                pkg_parts = _package_parts_for_file(package_file)
                up = imp.relative_level - 1
                if up > len(pkg_parts):
                    continue
                base_parts = pkg_parts[: len(pkg_parts) - up]
                mod_parts = imp.module.split(".") if imp.module else []
                target_mod = ".".join(base_parts + mod_parts)
            else:
                target_mod = imp.module or ""

            files, _ = self.table.resolve_module_files(target_mod)
            if len(files) != 1:
                continue
            defs = self.table.lookup_module_symbol(files[0], imp.symbol)
            if len(defs) == 1:
                return defs[0]
            nested = self._follow_reexport(
                files[0], imp.symbol, depth=depth + 1, visited=seen
            )
            if nested is not None:
                return nested
        return None

    def _make_unresolved_import_dep(
        self,
        source_id: str,
        caller_scope: str,
        source_file: str,
        imp: ImportInfo,
        status: str,
        reason: str,
        candidates: list[str] | None = None,
    ) -> ResolvedDependency:
        dots = "." * imp.relative_level
        mod = imp.module or ""
        if imp.import_type == "import":
            expr = f"import {mod}"
        else:
            expr = f"from {dots}{mod} import {imp.symbol or '*'}"

        return ResolvedDependency(
            relationship="IMPORTS",
            source_id=source_id,
            source_qualified_name=caller_scope,
            file_path=source_file,
            line_number=imp.line_number,
            resolution_status=status,
            confidence_category=(
                "ambiguous_candidates" if status == "ambiguous" else "unresolved_static"
            ),
            evidence=reason,
            unresolved_record=UnresolvedDependency(
                source_id=source_id,
                source_qualified_name=caller_scope,
                dependency_kind="import",
                target_expression=expr,
                file_path=source_file,
                line_number=imp.line_number,
                resolution_status=status,
                reason=reason,
                candidates=list(candidates or [])[: self.table.max_candidates],
            ),
        )

    def _lookup_scope_definition(
        self,
        file_path: str,
        scope_qname: str,
        name: str,
    ) -> list[SymbolDefinition]:
        return list(
            self.table.definitions_by_parent_and_name.get((file_path, scope_qname, name), [])
        )

    def _find_caller_node(
        self,
        parsed_file: ParsedFileResult,
        caller_qname: str,
        line_number: int,
    ) -> tuple[str, SymbolDefinition | None]:
        """Determine the most specific enclosing node ID for a call or reference."""
        file_path = parsed_file.file_path
        if caller_qname == parsed_file.module_name:
            return self.table.file_node_ids[file_path], None

        candidates = [
            d
            for d in self.table.functions_by_qname.get(caller_qname, [])
            if d.file_path == file_path
        ]
        if not candidates:
            candidates = [
                d
                for d in self.table.classes_by_qname.get(caller_qname, [])
                if d.file_path == file_path
            ]

        if not candidates:
            return self.table.file_node_ids[file_path], None

        containing = [
            d for d in candidates if d.start_line <= line_number <= d.end_line
        ]
        chosen = containing[-1] if containing else candidates[0]
        return chosen.node_id, chosen

    def _resolve_identifier_in_scope(
        self,
        parsed_file: ParsedFileResult,
        caller_qname: str,
        name: str,
    ) -> tuple[str, str, list[SymbolDefinition], ImportBinding | None, str]:
        """Resolve a bare identifier across lexical scopes and file import bindings.

        Returns ``(status, confidence, symbol_defs, import_binding, reason)``.
        """
        file_path = parsed_file.file_path
        module_name = parsed_file.module_name

        # Build scope chain from innermost scope up to module_name.
        scope_chain: list[str] = []
        cursor = caller_qname
        while cursor:
            scope_chain.append(cursor)
            if cursor == module_name or "." not in cursor:
                break
            cursor = cursor.rsplit(".", 1)[0]
        if module_name not in scope_chain:
            scope_chain.append(module_name)

        # Walk enclosing scopes (excluding class body scope for bare calls, since
        # Python methods do not implicitly resolve bare names from class attributes).
        for scope_qname in scope_chain:
            # Skip class scope for bare identifier resolution unless it's the direct scope.
            is_class_scope = any(
                d.file_path == file_path
                for d in self.table.classes_by_qname.get(scope_qname, [])
            )
            if is_class_scope and scope_qname != caller_qname:
                continue

            local_defs = self._lookup_scope_definition(file_path, scope_qname, name)
            if len(local_defs) == 1:
                return "resolved", "lexical_scope_match", local_defs, None, ""
            if len(local_defs) > 1:
                return (
                    "ambiguous",
                    "ambiguous_candidates",
                    local_defs,
                    None,
                    f"Multiple definitions of '{name}' in scope '{scope_qname}'.",
                )

            # Check function-scoped imports before checking local variable shadowing.
            scoped_imports = [
                b
                for b in self.import_bindings_by_file[file_path].get(name, [])
                if (b.import_info.scope or module_name) == scope_qname
            ]
            if len(scoped_imports) == 1:
                return "resolved", "import_binding_match", [], scoped_imports[0], ""
            if len(scoped_imports) > 1:
                # Multiple imports in same scope with same alias; latest or ambiguous.
                return (
                    "ambiguous",
                    "ambiguous_candidates",
                    [],
                    scoped_imports[-1],
                    f"Multiple import bindings for '{name}' in '{scope_qname}'.",
                )

            # Conservative shadowing check: local param or variable shadows outer scopes.
            if (
                scope_qname != module_name
                and name in self.table.local_bindings_by_scope.get((file_path, scope_qname), set())
            ):
                return (
                    "unresolved",
                    "unresolved_static",
                    [],
                    None,
                    f"Identifier '{name}' is shadowed by a local variable or parameter in '{scope_qname}'.",
                )

        # Check module-level import bindings.
        module_imports = [
            b
            for b in self.import_bindings_by_file[file_path].get(name, [])
            if (b.import_info.scope or module_name) == module_name
        ]
        if len(module_imports) == 1:
            return "resolved", "import_binding_match", [], module_imports[0], ""
        if len(module_imports) > 1:
            return (
                "ambiguous",
                "ambiguous_candidates",
                [],
                None,
                f"Multiple module-level import bindings for '{name}' in '{file_path}'.",
            )

        # Check wildcard imports conservatively.
        wildcard_matches: list[SymbolDefinition] = []
        for wb in self.wildcard_imports_by_file.get(file_path, []):
            if wb.target_file_path:
                wildcard_matches.extend(
                    self.table.lookup_module_symbol(wb.target_file_path, name)
                )
        if len(wildcard_matches) == 1:
            return "heuristic", "import_binding_match", wildcard_matches, None, ""
        if len(wildcard_matches) > 1:
            return (
                "ambiguous",
                "ambiguous_candidates",
                wildcard_matches,
                None,
                f"Multiple wildcard imports provide '{name}'.",
            )

        return "unresolved", "unresolved_static", [], None, f"Symbol '{name}' not resolved in '{file_path}'."

    def _resolve_base_class(
        self,
        parsed_file: ParsedFileResult,
        class_def: SymbolDefinition,
        base_expr: str,
    ) -> tuple[ResolvedDependency, SymbolDefinition | None]:
        file_path = parsed_file.file_path
        clean_base = _strip_generic_base(base_expr)

        if not clean_base:
            reason = f"Unsupported base class expression '{base_expr}'."
            return self._make_unresolved_inheritance_dep(
                class_def, file_path, base_expr, "unresolved", reason
            ), None

        if "." not in clean_base:
            status, category, defs, binding, reason = self._resolve_identifier_in_scope(
                parsed_file, class_def.parent_scope, clean_base
            )
            if defs and status in ("resolved", "heuristic"):
                target = defs[0]
                return ResolvedDependency(
                    relationship="INHERITS",
                    source_id=class_def.node_id,
                    source_qualified_name=class_def.qualified_name,
                    file_path=file_path,
                    line_number=class_def.start_line,
                    resolution_status=status,
                    confidence_category=category,
                    evidence=f"Class '{class_def.name}' inherits '{target.qualified_name}'.",
                    target_node_id=target.node_id,
                    target_name=target.qualified_name,
                    target_node_type=target.node_type,
                ), target

            if binding is not None:
                return self._inheritance_from_binding(
                    class_def, file_path, base_expr, binding
                )

            if status == "ambiguous":
                cands = [d.node_id for d in defs]
                return self._make_unresolved_inheritance_dep(
                    class_def, file_path, base_expr, "ambiguous", reason, cands
                ), None

            if clean_base in _BUILTIN_NAMES:
                ext_id = f"ext_sym:builtins.{clean_base}"
                return ResolvedDependency(
                    relationship="INHERITS",
                    source_id=class_def.node_id,
                    source_qualified_name=class_def.qualified_name,
                    file_path=file_path,
                    line_number=class_def.start_line,
                    resolution_status="external",
                    confidence_category="external_stdlib",
                    evidence=f"Class '{class_def.name}' inherits builtin '{clean_base}'.",
                    target_node_id=ext_id,
                    target_name=f"builtins.{clean_base}",
                    target_node_type="external_symbol",
                    is_external=True,
                    external_kind="stdlib",
                ), None

            return self._make_unresolved_inheritance_dep(
                class_def, file_path, base_expr, "unresolved", reason
            ), None

        # Dotted base class: e.g., models.BaseModel or abc.ABC
        parts = clean_base.split(".")
        head = parts[0]
        rest = parts[1:]
        bindings = self.import_bindings_by_file[file_path].get(head, [])
        if len(bindings) == 1:
            binding = bindings[0]
            if binding.is_external and binding.target_module_name:
                full_name = f"{binding.target_module_name}.{'.'.join(rest)}"
                ext_id = f"ext_sym:{full_name}"
                category = (
                    "external_stdlib"
                    if binding.external_kind == "stdlib"
                    else "external_third_party"
                )
                return ResolvedDependency(
                    relationship="INHERITS",
                    source_id=class_def.node_id,
                    source_qualified_name=class_def.qualified_name,
                    file_path=file_path,
                    line_number=class_def.start_line,
                    resolution_status="external",
                    confidence_category=category,
                    evidence=f"Class '{class_def.name}' inherits external '{full_name}'.",
                    target_node_id=ext_id,
                    target_name=full_name,
                    target_node_type="external_symbol",
                    is_external=True,
                    external_kind=binding.external_kind,
                ), None

            if binding.target_module_name and len(rest) == 1:
                sub_mod = binding.target_module_name
                files, _ = self.table.resolve_module_files(sub_mod)
                if len(files) == 1:
                    defs = self.table.lookup_module_symbol(files[0], rest[0])
                    if len(defs) == 1:
                        target = defs[0]
                        return ResolvedDependency(
                            relationship="INHERITS",
                            source_id=class_def.node_id,
                            source_qualified_name=class_def.qualified_name,
                            file_path=file_path,
                            line_number=class_def.start_line,
                            resolution_status="resolved",
                            confidence_category="import_binding_match",
                            evidence=f"Class '{class_def.name}' inherits '{target.qualified_name}' via module import.",
                            target_node_id=target.node_id,
                            target_name=target.qualified_name,
                            target_node_type=target.node_type,
                        ), target

        return self._make_unresolved_inheritance_dep(
            class_def,
            file_path,
            base_expr,
            "unresolved",
            f"Base class '{base_expr}' could not be statically resolved.",
        ), None

    def _inheritance_from_binding(
        self,
        class_def: SymbolDefinition,
        file_path: str,
        base_expr: str,
        binding: ImportBinding,
    ) -> tuple[ResolvedDependency, SymbolDefinition | None]:
        if binding.resolution_status in ("resolved", "heuristic") and binding.target_node_id:
            target_def = self.table.definitions_by_id.get(binding.target_node_id)
            if target_def is not None:
                return ResolvedDependency(
                    relationship="INHERITS",
                    source_id=class_def.node_id,
                    source_qualified_name=class_def.qualified_name,
                    file_path=file_path,
                    line_number=class_def.start_line,
                    resolution_status=binding.resolution_status,
                    confidence_category="import_binding_match",
                    evidence=f"Class '{class_def.name}' inherits imported '{target_def.qualified_name}'.",
                    target_node_id=target_def.node_id,
                    target_name=target_def.qualified_name,
                    target_node_type=target_def.node_type,
                ), target_def

        if binding.is_external and binding.target_node_id:
            return ResolvedDependency(
                relationship="INHERITS",
                source_id=class_def.node_id,
                source_qualified_name=class_def.qualified_name,
                file_path=file_path,
                line_number=class_def.start_line,
                resolution_status="external",
                confidence_category=binding.confidence_category,
                evidence=f"Class '{class_def.name}' inherits external '{binding.target_module_name}.{binding.target_symbol_name or base_expr}'.",
                target_node_id=binding.target_node_id,
                target_name=f"{binding.target_module_name}.{binding.target_symbol_name}"
                if binding.target_symbol_name
                else binding.target_module_name,
                target_node_type="external_symbol" if binding.target_symbol_name else "external_module",
                is_external=True,
                external_kind=binding.external_kind,
            ), None

        return self._make_unresolved_inheritance_dep(
            class_def,
            file_path,
            base_expr,
            binding.resolution_status if binding.resolution_status in ("ambiguous", "unresolved") else "unresolved",
            binding.reason or f"Imported base class '{base_expr}' could not be resolved.",
            binding.candidates,
        ), None

    def _make_unresolved_inheritance_dep(
        self,
        class_def: SymbolDefinition,
        file_path: str,
        base_expr: str,
        status: str,
        reason: str,
        candidates: list[str] | None = None,
    ) -> ResolvedDependency:
        return ResolvedDependency(
            relationship="INHERITS",
            source_id=class_def.node_id,
            source_qualified_name=class_def.qualified_name,
            file_path=file_path,
            line_number=class_def.start_line,
            resolution_status=status,
            confidence_category=(
                "ambiguous_candidates" if status == "ambiguous" else "unresolved_static"
            ),
            evidence=reason,
            unresolved_record=UnresolvedDependency(
                source_id=class_def.node_id,
                source_qualified_name=class_def.qualified_name,
                dependency_kind="inheritance",
                target_expression=base_expr,
                file_path=file_path,
                line_number=class_def.start_line,
                resolution_status=status,
                reason=reason,
                candidates=list(candidates or [])[: self.table.max_candidates],
            ),
        )

    def _resolve_single_call(
        self,
        parsed_file: ParsedFileResult,
        call: FunctionCallInfo,
    ) -> ResolvedDependency:
        file_path = parsed_file.file_path
        caller_qname = call.caller_qualified_name
        source_id, caller_def = self._find_caller_node(
            parsed_file, caller_qname, call.line_number
        )

        if call.call_type in ("dynamic_call", "chained_call") or call.resolution_status == "dynamic":
            reason = f"Dynamic or chained call expression '{call.callee_name}' cannot be resolved statically."
            return self._make_unresolved_call_dep(
                source_id, caller_qname, file_path, call, "dynamic", "dynamic_expression", reason
            )

        # Case 1: Bare function/class call `foo()`
        if call.call_type == "function_call":
            return self._resolve_bare_call(
                parsed_file, source_id, caller_qname, call
            )

        # Case 2: `self.method()` or `cls.method()`
        if call.call_type == "method_call":
            return self._resolve_self_or_cls_call(
                parsed_file, source_id, caller_def, caller_qname, call
            )

        # Case 3: `obj.attr()` or `mod.sub.fn()`
        if call.call_type == "attribute_call":
            return self._resolve_attribute_call(
                parsed_file, source_id, caller_qname, call
            )

        reason = f"Unsupported call expression '{call.callee_name}'."
        return self._make_unresolved_call_dep(
            source_id, caller_qname, file_path, call, "unresolved", "unresolved_static", reason
        )

    def _resolve_bare_call(
        self,
        parsed_file: ParsedFileResult,
        source_id: str,
        caller_qname: str,
        call: FunctionCallInfo,
    ) -> ResolvedDependency:
        file_path = parsed_file.file_path
        callee = call.callee_name

        status, category, defs, binding, reason = self._resolve_identifier_in_scope(
            parsed_file, caller_qname, callee
        )

        if defs and status in ("resolved", "heuristic"):
            target = defs[0]
            return ResolvedDependency(
                relationship="CALLS",
                source_id=source_id,
                source_qualified_name=caller_qname,
                file_path=file_path,
                line_number=call.line_number,
                resolution_status=status,
                confidence_category=category,
                evidence=f"Resolved call '{callee}' to '{target.qualified_name}'.",
                target_node_id=target.node_id,
                target_name=target.qualified_name,
                target_node_type=target.node_type,
            )

        if binding is not None:
            return self._call_from_binding(
                source_id, caller_qname, file_path, call, binding
            )

        if status == "ambiguous":
            cands = [d.node_id for d in defs]
            return self._make_unresolved_call_dep(
                source_id, caller_qname, file_path, call, "ambiguous", category, reason, cands
            )

        # Avoid treating builtins shadowed by local vars as builtin calls.
        if (
            callee in _BUILTIN_NAMES
            and "shadowed by a local" not in reason.lower()
        ):
            ext_id = f"ext_sym:builtins.{callee}"
            return ResolvedDependency(
                relationship="CALLS",
                source_id=source_id,
                source_qualified_name=caller_qname,
                file_path=file_path,
                line_number=call.line_number,
                resolution_status="external",
                confidence_category="external_stdlib",
                evidence=f"Call to Python builtin '{callee}'.",
                target_node_id=ext_id,
                target_name=f"builtins.{callee}",
                target_node_type="external_symbol",
                is_external=True,
                external_kind="stdlib",
            )

        return self._make_unresolved_call_dep(
            source_id, caller_qname, file_path, call, "unresolved", "unresolved_static", reason
        )

    def _call_from_binding(
        self,
        source_id: str,
        caller_qname: str,
        file_path: str,
        call: FunctionCallInfo,
        binding: ImportBinding,
    ) -> ResolvedDependency:
        if binding.resolution_status in ("resolved", "heuristic") and binding.target_node_id:
            target_def = self.table.definitions_by_id.get(binding.target_node_id)
            if target_def is not None:
                return ResolvedDependency(
                    relationship="CALLS",
                    source_id=source_id,
                    source_qualified_name=caller_qname,
                    file_path=file_path,
                    line_number=call.line_number,
                    resolution_status=binding.resolution_status,
                    confidence_category="import_binding_match",
                    evidence=f"Resolved imported call '{call.callee_name}' -> '{target_def.qualified_name}'.",
                    target_node_id=target_def.node_id,
                    target_name=target_def.qualified_name,
                    target_node_type=target_def.node_type,
                )
            # Target is a module file (e.g. calling something imported as file)
            return ResolvedDependency(
                relationship="CALLS",
                source_id=source_id,
                source_qualified_name=caller_qname,
                file_path=file_path,
                line_number=call.line_number,
                resolution_status=binding.resolution_status,
                confidence_category="import_binding_match",
                evidence=f"Resolved imported call '{call.callee_name}' -> '{binding.target_module_name}'.",
                target_node_id=binding.target_node_id,
                target_name=binding.target_module_name,
                target_node_type="file",
            )

        if binding.is_external and binding.target_node_id:
            target_label = (
                f"{binding.target_module_name}.{binding.target_symbol_name}"
                if binding.target_symbol_name
                else (binding.target_module_name or call.callee_name)
            )
            return ResolvedDependency(
                relationship="CALLS",
                source_id=source_id,
                source_qualified_name=caller_qname,
                file_path=file_path,
                line_number=call.line_number,
                resolution_status="external",
                confidence_category=binding.confidence_category,
                evidence=f"External call '{call.callee_name}' -> '{target_label}'.",
                target_node_id=binding.target_node_id,
                target_name=target_label,
                target_node_type="external_symbol" if binding.target_symbol_name else "external_module",
                is_external=True,
                external_kind=binding.external_kind,
            )

        status = (
            binding.resolution_status
            if binding.resolution_status in ("ambiguous", "unresolved")
            else "unresolved"
        )
        return self._make_unresolved_call_dep(
            source_id,
            caller_qname,
            file_path,
            call,
            status,
            "ambiguous_candidates" if status == "ambiguous" else "unresolved_static",
            binding.reason or f"Imported target for '{call.callee_name}' is unresolved.",
            binding.candidates,
        )

    def _find_enclosing_class_def(
        self,
        parsed_file: ParsedFileResult,
        caller_def: SymbolDefinition | None,
        caller_qname: str,
    ) -> SymbolDefinition | None:
        file_path = parsed_file.file_path
        cursor = caller_def.parent_scope if caller_def else caller_qname
        while cursor and cursor != parsed_file.module_name:
            matches = [
                d
                for d in self.table.classes_by_qname.get(cursor, [])
                if d.file_path == file_path
            ]
            if matches:
                return matches[-1]
            if "." not in cursor:
                break
            cursor = cursor.rsplit(".", 1)[0]
        return None

    def _resolve_self_or_cls_call(
        self,
        parsed_file: ParsedFileResult,
        source_id: str,
        caller_def: SymbolDefinition | None,
        caller_qname: str,
        call: FunctionCallInfo,
    ) -> ResolvedDependency:
        file_path = parsed_file.file_path
        _, method_name = call.callee_name.split(".", 1)
        class_def = self._find_enclosing_class_def(parsed_file, caller_def, caller_qname)

        if class_def is None:
            return self._make_unresolved_call_dep(
                source_id,
                caller_qname,
                file_path,
                call,
                "unresolved",
                "unresolved_static",
                f"No enclosing class found for '{call.callee_name}'.",
            )

        direct_methods = self.table.class_methods_by_name.get(
            (class_def.file_path, class_def.qualified_name, method_name), []
        )
        if len(direct_methods) == 1:
            target = direct_methods[0]
            return ResolvedDependency(
                relationship="CALLS",
                source_id=source_id,
                source_qualified_name=caller_qname,
                file_path=file_path,
                line_number=call.line_number,
                resolution_status="resolved",
                confidence_category="lexical_scope_match",
                evidence=f"Resolved '{call.callee_name}' to method '{target.qualified_name}'.",
                target_node_id=target.node_id,
                target_name=target.qualified_name,
                target_node_type=target.node_type,
            )

        if len(direct_methods) > 1:
            cands = [d.node_id for d in direct_methods]
            return self._make_unresolved_call_dep(
                source_id,
                caller_qname,
                file_path,
                call,
                "ambiguous",
                "ambiguous_candidates",
                f"Multiple definitions of method '{method_name}' on '{class_def.qualified_name}'.",
                cands,
            )

        # Search resolved base classes via bounded BFS.
        queue: deque[tuple[SymbolDefinition, int]] = deque(
            (base_def, 1)
            for base_def in self.class_inheritance_map.get(class_def.node_id, [])
        )
        visited: set[str] = {class_def.node_id}
        inherited_matches: list[SymbolDefinition] = []

        while queue:
            base_def, depth = queue.popleft()
            if base_def.node_id in visited or depth > _MAX_INHERITANCE_DEPTH:
                continue
            visited.add(base_def.node_id)

            base_methods = self.table.class_methods_by_name.get(
                (base_def.file_path, base_def.qualified_name, method_name), []
            )
            if base_methods:
                inherited_matches.extend(base_methods)
                continue

            for parent in self.class_inheritance_map.get(base_def.node_id, []):
                if parent.node_id not in visited:
                    queue.append((parent, depth + 1))

        if len(inherited_matches) == 1:
            target = inherited_matches[0]
            return ResolvedDependency(
                relationship="CALLS",
                source_id=source_id,
                source_qualified_name=caller_qname,
                file_path=file_path,
                line_number=call.line_number,
                resolution_status="heuristic",
                confidence_category="class_hierarchy_match",
                evidence=f"Resolved '{call.callee_name}' via base class '{target.parent_scope}' -> '{target.qualified_name}'.",
                target_node_id=target.node_id,
                target_name=target.qualified_name,
                target_node_type=target.node_type,
            )

        if len(inherited_matches) > 1:
            cands = [d.node_id for d in inherited_matches[: self.table.max_candidates]]
            return self._make_unresolved_call_dep(
                source_id,
                caller_qname,
                file_path,
                call,
                "ambiguous",
                "ambiguous_candidates",
                f"Multiple inherited candidates for '{call.callee_name}'.",
                cands,
            )

        return self._make_unresolved_call_dep(
            source_id,
            caller_qname,
            file_path,
            call,
            "unresolved",
            "unresolved_static",
            f"Method '{method_name}' not found on '{class_def.qualified_name}' or resolved bases.",
        )

    def _resolve_attribute_call(
        self,
        parsed_file: ParsedFileResult,
        source_id: str,
        caller_qname: str,
        call: FunctionCallInfo,
    ) -> ResolvedDependency:
        file_path = parsed_file.file_path
        parts = call.callee_name.split(".")
        head = parts[0]
        rest = parts[1:]

        # 1. Check local or imported symbol matching `head`.
        status, category, defs, binding, _ = self._resolve_identifier_in_scope(
            parsed_file, caller_qname, head
        )

        # Disambiguate dotted module prefixes when multiple `import pkg.sub` share `pkg`.
        if binding is None and status == "ambiguous":
            pkg_bindings = self.import_bindings_by_file[file_path].get(head, [])
            best_match: ImportBinding | None = None
            best_len = -1
            for cand in pkg_bindings:
                mod = cand.target_module_name or cand.import_info.module or ""
                if mod and call.callee_name.startswith(mod + ".") and len(mod) > best_len:
                    best_match = cand
                    best_len = len(mod)
            if best_match is not None:
                binding = best_match

        # Case 1a: `head` is an internal class (e.g., AuthService.from_env())
        if defs and status in ("resolved", "heuristic") and defs[0].node_type == "class" and len(rest) == 1:
            cls_def = defs[0]
            methods = self.table.class_methods_by_name.get(
                (cls_def.file_path, cls_def.qualified_name, rest[0]), []
            )
            if len(methods) == 1:
                target = methods[0]
                return ResolvedDependency(
                    relationship="CALLS",
                    source_id=source_id,
                    source_qualified_name=caller_qname,
                    file_path=file_path,
                    line_number=call.line_number,
                    resolution_status="resolved",
                    confidence_category="lexical_scope_match",
                    evidence=f"Resolved class method call '{call.callee_name}' -> '{target.qualified_name}'.",
                    target_node_id=target.node_id,
                    target_name=target.qualified_name,
                    target_node_type=target.node_type,
                )

        # Case 1b: `head` is an imported module, submodule, or class.
        if binding is not None:
            if binding.is_external and binding.target_module_name:
                full_target = f"{binding.target_module_name}.{'.'.join(rest)}"
                if binding.target_symbol_name:
                    full_target = f"{binding.target_module_name}.{binding.target_symbol_name}.{'.'.join(rest)}"
                ext_id = f"ext_sym:{full_target}"
                ext_cat = (
                    "external_stdlib"
                    if binding.external_kind == "stdlib"
                    else "external_third_party"
                )
                return ResolvedDependency(
                    relationship="CALLS",
                    source_id=source_id,
                    source_qualified_name=caller_qname,
                    file_path=file_path,
                    line_number=call.line_number,
                    resolution_status="external",
                    confidence_category=ext_cat,
                    evidence=f"External attribute call '{call.callee_name}' -> '{full_target}'.",
                    target_node_id=ext_id,
                    target_name=full_target,
                    target_node_type="external_symbol",
                    is_external=True,
                    external_kind=binding.external_kind,
                )

            # `head` bound to an internal module file (e.g. `import helpers` or `from core import parser`)
            if binding.target_file_path and binding.target_symbol_name is None:
                if len(rest) == 1:
                    defs_in_mod = self.table.lookup_module_symbol(
                        binding.target_file_path, rest[0]
                    )
                    if len(defs_in_mod) == 1:
                        target = defs_in_mod[0]
                        return ResolvedDependency(
                            relationship="CALLS",
                            source_id=source_id,
                            source_qualified_name=caller_qname,
                            file_path=file_path,
                            line_number=call.line_number,
                            resolution_status=binding.resolution_status,
                            confidence_category="import_binding_match",
                            evidence=f"Resolved module attribute call '{call.callee_name}' -> '{target.qualified_name}'.",
                            target_node_id=target.node_id,
                            target_name=target.qualified_name,
                            target_node_type=target.node_type,
                        )
                elif len(rest) == 2:
                    cls_defs = self.table.lookup_module_symbol(
                        binding.target_file_path, rest[0]
                    )
                    if len(cls_defs) == 1 and cls_defs[0].node_type == "class":
                        methods = self.table.class_methods_by_name.get(
                            (cls_defs[0].file_path, cls_defs[0].qualified_name, rest[1]),
                            [],
                        )
                        if len(methods) == 1:
                            target = methods[0]
                            return ResolvedDependency(
                                relationship="CALLS",
                                source_id=source_id,
                                source_qualified_name=caller_qname,
                                file_path=file_path,
                                line_number=call.line_number,
                                resolution_status="resolved",
                                confidence_category="import_binding_match",
                                evidence=f"Resolved '{call.callee_name}' -> '{target.qualified_name}'.",
                                target_node_id=target.node_id,
                                target_name=target.qualified_name,
                                target_node_type=target.node_type,
                            )

                # For `import core.scanner` followed by `core.scanner.scan()`, Python binds `head="core"`
                # to `core.scanner` module binding if single import. Try resolving prefix as module!
                if binding.import_info.import_type == "import" and binding.import_info.module:
                    mod_prefix = binding.import_info.module
                    if call.callee_name.startswith(mod_prefix + "."):
                        rem = call.callee_name[len(mod_prefix) + 1 :].split(".")
                        mod_files, _ = self.table.resolve_module_files(mod_prefix)
                        if len(mod_files) == 1 and len(rem) == 1:
                            defs_in_mod = self.table.lookup_module_symbol(mod_files[0], rem[0])
                            if len(defs_in_mod) == 1:
                                target = defs_in_mod[0]
                                return ResolvedDependency(
                                    relationship="CALLS",
                                    source_id=source_id,
                                    source_qualified_name=caller_qname,
                                    file_path=file_path,
                                    line_number=call.line_number,
                                    resolution_status="resolved",
                                    confidence_category="import_binding_match",
                                    evidence=f"Resolved dotted module call '{call.callee_name}' -> '{target.qualified_name}'.",
                                    target_node_id=target.node_id,
                                    target_name=target.qualified_name,
                                    target_node_type=target.node_type,
                                )

            # `head` bound to an imported internal class (e.g. `AuthService.from_env()`)
            if binding.target_node_id and binding.target_symbol_name and len(rest) == 1:
                cls_def = self.table.definitions_by_id.get(binding.target_node_id)
                if cls_def is not None and cls_def.node_type == "class":
                    methods = self.table.class_methods_by_name.get(
                        (cls_def.file_path, cls_def.qualified_name, rest[0]), []
                    )
                    if len(methods) == 1:
                        target = methods[0]
                        return ResolvedDependency(
                            relationship="CALLS",
                            source_id=source_id,
                            source_qualified_name=caller_qname,
                            file_path=file_path,
                            line_number=call.line_number,
                            resolution_status="resolved",
                            confidence_category="import_binding_match",
                            evidence=f"Resolved imported class method '{call.callee_name}' -> '{target.qualified_name}'.",
                            target_node_id=target.node_id,
                            target_name=target.qualified_name,
                            target_node_type=target.node_type,
                        )

        # 2. Conservative single-hop type annotation lookup on parameter or local variable.
        if len(rest) == 1:
            annotated_type = self.table.typed_locals_by_scope.get(
                (file_path, caller_qname), {}
            ).get(head)
            if annotated_type:
                t_status, _, t_defs, t_binding, _ = self._resolve_identifier_in_scope(
                    parsed_file, caller_qname, annotated_type
                )
                cls_def = None
                if t_defs and t_status in ("resolved", "heuristic") and t_defs[0].node_type == "class":
                    cls_def = t_defs[0]
                elif t_binding and t_binding.target_node_id:
                    cand = self.table.definitions_by_id.get(t_binding.target_node_id)
                    if cand is not None and cand.node_type == "class":
                        cls_def = cand

                if cls_def is not None:
                    methods = self.table.class_methods_by_name.get(
                        (cls_def.file_path, cls_def.qualified_name, rest[0]), []
                    )
                    if len(methods) == 1:
                        target = methods[0]
                        return ResolvedDependency(
                            relationship="CALLS",
                            source_id=source_id,
                            source_qualified_name=caller_qname,
                            file_path=file_path,
                            line_number=call.line_number,
                            resolution_status="heuristic",
                            confidence_category="class_hierarchy_match",
                            evidence=f"Resolved '{call.callee_name}' via type annotation '{head}: {annotated_type}' -> '{target.qualified_name}'.",
                            target_node_id=target.node_id,
                            target_name=target.qualified_name,
                            target_node_type=target.node_type,
                        )

        return self._make_unresolved_call_dep(
            source_id,
            caller_qname,
            file_path,
            call,
            "unresolved",
            "unresolved_static",
            f"Receiver '{head}' in '{call.callee_name}' cannot be resolved statically.",
        )

    def _make_unresolved_call_dep(
        self,
        source_id: str,
        caller_qname: str,
        file_path: str,
        call: FunctionCallInfo,
        status: str,
        confidence_category: str,
        reason: str,
        candidates: list[str] | None = None,
    ) -> ResolvedDependency:
        return ResolvedDependency(
            relationship="CALLS",
            source_id=source_id,
            source_qualified_name=caller_qname,
            file_path=file_path,
            line_number=call.line_number,
            resolution_status=status,
            confidence_category=confidence_category,
            evidence=reason,
            unresolved_record=UnresolvedDependency(
                source_id=source_id,
                source_qualified_name=caller_qname,
                dependency_kind="call",
                target_expression=call.callee_name,
                file_path=file_path,
                line_number=call.line_number,
                resolution_status=status,
                reason=reason,
                candidates=list(candidates or [])[: self.table.max_candidates],
            ),
        )
