"""Unit tests for Module 6 AST-aware code chunking and identifier normalization."""

from __future__ import annotations

from pathlib import Path

from core.code_chunker import (
    ASTCodeChunker,
    build_embedding_input,
    estimate_token_count,
    normalize_identifier,
)
from core.models import ChunkingConfig, RepositoryInfo


FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "search_project"


def test_normalize_identifier_cases_and_separators() -> None:
    assert normalize_identifier("validate_github_url") == "validate github url"
    assert normalize_identifier("RepositoryScanner") == "repository scanner"
    assert normalize_identifier("authenticateUser") == "authenticate user"
    assert normalize_identifier("HTTPSConnectionPool") == "https connection pool"
    assert normalize_identifier("core.parser/CodeParser") == "core parser code parser"
    assert normalize_identifier("") == ""


def test_ast_chunker_extracts_all_symbol_boundaries() -> None:
    auth_src = (FIXTURE_DIR / "auth_service.py").read_text(encoding="utf-8")
    repo_info = RepositoryInfo(
        name="search_project",
        owner="local",
        url="local://search_project",
        commit_sha="abc1234",
        branch="main",
    )
    chunker = ASTCodeChunker()
    batch = chunker.chunk_files(
        [("auth_service.py", auth_src)],
        repository_info=repo_info,
    )

    assert not batch.warnings
    by_qname = {c.qualified_name: c for c in batch.chunks}

    assert "auth_service.verify_token_signature" in by_qname
    assert by_qname["auth_service.verify_token_signature"].symbol_type == "function"
    assert (
        "auth_service.verify_token_signature._constant_time_compare" in by_qname
    )
    assert (
        by_qname[
            "auth_service.verify_token_signature._constant_time_compare"
        ].symbol_type
        == "nested_function"
    )
    assert "auth_service.AuthManager" in by_qname
    assert by_qname["auth_service.AuthManager"].symbol_type == "class"
    assert "auth_service.AuthManager.authenticateUser" in by_qname
    assert by_qname["auth_service.AuthManager.authenticateUser"].symbol_type == "method"
    assert "auth_service.async_refresh_tokens" in by_qname
    assert by_qname["auth_service.async_refresh_tokens"].symbol_type == "async_function"
    assert "auth_service" in by_qname
    assert by_qname["auth_service"].symbol_type == "module"

    # Normalized identifiers include human-readable words without altering source
    auth_method = by_qname["auth_service.AuthManager.authenticateUser"]
    assert "authenticate user" in auth_method.normalized_identifiers
    assert "def authenticateUser" in auth_method.code_excerpt
    assert auth_method.snapshot_id == "abc1234"
    assert (
        auth_method.graph_node_id
        == "func:auth_service.py:auth_service.AuthManager.authenticateUser@L32"
    )


def test_chunk_ids_are_deterministic() -> None:
    src = "def alpha():\n    return 1\n\ndef alpha():\n    return 2\n"
    chunker = ASTCodeChunker()
    first = chunker.chunk_files([("dup.py", src)])
    second = chunker.chunk_files([("dup.py", src)])

    assert [c.chunk_id for c in first.chunks] == [c.chunk_id for c in second.chunks]
    # Duplicate definitions in the same scope produce distinct chunk IDs
    func_ids = [c.chunk_id for c in first.chunks if c.symbol_type == "function"]
    assert len(func_ids) == 2
    assert func_ids[0] != func_ids[1]


def test_large_function_splits_at_statement_boundaries_with_overlap() -> None:
    graph_src = (FIXTURE_DIR / "graph_utils.py").read_text(encoding="utf-8")
    # Force low token budget so compute_cyclomatic_complexity splits cleanly
    cfg = ChunkingConfig(
        max_chunk_tokens=95,
        overlap_statements=1,
        include_module_chunk=False,
    )
    batch = ASTCodeChunker(config=cfg).chunk_files([("graph_utils.py", graph_src)])

    complexity_chunks = [
        c
        for c in batch.chunks
        if c.qualified_name == "graph_utils.compute_cyclomatic_complexity"
    ]
    assert len(complexity_chunks) >= 2
    assert all(c.is_split for c in complexity_chunks)
    assert [c.part_index for c in complexity_chunks] == list(
        range(1, len(complexity_chunks) + 1)
    )
    assert all(c.total_parts == len(complexity_chunks) for c in complexity_chunks)
    assert all(c.truncation_note for c in complexity_chunks)
    # Preserved monotonically increasing start lines and distinct chunk IDs
    assert len({c.chunk_id for c in complexity_chunks}) == len(complexity_chunks)
    assert complexity_chunks[0].start_line < complexity_chunks[-1].end_line


def test_chunker_handles_empty_and_syntax_error_safely() -> None:
    side_effect_src = "def broken(:\n    raise RuntimeError('should not execute')\n"
    valid_src = "def ok():\n    return 42\n"
    batch = ASTCodeChunker().chunk_files(
        [("empty.py", "   \n"), ("bad.py", side_effect_src), ("good.py", valid_src)]
    )

    assert len(batch.warnings) >= 1
    assert any("bad.py" in w for w in batch.warnings)
    assert any(c.qualified_name == "good.ok" for c in batch.chunks)


def test_chunk_limit_enforced() -> None:
    many_funcs = "\n".join(f"def f_{i}():\n    return {i}\n" for i in range(10))
    cfg = ChunkingConfig(max_chunks=3, include_module_chunk=False)
    batch = ASTCodeChunker(config=cfg).chunk_files([("many.py", many_funcs)])

    assert len(batch.chunks) == 3
    assert any("limit" in w.lower() for w in batch.warnings)


def test_build_embedding_input_and_token_estimator() -> None:
    text = build_embedding_input(
        qualified_name="core.mod.fn",
        symbol_type="function",
        normalized_identifiers="fn",
        file_path="core/mod.py",
        docstring="Check input.",
        code_excerpt="def fn():\n    return True",
    )
    assert "Qualified name: core.mod.fn" in text
    assert "Docstring: Check input." in text
    assert estimate_token_count(text) > 0
