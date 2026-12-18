"""Local SentenceTransformer embedding engine and L2 vector normalization (Module 6).

Why Normalized Inner Product = Cosine Similarity:
    For any two L2-normalized vectors u and v (||u|| = ||v|| = 1), their inner
    product is <u, v> = ||u|| * ||v|| * cos(theta) = cos(theta). Normalizing all
    corpus and query vectors to unit float32 length makes FAISS ``IndexFlatIP``
    and NumPy matrix multiplication compute exact cosine similarity.
"""

from __future__ import annotations

from typing import Any, Protocol

from core.models import EmbeddingConfig

DEFAULT_MAX_QUERY_CHARS = 2_000


class EmbeddingError(Exception):
    """Base exception for Module 6 embedding failures."""


class EmbeddingModelError(EmbeddingError):
    """Raised when an embedding model cannot be downloaded, loaded, or executed."""


class EmbeddingValidationError(EmbeddingError, ValueError):
    """Raised when query text or embedding vectors fail validation."""


class EmbedderProtocol(Protocol):
    """Protocol satisfied by ``EmbeddingEngine`` and deterministic test mocks."""

    @property
    def model_name(self) -> str: ...

    @property
    def model_revision(self) -> str | None: ...

    @property
    def dimension(self) -> int: ...

    def embed_documents(self, texts: list[str]) -> Any: ...

    def embed_query(self, query: str) -> Any: ...


def normalize_vectors(vectors: Any, *, allow_zero_norm: bool = False) -> Any:
    """Validate and L2-normalize a 1D or 2D vector array into float32."""
    import numpy as np

    arr = np.asarray(vectors, dtype=np.float32)
    if arr.ndim == 1:
        arr = arr.reshape(1, -1)
    if arr.ndim != 2:
        raise EmbeddingValidationError(
            f"Expected 1D or 2D embedding array, got shape {arr.shape}."
        )
    if arr.shape[0] == 0 or arr.shape[1] == 0:
        raise EmbeddingValidationError(
            f"Embedding array cannot be empty (shape {arr.shape})."
        )
    if not np.all(np.isfinite(arr)):
        raise EmbeddingValidationError(
            "Embedding array contains non-finite values (NaN or Inf)."
        )

    norms = np.linalg.norm(arr, axis=1, keepdims=True)
    zero_mask = norms <= 1e-12
    if np.any(zero_mask) and not allow_zero_norm:
        raise EmbeddingValidationError(
            "Zero-norm embedding vector cannot be L2-normalized."
        )

    safe_norms = np.where(zero_mask, 1.0, norms)
    normalized = (arr / safe_norms).astype(np.float32, copy=False)
    return normalized


