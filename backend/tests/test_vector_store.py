"""Unit tests for Module 6 VectorStore (FAISS/NumPy backends & safe persistence)."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from core.models import CodeChunk
from core.vector_store import (
    IndexCorruptedError,
    IndexIncompatibleError,
    IndexLimitError,
    IndexNotFoundError,
    VectorStore,
    VectorStoreError,
    delete_saved_index,
    list_saved_indexes,
    resolve_index_dir,
    validate_index_name,
)


def _sample_chunks() -> list[CodeChunk]:
    return [
        CodeChunk(
            chunk_id="chunk:a.py:a.alpha@L1",
            repository_name="demo",
            snapshot_id="s1",
            file_path="a.py",
            qualified_name="a.alpha",
            symbol_type="function",
            start_line=1,
            end_line=3,
            code_excerpt="def alpha():\n    return 1",
            content_hash="h1",
        ),
        CodeChunk(
            chunk_id="chunk:b.py:b.beta@L1",
            repository_name="demo",
            snapshot_id="s1",
            file_path="b.py",
            qualified_name="b.beta",
            symbol_type="function",
            start_line=1,
            end_line=3,
            code_excerpt="def beta():\n    return 2",
            content_hash="h2",
        ),
        CodeChunk(
            chunk_id="chunk:c.py:c.gamma@L1",
            repository_name="demo",
            snapshot_id="s1",
            file_path="c.py",
            qualified_name="c.gamma",
            symbol_type="class",
            start_line=1,
            end_line=5,
            code_excerpt="class gamma:\n    pass",
            content_hash="h3",
        ),
    ]


@pytest.mark.parametrize("prefer_faiss", [False, True])
def test_vector_store_exact_search_and_tie_breaking(prefer_faiss: bool) -> None:
    chunks = _sample_chunks()
    # Give chunks 0 and 2 identical embeddings to check deterministic chunk_id tie-break
    embeddings = np.asarray(
        [
            [1.0, 0.0, 0.0],
            [0.0, 1.0, 0.0],
            [1.0, 0.0, 0.0],
        ],
        dtype=np.float32,
    )
    store = VectorStore(prefer_faiss=prefer_faiss)
    store.build(chunks, embeddings)

    hits = store.search(np.asarray([1.0, 0.0, 0.0], dtype=np.float32), top_k=3)
    assert len(hits) == 3
    assert hits[0][0] == 0
    assert hits[1][0] == 2  # a.py < c.py lexicographically
    assert hits[0][1] == pytest.approx(1.0, abs=1e-6)
    assert hits[2][0] == 1
    assert hits[2][1] == pytest.approx(0.0, abs=1e-6)


def test_vector_store_empty_index() -> None:
    store = VectorStore(prefer_faiss=False)
    store.build([], np.zeros((0, 4), dtype=np.float32))
    assert store.is_empty
    assert store.search(np.asarray([1.0, 0.0, 0.0, 0.0], dtype=np.float32), top_k=5) == []


def test_vector_store_save_load_and_list_delete(tmp_path: Path) -> None:
    chunks = _sample_chunks()
    embeddings = np.asarray(
        [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]],
        dtype=np.float32,
    )
    store = VectorStore(prefer_faiss=True)
    store.build(chunks, embeddings)

    index_dir = resolve_index_dir("demo_repo", index_root=tmp_path)
    manifest = store.save(
        index_dir,
        repository_name="demo",
        repository_url="https://github.com/user/demo",
        snapshot_id="abc123",
        model_name="sentence-transformers/all-MiniLM-L6-v2",
        model_revision=None,
        chunking_config={"max_chunk_tokens": 220},
    )
    assert (index_dir / "manifest.json").is_file()
    assert (index_dir / "chunks.json").is_file()
    assert (index_dir / "embeddings.npy").is_file()
    assert manifest.chunk_count == 3

    loaded_store, loaded_manifest = VectorStore.load(
        index_dir,
        expected_model_name="sentence-transformers/all-MiniLM-L6-v2",
    )
    assert loaded_manifest.integrity_sha256 == manifest.integrity_sha256
    hits = loaded_store.search(np.asarray([0.0, 1.0, 0.0], dtype=np.float32), top_k=1)
    assert hits[0][0] == 1

    listed = list_saved_indexes(index_root=tmp_path)
    assert len(listed) == 1
    assert listed[0]["repository_name"] == "demo"

    assert delete_saved_index("demo_repo", index_root=tmp_path) is True
    assert delete_saved_index("demo_repo", index_root=tmp_path) is False


def test_vector_store_integrity_and_compatibility_checks(tmp_path: Path) -> None:
    chunks = _sample_chunks()
    embeddings = np.asarray(
        [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]],
        dtype=np.float32,
    )
    store = VectorStore(prefer_faiss=False)
    store.build(chunks, embeddings)
    index_dir = tmp_path / "idx"
    store.save(
        index_dir,
        repository_name="demo",
        repository_url="local://demo",
        snapshot_id="s1",
        model_name="model-a",
        model_revision=None,
        chunking_config={},
    )

    with pytest.raises(IndexIncompatibleError):
        VectorStore.load(index_dir, expected_model_name="model-b")

    # Tamper chunks.json without updating manifest SHA-256
    chunks_path = index_dir / "chunks.json"
    tampered = json.loads(chunks_path.read_text(encoding="utf-8"))
    tampered[0]["qualified_name"] = "tampered"
    chunks_path.write_text(json.dumps(tampered), encoding="utf-8")

    with pytest.raises(IndexCorruptedError):
        VectorStore.load(index_dir)

    with pytest.raises(IndexNotFoundError):
        VectorStore.load(tmp_path / "does_not_exist")


def test_index_name_path_traversal_and_resource_limits(tmp_path: Path) -> None:
    for bad in ["../escape", "a/b", "a\\b", "..", ".hidden", ""]:
        with pytest.raises(VectorStoreError):
            validate_index_name(bad)
        with pytest.raises(VectorStoreError):
            resolve_index_dir(bad, index_root=tmp_path)

    store = VectorStore(prefer_faiss=False, max_chunks=2)
    with pytest.raises(IndexLimitError):
        store.build(_sample_chunks(), np.eye(3, dtype=np.float32))
