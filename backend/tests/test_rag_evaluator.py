"""Unit tests for Module 7 deterministic RAG evaluation metrics."""

from __future__ import annotations

from pathlib import Path

from core.llm_provider import MockLLMProvider
from core.models import ChunkingConfig, EmbeddingConfig, RepositoryInfo
from core.rag_engine import RAGConfig, RAGEngine
from core.rag_evaluator import evaluate_rag_dataset
from core.semantic_search import SemanticSearchEngine
from tests.test_rag_engine import _RAGMockEmbedder


def test_rag_evaluator_computes_deterministic_and_oos_metrics() -> None:
    files = [
        ("auth.py", 'def validate_token(tok: str) -> bool:\n    """Validate token string."""\n    return bool(tok)\n'),
        ("service.py", 'def login(user: str) -> bool:\n    """Authenticate session."""\n    return bool(user)\n'),
    ]
    repo = RepositoryInfo(name="eval_repo", owner="local", url="local://eval_repo", commit_sha="s1")
    se = SemanticSearchEngine(
        embedder=_RAGMockEmbedder(),
        embedding_config=EmbeddingConfig(model_name="mock-rag-minilm"),
        chunking_config=ChunkingConfig(include_module_chunk=False),
    )
    se.build_index(files, repository_info=repo, index_name="eval_repo")

    engine = RAGEngine(
        search_engine=se,
        llm_provider=MockLLMProvider(),
        rag_config=RAGConfig(min_semantic_similarity=0.55),
    )

    dataset = [
        {
            "id": "e1",
            "question": "Where is validate_token defined?",
            "expected_intent": "symbol_discovery",
            "expected_symbols": ["auth.validate_token"],
            "expected_files": ["auth.py"],
            "out_of_scope": False,
        },
        {
            "id": "e2",
            "question": "Configure Kubernetes Helm chart ingress autoscaling.",
            "expected_intent": "out_of_scope",
            "expected_symbols": [],
            "expected_files": [],
            "out_of_scope": True,
        },
    ]

    result = evaluate_rag_dataset(engine, dataset, index_name="eval_repo")
    assert result.dataset_size == 2
    assert result.retrieval_recall_at_5 == 1.0
    assert result.retrieval_mrr == 1.0
    assert result.citation_validity_rate == 1.0
    assert result.out_of_scope_rejection_rate == 1.0
    assert result.sufficiency_accuracy == 1.0
    assert result.provider_failure_count == 0
    assert any("MockLLMProvider" in n for n in result.notes)


def test_evaluator_separates_symbol_file_raw_vs_context_and_provider_failures() -> None:
    files = [
        ("auth.py", 'def fn_one():\n    return 1\n\ndef fn_two():\n    return 2\n'),
        ("billing.py", 'def charge():\n    return 3\n'),
    ]
    repo = RepositoryInfo(name="eval_sep", owner="local", url="local://eval_sep", commit_sha="s2")
    se = SemanticSearchEngine(
        embedder=_RAGMockEmbedder(),
        embedding_config=EmbeddingConfig(model_name="mock-rag-minilm"),
        chunking_config=ChunkingConfig(include_module_chunk=False),
    )
    se.build_index(files, repository_info=repo, index_name="eval_sep")

    # 1. Multiple expected symbols + unlabeled overview question + no OOS rows
    engine_ok = RAGEngine(
        search_engine=se,
        llm_provider=MockLLMProvider(),
        rag_config=RAGConfig(min_semantic_similarity=0.0, top_k=5),
    )
    ds = [
        {
            "id": "multi",
            "question": "Explain fn_one and fn_two in auth.py",
            "expected_intent": "code_explanation",
            "expected_symbols": ["auth.fn_one", "auth.fn_two"],
            "expected_files": ["auth.py"],
            "out_of_scope": False,
        },
        {
            "id": "unlabeled",
            "question": "Give an overview of auth.py",
            "expected_intent": "general_understanding",
            "expected_symbols": [],
            "expected_files": [],
            "out_of_scope": False,
        },
    ]
    res = evaluate_rag_dataset(engine_ok, ds, index_name="eval_sep")
    assert res.symbol_metrics["evaluated_queries"] == 1
    assert res.file_metrics["evaluated_queries"] == 1
    assert res.symbol_metrics["recall_at_5"] <= 1.0
    assert res.out_of_scope_rejection_rate is None  # N/A when 0 OOS queries
    assert res.intent_evaluated_queries == 2
    assert res.retrieval_symbol_metrics["status"] == "evaluated"

    # 2. Provider errors must NOT count as adequate sufficiency or citation validity
    from core.llm_provider import LLMConnectionError

    class _AlwaysFailProvider:
        provider_name = "mock"
        model_name = "broken"

        def generate(self, **_kwargs):
            raise LLMConnectionError("down")

        def stream_generate(self, **_kwargs):
            raise LLMConnectionError("down")

    engine_fail = RAGEngine(search_engine=se, llm_provider=_AlwaysFailProvider())
    res_fail = evaluate_rag_dataset(engine_fail, ds[:1], index_name="eval_sep")
    assert res_fail.provider_failure_count == 1
    assert res_fail.sufficiency_accuracy == 0.0
    assert res_fail.citation_validity_rate is None
