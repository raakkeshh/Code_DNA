"""Unit tests for Module 6 SemanticSearchEngine (modes, filters, cache, eval)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from core.models import ChunkingConfig, EmbeddingConfig, QualityAnalysisResult, ComplexityMetric, RepositoryInfo
from core.semantic_search import SearchConfig, SemanticSearchEngine, evaluate_search_dataset


FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "search_project"


class DeterministicCodeEmbedder:
    """Offline deterministic keyword-projection embedder for unit tests."""

    _CONCEPTS = [
        ("token", "signature", "hmac", "authenticate", "session", "user", "login"),
        ("circular", "cycle", "cycles", "scc", "dependency", "graph", "adjacency"),
        ("cyclomatic", "complexity", "branch", "branches", "elif", "while", "if"),
        ("refresh", "async", "refreshed", "usernames"),
        ("test", "assert", "happy", "path"),
    ]

    def __init__(self, model_name: str = "mock-code-minilm") -> None:
        self._model_name = model_name
        self.embedded_batches: list[list[str]] = []

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def model_revision(self) -> str | None:
        return "mock-v1"

    @property
    def dimension(self) -> int:
        return len(self._CONCEPTS) + 1

    def _encode_one(self, text: str) -> np.ndarray:
        lower = text.lower()
        vec = np.zeros(self.dimension, dtype=np.float32)
        for i, keywords in enumerate(self._CONCEPTS):
            vec[i] = float(sum(lower.count(kw) for kw in keywords))
        vec[-1] = 0.05  # avoid zero-norm vectors on unrelated text
        vec /= float(np.linalg.norm(vec))
        return vec

    def embed_documents(self, texts: list[str]) -> np.ndarray:
        self.embedded_batches.append(list(texts))
        if not texts:
            return np.zeros((0, self.dimension), dtype=np.float32)
        return np.vstack([self._encode_one(t) for t in texts]).astype(np.float32)

    def embed_query(self, query: str) -> np.ndarray:
        return self._encode_one(query)


def _load_fixture_files() -> list[tuple[str, str]]:
    items: list[tuple[str, str]] = []
    for path in sorted(FIXTURE_DIR.rglob("*.py")):
        rel = path.relative_to(FIXTURE_DIR).as_posix()
        items.append((rel, path.read_text(encoding="utf-8")))
    return items


def test_semantic_lexical_and_hybrid_search_modes(tmp_path: Path) -> None:
    embedder = DeterministicCodeEmbedder()
    engine = SemanticSearchEngine(
        embedder=embedder,
        embedding_config=EmbeddingConfig(model_name="mock-code-minilm"),
        chunking_config=ChunkingConfig(include_module_chunk=False),
    )
    repo_info = RepositoryInfo(
        name="search_project",
        owner="local",
        url="local://search_project",
        commit_sha="rev1",
    )
    build_res = engine.build_index(
        _load_fixture_files(),
        repository_info=repo_info,
        index_name="proj",
        persist_dir=tmp_path / "proj",
    )
    assert build_res.total_chunks >= 6
    assert build_res.newly_embedded_chunks == build_res.total_chunks

    sem = engine.search("How are circular dependency cycles detected?", mode="semantic", top_k=3)
    assert sem.status == "success"
    assert sem.results[0].qualified_name == "graph_utils.detect_circular_dependencies"
    assert sem.results[0].semantic_similarity is not None
    assert sem.results[0].lexical_score is None

    lex = engine.search("verify_token_signature", mode="lexical", top_k=3)
    assert lex.results[0].qualified_name == "auth_service.verify_token_signature"
    assert lex.results[0].lexical_score is not None

    hyb = engine.search("authenticateUser session token", mode="hybrid", top_k=3)
    assert hyb.results[0].qualified_name == "auth_service.AuthManager.authenticateUser"
    assert hyb.results[0].semantic_rank == 1
    assert hyb.results[0].lexical_rank == 1
    assert "semantic" in hyb.results[0].explanation.lower()
    assert "lexical" in hyb.results[0].explanation.lower()


def test_metadata_filters_and_deduplication(tmp_path: Path) -> None:
    embedder = DeterministicCodeEmbedder()
    # Low token threshold forces splitting on compute_cyclomatic_complexity
    engine = SemanticSearchEngine(
        embedder=embedder,
        embedding_config=EmbeddingConfig(model_name="mock-code-minilm"),
        chunking_config=ChunkingConfig(max_chunk_tokens=95, include_module_chunk=False),
    )
    engine.build_index(_load_fixture_files(), index_name="proj", persist_dir=tmp_path / "proj")

    no_tests = engine.search(
        "authenticateUser assert happy path",
        mode="hybrid",
        top_k=10,
        exclude_tests=True,
    )
    assert all(not r.file_path.startswith("tests/") for r in no_tests.results)

    only_async = engine.search("refresh usernames", mode="hybrid", symbol_type="async_function")
    assert len(only_async.results) == 1
    assert only_async.results[0].qualified_name == "auth_service.async_refresh_tokens"

    only_prefix = engine.search("token", mode="lexical", file_path_prefix="auth_service.py")
    assert all(r.file_path.startswith("auth_service.py") for r in only_prefix.results)

    # Deduplication collapses multiple split subchunks of compute_cyclomatic_complexity
    deduped = engine.search(
        "cyclomatic complexity branches",
        mode="hybrid",
        top_k=5,
        deduplicate_components=True,
    )
    names_deduped = [r.qualified_name for r in deduped.results]
    assert names_deduped.count("graph_utils.compute_cyclomatic_complexity") == 1

    not_deduped = engine.search(
        "cyclomatic complexity branches",
        mode="hybrid",
        top_k=10,
        deduplicate_components=False,
    )
    names_raw = [r.qualified_name for r in not_deduped.results]
    assert names_raw.count("graph_utils.compute_cyclomatic_complexity") >= 2


def test_incremental_indexing_reuses_unchanged_and_removes_deleted(tmp_path: Path) -> None:
    embedder = DeterministicCodeEmbedder()
    cfg = EmbeddingConfig(model_name="mock-code-minilm")
    index_dir = tmp_path / "inc_idx"

    items_v1 = [
        ("mod_a.py", "def func_one():\n    return 'token'\n"),
        ("mod_b.py", "def func_two():\n    return 'cycle'\n"),
    ]
    engine1 = SemanticSearchEngine(embedder=embedder, embedding_config=cfg)
    r1 = engine1.build_index(items_v1, index_name="inc_idx", persist_dir=index_dir, use_cache=True)
    assert r1.newly_embedded_chunks == r1.total_chunks

    # v2: mod_a unchanged, mod_b deleted, mod_c added
    items_v2 = [
        ("mod_a.py", "def func_one():\n    return 'token'\n"),
        ("mod_c.py", "def func_three():\n    return 'complexity'\n"),
    ]
    engine2 = SemanticSearchEngine(embedder=embedder, embedding_config=cfg)
    r2 = engine2.build_index(items_v2, index_name="inc_idx", persist_dir=index_dir, use_cache=True)
    assert r2.cached_chunks_reused == 1  # function chunk of unchanged mod_a.py
    assert r2.newly_embedded_chunks == 1  # function chunk of new mod_c.py
    assert r2.removed_chunks == 1  # function chunk of deleted mod_b.py

    # Stale deleted symbol must never appear in results
    res = engine2.search("func_two cycle", mode="hybrid", top_k=5)
    assert all(r.file_path != "mod_b.py" for r in res.results)


def test_enrichment_attachment_and_evaluation_metrics() -> None:
    embedder = DeterministicCodeEmbedder()
    engine = SemanticSearchEngine(
        embedder=embedder,
        embedding_config=EmbeddingConfig(model_name="mock-code-minilm"),
        chunking_config=ChunkingConfig(include_module_chunk=False),
    )
    engine.build_index(_load_fixture_files(), index_name="eval_idx")

    q_report = QualityAnalysisResult(
        complexity_metrics=[
            ComplexityMetric(
                name="compute_cyclomatic_complexity",
                qualified_name="graph_utils.compute_cyclomatic_complexity",
                file_path="graph_utils.py",
                start_line=18,
                end_line=38,
                cyclomatic_complexity=10,
                complexity_category="moderate",
                max_nesting_depth=2,
                parameter_count=1,
                raw_parameter_count=1,
                statement_count=11,
                line_span=21,
                decision_breakdown={},
            )
        ]
    )
    engine.attach_enrichment(quality_report=q_report)

    res = engine.search("cyclomatic complexity", mode="semantic", top_k=2)
    assert res.results[0].enrichment["cyclomatic_complexity"] == 10

    dataset = [
        {
            "query": "Where are circular dependency cycles detected?",
            "relevant_symbols": ["graph_utils.detect_circular_dependencies"],
        },
        {
            "query": "Which function refreshes session tokens asynchronously?",
            "relevant_symbols": ["auth_service.async_refresh_tokens"],
        },
        {
            "query": "Unrelated Kubernetes Helm ingress rule",
            "relevant_symbols": [],
        },
    ]
    eval_res = evaluate_search_dataset(engine, dataset, index_name="eval_idx")
    assert eval_res.dataset_size == 3
    assert eval_res.mode_metrics["hybrid"]["evaluated_queries"] == 2
    assert eval_res.mode_metrics["hybrid"]["recall_at_5"] == 1.0
    assert eval_res.mode_metrics["hybrid"]["mrr"] >= 0.5


def test_embedding_config_changes_invalidate_cached_embeddings(tmp_path: Path) -> None:
    embedder = DeterministicCodeEmbedder()
    idx_dir = tmp_path / "cfg_cache_idx"
    items = [("mod.py", "def alpha():\n    return 'token'\n")]

    e1 = SemanticSearchEngine(
        embedder=embedder,
        embedding_config=EmbeddingConfig(
            model_name="mock-code-minilm",
            document_prefix="doc: ",
            max_seq_length=256,
        ),
        chunking_config=ChunkingConfig(include_module_chunk=False),
    )
    b1 = e1.build_index(items, index_name="cfg_idx", persist_dir=idx_dir, use_cache=True)
    assert b1.newly_embedded_chunks == 1

    # Changing document_prefix must invalidate old cached vectors
    e2 = SemanticSearchEngine(
        embedder=embedder,
        embedding_config=EmbeddingConfig(
            model_name="mock-code-minilm",
            document_prefix="passage: ",
            max_seq_length=256,
        ),
        chunking_config=ChunkingConfig(include_module_chunk=False),
    )
    b2 = e2.build_index(items, index_name="cfg_idx", persist_dir=idx_dir, use_cache=True)
    assert b2.cached_chunks_reused == 0
    assert b2.newly_embedded_chunks == 1
    assert any("changed" in w.lower() for w in b2.warnings)


def test_deduplication_expands_probe_to_preserve_unique_top_k() -> None:
    class _TokenAwareEmbedder(DeterministicCodeEmbedder):
        def count_tokens(self, text: str) -> int:
            return len(text.split())

    # Create 1 huge split function (>= 45 parts) + 8 small distinct functions
    big_fn = "def huge_fn():\n" + "\n".join(f"    v_{i} = 'token {i}'" for i in range(60))
    small_fns = "\n".join(f"def small_{i}():\n    return 'token'\n" for i in range(8))
    items = [("big.py", big_fn), ("small.py", small_fns)]

    engine = SemanticSearchEngine(
        embedder=_TokenAwareEmbedder(),
        embedding_config=EmbeddingConfig(model_name="mock-code-minilm", max_seq_length=15),
        chunking_config=ChunkingConfig(max_chunk_tokens=45, include_module_chunk=False),
    )
    build_res = engine.build_index(items, index_name="probe_idx")
    assert any("exceed model max_seq_length" in w for w in build_res.warnings)

    res = engine.search("token", mode="semantic", top_k=6, deduplicate_components=True)
    assert len(res.results) == 6
    assert len({r.qualified_name for r in res.results}) == 6


def test_pre_embedding_token_validation_and_index_config_mismatch(tmp_path: Path) -> None:
    from core.vector_store import IndexIncompatibleError

    class _StrictTokenEmbedder(DeterministicCodeEmbedder):
        def count_tokens(self, text: str) -> int:
            return len(text.split())

    long_single_line = 'def single_long():\n    return "' + ("word " * 40) + '"\n'
    embedder = _StrictTokenEmbedder()
    engine = SemanticSearchEngine(
        embedder=embedder,
        embedding_config=EmbeddingConfig(
            model_name="mock-code-minilm",
            document_prefix="passage: ",
            max_seq_length=25,
        ),
        chunking_config=ChunkingConfig(max_chunk_tokens=200, include_module_chunk=False),
    )
    idx_dir = tmp_path / "strict_idx"
    res = engine.build_index([("long_line.py", long_single_line)], index_name="strict_idx", persist_dir=idx_dir)
    assert any("exceed model max_seq_length" in w for w in res.warnings)
    # Every string actually passed to embed_documents must already satisfy max_seq_length!
    for batch in embedder.embedded_batches:
        for txt in batch:
            assert embedder.count_tokens(f"passage: {txt}") <= 25

    with pytest.raises(IndexIncompatibleError):
        SemanticSearchEngine.from_saved_index(
            "strict_idx",
            index_root=tmp_path,
            embedding_config=EmbeddingConfig(
                model_name="mock-code-minilm",
                document_prefix="different: ",
                max_seq_length=25,
            ),
        )

