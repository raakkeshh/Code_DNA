"""AST-aware Python code chunking and identifier normalization (Module 6).

Divides repository source files along logical AST boundaries (functions,
async functions, methods, nested functions, class summaries, and module-level
code) while preserving accurate source line ranges, deterministic chunk IDs,
and normalized identifier terms for semantic and lexical retrieval.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
from functools import lru_cache
import hashlib
import re
from typing import Callable, Iterable

from core.models import ChunkingConfig, CodeChunk, RepositoryInfo
from core.parser import (
    ASTComplexityError,
    DEFAULT_MAX_AST_DEPTH,
    DEFAULT_MAX_AST_NODES,
    DEFAULT_MAX_FILE_SIZE_BYTES,
    _check_ast_limits,
    derive_module_name,
    normalize_relative_path,
)

_WORD_RE = re.compile(r"[A-Za-z0-9_]+")
_PUNCT_RE = re.compile(r"[^\sA-Za-z0-9_]")
_CAMEL_BOUNDARY_1 = re.compile(r"([a-z0-9])([A-Z])")
_CAMEL_BOUNDARY_2 = re.compile(r"([A-Z]+)([A-Z][a-z])")
_SEP_RE = re.compile(r"[_\-./:\\]+")


@lru_cache(maxsize=16384)
def normalize_identifier(identifier: str) -> str:
    """Convert snake_case, camelCase, PascalCase, and dotted paths into words.

    Original source code is never modified; normalized terms are stored
    separately in chunk metadata and embedding input.
    """
    if not identifier:
        return ""
    text = _SEP_RE.sub(" ", identifier)
    text = _CAMEL_BOUNDARY_2.sub(r"\1 \2", text)
    text = _CAMEL_BOUNDARY_1.sub(r"\1 \2", text)
    tokens = [tok.lower() for tok in text.split() if tok.strip()]
    return " ".join(tokens)


def estimate_token_count(text: str) -> int:
    """Conservative offline WordPiece/BPE token estimate in O(len(text))."""
    if not text:
        return 0
    words = len(_WORD_RE.findall(text))
    punct = len(_PUNCT_RE.findall(text))
    return max(1, int(words * 1.15 + punct * 0.45))


def build_embedding_input(
    *,
    qualified_name: str,
    symbol_type: str,
    normalized_identifiers: str,
    file_path: str,
    docstring: str | None,
    code_excerpt: str,
    parent_context: str | None = None,
) -> str:
    """Construct structured embedding text from extracted repository metadata."""
    lines = [
        f"Qualified name: {qualified_name}",
        f"Type: {symbol_type}",
        f"Identifier words: {normalized_identifiers}",
        f"File: {file_path}",
    ]
    if parent_context:
        lines.append(f"Parent context: {parent_context}")
    if docstring:
        clean_doc = " ".join(docstring.strip().split())
        lines.append(f"Docstring: {clean_doc}")
    lines.append("Source:")
    lines.append(code_excerpt)
    return "\n".join(lines)


def _compute_content_hash(
    *,
    embedding_text: str,
    start_line: int,
    end_line: int,
    symbol_type: str,
) -> str:
    payload = f"{symbol_type}:{start_line}:{end_line}\n{embedding_text}".encode(
        "utf-8", errors="replace"
    )
    return hashlib.sha256(payload).hexdigest()


@dataclass(slots=True)
class ChunkBatchResult:
    """Collection of generated chunks and non-fatal chunking warnings."""

    chunks: list[CodeChunk] = field(default_factory=list)
    snapshot_id: str = ""
    source_snapshot_hash: str = ""
    commit_sha: str | None = None
    warnings: list[str] = field(default_factory=list)
    skipped_files: list[str] = field(default_factory=list)
    is_partial: bool = False


def compute_source_snapshot_hash(items: Iterable[object]) -> str:
    """Compute a deterministic 16-char SHA-256 fingerprint from sorted file paths & source contents."""
    collected: list[tuple[str, str]] = []
    for item in items:
        if isinstance(item, tuple) and len(item) == 2:
            rel_path = normalize_relative_path(str(item[0]))
            source = str(item[1])
        elif hasattr(item, "relative_path") and hasattr(item, "content"):
            rel_path = normalize_relative_path(str(getattr(item, "relative_path")))
            source = str(getattr(item, "content"))
        else:
            continue
        collected.append((rel_path, source))
    collected.sort(key=lambda pair: pair[0])
    hasher = hashlib.sha256()
    for rel_path, source in collected:
        hasher.update(rel_path.encode("utf-8", errors="replace"))
        hasher.update(b"\x00")
        hasher.update(source.encode("utf-8", errors="replace"))
        hasher.update(b"\x00")
    return hasher.hexdigest()[:16]


def _slice_lines(lines: list[str], start_line: int, end_line: int) -> str:
    start_idx = max(0, start_line - 1)
    end_idx = min(len(lines), max(start_idx + 1, end_line))
    return "\n".join(lines[start_idx:end_idx])


def _extract_signature_line(lines: list[str], node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) -> str:
    """Return the declaration header line(s) up to the body start."""
    body_start = node.body[0].lineno if node.body else (node.end_lineno or node.lineno)
    header_end = max(node.lineno, min(body_start - 1, node.end_lineno or node.lineno))
    header = _slice_lines(lines, node.lineno, header_end).strip()
    if not header:
        header = lines[node.lineno - 1].strip() if 0 <= node.lineno - 1 < len(lines) else node.name
    return header


def _format_func_signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    try:
        args_str = ast.unparse(node.args)
    except Exception:
        args_str = "..."
    ret = ""
    if node.returns is not None:
        try:
            ret = f" -> {ast.unparse(node.returns)}"
        except Exception:
            ret = ""
    return f"{prefix} {node.name}({args_str}){ret}"


class ASTCodeChunker:
    """Splits Python source files into AST-aligned, size-bounded ``CodeChunk``s."""

    def __init__(
        self,
        config: ChunkingConfig | None = None,
        *,
        token_counter: Callable[[str], int] | None = None,
        max_file_size_bytes: int = DEFAULT_MAX_FILE_SIZE_BYTES,
        max_ast_nodes: int = DEFAULT_MAX_AST_NODES,
        max_ast_depth: int = DEFAULT_MAX_AST_DEPTH,
    ) -> None:
        self.config = config or ChunkingConfig()
        self.token_counter = token_counter or estimate_token_count
        self.max_file_size_bytes = max_file_size_bytes
        self.max_ast_nodes = max_ast_nodes
        self.max_ast_depth = max_ast_depth
        self._cached_lines_id: int | None = None
        self._cached_line_prefix: list[int] | None = None

    def chunk_files(
        self,
        items: Iterable[object],
        *,
        repository_info: RepositoryInfo | None = None,
    ) -> ChunkBatchResult:
        """Chunk an iterable of ``ScannedFile`` or ``(relative_path, source)`` pairs."""
        repo_name = repository_info.name if repository_info else "workspace"
        snapshot_hasher = hashlib.sha256()

        collected_inputs: list[tuple[str, str]] = []
        for item in items:
            if isinstance(item, tuple) and len(item) == 2:
                rel_path = normalize_relative_path(str(item[0]))
                source = str(item[1])
            elif hasattr(item, "relative_path") and hasattr(item, "content"):
                rel_path = normalize_relative_path(str(getattr(item, "relative_path")))
                source = str(getattr(item, "content"))
            else:
                continue
            collected_inputs.append((rel_path, source))

        collected_inputs.sort(key=lambda pair: pair[0])
        for rel_path, source in collected_inputs:
            snapshot_hasher.update(rel_path.encode("utf-8", errors="replace"))
            snapshot_hasher.update(b"\x00")
            snapshot_hasher.update(source.encode("utf-8", errors="replace"))
            snapshot_hasher.update(b"\x00")

        source_snapshot_hash = snapshot_hasher.hexdigest()[:16]
        commit_sha = repository_info.commit_sha if repository_info else None
        snapshot_id = commit_sha or source_snapshot_hash

        result = ChunkBatchResult(
            snapshot_id=snapshot_id,
            source_snapshot_hash=source_snapshot_hash,
            commit_sha=commit_sha,
        )
        used_ids: set[str] = set()

        def _alloc_chunk_id(base_id: str) -> str:
            if base_id not in used_ids:
                used_ids.add(base_id)
                return base_id
            idx = 2
            while f"{base_id}#{idx}" in used_ids:
                idx += 1
            uid = f"{base_id}#{idx}"
            used_ids.add(uid)
            return uid

        for rel_path, source in collected_inputs:
            if len(result.chunks) >= self.config.max_chunks:
                result.is_partial = True
                result.warnings.append(
                    f"Maximum chunk limit ({self.config.max_chunks}) reached; remaining files skipped."
                )
                result.skipped_files.append(rel_path)
                continue

            source_bytes = len(source.encode("utf-8", errors="replace"))
            if source_bytes > self.max_file_size_bytes:
                result.is_partial = True
                result.skipped_files.append(rel_path)
                result.warnings.append(
                    f"Skipped chunking '{rel_path}': size ({source_bytes} bytes) exceeds limit."
                )
                continue

            if not source.strip():
                continue

            try:
                tree = ast.parse(source, filename=rel_path, type_comments=False)
                _check_ast_limits(
                    tree,
                    max_nodes=self.max_ast_nodes,
                    max_depth=self.max_ast_depth,
                )
            except (SyntaxError, ASTComplexityError, RecursionError, ValueError) as exc:
                result.is_partial = True
                result.skipped_files.append(rel_path)
                result.warnings.append(f"Skipped chunking '{rel_path}': {exc}")
                continue

            file_chunks = self._chunk_module_ast(
                tree=tree,
                source=source,
                file_path=rel_path,
                repository_name=repo_name,
                snapshot_id=snapshot_id,
                alloc_id=_alloc_chunk_id,
            )

            remaining = self.config.max_chunks - len(result.chunks)
            if len(file_chunks) > remaining:
                result.chunks.extend(file_chunks[:remaining])
                result.is_partial = True
                result.warnings.append(
                    f"Maximum chunk limit ({self.config.max_chunks}) reached inside '{rel_path}'."
                )
                break

            result.chunks.extend(file_chunks)

        return result

    def _chunk_module_ast(
        self,
        *,
        tree: ast.Module,
        source: str,
        file_path: str,
        repository_name: str,
        snapshot_id: str,
        alloc_id: Callable[[str], str],
    ) -> list[CodeChunk]:
        lines = source.splitlines()
        self._cached_lines_id = None
        self._cached_line_prefix = None
        module_name = derive_module_name(file_path)
        chunks: list[CodeChunk] = []

        # 1. Extract module-level chunk (imports, docstrings, constants, top-level statements)
        if self.config.include_module_chunk:
            mod_stmts = [
                stmt
                for stmt in tree.body
                if not isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            ]
            if mod_stmts:
                mod_chunk = self._build_module_chunks(
                    stmts=mod_stmts,
                    lines=lines,
                    file_path=file_path,
                    module_name=module_name,
                    module_docstring=ast.get_docstring(tree),
                    repository_name=repository_name,
                    snapshot_id=snapshot_id,
                    alloc_id=alloc_id,
                )
                chunks.extend(mod_chunk)

        # 2. Recursively extract classes, functions, methods, and nested functions
        def _visit_body(
            stmts: list[ast.stmt],
            parent_qname: str,
            parent_type: str,
            parent_ctx: str | None,
        ) -> None:
            for stmt in stmts:
                if isinstance(stmt, ast.ClassDef):
                    cls_qname = f"{parent_qname}.{stmt.name}"
                    if self.config.include_class_summary:
                        chunks.extend(
                            self._build_class_chunks(
                                node=stmt,
                                lines=lines,
                                file_path=file_path,
                                class_qname=cls_qname,
                                parent_context=parent_ctx or module_name,
                                repository_name=repository_name,
                                snapshot_id=snapshot_id,
                                alloc_id=alloc_id,
                            )
                        )
                    _visit_body(
                        stmt.body,
                        cls_qname,
                        "class",
                        f"class {stmt.name} ({cls_qname})",
                    )
                elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    fn_qname = f"{parent_qname}.{stmt.name}"
                    if parent_type == "class":
                        sym_type = "method"
                    elif parent_type == "function":
                        sym_type = "nested_function"
                    elif isinstance(stmt, ast.AsyncFunctionDef):
                        sym_type = "async_function"
                    else:
                        sym_type = "function"

                    chunks.extend(
                        self._build_function_chunks(
                            node=stmt,
                            lines=lines,
                            file_path=file_path,
                            fn_qname=fn_qname,
                            symbol_type=sym_type,
                            parent_context=parent_ctx or module_name,
                            repository_name=repository_name,
                            snapshot_id=snapshot_id,
                            alloc_id=alloc_id,
                        )
                    )
                    _visit_body(
                        stmt.body,
                        fn_qname,
                        "function",
                        f"function {stmt.name} ({fn_qname})",
                    )

        _visit_body(tree.body, module_name, "module", f"module {module_name}")
        return chunks

    def _build_module_chunks(
        self,
        *,
        stmts: list[ast.stmt],
        lines: list[str],
        file_path: str,
        module_name: str,
        module_docstring: str | None,
        repository_name: str,
        snapshot_id: str,
        alloc_id: Callable[[str], str],
    ) -> list[CodeChunk]:
        stmt_groups = self._split_statements_by_budget(
            stmts=stmts,
            lines=lines,
            header_text="",
            qualified_name=module_name,
            symbol_type="module",
            file_path=file_path,
            docstring=module_docstring,
            parent_context=None,
        )
        total_parts = len(stmt_groups)
        built: list[CodeChunk] = []
        for idx, (s_line, e_line, excerpt, note) in enumerate(stmt_groups, start=1):
            norm_ids = normalize_identifier(f"{module_name} {file_path}")
            emb_text = build_embedding_input(
                qualified_name=module_name,
                symbol_type="module",
                normalized_identifiers=norm_ids,
                file_path=file_path,
                docstring=module_docstring,
                code_excerpt=excerpt,
            )
            base_id = (
                f"chunk:file:{file_path}"
                if total_parts == 1
                else f"chunk:file:{file_path}#part{idx}"
            )
            built.append(
                CodeChunk(
                    chunk_id=alloc_id(base_id),
                    repository_name=repository_name,
                    snapshot_id=snapshot_id,
                    file_path=file_path,
                    qualified_name=module_name,
                    symbol_type="module",
                    start_line=s_line,
                    end_line=e_line,
                    code_excerpt=excerpt,
                    docstring=module_docstring,
                    signature=None,
                    parent_context=None,
                    normalized_identifiers=norm_ids,
                    embedding_text=emb_text,
                    content_hash=_compute_content_hash(
                        embedding_text=emb_text,
                        start_line=s_line,
                        end_line=e_line,
                        symbol_type="module",
                    ),
                    graph_node_id=f"file:{file_path}",
                    is_split=total_parts > 1,
                    part_index=idx,
                    total_parts=total_parts,
                    truncation_note=note,
                    estimated_tokens=self.token_counter(emb_text),
                )
            )
        return built

    def _build_class_chunks(
        self,
        *,
        node: ast.ClassDef,
        lines: list[str],
        file_path: str,
        class_qname: str,
        parent_context: str,
        repository_name: str,
        snapshot_id: str,
        alloc_id: Callable[[str], str],
    ) -> list[CodeChunk]:
        """Build compact class summary chunk without duplicating method bodies."""
        start_line = node.lineno
        end_line = node.end_lineno or node.lineno
        docstring = ast.get_docstring(node)

        summary_lines = [_extract_signature_line(lines, node)]
        if docstring:
            summary_lines.append(f'    """{docstring}"""')

        for stmt in node.body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                summary_lines.append(f"    {_format_func_signature(stmt)}: ...")
            elif isinstance(stmt, (ast.Assign, ast.AnnAssign)):
                try:
                    summary_lines.append(f"    {ast.unparse(stmt)}")
                except Exception:
                    continue

        excerpt = "\n".join(summary_lines)
        id_words = [class_qname, node.name] + [
            stmt.name
            for stmt in node.body
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef))
        ]
        norm_ids = normalize_identifier(" ".join(id_words))
        emb_text = build_embedding_input(
            qualified_name=class_qname,
            symbol_type="class",
            normalized_identifiers=norm_ids,
            file_path=file_path,
            docstring=docstring,
            code_excerpt=excerpt,
            parent_context=parent_context,
        )

        # Bound oversized class summary if it has dozens of methods/attributes
        trunc_note: str | None = None
        if self.token_counter(emb_text) > self.config.max_chunk_tokens:
            trimmed_lines: list[str] = []
            for line in summary_lines:
                candidate = "\n".join(trimmed_lines + [line])
                cand_emb = build_embedding_input(
                    qualified_name=class_qname,
                    symbol_type="class",
                    normalized_identifiers=norm_ids,
                    file_path=file_path,
                    docstring=docstring,
                    code_excerpt=candidate,
                    parent_context=parent_context,
                )
                if trimmed_lines and self.token_counter(cand_emb) > self.config.max_chunk_tokens:
                    break
                trimmed_lines.append(line)
            excerpt = "\n".join(trimmed_lines) + "\n    # ... additional members indexed individually"
            emb_text = build_embedding_input(
                qualified_name=class_qname,
                symbol_type="class",
                normalized_identifiers=norm_ids,
                file_path=file_path,
                docstring=docstring,
                code_excerpt=excerpt,
                parent_context=parent_context,
            )
            trunc_note = "Class summary trimmed to respect max_chunk_tokens; methods indexed separately."

        graph_id = f"class:{file_path}:{class_qname}@L{start_line}"
        chunk_id = alloc_id(f"chunk:{graph_id}")
        return [
            CodeChunk(
                chunk_id=chunk_id,
                repository_name=repository_name,
                snapshot_id=snapshot_id,
                file_path=file_path,
                qualified_name=class_qname,
                symbol_type="class",
                start_line=start_line,
                end_line=end_line,
                code_excerpt=excerpt,
                docstring=docstring,
                signature=_extract_signature_line(lines, node),
                parent_context=parent_context,
                normalized_identifiers=norm_ids,
                embedding_text=emb_text,
                content_hash=_compute_content_hash(
                    embedding_text=emb_text,
                    start_line=start_line,
                    end_line=end_line,
                    symbol_type="class",
                ),
                graph_node_id=graph_id,
                is_split=False,
                part_index=1,
                total_parts=1,
                truncation_note=trunc_note,
                estimated_tokens=self.token_counter(emb_text),
            )
        ]

    def _build_function_chunks(
        self,
        *,
        node: ast.FunctionDef | ast.AsyncFunctionDef,
        lines: list[str],
        file_path: str,
        fn_qname: str,
        symbol_type: str,
        parent_context: str,
        repository_name: str,
        snapshot_id: str,
        alloc_id: Callable[[str], str],
    ) -> list[CodeChunk]:
        start_line = node.lineno
        end_line = node.end_lineno or node.lineno
        docstring = ast.get_docstring(node)
        signature = _format_func_signature(node)
        full_excerpt = _slice_lines(lines, start_line, end_line)

        # Collect identifiers inside the function body for normalization
        body_names: list[str] = [fn_qname, node.name]
        for child in ast.walk(node):
            if isinstance(child, ast.Name):
                body_names.append(child.id)
            elif isinstance(child, ast.Attribute):
                body_names.append(child.attr)
        # Deduplicate while preserving order, bounded to keep header compact
        seen_words: set[str] = set()
        unique_names: list[str] = []
        for nm in body_names:
            if nm not in seen_words:
                seen_words.add(nm)
                unique_names.append(nm)
            if len(unique_names) >= 30:
                break
        norm_ids = normalize_identifier(" ".join(unique_names))

        full_emb_text = build_embedding_input(
            qualified_name=fn_qname,
            symbol_type=symbol_type,
            normalized_identifiers=norm_ids,
            file_path=file_path,
            docstring=docstring,
            code_excerpt=full_excerpt,
            parent_context=parent_context,
        )
        graph_id = f"func:{file_path}:{fn_qname}@L{start_line}"
        est_tokens = self.token_counter(full_emb_text)

        if est_tokens <= self.config.max_chunk_tokens:
            return [
                CodeChunk(
                    chunk_id=alloc_id(f"chunk:{graph_id}"),
                    repository_name=repository_name,
                    snapshot_id=snapshot_id,
                    file_path=file_path,
                    qualified_name=fn_qname,
                    symbol_type=symbol_type,
                    start_line=start_line,
                    end_line=end_line,
                    code_excerpt=full_excerpt,
                    docstring=docstring,
                    signature=signature,
                    parent_context=parent_context,
                    normalized_identifiers=norm_ids,
                    embedding_text=full_emb_text,
                    content_hash=_compute_content_hash(
                        embedding_text=full_emb_text,
                        start_line=start_line,
                        end_line=end_line,
                        symbol_type=symbol_type,
                    ),
                    graph_node_id=graph_id,
                    is_split=False,
                    part_index=1,
                    total_parts=1,
                    truncation_note=None,
                    estimated_tokens=est_tokens,
                )
            ]

        # Split oversized function at logical statement boundaries
        header_line = _extract_signature_line(lines, node)
        groups = self._split_statements_by_budget(
            stmts=node.body,
            lines=lines,
            header_text=header_line,
            qualified_name=fn_qname,
            symbol_type=symbol_type,
            file_path=file_path,
            docstring=docstring,
            parent_context=parent_context,
            normalized_identifiers=norm_ids,
        )
        total_parts = len(groups)
        built: list[CodeChunk] = []
        part_ids = [alloc_id(f"chunk:{graph_id}#part{i}") for i in range(1, total_parts + 1)]
        for idx, ((s_line, e_line, excerpt, note), chunk_id) in enumerate(
            zip(groups, part_ids), start=1
        ):
            # Extract identifiers specifically from this subchunk slice so implementation parts
            # (part 2..N) reflect their own logic cleanly rather than being diluted by distant lines.
            slice_tokens = [fn_qname, node.name]
            for ident in _WORD_RE.findall(excerpt):
                if len(ident) > 1 and not ident.isdigit():
                    slice_tokens.append(ident)
            part_unique: list[str] = []
            part_seen: set[str] = set()
            for tok in slice_tokens:
                if tok not in part_seen:
                    part_seen.add(tok)
                    part_unique.append(tok)
                if len(part_unique) >= 16:
                    break
            part_norm_ids = normalize_identifier(" ".join(part_unique))
            part_doc = docstring if idx == 1 else None

            emb_text = build_embedding_input(
                qualified_name=fn_qname,
                symbol_type=symbol_type,
                normalized_identifiers=part_norm_ids,
                file_path=file_path,
                docstring=part_doc,
                code_excerpt=excerpt,
                parent_context=parent_context,
            )
            built.append(
                CodeChunk(
                    chunk_id=chunk_id,
                    repository_name=repository_name,
                    snapshot_id=snapshot_id,
                    file_path=file_path,
                    qualified_name=fn_qname,
                    symbol_type=symbol_type,
                    start_line=s_line,
                    end_line=e_line,
                    code_excerpt=excerpt,
                    docstring=part_doc,
                    signature=signature,
                    parent_context=parent_context,
                    normalized_identifiers=part_norm_ids,
                    embedding_text=emb_text,
                    content_hash=_compute_content_hash(
                        embedding_text=emb_text,
                        start_line=s_line,
                        end_line=e_line,
                        symbol_type=symbol_type,
                    ),
                    graph_node_id=graph_id,
                    is_split=True,
                    part_index=idx,
                    total_parts=total_parts,
                    truncation_note=note,
                    estimated_tokens=self.token_counter(emb_text),
                    metadata={
                        "sibling_chunk_ids": [pid for pid in part_ids if pid != chunk_id],
                    },
                )
            )
        return built

    def _split_statements_by_budget(
        self,
        *,
        stmts: list[ast.stmt],
        lines: list[str],
        header_text: str,
        qualified_name: str,
        symbol_type: str,
        file_path: str,
        docstring: str | None,
        parent_context: str | None,
        normalized_identifiers: str | None = None,
    ) -> list[tuple[int, int, str, str]]:
        """Split a statement sequence into token-bounded chunks with statement overlap."""
        norm_ids = normalized_identifiers or normalize_identifier(qualified_name)
        max_tokens = self.config.max_chunk_tokens
        overlap = self.config.overlap_statements

        def _measure_prefix_tokens() -> tuple[int, list[int]]:
            header_emb = build_embedding_input(
                qualified_name=qualified_name,
                symbol_type=symbol_type,
                normalized_identifiers=norm_ids,
                file_path=file_path,
                docstring=docstring,
                code_excerpt=header_text,
                parent_context=parent_context,
            )
            overhead = self.token_counter(header_emb)
            # Precompute O(1) prefix sums of per-line token deltas ONCE per file,
            # subtracting empty-input special-token / prefix baseline so each line is not over-counted.
            if self._cached_lines_id != id(lines) or self._cached_line_prefix is None:
                baseline = max(0, int(self.token_counter("")))
                prefix = [0] * (len(lines) + 1)
                for idx_line, raw_line in enumerate(lines, start=1):
                    delta = max(0, int(self.token_counter(raw_line)) - baseline)
                    prefix[idx_line] = prefix[idx_line - 1] + delta
                self._cached_lines_id = id(lines)
                self._cached_line_prefix = prefix
            else:
                prefix = self._cached_line_prefix
            return overhead, prefix

        overhead_tokens, prefix_tokens = _measure_prefix_tokens()

        def _range_tokens(s_line: int, e_line: int) -> int:
            s_clamped = max(1, s_line)
            e_clamped = min(len(lines), e_line)
            if e_clamped < s_clamped:
                return overhead_tokens
            return overhead_tokens + (prefix_tokens[e_clamped] - prefix_tokens[s_clamped - 1])

        groups: list[tuple[int, int, str, str]] = []
        idx = 0
        while idx < len(stmts):
            current_stmts: list[ast.stmt] = []
            j = idx
            while j < len(stmts):
                cand_stmts = current_stmts + [stmts[j]]
                s_line = cand_stmts[0].lineno
                e_line = cand_stmts[-1].end_lineno or cand_stmts[-1].lineno
                tok_est = _range_tokens(s_line, e_line)
                if current_stmts and tok_est > max_tokens:
                    break
                current_stmts = cand_stmts
                j += 1
                if tok_est > max_tokens:
                    # Single oversized statement; stop growing and split by lines below
                    break

            s_line = current_stmts[0].lineno
            e_line = current_stmts[-1].end_lineno or current_stmts[-1].lineno

            if len(current_stmts) == 1 and _range_tokens(s_line, e_line) > max_tokens:
                # Split single massive statement into line windows in O(lines)
                line_chunks = self._split_single_block_by_lines(
                    s_line=s_line,
                    e_line=e_line,
                    lines=lines,
                    header_text=header_text,
                    range_tokens_fn=_range_tokens,
                    max_tokens=max_tokens,
                )
                groups.extend(line_chunks)
            else:
                body_excerpt = _slice_lines(lines, s_line, e_line)
                full = f"{header_text}\n{body_excerpt}" if header_text else body_excerpt
                groups.append(
                    (
                        s_line,
                        e_line,
                        full,
                        f"Split at statement boundaries (max_chunk_tokens={max_tokens}).",
                    )
                )

            if j >= len(stmts):
                break
            next_idx = max(idx + 1, j - overlap)
            idx = next_idx

        return groups

    @staticmethod
    def _split_single_block_by_lines(
        *,
        s_line: int,
        e_line: int,
        lines: list[str],
        header_text: str,
        range_tokens_fn: Callable[[int, int], int],
        max_tokens: int,
    ) -> list[tuple[int, int, str, str]]:
        """Fallback line-window splitter for single statements exceeding token budget."""
        subgroups: list[tuple[int, int, str, str]] = []
        cursor = s_line
        while cursor <= e_line:
            end_cursor = cursor
            while end_cursor < e_line:
                if range_tokens_fn(cursor, end_cursor + 1) > max_tokens:
                    break
                end_cursor += 1
            excerpt = _slice_lines(lines, cursor, end_cursor)
            full = f"{header_text}\n{excerpt}" if header_text else excerpt
            subgroups.append(
                (
                    cursor,
                    end_cursor,
                    full,
                    f"Split oversized statement by line boundaries (max_chunk_tokens={max_tokens}).",
                )
            )
            if end_cursor >= e_line:
                break
            cursor = max(cursor + 1, end_cursor)
        return subgroups
