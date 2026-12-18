"""Exact FAISS IndexFlatIP + NumPy fallback vector index & safe persistence (Module 6).

Security Notes:
    - Never uses ``pickle`` deserialization (``allow_pickle=False`` always).
    - Validates manifest integrity (SHA-256 over ``chunks.json`` + ``embeddings.npy``),
      array shapes, float32 dtypes, and resource bounds on load.
    - Rebuilds the in-memory FAISS ``IndexFlatIP`` directly from validated
      numeric arrays rather than deserializing arbitrary untrusted binary index files.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import shutil
from typing import Any

from core.embedding_engine import EmbeddingValidationError, normalize_vectors
from core.models import CodeChunk, IndexManifest

DEFAULT_INDEX_ROOT = Path("indexes")
INDEX_SCHEMA_VERSION = "1.2.0"
SUPPORTED_INDEX_SCHEMA_VERSIONS: frozenset[str] = frozenset({"1.0.0", "1.1.0", "1.2.0"})
DEFAULT_MAX_INDEX_CHUNKS = 20_000
DEFAULT_MAX_INDEX_BYTES = 500 * 1024 * 1024  # 500 MiB
DEFAULT_MAX_METADATA_FILE_BYTES = 100 * 1024 * 1024  # 100 MiB
_INDEX_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")


class VectorStoreError(Exception):
    """Base exception for Module 6 vector store and persistence failures."""


class IndexNotFoundError(VectorStoreError):
    """Raised when a requested persisted search index does not exist."""


class IndexCorruptedError(VectorStoreError):
    """Raised when persisted index data fails integrity or schema checks."""


class IndexIncompatibleError(VectorStoreError):
    """Raised when an index was built with an incompatible model or dimension."""


class IndexLimitError(VectorStoreError):
    """Raised when index chunk count or storage size exceeds configured limits."""


def validate_index_name(name: str) -> str:
    """Validate and return a safe directory name for persisted indexes."""
    if not isinstance(name, str) or not _INDEX_NAME_RE.match(name) or ".." in name:
        raise VectorStoreError(
            f"Invalid index name {name!r}. Use 1-80 alphanumeric, '.', '_', or '-' "
            "characters without path separators or '..'."
        )
    return name


def resolve_index_dir(index_name: str, index_root: str | Path = DEFAULT_INDEX_ROOT) -> Path:
    """Resolve and verify containment of an index directory under ``index_root``."""
    safe_name = validate_index_name(index_name)
    root = Path(index_root).resolve()
    target = (root / safe_name).resolve()
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise VectorStoreError(f"Index path escapes index root: {index_name!r}") from exc
    return target


def _try_import_faiss() -> Any | None:
    try:
        import faiss  # type: ignore[import-not-found]

        return faiss
    except Exception:
        return None


def _compute_integrity_digest(chunks_bytes: bytes, embeddings_bytes: bytes) -> str:
    hasher = hashlib.sha256()
    hasher.update(chunks_bytes)
    hasher.update(b"\x00")
    hasher.update(embeddings_bytes)
    return hasher.hexdigest()


class VectorStore:
    """In-memory and persistable exact inner-product vector index."""

    def __init__(
        self,
        *,
        prefer_faiss: bool = True,
        max_chunks: int = DEFAULT_MAX_INDEX_CHUNKS,
        max_index_bytes: int = DEFAULT_MAX_INDEX_BYTES,
    ) -> None:
        if max_chunks <= 0 or max_index_bytes <= 0:
            raise ValueError("max_chunks and max_index_bytes must be positive.")

        self.prefer_faiss = prefer_faiss
        self.max_chunks = max_chunks
        self.max_index_bytes = max_index_bytes

        self._faiss = _try_import_faiss() if prefer_faiss else None
        self.backend: str = "faiss" if self._faiss is not None else "numpy"

        self.chunks: list[CodeChunk] = []
        self.embeddings: Any = None
        self.dimension: int = 0
        self._faiss_index: Any = None
        self.chunk_id_to_pos: dict[str, int] = {}

    @property
    def is_empty(self) -> bool:
        return len(self.chunks) == 0

    def build(
        self,
        chunks: list[CodeChunk],
        embeddings: Any = None,
        *,
        expected_dimension: int | None = None,
    ) -> None:
        """Populate the index from ``chunks`` and optional float32 vectors (None => lexical-only)."""
        if len(chunks) > self.max_chunks:
            raise IndexLimitError(
                f"Chunk count ({len(chunks)}) exceeds limit of {self.max_chunks}."
            )

        if embeddings is None:
            self.chunks = list(chunks)
            self.embeddings = None
            self.dimension = 0
            self._faiss_index = None
            self.backend = "lexical"
            self.chunk_id_to_pos = {chunk.chunk_id: idx for idx, chunk in enumerate(self.chunks)}
            return

        import numpy as np

        if not chunks:
            self.chunks = []
            self.dimension = expected_dimension or 0
            self.embeddings = np.empty((0, self.dimension), dtype=np.float32)
            self._faiss_index = None
            self.chunk_id_to_pos = {}
            return

        arr = normalize_vectors(embeddings, allow_zero_norm=True)
        if arr.shape[0] != len(chunks):
            raise VectorStoreError(
                f"Mismatch between chunk count ({len(chunks)}) and embedding rows ({arr.shape[0]})."
            )
        if expected_dimension is not None and arr.shape[1] != expected_dimension:
            raise IndexIncompatibleError(
                f"Expected embedding dimension {expected_dimension}, got {arr.shape[1]}."
            )
        if arr.nbytes > self.max_index_bytes:
            raise IndexLimitError(
                f"Embedding array size ({arr.nbytes} bytes) exceeds limit of {self.max_index_bytes} bytes."
            )

        self.chunks = list(chunks)
        self.embeddings = np.ascontiguousarray(arr, dtype=np.float32)
        self.dimension = int(arr.shape[1])
        self.chunk_id_to_pos = {chunk.chunk_id: idx for idx, chunk in enumerate(self.chunks)}

        if self._faiss is not None:
            index = self._faiss.IndexFlatIP(self.dimension)
            index.add(self.embeddings)
            self._faiss_index = index
        else:
            self._faiss_index = None

    def search(
        self,
        query_vector: Any,
        *,
        top_k: int = 5,
        allowed_indices: list[int] | None = None,
    ) -> list[tuple[int, float]]:
        """Return deterministic Top-K ``(chunk_index, cosine_similarity)`` pairs."""
        import numpy as np

        if top_k <= 0:
            raise ValueError("top_k must be positive.")
        if self.is_empty or self.embeddings is None or self.dimension == 0:
            return []
        if allowed_indices is not None and len(allowed_indices) == 0:
            return []

        q_arr = normalize_vectors(query_vector, allow_zero_norm=False)
        if q_arr.shape[1] != self.dimension:
            raise IndexIncompatibleError(
                f"Query dimension ({q_arr.shape[1]}) does not match index dimension ({self.dimension})."
            )

        # Filtered exact search: compute inner product over the prefiltered subset
        # so metadata filters never miss relevant chunks.
        if allowed_indices is not None:
            valid_idx = [i for i in allowed_indices if 0 <= i < len(self.chunks)]
            if not valid_idx:
                return []
            sub_matrix = self.embeddings[valid_idx]
            scores = (sub_matrix @ q_arr[0]).astype(float)
            pairs = [
                (valid_idx[pos], float(scores[pos]))
                for pos in range(len(valid_idx))
            ]
            pairs.sort(key=lambda item: (-round(item[1], 7), self.chunks[item[0]].chunk_id))
            return pairs[:top_k]

        k = min(top_k, len(self.chunks))
        if self._faiss_index is not None:
            # Request slightly more when ties can occur, or exact all if small, for deterministic sort
            probe_k = min(len(self.chunks), max(k, k + 10))
            distances, indices = self._faiss_index.search(q_arr, probe_k)
            pairs = [
                (int(idx), float(dist))
                for idx, dist in zip(indices[0], distances[0])
                if idx >= 0
            ]
        else:
            scores = (self.embeddings @ q_arr[0]).astype(float)
            pairs = [(idx, float(scores[idx])) for idx in range(len(self.chunks))]

        pairs.sort(key=lambda item: (-round(item[1], 7), self.chunks[item[0]].chunk_id))
        return pairs[:k]

    def get_chunks_by_qualified_name(self, qualified_name: str) -> list[CodeChunk]:
        """Return all indexed chunks matching an exact qualified symbol name, ordered by part."""
        matched = [
            chunk
            for chunk in self.chunks
            if chunk.qualified_name == qualified_name
        ]
        matched.sort(key=lambda c: (c.file_path, c.start_line, c.part_index))
        return matched

    def get_neighboring_chunks(
        self,
        chunk: CodeChunk,
        *,
        window: int = 1,
        same_symbol_only: bool = True,
    ) -> list[CodeChunk]:
        """Retrieve neighboring chunks (e.g., implementation body parts of split functions)."""
        if window <= 0 or not self.chunks:
            return []
        if same_symbol_only:
            siblings = [
                c
                for c in self.chunks
                if c.file_path == chunk.file_path
                and c.qualified_name == chunk.qualified_name
                and c.chunk_id != chunk.chunk_id
                and abs(c.part_index - chunk.part_index) <= window
            ]
            siblings.sort(key=lambda c: (c.part_index, c.start_line))
            return siblings

        pos = self.chunk_id_to_pos.get(chunk.chunk_id)
        if pos is None:
            return []
        neighbors: list[CodeChunk] = []
        for offset in range(-window, window + 1):
            if offset == 0:
                continue
            cand_pos = pos + offset
            if 0 <= cand_pos < len(self.chunks):
                cand = self.chunks[cand_pos]
                if cand.file_path == chunk.file_path:
                    neighbors.append(cand)
        return neighbors

    def save(
        self,
        index_dir: str | Path,
        *,
        repository_name: str,
        repository_url: str,
        snapshot_id: str,
        source_snapshot_hash: str = "",
        commit_sha: str | None = None,
        model_name: str,
        model_revision: str | None,
        chunking_config: dict[str, Any],
        embedding_config: dict[str, Any] | None = None,
    ) -> IndexManifest:
        """Persist chunks, numeric embeddings (when enabled), manifest, and local FAISS index."""
        target_dir = Path(index_dir)
        target_dir.mkdir(parents=True, exist_ok=True)

        chunks_path = target_dir / "chunks.json"
        embeddings_path = target_dir / "embeddings.npy"
        manifest_path = target_dir / "manifest.json"
        faiss_path = target_dir / "index.faiss"

        chunks_payload = [chunk.to_dict() for chunk in self.chunks]
        chunks_bytes = json.dumps(chunks_payload, separators=(",", ":")).encode("utf-8")
        chunks_path.write_bytes(chunks_bytes)

        is_lexical = self.backend == "lexical" or (self.embeddings is None and len(self.chunks) > 0)
        if is_lexical:
            embeddings_bytes = b"lexical-only"
            if embeddings_path.exists():
                embeddings_path.unlink()
            if faiss_path.exists():
                faiss_path.unlink()
            norm_label = "none"
            backend_label = "lexical"
            dim_val = 0
        else:
            import numpy as np

            arr = (
                self.embeddings
                if self.embeddings is not None
                else np.empty((0, self.dimension), dtype=np.float32)
            )
            with embeddings_path.open("wb") as fh:
                np.save(fh, arr, allow_pickle=False)
            embeddings_bytes = embeddings_path.read_bytes()
            norm_label = "l2"
            backend_label = self.backend
            dim_val = self.dimension

        integrity_sha = _compute_integrity_digest(chunks_bytes, embeddings_bytes)
        manifest = IndexManifest(
            schema_version=INDEX_SCHEMA_VERSION,
            repository_name=repository_name,
            repository_url=repository_url,
            snapshot_id=snapshot_id,
            source_snapshot_hash=source_snapshot_hash or snapshot_id,
            commit_sha=commit_sha,
            model_name=model_name,
            model_revision=model_revision,
            embedding_dimension=dim_val,
            normalization=norm_label,
            embedding_config=dict(embedding_config or {}),
            chunking_config=chunking_config,
            chunk_count=len(self.chunks),
            index_backend=backend_label,
            created_at=datetime.now(timezone.utc).isoformat(),
            integrity_sha256=integrity_sha,
        )
        manifest_path.write_text(manifest.to_json(indent=2), encoding="utf-8")

        if not is_lexical and self._faiss_index is not None and self._faiss is not None:
            self._faiss.write_index(self._faiss_index, str(faiss_path))
        elif faiss_path.exists():
            faiss_path.unlink()

        return manifest

    @classmethod
    def load(
        cls,
        index_dir: str | Path,
        *,
        expected_model_name: str | None = None,
        prefer_faiss: bool = True,
        max_chunks: int = DEFAULT_MAX_INDEX_CHUNKS,
        max_index_bytes: int = DEFAULT_MAX_INDEX_BYTES,
        max_metadata_bytes: int = DEFAULT_MAX_METADATA_FILE_BYTES,
    ) -> tuple[VectorStore, IndexManifest]:
        """Validate and reload a persisted vector or lexical index safely without pickle."""
        target_dir = Path(index_dir)
        manifest_path = target_dir / "manifest.json"
        chunks_path = target_dir / "chunks.json"
        embeddings_path = target_dir / "embeddings.npy"

        if not target_dir.exists() or not manifest_path.exists():
            raise IndexNotFoundError(f"Search index not found in '{target_dir}'.")
        if not chunks_path.exists():
            raise IndexCorruptedError(
                f"Persisted index in '{target_dir}' is missing chunks.json."
            )

        for meta_file in (manifest_path, chunks_path):
            if meta_file.stat().st_size > max_metadata_bytes:
                raise IndexLimitError(
                    f"Metadata file '{meta_file.name}' exceeds limit of {max_metadata_bytes} bytes."
                )

        try:
            manifest_raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise IndexCorruptedError(f"Corrupted manifest.json: {exc}") from exc

        if (
            not isinstance(manifest_raw, dict)
            or manifest_raw.get("schema_version") not in SUPPORTED_INDEX_SCHEMA_VERSIONS
        ):
            raise IndexCorruptedError("Unsupported or missing index manifest schema_version.")

        required_manifest_keys = (
            "repository_name",
            "snapshot_id",
            "model_name",
            "embedding_dimension",
            "chunk_count",
            "integrity_sha256",
        )
        for key in required_manifest_keys:
            if key not in manifest_raw:
                raise IndexCorruptedError(f"Manifest missing required field '{key}'.")

        manifest = IndexManifest(
            schema_version=str(manifest_raw["schema_version"]),
            repository_name=str(manifest_raw["repository_name"]),
            repository_url=str(manifest_raw.get("repository_url", "")),
            snapshot_id=str(manifest_raw["snapshot_id"]),
            source_snapshot_hash=str(
                manifest_raw.get("source_snapshot_hash") or manifest_raw["snapshot_id"]
            ),
            commit_sha=manifest_raw.get("commit_sha"),
            model_name=str(manifest_raw["model_name"]),
            model_revision=manifest_raw.get("model_revision"),
            embedding_dimension=int(manifest_raw["embedding_dimension"]),
            normalization=str(manifest_raw.get("normalization", "l2")),
            embedding_config=dict(manifest_raw.get("embedding_config", {})),
            chunking_config=dict(manifest_raw.get("chunking_config", {})),
            chunk_count=int(manifest_raw["chunk_count"]),
            index_backend=str(manifest_raw.get("index_backend", "numpy")),
            created_at=str(manifest_raw.get("created_at", "")),
            integrity_sha256=str(manifest_raw["integrity_sha256"]),
        )

        if manifest.chunk_count > max_chunks:
            raise IndexLimitError(
                f"Manifest chunk_count ({manifest.chunk_count}) exceeds limit ({max_chunks})."
            )

        is_lexical = manifest.index_backend == "lexical"
        if not is_lexical:
            if not embeddings_path.exists():
                raise IndexCorruptedError(
                    f"Persisted index in '{target_dir}' is missing embeddings.npy."
                )
            if embeddings_path.stat().st_size > max_index_bytes:
                raise IndexLimitError(
                    f"Embeddings file exceeds limit of {max_index_bytes} bytes."
                )

        if expected_model_name and not is_lexical and manifest.model_name != expected_model_name:
            raise IndexIncompatibleError(
                f"Index was built with model '{manifest.model_name}', "
                f"but '{expected_model_name}' was requested."
            )

        chunks_bytes = chunks_path.read_bytes()
        embeddings_bytes = b"lexical-only" if is_lexical else embeddings_path.read_bytes()
        actual_sha = _compute_integrity_digest(chunks_bytes, embeddings_bytes)
        if actual_sha != manifest.integrity_sha256:
            raise IndexCorruptedError(
                "Index integrity SHA-256 verification failed; index files may be corrupted or tampered with."
            )

        try:
            raw_chunks = json.loads(chunks_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise IndexCorruptedError(f"Corrupted chunks.json: {exc}") from exc

        if not isinstance(raw_chunks, list) or len(raw_chunks) != manifest.chunk_count:
            raise IndexCorruptedError("chunks.json count does not match manifest chunk_count.")

        chunks = [_deserialize_chunk(item) for item in raw_chunks]

        if is_lexical:
            store = cls(
                prefer_faiss=False,
                max_chunks=max_chunks,
                max_index_bytes=max_index_bytes,
            )
            store.build(chunks, None, expected_dimension=0)
            return store, manifest

        import numpy as np

        try:
            with embeddings_path.open("rb") as fh:
                embeddings = np.load(fh, allow_pickle=False)
        except Exception as exc:
            raise IndexCorruptedError(f"Failed to load embeddings.npy safely: {exc}") from exc

        if embeddings.dtype != np.float32 or embeddings.ndim != 2:
            raise IndexCorruptedError(
                f"Invalid embeddings array dtype/shape: {embeddings.dtype}, {embeddings.shape}."
            )
        if embeddings.shape != (manifest.chunk_count, manifest.embedding_dimension):
            raise IndexCorruptedError(
                f"Embeddings shape {embeddings.shape} does not match manifest "
                f"({manifest.chunk_count}, {manifest.embedding_dimension})."
            )
        if embeddings.size > 0 and not np.all(np.isfinite(embeddings)):
            raise IndexCorruptedError("Loaded embeddings contain non-finite values.")

        store = cls(
            prefer_faiss=prefer_faiss,
            max_chunks=max_chunks,
            max_index_bytes=max_index_bytes,
        )
        # Always rebuild FAISS IndexFlatIP from validated numeric embeddings rather than
        # deserializing arbitrary binary FAISS index artifacts.
        store.build(
            chunks,
            embeddings,
            expected_dimension=manifest.embedding_dimension,
        )
        return store, manifest


def _deserialize_chunk(raw: dict[str, Any]) -> CodeChunk:
    if not isinstance(raw, dict):
        raise IndexCorruptedError("Each chunk entry must be a JSON object.")
    for req in (
        "chunk_id",
        "repository_name",
        "snapshot_id",
        "file_path",
        "qualified_name",
        "symbol_type",
        "start_line",
        "end_line",
        "code_excerpt",
    ):
        if req not in raw:
            raise IndexCorruptedError(f"Chunk entry missing required field '{req}'.")

    return CodeChunk(
        chunk_id=str(raw["chunk_id"]),
        repository_name=str(raw["repository_name"]),
        snapshot_id=str(raw["snapshot_id"]),
        file_path=str(raw["file_path"]),
        qualified_name=str(raw["qualified_name"]),
        symbol_type=str(raw["symbol_type"]),
        start_line=int(raw["start_line"]),
        end_line=int(raw["end_line"]),
        code_excerpt=str(raw["code_excerpt"]),
        docstring=raw.get("docstring"),
        signature=raw.get("signature"),
        parent_context=raw.get("parent_context"),
        normalized_identifiers=str(raw.get("normalized_identifiers", "")),
        embedding_text=str(raw.get("embedding_text", "")),
        content_hash=str(raw.get("content_hash", "")),
        graph_node_id=raw.get("graph_node_id"),
        is_split=bool(raw.get("is_split", False)),
        part_index=int(raw.get("part_index", 1)),
        total_parts=int(raw.get("total_parts", 1)),
        truncation_note=raw.get("truncation_note"),
        estimated_tokens=int(raw.get("estimated_tokens", 0)),
        metadata=dict(raw.get("metadata", {})),
    )


def list_saved_indexes(index_root: str | Path = DEFAULT_INDEX_ROOT) -> list[dict[str, Any]]:
    """List valid saved indexes under ``index_root`` with summary metadata."""
    root = Path(index_root)
    if not root.exists() or not root.is_dir():
        return []
    entries: list[dict[str, Any]] = []
    for child in sorted(root.iterdir(), key=lambda p: p.name):
        if not child.is_dir():
            continue
        manifest_file = child / "manifest.json"
        if not manifest_file.exists():
            continue
        try:
            data = json.loads(manifest_file.read_text(encoding="utf-8"))
        except Exception:
            continue
        entries.append(
            {
                "index_name": child.name,
                "repository_name": data.get("repository_name"),
                "snapshot_id": data.get("snapshot_id"),
                "model_name": data.get("model_name"),
                "chunk_count": data.get("chunk_count"),
                "index_backend": data.get("index_backend"),
                "created_at": data.get("created_at"),
            }
        )
    return entries


def delete_saved_index(
    index_name: str,
    index_root: str | Path = DEFAULT_INDEX_ROOT,
) -> bool:
    """Safely delete a persisted index directory under ``index_root``."""
    target_dir = resolve_index_dir(index_name, index_root=index_root)
    if not target_dir.exists():
        return False
    shutil.rmtree(target_dir)
    return True
