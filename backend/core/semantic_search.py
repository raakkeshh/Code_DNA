"""Semantic, lexical (BM25), and hybrid (RRF) code search engine (Module 6).

Supports:
    - Exact FAISS ``IndexFlatIP`` / NumPy cosine-similarity retrieval.
    - Code-aware Okapi BM25 lexical retrieval over identifiers and normalized terms.
    - Reciprocal Rank Fusion (RRF) combining semantic and lexical rankings.
    - Metadata pre-filtering, split-chunk deduplication, and incremental caching.
    - Retrieval evaluation (Recall@1/3/5, Precision@K, MRR, nDCG@5, latency).
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import math
from pathlib import Path
import re
import time
from typing import Any, Iterable

from core.code_chunker import (
    ASTCodeChunker,
    _compute_content_hash,
    build_embedding_input,
    estimate_token_count,
    normalize_identifier,
)
from core.embedding_engine import EmbedderProtocol, EmbeddingEngine, EmbeddingValidationError
from core.graph_builder import DependencyGraph
from core.models import (
    ChunkingConfig,
    CodeChunk,
    EmbeddingConfig,
    IndexBuildResult,
    IndexManifest,
    QualityAnalysisResult,
    RepositoryInfo,
    SearchEvaluationResult,
    SearchQuery,
    SearchResponse,
    SearchResult,
)
from core.risk_analyzer import is_test_file_path
from core.vector_store import (
    DEFAULT_INDEX_ROOT,
    INDEX_SCHEMA_VERSION,
    IndexCorruptedError,
    IndexIncompatibleError,
    IndexNotFoundError,
    VectorStore,
    resolve_index_dir,
)

DEFAULT_MAX_TOP_K = 50
DEFAULT_RRF_K = 60
_LEX_SPLIT_RE = re.compile(r"[A-Za-z0-9_]+")


def tokenize_for_lexical_search(text: str) -> list[str]:
    """Tokenize code or query text, preserving exact identifiers and split words."""
    if not text:
        return []
    tokens: list[str] = []
    for raw in _LEX_SPLIT_RE.findall(text):
        lowered = raw.lower()
        tokens.append(lowered)
        norm = normalize_identifier(raw)
        if norm and norm != lowered:
            tokens.extend(norm.split())
    return tokens


class BM25CodeIndex:
    """Lightweight Okapi BM25 scorer tailored for Python code chunks."""

    def __init__(self, k1: float = 1.5, b: float = 0.75) -> None:
        self.k1 = k1
        self.b = b
        self.chunks: list[CodeChunk] = []
        self.doc_term_freqs: list[Counter[str]] = []
        self.doc_lengths: list[int] = []
        self.doc_freq: Counter[str] = Counter()
        self.avgdl: float = 0.0

    def build(self, chunks: list[CodeChunk]) -> None:
        self.chunks = list(chunks)
        self.doc_term_freqs = []
        self.doc_lengths = []
        self.doc_freq = Counter()

        for chunk in chunks:
            # Weight qualified name and normalized identifier terms cleanly.
            doc_text = "\n".join(
                [
                    chunk.qualified_name,
                    chunk.qualified_name,
                    chunk.normalized_identifiers,
                    chunk.file_path,
                    chunk.docstring or "",
                    chunk.code_excerpt,
                ]
            )
            tokens = tokenize_for_lexical_search(doc_text)
            tf = Counter(tokens)
            self.doc_term_freqs.append(tf)
            self.doc_lengths.append(len(tokens))
            for term in tf.keys():
                self.doc_freq[term] += 1

        self.avgdl = (
            sum(self.doc_lengths) / len(self.doc_lengths) if self.doc_lengths else 0.0
        )

    def search(
        self,
        query: str,
        *,
        top_k: int = 5,
        allowed_indices: list[int] | None = None,
    ) -> list[tuple[int, float]]:
        if not self.chunks or top_k <= 0:
            return []
        if allowed_indices is not None and len(allowed_indices) == 0:
            return []

        q_tokens = tokenize_for_lexical_search(query)
        if not q_tokens:
            return []
        unique_q_tokens = list(dict.fromkeys(q_tokens))
        raw_query_lower = query.strip().lower()

        n_docs = len(self.chunks)
        candidates = (
            allowed_indices if allowed_indices is not None else list(range(n_docs))
        )

        scored: list[tuple[int, float]] = []
        for idx in candidates:
            if idx < 0 or idx >= n_docs:
                continue
            tf = self.doc_term_freqs[idx]
            dl = self.doc_lengths[idx]
            if dl == 0:
                continue

            score = 0.0
            for term in unique_q_tokens:
                freq = tf.get(term, 0)
                if freq == 0:
                    continue
                df = self.doc_freq.get(term, 0)
                idf = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))
                denom = freq + self.k1 * (1.0 - self.b + self.b * (dl / max(1e-9, self.avgdl)))
                score += idf * ((freq * (self.k1 + 1.0)) / max(1e-9, denom))

            # Deterministic bonus for exact symbol / qualified_name match
            chunk = self.chunks[idx]
            qname_lower = chunk.qualified_name.lower()
            short_name = qname_lower.rsplit(".", 1)[-1]
            if raw_query_lower == qname_lower or raw_query_lower == short_name:
                score += 1.5
            elif short_name in unique_q_tokens or qname_lower in raw_query_lower:
                score += 0.35

            if score > 0.0:
                scored.append((idx, score))

        scored.sort(key=lambda item: (-round(item[1], 7), self.chunks[item[0]].chunk_id))
        return scored[:top_k]


def _embedding_cache_signature(
    cfg: EmbeddingConfig,
    *,
    model_name: str,
    model_revision: str | None,
) -> dict[str, Any]:
    """Return canonical subset of embedding settings that require vector re-embedding."""
    return {
        "model_name": model_name,
        "model_revision": model_revision,
        "document_prefix": cfg.document_prefix,
        "query_prefix": cfg.query_prefix,
        "max_seq_length": cfg.max_seq_length,
        "normalize_embeddings": cfg.normalize_embeddings,
    }


@dataclass(slots=True)
class SearchConfig:
    """Configuration for semantic, lexical, and hybrid search ranking."""

    max_top_k: int = DEFAULT_MAX_TOP_K
    rrf_k: int = DEFAULT_RRF_K
    semantic_weight: float = 1.0
    lexical_weight: float = 1.0
    default_min_similarity: float | None = None
    prefer_faiss: bool = True

    def __post_init__(self) -> None:
        if self.max_top_k <= 0 or self.rrf_k <= 0:
            raise ValueError("max_top_k and rrf_k must be positive.")
        if self.semantic_weight < 0 or self.lexical_weight < 0:
            raise ValueError("Fusion weights must be non-negative.")


class SemanticSearchEngine:
    """End-to-end semantic, lexical, and hybrid code retrieval engine."""

    def __init__(
        self,
        *,
        embedder: EmbedderProtocol | None = None,
        embedding_config: EmbeddingConfig | None = None,
        chunking_config: ChunkingConfig | None = None,
        search_config: SearchConfig | None = None,
        vector_store: VectorStore | None = None,
        enable_embeddings: bool = True,
    ) -> None:
        self.embedding_config = embedding_config or EmbeddingConfig()
        self.chunking_config = chunking_config or ChunkingConfig()
        self.search_config = search_config or SearchConfig()
        self.enable_embeddings = enable_embeddings
        self.embedder: EmbedderProtocol | None = (
            embedder
            if embedder is not None
            else (EmbeddingEngine(config=self.embedding_config) if enable_embeddings else None)
        )
        self.vector_store = vector_store or VectorStore(
            prefer_faiss=self.search_config.prefer_faiss if self.embedder is not None else False
        )
        self.lexical_index = BM25CodeIndex()
        self.manifest: IndexManifest | None = None

        # Optional Module 3 & Module 5 enrichment sources
        self._dependency_graph: DependencyGraph | None = None
        self._quality_lookup: dict[tuple[str, str], dict[str, Any]] = {}

    def attach_enrichment(
        self,
        *,
        dependency_graph: DependencyGraph | None = None,
        quality_report: QualityAnalysisResult | None = None,
    ) -> None:
        """Attach optional Module 3 graph and Module 5 quality context."""
        if dependency_graph is not None:
            self._dependency_graph = dependency_graph
        if quality_report is not None:
            lookup: dict[tuple[str, str], dict[str, Any]] = {}
            for cm in quality_report.complexity_metrics:
                lookup[(cm.file_path, cm.qualified_name)] = {
                    "cyclomatic_complexity": cm.cyclomatic_complexity,
                    "complexity_category": cm.complexity_category,
                    "max_nesting_depth": cm.max_nesting_depth,
                }
            for finding in quality_report.findings:
                key = (finding.file_path or "", finding.qualified_name)
                entry = lookup.setdefault(key, {})
                entry.setdefault("quality_findings", []).append(finding.rule_id)
            self._quality_lookup = lookup

    def _make_pre_embedding_token_counter(self) -> Any:
        """Count tokens with model tokenizer (with prefix + special tokens) or safe fallback."""
        doc_prefix = self.embedding_config.document_prefix
        count_fn = getattr(self.embedder, "count_tokens", None) if self.embedder is not None else None

        def _count(text: str) -> int:
            prepared = f"{doc_prefix}{text}" if doc_prefix else text
            if callable(count_fn):
                tok_val = count_fn(prepared)
                if isinstance(tok_val, int):
                    return tok_val
            return estimate_token_count(prepared) + 2

        return _count

    def _enforce_pre_embedding_token_limit(
        self,
        chunks: list[CodeChunk],
        *,
        max_seq_length: int,
        token_counter: Any,
        warnings: list[str],
    ) -> list[CodeChunk]:
        """Validate & split/shorten oversized chunks BEFORE calling embed_documents()."""
        validated: list[CodeChunk] = []
        split_or_trimmed_names: list[str] = []
        used_ids: set[str] = set()

        def _alloc(uid: str) -> str:
            cand = uid
            n = 2
            while cand in used_ids:
                cand = f"{uid}#{n}"
                n += 1
            used_ids.add(cand)
            return cand

        for chunk in chunks:
            tok_count = int(token_counter(chunk.embedding_text))
            chunk.metadata["actual_tokens"] = tok_count
            if tok_count <= max_seq_length:
                chunk.chunk_id = _alloc(chunk.chunk_id)
                chunk.metadata["exceeds_max_seq_length"] = False
                validated.append(chunk)
                continue

            split_or_trimmed_names.append(f"{chunk.qualified_name} ({tok_count} tokens)")
            excerpt_lines = chunk.code_excerpt.splitlines()
            if len(excerpt_lines) > 1:
                # Partition lines into subchunks that respect max_seq_length
                line_groups: list[tuple[int, int, list[str]]] = []
                idx = 0
                while idx < len(excerpt_lines):
                    chosen_lines: list[str] = []
                    j = idx
                    while j < len(excerpt_lines):
                        cand_lines = chosen_lines + [excerpt_lines[j]]
                        cand_emb = build_embedding_input(
                            qualified_name=chunk.qualified_name,
                            symbol_type=chunk.symbol_type,
                            normalized_identifiers=chunk.normalized_identifiers,
                            file_path=chunk.file_path,
                            docstring=chunk.docstring,
                            code_excerpt="\n".join(cand_lines),
                            parent_context=chunk.parent_context,
                        )
                        if chosen_lines and int(token_counter(cand_emb)) > max_seq_length:
                            break
                        chosen_lines = cand_lines
                        j += 1
                        if int(token_counter(cand_emb)) > max_seq_length:
                            break
                    s_off = idx
                    e_off = idx + len(chosen_lines) - 1
                    line_groups.append(
                        (
                            chunk.start_line + s_off,
                            min(chunk.end_line, chunk.start_line + e_off),
                            chosen_lines,
                        )
                    )
                    idx = j

                total_new_parts = len(line_groups)
                for p_idx, (s_l, e_l, p_lines) in enumerate(line_groups, start=1):
                    p_excerpt = "\n".join(p_lines)
                    p_doc = chunk.docstring if p_idx == 1 else None
                    p_emb = build_embedding_input(
                        qualified_name=chunk.qualified_name,
                        symbol_type=chunk.symbol_type,
                        normalized_identifiers=chunk.normalized_identifiers,
                        file_path=chunk.file_path,
                        docstring=p_doc,
                        code_excerpt=p_excerpt,
                        parent_context=chunk.parent_context,
                    )
                    p_tok = int(token_counter(p_emb))
                    if p_tok > max_seq_length and p_doc:
                        p_doc = None
                        p_emb = build_embedding_input(
                            qualified_name=chunk.qualified_name,
                            symbol_type=chunk.symbol_type,
                            normalized_identifiers=chunk.normalized_identifiers,
                            file_path=chunk.file_path,
                            docstring=None,
                            code_excerpt=p_excerpt,
                            parent_context=chunk.parent_context,
                        )
                        p_tok = int(token_counter(p_emb))
                    if p_tok > max_seq_length:
                        # Binary-search shorten single oversized line excerpt by words
                        words = p_excerpt.split()
                        lo, hi = 1, len(words)
                        best_excerpt = words[0] if words else ""
                        while lo <= hi:
                            mid = (lo + hi) // 2
                            cand_ex = " ".join(words[:mid])
                            cand_emb = build_embedding_input(
                                qualified_name=chunk.qualified_name,
                                symbol_type=chunk.symbol_type,
                                normalized_identifiers=chunk.normalized_identifiers,
                                file_path=chunk.file_path,
                                docstring=None,
                                code_excerpt=cand_ex,
                                parent_context=chunk.parent_context,
                            )
                            if int(token_counter(cand_emb)) <= max_seq_length:
                                best_excerpt = cand_ex
                                lo = mid + 1
                            else:
                                hi = mid - 1
                        p_excerpt = best_excerpt
                        p_emb = build_embedding_input(
                            qualified_name=chunk.qualified_name,
                            symbol_type=chunk.symbol_type,
                            normalized_identifiers=chunk.normalized_identifiers,
                            file_path=chunk.file_path,
                            docstring=None,
                            code_excerpt=p_excerpt,
                            parent_context=chunk.parent_context,
                        )
                        p_tok = int(token_counter(p_emb))
                    sub_id = _alloc(
                        f"{chunk.chunk_id}#tok{p_idx}" if total_new_parts > 1 else chunk.chunk_id
                    )
                    validated.append(
                        CodeChunk(
                            chunk_id=sub_id,
                            repository_name=chunk.repository_name,
                            snapshot_id=chunk.snapshot_id,
                            file_path=chunk.file_path,
                            qualified_name=chunk.qualified_name,
                            symbol_type=chunk.symbol_type,
                            start_line=s_l,
                            end_line=max(s_l, e_l),
                            code_excerpt=p_excerpt,
                            docstring=p_doc,
                            signature=chunk.signature,
                            parent_context=chunk.parent_context,
                            normalized_identifiers=chunk.normalized_identifiers,
                            embedding_text=p_emb,
                            content_hash=_compute_content_hash(
                                embedding_text=p_emb,
                                start_line=s_l,
                                end_line=max(s_l, e_l),
                                symbol_type=chunk.symbol_type,
                            ),
                            graph_node_id=chunk.graph_node_id,
                            is_split=True,
                            part_index=p_idx,
                            total_parts=total_new_parts,
                            truncation_note=(
                                f"Split/shortened pre-embedding to satisfy max_seq_length={max_seq_length}."
                            ),
                            estimated_tokens=p_tok,
                            metadata={
                                **chunk.metadata,
                                "actual_tokens": p_tok,
                                "exceeds_max_seq_length": p_tok > max_seq_length,
                                "pre_embedding_adjusted": True,
                            },
                        )
                    )
            else:
                # Single-line oversized chunk: trim words/docstring cleanly before encoding
                words = chunk.code_excerpt.split()
                lo, hi = 0, len(words)
                best_ex = ""
                best_doc = chunk.docstring
                # First try dropping docstring before trimming code
                no_doc_emb = build_embedding_input(
                    qualified_name=chunk.qualified_name,
                    symbol_type=chunk.symbol_type,
                    normalized_identifiers=chunk.normalized_identifiers,
                    file_path=chunk.file_path,
                    docstring=None,
                    code_excerpt=chunk.code_excerpt,
                    parent_context=chunk.parent_context,
                )
                if int(token_counter(no_doc_emb)) <= max_seq_length:
                    best_doc = None
                    best_ex = chunk.code_excerpt
                else:
                    best_doc = None
                    while lo <= hi:
                        mid = (lo + hi) // 2
                        cand_ex = " ".join(words[:mid])
                        cand_emb = build_embedding_input(
                            qualified_name=chunk.qualified_name,
                            symbol_type=chunk.symbol_type,
                            normalized_identifiers=chunk.normalized_identifiers,
                            file_path=chunk.file_path,
                            docstring=None,
                            code_excerpt=cand_ex,
                            parent_context=chunk.parent_context,
                        )
                        if int(token_counter(cand_emb)) <= max_seq_length:
                            best_ex = cand_ex
                            lo = mid + 1
                        else:
                            hi = mid - 1
                p_emb = build_embedding_input(
                    qualified_name=chunk.qualified_name,
                    symbol_type=chunk.symbol_type,
                    normalized_identifiers=chunk.normalized_identifiers,
                    file_path=chunk.file_path,
                    docstring=best_doc,
                    code_excerpt=best_ex,
                    parent_context=chunk.parent_context,
                )
                p_tok = int(token_counter(p_emb))
                chunk.chunk_id = _alloc(chunk.chunk_id)
                chunk.docstring = best_doc
                chunk.code_excerpt = best_ex
                chunk.embedding_text = p_emb
                chunk.estimated_tokens = p_tok
                chunk.truncation_note = (
                    f"Shortened pre-embedding to satisfy max_seq_length={max_seq_length}."
                )
                chunk.content_hash = _compute_content_hash(
                    embedding_text=p_emb,
                    start_line=chunk.start_line,
                    end_line=chunk.end_line,
                    symbol_type=chunk.symbol_type,
                )
                chunk.metadata["actual_tokens"] = p_tok
                chunk.metadata["exceeds_max_seq_length"] = p_tok > max_seq_length
                chunk.metadata["pre_embedding_adjusted"] = True
                validated.append(chunk)

        if split_or_trimmed_names:
            warnings.append(
                f"{len(split_or_trimmed_names)} chunk(s) exceed model max_seq_length ({max_seq_length}) "
                f"and were split/shortened pre-embedding before encoding (largest: {split_or_trimmed_names[0]})."
            )
        return validated

    def build_index(
        self,
        scanned_files: Iterable[object],
        *,
        repository_info: RepositoryInfo | None = None,
        index_name: str = "workspace",
        persist_dir: str | Path | None = None,
        use_cache: bool = True,
    ) -> IndexBuildResult:
        """Chunk files, validate token bounds pre-embedding, reuse valid cache, and build search index."""
        import numpy as np

        started = time.perf_counter()
        token_counter = self._make_pre_embedding_token_counter()
        eff_max_tokens = min(
            self.chunking_config.max_chunk_tokens,
            self.embedding_config.max_seq_length,
        )
        eff_chunk_cfg = ChunkingConfig(
            max_chunk_tokens=eff_max_tokens,
            overlap_statements=self.chunking_config.overlap_statements,
            max_chunks=self.chunking_config.max_chunks,
            include_module_chunk=self.chunking_config.include_module_chunk,
            include_class_summary=self.chunking_config.include_class_summary,
        )
        chunker = ASTCodeChunker(config=eff_chunk_cfg)
        chunk_batch = chunker.chunk_files(
            scanned_files, repository_info=repository_info
        )
        warnings = list(chunk_batch.warnings)
        chunks = self._enforce_pre_embedding_token_limit(
            chunk_batch.chunks,
            max_seq_length=self.embedding_config.max_seq_length,
            token_counter=token_counter,
            warnings=warnings,
        )
        limitations: list[str] = []

        if self.embedder is not None and self.vector_store.backend == "numpy" and self.search_config.prefer_faiss:
            limitations.append(
                "FAISS is unavailable in this environment; using exact NumPy cosine-similarity fallback."
            )
        if self.embedder is None:
            limitations.append(
                "Lightweight lexical BM25 indexing enabled; semantic embeddings were skipped to minimize memory usage."
            )

        repo_name = repository_info.name if repository_info else index_name
        repo_url = repository_info.url if repository_info else ""

        if self.embedder is None:
            self.vector_store.build(chunks, None, expected_dimension=0)
            self.lexical_index.build(chunks)
            empty_dim = 0
            status = (
                "partial"
                if (not chunks or chunk_batch.is_partial)
                else "success"
            )
            if not chunks:
                warnings.append("No indexable Python code chunks were found.")
            model_name_out = "bm25-lexical"
            model_rev_out: str | None = None
            emb_cfg_out: dict[str, Any] = {"retrieval_mode": "lexical"}
            reused_count = 0
            newly_embedded = 0
            removed_chunks = 0
        else:
            # Check incremental cache if persist_dir already holds a compatible index
            cache_by_hash: dict[str, Any] = {}
            old_hashes: set[str] = set()
            if use_cache and persist_dir is not None and Path(persist_dir).exists():
                try:
                    old_store, old_manifest = VectorStore.load(
                        persist_dir,
                        expected_model_name=self.embedder.model_name,
                        prefer_faiss=self.search_config.prefer_faiss,
                    )
                    same_revision = old_manifest.model_revision == self.embedder.model_revision
                    same_chunk_cfg = (
                        old_manifest.chunking_config == self.chunking_config.to_dict()
                    )
                    current_emb_sig = _embedding_cache_signature(
                        self.embedding_config,
                        model_name=self.embedder.model_name,
                        model_revision=self.embedder.model_revision,
                    )
                    saved_emb_cfg = old_manifest.embedding_config or {}
                    if saved_emb_cfg:
                        saved_rev = saved_emb_cfg.get("model_revision")
                        if saved_rev is None:
                            saved_rev = old_manifest.model_revision
                        saved_emb_sig = {
                            "model_name": str(saved_emb_cfg.get("model_name", old_manifest.model_name)),
                            "model_revision": saved_rev,
                            "document_prefix": str(saved_emb_cfg.get("document_prefix", "")),
                            "query_prefix": str(saved_emb_cfg.get("query_prefix", "")),
                            "max_seq_length": int(saved_emb_cfg.get("max_seq_length", 256)),
                            "normalize_embeddings": bool(saved_emb_cfg.get("normalize_embeddings", True)),
                        }
                        same_emb_cfg = saved_emb_sig == current_emb_sig
                    else:
                        # Legacy v1.0.0 manifests omitted embedding_config: reuse only when settings match defaults.
                        default_sig = _embedding_cache_signature(
                            EmbeddingConfig(
                                model_name=self.embedder.model_name,
                                model_revision=self.embedder.model_revision,
                            ),
                            model_name=self.embedder.model_name,
                            model_revision=self.embedder.model_revision,
                        )
                        same_emb_cfg = current_emb_sig == default_sig

                    if same_revision and same_chunk_cfg and same_emb_cfg:
                        for idx, old_chunk in enumerate(old_store.chunks):
                            if old_chunk.content_hash and old_store.embeddings is not None:
                                cache_by_hash[old_chunk.content_hash] = old_store.embeddings[idx]
                                old_hashes.add(old_chunk.content_hash)
                    else:
                        warnings.append(
                            "Existing index configuration, embedding settings, or model revision changed; rebuilding embeddings."
                        )
                except (IndexNotFoundError, IndexCorruptedError, IndexIncompatibleError) as exc:
                    warnings.append(
                        f"Existing index cache ignored ({exc}); rebuilding embeddings."
                    )

            new_hashes = {c.content_hash for c in chunks if c.content_hash}
            removed_chunks = len(old_hashes - new_hashes) if old_hashes else 0

            reused_count = 0
            to_embed_indices: list[int] = []
            to_embed_texts: list[str] = []
            cached_vectors: dict[int, Any] = {}

            for idx, chunk in enumerate(chunks):
                cached = cache_by_hash.get(chunk.content_hash)
                if cached is not None:
                    cached_vectors[idx] = cached
                    reused_count += 1
                else:
                    to_embed_indices.append(idx)
                    to_embed_texts.append(chunk.embedding_text)

            newly_embedded = len(to_embed_texts)
            if not chunks:
                import numpy as np

                empty_dim = 0
                self.vector_store.build([], np.empty((0, 0), dtype=np.float32))
                self.lexical_index.build([])
                warnings.append("No indexable Python code chunks were found.")
                status = "partial"
            else:
                import numpy as np

                if to_embed_texts:
                    new_vecs = self.embedder.embed_documents(to_embed_texts)
                    dim = int(new_vecs.shape[1])
                    all_vecs = np.empty((len(chunks), dim), dtype=np.float32)
                    for pos, vec in cached_vectors.items():
                        all_vecs[pos] = vec
                    for out_pos, orig_idx in enumerate(to_embed_indices):
                        all_vecs[orig_idx] = new_vecs[out_pos]
                else:
                    first_vec = next(iter(cached_vectors.values()))
                    dim = int(first_vec.shape[0])
                    all_vecs = np.stack(
                        [cached_vectors[i] for i in range(len(chunks))], axis=0
                    ).astype(np.float32)

                self.vector_store.build(chunks, all_vecs, expected_dimension=dim)
                self.lexical_index.build(chunks)
                empty_dim = self.vector_store.dimension
                status = "partial" if chunk_batch.is_partial else "success"

            model_name_out = self.embedder.model_name
            model_rev_out = self.embedder.model_revision
            emb_cfg_out = self.embedding_config.to_dict()

        saved_dir_str: str | None = None
        if persist_dir is not None:
            persist_path = Path(persist_dir)
            self.manifest = self.vector_store.save(
                persist_path,
                repository_name=repo_name,
                repository_url=repo_url,
                snapshot_id=chunk_batch.snapshot_id,
                source_snapshot_hash=chunk_batch.source_snapshot_hash,
                commit_sha=chunk_batch.commit_sha,
                model_name=model_name_out,
                model_revision=model_rev_out,
                chunking_config=self.chunking_config.to_dict(),
                embedding_config=emb_cfg_out,
            )
            saved_dir_str = str(persist_path)
        else:
            self.manifest = IndexManifest(
                schema_version=INDEX_SCHEMA_VERSION,
                repository_name=repo_name,
                repository_url=repo_url,
                snapshot_id=chunk_batch.snapshot_id,
                source_snapshot_hash=chunk_batch.source_snapshot_hash,
                commit_sha=chunk_batch.commit_sha,
                model_name=model_name_out,
                model_revision=model_rev_out,
                embedding_dimension=empty_dim,
                embedding_config=emb_cfg_out,
                chunking_config=self.chunking_config.to_dict(),
                chunk_count=len(chunks),
                index_backend=self.vector_store.backend,
            )

        elapsed = round(time.perf_counter() - started, 4)
        return IndexBuildResult(
            status=status,
            index_name=index_name,
            index_dir=saved_dir_str,
            index_backend=self.vector_store.backend,
            model_name=model_name_out,
            embedding_dimension=empty_dim,
            total_chunks=len(chunks),
            cached_chunks_reused=reused_count,
            newly_embedded_chunks=newly_embedded,
            removed_chunks=removed_chunks,
            indexing_duration_seconds=elapsed,
            warnings=warnings,
            limitations=limitations,
        )

    @classmethod
    def from_saved_index(
        cls,
        index_name: str,
        *,
        index_root: str | Path = DEFAULT_INDEX_ROOT,
        embedder: EmbedderProtocol | None = None,
        embedding_config: EmbeddingConfig | None = None,
        search_config: SearchConfig | None = None,
        enable_embeddings: bool = True,
    ) -> SemanticSearchEngine:
        """Load a persisted search index safely and rebuild its BM25 index."""
        index_dir = resolve_index_dir(index_name, index_root=index_root)
        s_cfg = search_config or SearchConfig()
        expected_model = (
            embedder.model_name
            if embedder is not None
            else (embedding_config.model_name if embedding_config else None)
        )
        store, manifest = VectorStore.load(
            index_dir,
            expected_model_name=expected_model,
            prefer_faiss=s_cfg.prefer_faiss,
        )
        if manifest.index_backend == "lexical":
            engine = cls(
                embedder=None,
                embedding_config=EmbeddingConfig(model_name="bm25-lexical"),
                search_config=s_cfg,
                vector_store=store,
                enable_embeddings=False,
            )
            engine.manifest = manifest
            engine.lexical_index.build(store.chunks)
            return engine

        if embedding_config is not None:
            e_cfg = embedding_config
            active_sig = _embedding_cache_signature(
                e_cfg,
                model_name=e_cfg.model_name,
                model_revision=e_cfg.model_revision,
            )
            if manifest.embedding_config:
                saved_raw = manifest.embedding_config
                saved_sig = {
                    "model_name": str(saved_raw.get("model_name", manifest.model_name)),
                    "model_revision": saved_raw.get("model_revision", manifest.model_revision),
                    "document_prefix": str(saved_raw.get("document_prefix", "")),
                    "query_prefix": str(saved_raw.get("query_prefix", "")),
                    "max_seq_length": int(saved_raw.get("max_seq_length", 256)),
                    "normalize_embeddings": bool(saved_raw.get("normalize_embeddings", True)),
                }
            else:
                saved_sig = _embedding_cache_signature(
                    EmbeddingConfig(
                        model_name=manifest.model_name,
                        model_revision=manifest.model_revision,
                    ),
                    model_name=manifest.model_name,
                    model_revision=manifest.model_revision,
                )
            if saved_sig != active_sig:
                raise IndexIncompatibleError(
                    "Loaded index embedding configuration does not match the active EmbeddingConfig; "
                    "rebuild the index before searching."
                )
        elif manifest.embedding_config:
            emb_raw = manifest.embedding_config
            e_cfg = EmbeddingConfig(
                model_name=str(emb_raw.get("model_name", manifest.model_name)),
                model_revision=emb_raw.get("model_revision", manifest.model_revision),
                query_prefix=str(emb_raw.get("query_prefix", "")),
                document_prefix=str(emb_raw.get("document_prefix", "")),
                device=str(emb_raw.get("device", "cpu")),
                batch_size=int(emb_raw.get("batch_size", 32)),
                max_seq_length=int(emb_raw.get("max_seq_length", 256)),
                local_files_only=bool(emb_raw.get("local_files_only", False)),
                normalize_embeddings=bool(emb_raw.get("normalize_embeddings", True)),
            )
        else:
            e_cfg = EmbeddingConfig(
                model_name=manifest.model_name,
                model_revision=manifest.model_revision,
            )
        engine = cls(
            embedder=embedder if enable_embeddings else None,
            embedding_config=e_cfg,
            search_config=s_cfg,
            vector_store=store,
            enable_embeddings=enable_embeddings,
        )
        engine.manifest = manifest
        engine.lexical_index.build(store.chunks)
        return engine

    def get_neighboring_chunks(
        self,
        chunk: CodeChunk,
        *,
        window: int = 1,
        same_symbol_only: bool = True,
    ) -> list[CodeChunk]:
        """Return neighboring chunks from the underlying vector store."""
        return self.vector_store.get_neighboring_chunks(
            chunk, window=window, same_symbol_only=same_symbol_only
        )

    def get_chunks_by_qualified_name(self, qualified_name: str) -> list[CodeChunk]:
        """Return all indexed chunks matching an exact qualified symbol name."""
        return self.vector_store.get_chunks_by_qualified_name(qualified_name)

    def search(
        self,
        query: str | SearchQuery,
        *,
        top_k: int = 5,
        mode: str = "hybrid",
        min_similarity: float | None = None,
        file_path_prefix: str | None = None,
        symbol_type: str | None = None,
        qualified_name_prefix: str | None = None,
        repository_name: str | None = None,
        exclude_tests: bool = False,
        deduplicate_components: bool = True,
    ) -> SearchResponse:
        """Execute semantic, lexical, or hybrid retrieval over indexed code chunks."""
        started = time.perf_counter()
        if isinstance(query, SearchQuery):
            sq = query
        else:
            sq = SearchQuery(
                query=query,
                top_k=top_k,
                mode=mode,
                min_similarity=min_similarity,
                file_path_prefix=file_path_prefix,
                symbol_type=symbol_type,
                qualified_name_prefix=qualified_name_prefix,
                repository_name=repository_name,
                exclude_tests=exclude_tests,
                deduplicate_components=deduplicate_components,
            )

        if not isinstance(sq.query, str) or not sq.query.strip():
            raise EmbeddingValidationError("Search query must be a non-empty string.")
        if sq.mode not in ("semantic", "lexical", "hybrid"):
            raise ValueError(
                f"Unsupported search mode {sq.mode!r}. Use 'semantic', 'lexical', or 'hybrid'."
            )
        if sq.top_k <= 0 or sq.top_k > self.search_config.max_top_k:
            raise ValueError(
                f"top_k must be between 1 and {self.search_config.max_top_k}."
            )

        repo_meta = (
            {
                "name": self.manifest.repository_name,
                "snapshot_id": self.manifest.snapshot_id,
                "model_name": self.manifest.model_name,
            }
            if self.manifest is not None
            else {}
        )

        if self.vector_store.is_empty:
            return SearchResponse(
                status="empty",
                query=sq.query,
                search_mode=sq.mode,
                index_backend=self.vector_store.backend,
                repository=repo_meta,
                top_k=sq.top_k,
                total_candidates_considered=0,
                latency_ms=round((time.perf_counter() - started) * 1000.0, 2),
                results=[],
                warnings=["Search index is empty; no chunks are available."],
            )

        allowed_indices = self._filter_chunk_indices(sq)
        if not allowed_indices:
            return SearchResponse(
                status="empty",
                query=sq.query,
                search_mode=sq.mode,
                index_backend=self.vector_store.backend,
                repository=repo_meta,
                top_k=sq.top_k,
                total_candidates_considered=0,
                latency_ms=round((time.perf_counter() - started) * 1000.0, 2),
                results=[],
                warnings=["No indexed chunks matched the specified metadata filters."],
            )

        probe_k = min(len(allowed_indices), max(sq.top_k * 5, 40))
        eff_min_sim = (
            sq.min_similarity
            if sq.min_similarity is not None
            else self.search_config.default_min_similarity
        )

        warnings: list[str] = []
        limitations: list[str] = []

        lexical_only_index = (
            self.vector_store.backend == "lexical"
            or self.embedder is None
            or self.vector_store.embeddings is None
        )
        effective_mode = sq.mode
        if lexical_only_index and sq.mode in ("semantic", "hybrid"):
            effective_mode = "lexical"
            limitations.append(
                "Lexical BM25 retrieval active (semantic embeddings are disabled or unavailable; semantic similarity scores are omitted)."
            )

        if not lexical_only_index and self.vector_store.backend == "numpy" and self.search_config.prefer_faiss:
            limitations.append(
                "Exact NumPy cosine similarity fallback active (FAISS unavailable)."
            )

        q_vec = (
            self.embedder.embed_query(sq.query)
            if effective_mode in ("semantic", "hybrid") and self.embedder is not None
            else None
        )

        # Iteratively expand probe_k if deduplication collapses many split subchunks
        # of a few large functions/modules and leaves fewer than sq.top_k unique items.
        while True:
            sem_pairs: list[tuple[int, float]] = []
            lex_pairs: list[tuple[int, float]] = []

            if effective_mode in ("semantic", "hybrid") and q_vec is not None:
                raw_sem = self.vector_store.search(
                    q_vec,
                    top_k=probe_k,
                    allowed_indices=allowed_indices,
                )
                if eff_min_sim is not None:
                    sem_pairs = [(i, s) for i, s in raw_sem if s >= eff_min_sim]
                else:
                    sem_pairs = raw_sem

            if effective_mode in ("lexical", "hybrid"):
                lex_pairs = self.lexical_index.search(
                    sq.query,
                    top_k=probe_k,
                    allowed_indices=allowed_indices,
                )

            sem_rank_map = {idx: rank for rank, (idx, _) in enumerate(sem_pairs, start=1)}
            sem_score_map = {idx: score for idx, score in sem_pairs}
            lex_rank_map = {idx: rank for rank, (idx, _) in enumerate(lex_pairs, start=1)}
            lex_score_map = {idx: score for idx, score in lex_pairs}

            ranked_indices: list[tuple[int, float]] = []
            if effective_mode == "semantic":
                ranked_indices = list(sem_pairs)
            elif effective_mode == "lexical":
                ranked_indices = list(lex_pairs)
            else:
                rrf_k = self.search_config.rrf_k
                ws = self.search_config.semantic_weight
                wl = self.search_config.lexical_weight
                union_ids = set(sem_rank_map.keys()) | set(lex_rank_map.keys())
                fused: list[tuple[int, float]] = []
                for idx in union_ids:
                    score = 0.0
                    if idx in sem_rank_map:
                        score += ws / (rrf_k + sem_rank_map[idx])
                    if idx in lex_rank_map:
                        score += wl / (rrf_k + lex_rank_map[idx])
                    fused.append((idx, score))
                fused.sort(
                    key=lambda item: (
                        -round(item[1], 9),
                        -round(sem_score_map.get(item[0], -1.0), 7),
                        self.vector_store.chunks[item[0]].chunk_id,
                    )
                )
                ranked_indices = fused

            if not sq.deduplicate_components:
                break
            unique_comp_count = len(
                {
                    (
                        self.vector_store.chunks[idx].file_path,
                        self.vector_store.chunks[idx].qualified_name,
                        self.vector_store.chunks[idx].graph_node_id
                        or self.vector_store.chunks[idx].qualified_name,
                    )
                    for idx, _ in ranked_indices
                }
            )
            if unique_comp_count >= sq.top_k or probe_k >= len(allowed_indices):
                break
            next_probe = min(len(allowed_indices), max(probe_k * 3, probe_k + 40))
            if next_probe == probe_k:
                break
            probe_k = next_probe

        # Deduplicate split chunks belonging to the same component when requested.
        results: list[SearchResult] = []
        seen_components: set[tuple[str, str, str]] = set()
        for idx, final_score in ranked_indices:
            chunk = self.vector_store.chunks[idx]
            comp_key = (
                chunk.file_path,
                chunk.qualified_name,
                chunk.graph_node_id or chunk.qualified_name,
            )
            if sq.deduplicate_components:
                if comp_key in seen_components:
                    continue
                seen_components.add(comp_key)

            sem_s = sem_score_map.get(idx)
            lex_s = lex_score_map.get(idx)
            sem_r = sem_rank_map.get(idx)
            lex_r = lex_rank_map.get(idx)

            explanation = self._build_explanation(
                mode=effective_mode,
                chunk=chunk,
                sem_score=sem_s,
                sem_rank=sem_r,
                lex_rank=lex_r,
            )
            enrichment = self._lookup_enrichment(chunk)

            results.append(
                SearchResult(
                    rank=len(results) + 1,
                    chunk_id=chunk.chunk_id,
                    qualified_name=chunk.qualified_name,
                    file_path=chunk.file_path,
                    symbol_type=chunk.symbol_type,
                    start_line=chunk.start_line,
                    end_line=chunk.end_line,
                    semantic_similarity=(round(sem_s, 4) if sem_s is not None else None),
                    lexical_score=(round(lex_s, 4) if lex_s is not None else None),
                    semantic_rank=sem_r,
                    lexical_rank=lex_r,
                    retrieval_score=round(final_score, 6),
                    source_excerpt=chunk.code_excerpt,
                    docstring=chunk.docstring,
                    graph_node_id=chunk.graph_node_id,
                    explanation=explanation,
                    enrichment=enrichment,
                )
            )
            if len(results) >= sq.top_k:
                break

        latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
        return SearchResponse(
            schema_version="1.0.0",
            status="success",
            query=sq.query,
            search_mode=effective_mode,
            index_backend=self.vector_store.backend,
            repository=repo_meta,
            top_k=sq.top_k,
            total_candidates_considered=len(allowed_indices),
            latency_ms=latency_ms,
            results=results,
            warnings=warnings,
            limitations=limitations,
        )

    def _filter_chunk_indices(self, sq: SearchQuery) -> list[int]:
        prefix_path = (
            sq.file_path_prefix.replace("\\", "/").lstrip("./")
            if sq.file_path_prefix
            else None
        )
        matched: list[int] = []
        for idx, chunk in enumerate(self.vector_store.chunks):
            if prefix_path and not chunk.file_path.startswith(prefix_path):
                continue
            if sq.symbol_type and chunk.symbol_type != sq.symbol_type:
                continue
            if sq.qualified_name_prefix and not chunk.qualified_name.startswith(
                sq.qualified_name_prefix
            ):
                continue
            if sq.repository_name and chunk.repository_name != sq.repository_name:
                continue
            if sq.exclude_tests and is_test_file_path(chunk.file_path):
                continue
            matched.append(idx)
        return matched

    @staticmethod
    def _build_explanation(
        *,
        mode: str,
        chunk: CodeChunk,
        sem_score: float | None,
        sem_rank: int | None,
        lex_rank: int | None,
    ) -> str:
        parts: list[str] = [f"Matched {chunk.symbol_type} '{chunk.qualified_name}'"]
        if mode in ("semantic", "hybrid") and sem_score is not None:
            parts.append(f"semantic cosine={sem_score:.3f} (rank #{sem_rank})")
        if mode in ("lexical", "hybrid") and lex_rank is not None:
            parts.append(f"lexical BM25 rank #{lex_rank}")
        if chunk.is_split:
            parts.append(f"split subchunk {chunk.part_index}/{chunk.total_parts}")
        return "; ".join(parts) + "."

    def _lookup_enrichment(self, chunk: CodeChunk) -> dict[str, Any]:
        info: dict[str, Any] = {}
        if self._dependency_graph is not None and chunk.graph_node_id:
            if self._dependency_graph.get_node(chunk.graph_node_id) is not None:
                info["incoming_dependents"] = len(
                    self._dependency_graph.get_incoming_dependents(chunk.graph_node_id)
                )
                info["outgoing_dependencies"] = len(
                    self._dependency_graph.get_outgoing_dependencies(chunk.graph_node_id)
                )
        q_info = self._quality_lookup.get((chunk.file_path, chunk.qualified_name))
        if q_info:
            info.update(q_info)
        return info


def evaluate_search_dataset(
    engine: SemanticSearchEngine,
    dataset: list[dict[str, Any]],
    *,
    index_name: str = "",
    indexing_duration_seconds: float = 0.0,
    modes: tuple[str, ...] = ("semantic", "lexical", "hybrid"),
    eval_top_k: int = 5,
) -> SearchEvaluationResult:
    """Measure Recall@1/3/5, Precision@1/3/5, MRR, nDCG@5, and latency."""
    if not dataset:
        raise ValueError("Evaluation dataset must contain at least one query entry.")

    mode_metrics: dict[str, dict[str, Any]] = {}
    per_query_details: list[dict[str, Any]] = []

    for mode in modes:
        r1_hits = 0.0
        r3_hits = 0.0
        r5_hits = 0.0
        p1_sum = 0.0
        p3_sum = 0.0
        p5_sum = 0.0
        rr_sum = 0.0
        ndcg5_sum = 0.0
        latencies: list[float] = []
        evaluable_queries = 0

        for entry in dataset:
            query_text = str(entry["query"])
            rel_symbols = set(entry.get("relevant_symbols", []))
            rel_files = set(entry.get("relevant_files", []))
            total_relevant = len(rel_symbols) + len(rel_files)

            response = engine.search(
                query_text,
                top_k=eval_top_k,
                mode=mode,
                deduplicate_components=True,
            )
            latencies.append(response.latency_ms)

            if total_relevant == 0:
                per_query_details.append(
                    {
                        "mode": mode,
                        "query": query_text,
                        "out_of_scope": True,
                        "top_results": [r.qualified_name for r in response.results],
                        "top_similarity": (
                            response.results[0].semantic_similarity
                            if response.results
                            else None
                        ),
                    }
                )
                continue

            evaluable_queries += 1
            # Map each retrieved result to a unique relevant ground-truth target
            matched_targets: list[str | None] = []
            seen_rel_hits: set[str] = set()
            for res in response.results:
                hit_label: str | None = None
                if res.qualified_name in rel_symbols:
                    hit_label = f"sym:{res.qualified_name}"
                elif res.file_path in rel_files:
                    hit_label = f"file:{res.file_path}"

                if hit_label is not None and hit_label not in seen_rel_hits:
                    seen_rel_hits.add(hit_label)
                    matched_targets.append(hit_label)
                else:
                    matched_targets.append(None)

            hits_1 = sum(1 for m in matched_targets[:1] if m is not None)
            hits_3 = sum(1 for m in matched_targets[:3] if m is not None)
            hits_5 = sum(1 for m in matched_targets[:5] if m is not None)

            r1_hits += hits_1 / total_relevant
            r3_hits += hits_3 / total_relevant
            r5_hits += hits_5 / total_relevant
            p1_sum += hits_1 / 1.0
            p3_sum += hits_3 / 3.0
            p5_sum += hits_5 / 5.0

            first_rank = next(
                (i + 1 for i, m in enumerate(matched_targets) if m is not None), None
            )
            rr_sum += (1.0 / first_rank) if first_rank is not None else 0.0

            dcg = sum(
                1.0 / math.log2(i + 2)
                for i, m in enumerate(matched_targets[:5])
                if m is not None
            )
            ideal_hits = min(5, total_relevant)
            idcg = sum(1.0 / math.log2(i + 2) for i in range(ideal_hits))
            ndcg5_sum += (dcg / idcg) if idcg > 0 else 0.0

            per_query_details.append(
                {
                    "mode": mode,
                    "query": query_text,
                    "expected_symbols": sorted(rel_symbols),
                    "expected_files": sorted(rel_files),
                    "first_relevant_rank": first_rank,
                    "top_results": [r.qualified_name for r in response.results],
                    "latency_ms": response.latency_ms,
                }
            )

        denom = max(1, evaluable_queries)
        mode_metrics[mode] = {
            "evaluated_queries": evaluable_queries,
            "recall_at_1": round(r1_hits / denom, 4),
            "recall_at_3": round(r3_hits / denom, 4),
            "recall_at_5": round(r5_hits / denom, 4),
            "precision_at_1": round(p1_sum / denom, 4),
            "precision_at_3": round(p3_sum / denom, 4),
            "precision_at_5": round(p5_sum / denom, 4),
            "mrr": round(rr_sum / denom, 4),
            "ndcg_at_5": round(ndcg5_sum / denom, 4),
            "avg_latency_ms": round(
                sum(latencies) / max(1, len(latencies)), 2
            ),
        }

    return SearchEvaluationResult(
        schema_version="1.0.0",
        index_name=index_name,
        index_backend=engine.vector_store.backend,
        model_name=engine.embedder.model_name,
        dataset_size=len(dataset),
        indexing_duration_seconds=indexing_duration_seconds,
        mode_metrics=mode_metrics,
        per_query_details=per_query_details,
        notes=[
            "Relevant symbols are deduplicated across split subchunks so multiple parts of one function are not double-counted.",
            "Out-of-scope queries (relevant_symbols=[]) are recorded in per_query_details without inflating recall denominators.",
        ],
    )