class EmbeddingEngine:
    """Lazy-loading local SentenceTransformer wrapper for code and query embeddings."""

    def __init__(
        self,
        config: EmbeddingConfig | None = None,
        *,
        max_query_chars: int = DEFAULT_MAX_QUERY_CHARS,
    ) -> None:
        if max_query_chars <= 0:
            raise ValueError("max_query_chars must be positive.")
        self.config = config or EmbeddingConfig()
        self.max_query_chars = max_query_chars
        self._model: Any = None
        self._tokenizer: Any = None
        self._dimension: int | None = None

    @property
    def model_name(self) -> str:
        return self.config.model_name

    @property
    def model_revision(self) -> str | None:
        return self.config.model_revision

    @property
    def is_loaded(self) -> bool:
        return self._model is not None

    @property
    def dimension(self) -> int:
        if self._dimension is None:
            self.load_model()
        assert self._dimension is not None
        return self._dimension

    def _resolve_device(self) -> str:
        if self.config.device != "auto":
            return self.config.device
        try:
            import torch

            return "cuda" if torch.cuda.is_available() else "cpu"
        except Exception:
            return "cpu"

    def load_model(self) -> Any:
        """Lazily load the SentenceTransformer model on CPU or configured device."""
        if self._model is not None:
            return self._model

        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as exc:
            raise EmbeddingModelError(
                "sentence-transformers is not installed. Run "
                "`pip install sentence-transformers numpy` inside your virtual environment."
            ) from exc

        device = self._resolve_device()
        base_kwargs: dict[str, Any] = {
            "device": device,
            "trust_remote_code": False,
        }
        if self.config.model_revision:
            base_kwargs["revision"] = self.config.model_revision

        # Cache-first strategy: attempt local_files_only=True first so already-cached
        # models initialize immediately offline without HuggingFace Hub retry delays.
        try:
            model = None
            try:
                model = SentenceTransformer(
                    self.config.model_name,
                    **base_kwargs,
                    local_files_only=True,
                )
            except Exception as cache_exc:
                if self.config.local_files_only:
                    raise cache_exc
                model = SentenceTransformer(
                    self.config.model_name,
                    **base_kwargs,
                    local_files_only=False,
                )
            model.max_seq_length = self.config.max_seq_length
            dim_fn = getattr(model, "get_embedding_dimension", None) or getattr(
                model, "get_sentence_embedding_dimension", None
            )
            dim = dim_fn() if callable(dim_fn) else None
        except Exception as exc:
            hint = (
                " Model was requested with local_files_only=True; ensure it is already cached."
                if self.config.local_files_only
                else " Verify internet connectivity or cached HuggingFace model files."
            )
            raise EmbeddingModelError(
                f"Failed to load embedding model '{self.config.model_name}': {exc}.{hint}"
            ) from exc

        if not isinstance(dim, int) or dim <= 0:
            raise EmbeddingModelError(
                f"Invalid embedding dimension reported by '{self.config.model_name}': {dim!r}."
            )

        self._model = model
        self._tokenizer = getattr(model, "tokenizer", None) or self._tokenizer
        self._dimension = dim
        return self._model

    def load_tokenizer(self) -> Any | None:
        """Lazily load the model tokenizer without full weights when available."""
        if self._model is not None:
            model_tok = getattr(self._model, "tokenizer", None)
            if model_tok is not None:
                self._tokenizer = model_tok
                return self._tokenizer
        if self._tokenizer is not None:
            return self._tokenizer

        try:
            from transformers import AutoTokenizer
        except Exception:
            return None

        tok_kwargs: dict[str, Any] = {"trust_remote_code": False}
        if self.config.model_revision:
            tok_kwargs["revision"] = self.config.model_revision
        try:
            self._tokenizer = AutoTokenizer.from_pretrained(
                self.config.model_name,
                **tok_kwargs,
                local_files_only=True,
            )
            return self._tokenizer
        except Exception:
            return None

    def embed_documents(self, texts: list[str]) -> Any:
        """Generate batched float32 L2-normalized embeddings for code chunks."""
        import numpy as np

        if not texts:
            return np.empty((0, self.dimension), dtype=np.float32)

        model = self.load_model()
        prefix = self.config.document_prefix
        batch_sz = max(1, min(16, int(self.config.batch_size)))
        window_sz = max(batch_sz * 2, 32)
        parts: list[Any] = []

        try:
            for start in range(0, len(texts), window_sz):
                batch_texts = texts[start : start + window_sz]
                prepared = [f"{prefix}{t}" if prefix else t for t in batch_texts]
                raw = model.encode(
                    prepared,
                    batch_size=batch_sz,
                    convert_to_numpy=True,
                    normalize_embeddings=False,
                    show_progress_bar=False,
                )
                parts.append(np.asarray(raw, dtype=np.float32))
                del prepared, raw
        except Exception as exc:
            raise EmbeddingModelError(f"Document embedding generation failed: {exc}") from exc

        arr = np.vstack(parts).astype(np.float32, copy=False) if len(parts) > 1 else parts[0]
        if self.config.normalize_embeddings:
            return normalize_vectors(arr, allow_zero_norm=True)
        return arr

    def embed_query(self, query: str) -> Any:
        """Generate a normalized float32 embedding for a natural-language query."""
        import numpy as np

        if not isinstance(query, str) or not query.strip():
            raise EmbeddingValidationError("Search query must be a non-empty string.")
        if len(query) > self.max_query_chars:
            raise EmbeddingValidationError(
                f"Query length ({len(query)} chars) exceeds maximum of {self.max_query_chars} chars."
            )

        model = self.load_model()
        prefix = self.config.query_prefix
        prepared = f"{prefix}{query.strip()}" if prefix else query.strip()

        try:
            raw = model.encode(
                [prepared],
                batch_size=1,
                convert_to_numpy=True,
                normalize_embeddings=False,
                show_progress_bar=False,
            )
        except Exception as exc:
            raise EmbeddingModelError(f"Query embedding generation failed: {exc}") from exc

        arr = np.asarray(raw, dtype=np.float32)
        if self.config.normalize_embeddings:
            return normalize_vectors(arr, allow_zero_norm=False)[0]
        return arr.reshape(-1)

    def count_tokens(
        self,
        text: str,
        *,
        include_document_prefix: bool = False,
        add_special_tokens: bool = True,
    ) -> int | None:
        """Count tokens using the embedding tokenizer (lazy-loaded) without truncation warnings."""
        if text == "":
            if not add_special_tokens:
                return 0
        tokenizer = self.load_tokenizer()
        if tokenizer is None:
            return None
        prepared = (
            f"{self.config.document_prefix}{text}"
            if include_document_prefix and self.config.document_prefix
            else text
        )
        try:
            tokens = tokenizer.tokenize(prepared) if prepared else []
            extra = 0
            if add_special_tokens:
                extra = (
                    int(tokenizer.num_special_tokens_to_add(pair=False))
                    if hasattr(tokenizer, "num_special_tokens_to_add")
                    else 2
                )
            return len(tokens) + extra
        except Exception:
            try:
                encoded = tokenizer.encode(prepared, add_special_tokens=add_special_tokens)
                return len(encoded)
            except Exception:
                return None
