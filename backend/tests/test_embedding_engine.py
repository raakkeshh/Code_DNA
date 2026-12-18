"""Unit tests for Module 6 EmbeddingEngine and vector normalization."""

from __future__ import annotations

import numpy as np
import pytest

from core.embedding_engine import (
    EmbeddingEngine,
    EmbeddingModelError,
    EmbeddingValidationError,
    normalize_vectors,
)
from core.models import EmbeddingConfig


class _FakeSentenceTransformer:
    """Minimal mock mimicking sentence_transformers.SentenceTransformer."""

    def __init__(self, *args, **kwargs) -> None:
        self.init_args = args
        self.init_kwargs = kwargs
        self.max_seq_length = 256
        self.calls: list[list[str]] = []

    def get_sentence_embedding_dimension(self) -> int:
        return 4

    def encode(
        self,
        texts,
        *,
        batch_size: int = 32,
        convert_to_numpy: bool = True,
        normalize_embeddings: bool = False,
        show_progress_bar: bool = False,
    ) -> np.ndarray:
        self.calls.append(list(texts))
        rows = []
        for idx, text in enumerate(texts):
            rows.append([float(len(text)), float(idx + 1), 2.0, 0.5])
        return np.asarray(rows, dtype=np.float32)


def test_normalize_vectors_unit_length_and_cosine_equivalence() -> None:
    raw = np.asarray([[3.0, 4.0, 0.0], [1.0, 2.0, 2.0]], dtype=np.float64)
    normed = normalize_vectors(raw)

    assert normed.dtype == np.float32
    assert normed.shape == (2, 3)
    np.testing.assert_allclose(np.linalg.norm(normed, axis=1), [1.0, 1.0], atol=1e-6)

    # Inner product of normalized vectors equals exact cosine similarity
    expected_cos = float(np.dot(raw[0], raw[1]) / (np.linalg.norm(raw[0]) * np.linalg.norm(raw[1])))
    assert float(np.dot(normed[0], normed[1])) == pytest.approx(expected_cos, abs=1e-6)


def test_normalize_vectors_rejects_invalid_shapes_nan_and_zero_norm() -> None:
    with pytest.raises(EmbeddingValidationError):
        normalize_vectors(np.asarray([], dtype=np.float32))
    with pytest.raises(EmbeddingValidationError):
        normalize_vectors(np.asarray([[1.0, float("nan")]], dtype=np.float32))
    with pytest.raises(EmbeddingValidationError):
        normalize_vectors(np.asarray([[0.0, 0.0, 0.0]], dtype=np.float32))


def test_embedding_engine_lazy_loading_and_prefixes(monkeypatch) -> None:
    fake_model = _FakeSentenceTransformer()
    created_instances = []

    def _fake_load(self):
        created_instances.append(fake_model)
        self._model = fake_model
        self._dimension = fake_model.get_sentence_embedding_dimension()
        return fake_model

    monkeypatch.setattr(EmbeddingEngine, "load_model", _fake_load)

    cfg = EmbeddingConfig(
        model_name="BAAI/bge-small-en-v1.5",
        query_prefix="Represent query: ",
        document_prefix="Code: ",
        batch_size=8,
    )
    engine = EmbeddingEngine(config=cfg)
    assert not engine.is_loaded

    docs = engine.embed_documents(["def a(): pass", "def b(): pass"])
    assert engine.is_loaded
    assert len(created_instances) == 1
    assert docs.shape == (2, 4)
    assert docs.dtype == np.float32
    assert fake_model.calls[0] == ["Code: def a(): pass", "Code: def b(): pass"]

    q = engine.embed_query("find a")
    assert q.shape == (4,)
    assert np.linalg.norm(q) == pytest.approx(1.0, abs=1e-6)
    assert fake_model.calls[1] == ["Represent query: find a"]


def test_embedding_engine_validates_query_and_reports_model_error(monkeypatch) -> None:
    engine = EmbeddingEngine(max_query_chars=20)
    with pytest.raises(EmbeddingValidationError):
        engine.embed_query("   ")
    with pytest.raises(EmbeddingValidationError):
        engine.embed_query("x" * 21)

    def _fail_import(name, *args, **kwargs):
        if name == "sentence_transformers":
            raise ImportError("sentence_transformers missing")
        return original_import(name, *args, **kwargs)

    import builtins

    original_import = builtins.__import__
    monkeypatch.setattr(builtins, "__import__", _fail_import)
    with pytest.raises(EmbeddingModelError):
        engine.load_model()
