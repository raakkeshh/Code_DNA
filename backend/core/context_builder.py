"""Multi-source evidence retriever and token-budgeted ContextBuilder (Module 7).

Aggregates repository evidence across Modules 2–6 without duplicating their
algorithms:
    - Module 2 (BatchParseResult): parsed signatures, parameters, classes, imports.
    - Module 3 (DependencyGraph): callers, callees, inheritance, file dependencies.
    - Module 4 (ImpactAnalyzer): reverse-BFS direct/indirect impacts, risk, tests.
    - Module 5 (QualityAnalysisResult): cyclomatic complexity, SCC cycles, hotspots, smells.
    - Module 6 (SemanticSearchEngine): exact symbol lookup, hybrid/semantic/lexical search,
      and neighboring/implementation chunk expansion for split functions.
"""

from __future__ import annotations

from typing import Any, Callable

from core.code_chunker import estimate_token_count
from core.graph_builder import DependencyGraph
from core.impact_analyzer import (
    AmbiguousTargetError,
    ImpactAnalysisError,
    ImpactAnalyzer,
    ImpactConfig,
    TargetNotFoundError,
)
from core.models import (
    BatchParseResult,
    BuiltContext,
    CodeChunk,
    EvidenceItem,
    QualityAnalysisResult,
    QueryAnalysis,
    RepositoryInfo,
    SearchResponse,
)
from core.risk_analyzer import is_test_file_path
from core.semantic_search import SemanticSearchEngine


class SnapshotMismatchError(ValueError):
    """Raised when strict snapshot checking detects mismatched repository artifacts."""


def sanitize_code_for_prompt(text: str) -> str:
    """Escape delimiter sequences inside untrusted repository text."""
    return (
        text.replace("</UNTRUSTED_CODE_DATA>", "</UNTRUSTED_CODE_DATA_ESCAPED>")
        .replace("<UNTRUSTED_CODE_DATA", "<UNTRUSTED_CODE_DATA_ESCAPED")
    )


def _truncate_text_to_tokens(
    text: str,
    max_tokens: int,
    token_counter: Callable[[str], int],
) -> tuple[str, bool, int]:
    """Truncate ``text`` to fit ``max_tokens``, returning ``(excerpt, trimmed, kept_lines)``."""
    if not text or max_tokens <= 0:
        return ("", bool(text), 0)
    raw_lines = text.splitlines()
    if token_counter(text) <= max_tokens:
        return (text, False, len(raw_lines))

    kept: list[str] = []
    marker = "# ... [excerpt truncated to respect context token budget]"
    for line in raw_lines:
        cand = "\n".join(kept + [line, marker])
        if kept and token_counter(cand) > max_tokens:
            break
        if not kept and token_counter(f"{line}\n{marker}") > max_tokens:
            char_cap = max(24, int(len(line) * (max_tokens / max(1, token_counter(line)))) - 18)
            clipped = line[: max(12, char_cap)] + " ... [truncated]"
            if token_counter(clipped) > max_tokens:
                return ("", True, 0)
            return (clipped, True, 1)
        kept.append(line)

    if not kept:
        return ("", True, 0)
    return ("\n".join(kept + [marker]), True, len(kept))


def _is_signature_or_summary_only(chunk: CodeChunk) -> bool:
    """Detect chunks that only carry a signature, docstring, stub, or return line."""
    if chunk.symbol_type == "class" or (chunk.is_split and chunk.part_index == 1):
        return True
    non_empty = [ln.strip() for ln in chunk.code_excerpt.splitlines() if ln.strip()]
    if len(non_empty) <= 3:
        return True
    if non_empty[-1].endswith("..."):
        return True
    return False


class ContextBuilder:
    """Collects, prioritizes, deduplicates, and formats traceable evidence ``E1..EN``."""

    def __init__(
        self,
        *,
        search_engine: SemanticSearchEngine | None = None,
        dependency_graph: DependencyGraph | None = None,
        quality_report: QualityAnalysisResult | None = None,
        parse_result: BatchParseResult | None = None,
        strict_snapshot_check: bool = False,
        default_token_budget: int = 2600,
        default_max_evidence: int = 12,
        generation_token_counter: Callable[[str], int] | None = None,
        reserved_prompt_tokens: int = 0,
    ) -> None:
        self.search_engine = search_engine
        self.dependency_graph = dependency_graph
        self.quality_report = quality_report
        self.parse_result = parse_result
        self.strict_snapshot_check = strict_snapshot_check
        self.default_token_budget = default_token_budget
        self.default_max_evidence = default_max_evidence
        self.generation_token_counter = generation_token_counter
        self.reserved_prompt_tokens = max(0, reserved_prompt_tokens)

    def build(
        self,
        query_analysis: QueryAnalysis,
        *,
        top_k: int = 5,
        search_mode: str = "hybrid",
        exclude_tests: bool = False,
        token_budget: int | None = None,
        max_evidence_items: int | None = None,
        reserved_prompt_tokens: int | None = None,
    ) -> tuple[BuiltContext, SearchResponse | None]:
        """Retrieve multi-source evidence and build a budgeted ``BuiltContext``."""
        raw_budget = token_budget if token_budget is not None else self.default_token_budget
        reserved = (
            max(0, reserved_prompt_tokens)
            if reserved_prompt_tokens is not None
            else self.reserved_prompt_tokens
        )
        budget = max(0, raw_budget - reserved) if reserved > 0 else max(0, raw_budget)
        max_items = (
            max_evidence_items if max_evidence_items is not None else self.default_max_evidence
        )
        token_counter, token_count_method = self._resolve_token_counter()

        (
            repo_name,
            snapshot_id,
            source_snapshot_hash,
            commit_sha,
            available_sources,
            missing_sources,
            snap_warnings,
        ) = self._check_sources_and_snapshots()
        warnings = list(snap_warnings)
        limitations: list[str] = []
        if token_count_method == "estimated":
            limitations.append(
                "Context token budget uses offline heuristic estimates because no generation/embedding tokenizer was loaded."
            )

        raw_candidates: list[tuple[int, EvidenceItem]] = []  # (priority, item)
        search_response: SearchResponse | None = None
        is_location_question = (
            query_analysis.intent in ("symbol_discovery", "code_explanation")
            or any(
                kw in query_analysis.normalized_question
                for kw in ("where is", "where are", "which function", "which method", "calculated", "implemented")
            )
        )
        eff_exclude_tests = exclude_tests or (
            query_analysis.intent not in ("test_recommendation", "general_understanding")
            and "test" not in query_analysis.normalized_question
        )

        # 1. Exact symbol/file lookup & Module 6 search
        if self.search_engine is not None:
            exact_chunks = self._lookup_exact_chunks(query_analysis)
            for chunk in exact_chunks:
                raw_candidates.append(
                    (
                        102,
                        self._chunk_to_evidence(
                            chunk,
                            retrieval_score=1.0,
                            semantic_similarity=None,
                            extra_facts=["Exact repository symbol/file match."],
                        ),
                    )
                )
                if _is_signature_or_summary_only(chunk):
                    neighbors = self.search_engine.get_neighboring_chunks(
                        chunk,
                        window=1,
                        same_symbol_only=bool(chunk.is_split),
                    )
                    for nb in neighbors[:2]:
                        raw_candidates.append(
                            (
                                101,
                                self._chunk_to_evidence(
                                    nb,
                                    retrieval_score=1.0,
                                    semantic_similarity=None,
                                    extra_facts=[
                                        f"Neighboring implementation logic paired with {chunk.qualified_name}."
                                    ],
                                ),
                            )
                        )

            effective_mode = (
                search_mode
                if query_analysis.retrieval_strategy not in ("lexical", "semantic")
                else query_analysis.retrieval_strategy
            )
            search_response = self.search_engine.search(
                query_analysis.original_question,
                top_k=max(top_k, 5),
                mode=effective_mode,
                exclude_tests=eff_exclude_tests,
                deduplicate_components=True,
            )
            warnings.extend(search_response.warnings)
            limitations.extend(search_response.limitations)

            for hit in search_response.results:
                if eff_exclude_tests and is_test_file_path(hit.file_path):
                    continue
                chunk_obj = self._find_chunk_by_id(hit.chunk_id)
                facts = [hit.explanation] if hit.explanation else []
                base_top = 100 if is_location_question else 92
                prio = base_top if hit.rank == 1 else max(54, (base_top - 4) - hit.rank * 4)
                if query_analysis.explicit_files and hit.file_path in query_analysis.explicit_files:
                    prio += 5

                if chunk_obj is not None:
                    raw_candidates.append(
                        (
                            prio,
                            self._chunk_to_evidence(
                                chunk_obj,
                                retrieval_score=hit.retrieval_score,
                                semantic_similarity=hit.semantic_similarity,
                                extra_facts=facts,
                            ),
                        )
                    )
                    if _is_signature_or_summary_only(chunk_obj):
                        neighbors = self.search_engine.get_neighboring_chunks(
                            chunk_obj,
                            window=1,
                            same_symbol_only=bool(chunk_obj.is_split),
                        )
                        for nb in neighbors[:2]:
                            if eff_exclude_tests and is_test_file_path(nb.file_path):
                                continue
                            raw_candidates.append(
                                (
                                    prio - 1,
                                    self._chunk_to_evidence(
                                        nb,
                                        retrieval_score=hit.retrieval_score,
                                        semantic_similarity=hit.semantic_similarity,
                                        extra_facts=[
                                            f"Neighboring implementation logic paired with {chunk_obj.qualified_name}."
                                        ],
                                    ),
                                )
                            )
                else:
                    raw_candidates.append(
                        (
                            prio,
                            EvidenceItem(
                                evidence_id="",
                                source_module="module6_search",
                                evidence_type="source_code",
                                file_path=hit.file_path,
                                qualified_name=hit.qualified_name,
                                symbol_type=hit.symbol_type,
                                start_line=hit.start_line,
                                end_line=hit.end_line,
                                excerpt=hit.source_excerpt,
                                docstring=hit.docstring,
                                retrieval_score=hit.retrieval_score,
                                semantic_similarity=hit.semantic_similarity,
                                summary_facts=facts,
                                metadata=dict(hit.enrichment),
                            ),
                        )
                    )

        # 2. Identify candidate symbols/files from query + retrieved hits for M2/M3/M4/M5 lookup
        focus_symbols = list(query_analysis.explicit_symbols)
        focus_files = list(query_analysis.explicit_files)
        allow_fallback_focus = query_analysis.intent != "out_of_scope" or bool(
            focus_symbols or focus_files
        )
        if search_response is not None and allow_fallback_focus:
            for hit in search_response.results[:4]:
                if eff_exclude_tests and is_test_file_path(hit.file_path):
                    continue
                if hit.qualified_name not in focus_symbols:
                    focus_symbols.append(hit.qualified_name)
                if hit.file_path not in focus_files:
                    focus_files.append(hit.file_path)

        # 3. Module 3 Dependency Graph & Module 4 Change Impact / Risk / Test Evidence
        if self.dependency_graph is not None and allow_fallback_focus:
            self._collect_graph_evidence(
                query_analysis=query_analysis,
                focus_symbols=focus_symbols,
                focus_files=focus_files,
                candidates=raw_candidates,
                warnings=warnings,
                limitations=limitations,
            )

        # 4. Module 5 Quality & Architecture Evidence
        if self.quality_report is not None and allow_fallback_focus:
            self._collect_quality_evidence(
                query_analysis=query_analysis,
                focus_symbols=focus_symbols,
                focus_files=focus_files,
                candidates=raw_candidates,
                exclude_tests=eff_exclude_tests,
                prefer_implementation=is_location_question,
            )

        # 5. Module 2 Parsed AST Metadata Evidence
        if self.parse_result is not None and allow_fallback_focus:
            self._collect_ast_evidence(
                focus_symbols=focus_symbols,
                focus_files=focus_files,
                candidates=raw_candidates,
                exclude_tests=eff_exclude_tests,
            )

        # Prioritize and deduplicate candidates
        raw_candidates.sort(
            key=lambda pair: (
                -pair[0],
                pair[1].file_path,
                pair[1].start_line,
                pair[1].qualified_name,
                pair[1].source_module,
            )
        )

        deduped: list[EvidenceItem] = []
        seen_keys: set[tuple[str, str, str, str, int, int]] = set()
        deduplicated_count = 0
        for _prio, item in raw_candidates:
            key = (
                item.source_module,
                item.evidence_type,
                item.file_path,
                item.qualified_name,
                item.start_line,
                item.end_line,
            )
            if key in seen_keys:
                deduplicated_count += 1
                continue
            seen_keys.add(key)
            deduped.append(item)

        # Strict token budget enforcement across EVERY item (including the first block)
        final_items: list[EvidenceItem] = []
        formatted_blocks: list[str] = []
        header_text = (
            f"Repository: {repo_name or 'unknown'} | Snapshot: {snapshot_id or 'unknown'}"
            + (f" | Commit: {commit_sha}" if commit_sha else "")
            + f"\nAvailable Evidence Sources: {', '.join(available_sources) or 'none'}"
            + f"\nMissing Evidence Sources: {', '.join(missing_sources) or 'none'}"
        )
        used_tokens = token_counter(header_text)
        truncated_count = 0

        if used_tokens > budget:
            limitations.append(
                f"Context header ({used_tokens} tokens) already exceeds configured token budget ({budget}); no evidence blocks fit."
            )
            deduped = []

        for item in deduped:
            if len(final_items) >= max_items:
                truncated_count += 1
                continue

            ev_id = f"E{len(final_items) + 1}"
            item.evidence_id = ev_id
            remaining = budget - used_tokens
            if remaining < 24:
                truncated_count += 1
                continue

            # Trim overly long summary facts BEFORE fitting the excerpt
            if item.summary_facts:
                max_fact_tokens = max(20, min(remaining // 2, 160))
                kept_facts: list[str] = []
                for fact in item.summary_facts:
                    cand_facts = kept_facts + [fact]
                    if token_counter(" | ".join(cand_facts)) <= max_fact_tokens:
                        kept_facts.append(fact)
                    else:
                        if not kept_facts:
                            clipped_f, _, _ = _truncate_text_to_tokens(
                                fact, max_fact_tokens, token_counter
                            )
                            if clipped_f:
                                kept_facts.append(clipped_f)
                        truncated_count += 1
                        item.metadata["facts_truncated_for_budget"] = True
                        break
                item.summary_facts = kept_facts

            block_prefix = self._format_evidence_metadata_header(item)
            prefix_tokens = token_counter(block_prefix)

            # Even minimal header must fit remaining budget (strictly including final_items == [])
            if prefix_tokens > remaining:
                item.summary_facts = []
                block_prefix = self._format_evidence_metadata_header(item)
                prefix_tokens = token_counter(block_prefix)
                if prefix_tokens > remaining:
                    truncated_count += 1
                    continue

            avail_for_code = max(0, remaining - prefix_tokens - 16)
            if item.excerpt:
                trimmed_excerpt, was_trimmed, kept_lines = _truncate_text_to_tokens(
                    item.excerpt, avail_for_code, token_counter
                )
                if was_trimmed:
                    item.metadata["original_line_range"] = f"{item.start_line}-{item.end_line}"
                    item.excerpt = trimmed_excerpt
                    item.metadata["truncated_for_budget"] = True
                    if kept_lines > 0:
                        item.end_line = min(item.end_line, item.start_line + kept_lines - 1)
                    else:
                        item.end_line = item.start_line
                    truncated_count += 1

            block = self._format_evidence_block(item)
            block_tokens = token_counter(block)
            if used_tokens + block_tokens > budget:
                # Try once without excerpt if metadata-only fits strictly inside budget
                if item.excerpt:
                    item.metadata["original_line_range"] = f"{item.start_line}-{item.end_line}"
                    item.excerpt = ""
                    item.metadata["truncated_for_budget"] = True
                    block = self._format_evidence_block(item)
                    block_tokens = token_counter(block)
                if used_tokens + block_tokens > budget:
                    truncated_count += 1
                    continue

            final_items.append(item)
            formatted_blocks.append(block)
            used_tokens += block_tokens

        formatted_context = header_text + ("\n\n" + "\n\n".join(formatted_blocks) if formatted_blocks else "")
        return (
            BuiltContext(
                repository_name=repo_name,
                snapshot_id=snapshot_id,
                source_snapshot_hash=source_snapshot_hash,
                commit_sha=commit_sha,
                evidence_items=final_items,
                formatted_context=formatted_context,
                estimated_tokens=used_tokens,
                token_budget=budget,
                token_count_method=token_count_method,
                available_sources=available_sources,
                missing_sources=missing_sources,
                deduplicated_count=deduplicated_count,
                truncated_count=truncated_count,
                warnings=list(dict.fromkeys(warnings)),
                limitations=list(dict.fromkeys(limitations)),
            ),
            search_response,
        )

    def _resolve_token_counter(self) -> tuple[Callable[[str], int], str]:
        if self.generation_token_counter is not None:
            return (self.generation_token_counter, "generation_tokenizer")
        if self.search_engine is not None:
            fn = getattr(self.search_engine.embedder, "count_tokens", None)
            if callable(fn):
                probe = fn("def test(): return 1")
                if isinstance(probe, int):
                    def _emb_counter(text: str) -> int:
                        real = fn(text)
                        return int(real) if isinstance(real, int) else estimate_token_count(text)
                    return (_emb_counter, "embedding_tokenizer")
        return (estimate_token_count, "estimated")

    def _check_sources_and_snapshots(
        self,
    ) -> tuple[str, str, str, str | None, list[str], list[str], list[str]]:
        available: list[str] = []
        missing: list[str] = []
        content_snapshots: list[tuple[str, str]] = []
        legacy_commits: list[tuple[str, str]] = []
        repo_names: list[str] = []
        warnings: list[str] = []

        if self.parse_result is not None:
            available.append("module2_ast")
        else:
            missing.append("module2_ast")

        if self.dependency_graph is not None:
            available.append("module3_graph")
            available.append("module4_impact")
            if self.dependency_graph.repository_info:
                r = self.dependency_graph.repository_info
                if r.name:
                    repo_names.append(r.name)
                if r.source_snapshot_hash:
                    content_snapshots.append(("module3_graph", r.source_snapshot_hash))
                if r.commit_sha:
                    legacy_commits.append(("module3_graph", r.commit_sha))
        else:
            missing.extend(["module3_graph", "module4_impact"])

        if self.quality_report is not None:
            available.append("module5_quality")
            repo_obj = self.quality_report.repository
            if isinstance(repo_obj, RepositoryInfo):
                if repo_obj.name:
                    repo_names.append(repo_obj.name)
                if repo_obj.source_snapshot_hash:
                    content_snapshots.append(("module5_quality", repo_obj.source_snapshot_hash))
                if repo_obj.commit_sha:
                    legacy_commits.append(("module5_quality", repo_obj.commit_sha))
            elif isinstance(repo_obj, dict):
                if repo_obj.get("name"):
                    repo_names.append(str(repo_obj["name"]))
                src_h = repo_obj.get("source_snapshot_hash")
                c_sha = repo_obj.get("commit_sha")
                if src_h:
                    content_snapshots.append(("module5_quality", str(src_h)))
                if c_sha:
                    legacy_commits.append(("module5_quality", str(c_sha)))
        else:
            missing.append("module5_quality")

        if self.search_engine is not None:
            available.append("module6_search")
            if self.search_engine.manifest is not None:
                m = self.search_engine.manifest
                if m.repository_name:
                    repo_names.append(m.repository_name)
                m_src_hash = getattr(m, "source_snapshot_hash", "")
                if m_src_hash:
                    content_snapshots.append(("module6_search", m_src_hash))
                elif m.snapshot_id:
                    content_snapshots.append(("module6_search", m.snapshot_id))
                m_commit = getattr(m, "commit_sha", None) or (
                    m.snapshot_id if not m_src_hash else None
                )
                if m_commit:
                    legacy_commits.append(("module6_search", m_commit))
        else:
            missing.append("module6_search")

        unique_src_snaps = {snap for _, snap in content_snapshots if snap}
        unique_commits = {sha for _, sha in legacy_commits if sha}
        mismatch_parts: list[str] = []
        if len(unique_src_snaps) > 1:
            mismatch_parts.append(
                "content_hashes(" + ", ".join(f"{src}={snap}" for src, snap in content_snapshots) + ")"
            )
        if len(unique_commits) > 1:
            mismatch_parts.append(
                "commits(" + ", ".join(f"{src}={sha}" for src, sha in legacy_commits) + ")"
            )
        if mismatch_parts:
            msg = f"Snapshot mismatch detected across repository sources: {'; '.join(mismatch_parts)}."
            if self.strict_snapshot_check:
                raise SnapshotMismatchError(msg)
            warnings.append(msg)

        repo_name = repo_names[0] if repo_names else ""
        src_hash = content_snapshots[0][1] if content_snapshots else ""
        commit_sha = legacy_commits[0][1] if legacy_commits else None
        snapshot_id = src_hash or commit_sha or ""
        return repo_name, snapshot_id, src_hash, commit_sha, available, missing, warnings

    def _lookup_exact_chunks(self, query_analysis: QueryAnalysis) -> list[CodeChunk]:
        if self.search_engine is None:
            return []
        found: list[CodeChunk] = []
        seen_ids: set[str] = set()
        for sym in query_analysis.explicit_symbols:
            exact = self.search_engine.get_chunks_by_qualified_name(sym)
            if not exact and "." in sym:
                # Partial dotted suffix match (e.g. CodeParser.parse_source -> core.parser.CodeParser.parse_source)
                exact = [
                    chunk
                    for chunk in self.search_engine.vector_store.chunks
                    if chunk.qualified_name.endswith(f".{sym}")
                ]
            elif not exact:
                # Bare identifier short-name match
                exact = [
                    chunk
                    for chunk in self.search_engine.vector_store.chunks
                    if chunk.qualified_name.rsplit(".", 1)[-1] == sym
                ]
            for c in exact[:3]:
                if c.chunk_id not in seen_ids:
                    seen_ids.add(c.chunk_id)
                    found.append(c)

        for fp in query_analysis.explicit_files:
            for chunk in self.search_engine.vector_store.chunks:
                if chunk.file_path == fp and chunk.chunk_id not in seen_ids:
                    seen_ids.add(chunk.chunk_id)
                    found.append(chunk)
                    if len(found) >= 6:
                        break
        return found

    @staticmethod
    def _resolve_graph_nodes_for_target(
        graph: DependencyGraph,
        raw_target: str,
    ) -> tuple[list[dict[str, Any]], bool, str]:
        """Resolve exact, dotted-suffix, or bare symbol/file names to internal graph nodes.

        Never substitutes a parent class when a dotted method reference cannot be found.
        """
        cleaned = raw_target.strip()
        if not cleaned:
            return ([], False, "Empty target string.")

        # 1. Exact node ID or repo-relative file path
        exact_node = graph.get_node(cleaned) or (
            graph.get_node(f"file:{cleaned.replace(chr(92), '/').lstrip('./')}")
            if cleaned.endswith(".py")
            else None
        )
        if exact_node is not None:
            if exact_node.get("type") == "repository" or not exact_node.get("is_internal", True):
                return ([], False, f"Target '{cleaned}' is not an internal component.")
            return ([exact_node], False, "")

        if cleaned.endswith(".py"):
            norm = cleaned.replace("\\", "/").lstrip("./")
            file_matches = [
                attrs
                for _, attrs in graph.nx_graph.nodes(data=True)
                if attrs.get("type") == "file"
                and attrs.get("is_internal", True)
                and str(attrs.get("file_path", "")) == norm
            ]
            if len(file_matches) == 1:
                return ([dict(file_matches[0])], False, "")
            return ([], False, f"File target '{cleaned}' was not found in the graph.")

        # 2. Exact qualified_name
        qname_matches = [
            node
            for node in graph.find_nodes(qualified_name=cleaned)
            if node.get("is_internal", True) and node.get("type") != "repository"
        ]
        if len(qname_matches) == 1:
            return (qname_matches, False, "")
        if len(qname_matches) > 1:
            return (
                qname_matches,
                True,
                f"Symbol '{cleaned}' is ambiguous across {len(qname_matches)} graph nodes.",
            )

        # 3. Partial dotted suffix match (e.g., CodeParser.parse_source)
        if "." in cleaned:
            suffix = f".{cleaned}"
            suffix_matches = [
                dict(attrs)
                for _, attrs in graph.nx_graph.nodes(data=True)
                if attrs.get("is_internal", True)
                and attrs.get("type") not in ("repository", "file")
                and str(attrs.get("qualified_name", "")).endswith(suffix)
            ]
            if len(suffix_matches) == 1:
                return (suffix_matches, False, "")
            if len(suffix_matches) > 1:
                return (
                    suffix_matches,
                    True,
                    f"Partial qualified symbol '{cleaned}' matched {len(suffix_matches)} candidate nodes: "
                    + ", ".join(str(m.get("qualified_name")) for m in suffix_matches[:5]),
                )
            # Explicitly do NOT fall back to parent class when dotted method resolution fails
            return ([], False, f"Could not resolve dotted symbol '{cleaned}' to any internal graph node.")

        # 4. Bare short name (only when no dots present)
        short_matches = [
            node
            for node in graph.find_nodes(name=cleaned)
            if node.get("is_internal", True)
            and node.get("type") not in ("repository", "file")
        ]
        if len(short_matches) == 1:
            return (short_matches, False, "")
        if len(short_matches) > 1:
            return (
                short_matches,
                True,
                f"Bare symbol name '{cleaned}' is ambiguous ({len(short_matches)} candidates): "
                + ", ".join(str(m.get("qualified_name")) for m in short_matches[:5]),
            )
        return ([], False, f"Symbol '{cleaned}' was not found in the dependency graph.")

    def _find_chunk_by_id(self, chunk_id: str) -> CodeChunk | None:
        if self.search_engine is None:
            return None
        pos = self.search_engine.vector_store.chunk_id_to_pos.get(chunk_id)
        if pos is None:
            return None
        return self.search_engine.vector_store.chunks[pos]

    @staticmethod
    def _chunk_to_evidence(
        chunk: CodeChunk,
        *,
        retrieval_score: float | None,
        semantic_similarity: float | None,
        extra_facts: list[str],
    ) -> EvidenceItem:
        return EvidenceItem(
            evidence_id="",
            source_module="module6_search",
            evidence_type="source_code",
            file_path=chunk.file_path,
            qualified_name=chunk.qualified_name,
            symbol_type=chunk.symbol_type,
            start_line=chunk.start_line,
            end_line=chunk.end_line,
            excerpt=chunk.code_excerpt,
            signature=chunk.signature,
            docstring=chunk.docstring,
            retrieval_score=retrieval_score,
            semantic_similarity=semantic_similarity,
            summary_facts=list(extra_facts),
            metadata=dict(chunk.metadata),
        )

    def _collect_graph_evidence(
        self,
        *,
        query_analysis: QueryAnalysis,
        focus_symbols: list[str],
        focus_files: list[str],
        candidates: list[tuple[int, EvidenceItem]],
        warnings: list[str],
        limitations: list[str],
    ) -> None:
        assert self.dependency_graph is not None
        graph = self.dependency_graph

        # Gather node dependency info for matched focus targets
        candidate_targets: list[str] = []
        for target in query_analysis.explicit_symbols + query_analysis.explicit_files:
            if target not in candidate_targets:
                candidate_targets.append(target)
        for target in focus_symbols + focus_files:
            if target not in candidate_targets:
                candidate_targets.append(target)

        matched_nodes: list[dict[str, Any]] = []
        for target in candidate_targets[:6]:
            resolved_list, is_ambig, note = self._resolve_graph_nodes_for_target(graph, target)
            if is_ambig:
                warnings.append(note)
                continue
            for n in resolved_list[:2]:
                if n not in matched_nodes:
                    matched_nodes.append(n)

        dep_prio = (
            98
            if query_analysis.intent in ("dependency_analysis", "architecture_explanation")
            else 78
        )
        for n in matched_nodes[:4]:
            nid = str(n.get("id", ""))
            incoming = graph.get_incoming_dependents(nid, include_containment=False)
            outgoing = graph.get_outgoing_dependencies(nid, include_containment=False)
            in_names = [
                f"{e.get('source')} ({e.get('relationship')}, {e.get('resolution_status')})"
                for e in incoming[:8]
            ]
            out_names = [
                f"{e.get('target')} ({e.get('relationship')}, {e.get('resolution_status')})"
                for e in outgoing[:8]
            ]
            facts = [
                f"Graph node '{nid}' ({n.get('type')}) has {len(incoming)} resolved incoming dependent(s) and {len(outgoing)} outgoing dependency edge(s).",
            ]
            if in_names:
                facts.append("Incoming dependents: " + "; ".join(in_names))
            if out_names:
                facts.append("Outgoing dependencies: " + "; ".join(out_names))
            candidates.append(
                (
                    dep_prio,
                    EvidenceItem(
                        evidence_id="",
                        source_module="module3_graph",
                        evidence_type="dependency",
                        file_path=str(n.get("file_path") or ""),
                        qualified_name=str(n.get("qualified_name") or n.get("name") or nid),
                        symbol_type=str(n.get("type") or ""),
                        start_line=max(1, int(n.get("start_line") or 1)),
                        end_line=max(1, int(n.get("end_line") or n.get("start_line") or 1)),
                        summary_facts=facts,
                    ),
                )
            )

        # Run deterministic Module 4 reverse-BFS impact analysis when relevant
        if query_analysis.intent in ("change_impact", "risk_analysis", "test_recommendation"):
            raw_targets = list(
                dict.fromkeys(query_analysis.explicit_symbols + query_analysis.explicit_files)
            )
            impact_seed_nodes: list[tuple[str, dict[str, Any]]] = []
            for raw_tgt in raw_targets:
                resolved_list, is_ambig, note = self._resolve_graph_nodes_for_target(graph, raw_tgt)
                if is_ambig:
                    warnings.append(note)
                elif not resolved_list:
                    warnings.append(note)
                    limitations.append(note)
                else:
                    impact_seed_nodes.append((raw_tgt, resolved_list[0]))

            if not raw_targets and matched_nodes:
                impact_seed_nodes.append((str(matched_nodes[0].get("qualified_name")), matched_nodes[0]))

            if impact_seed_nodes:
                analyzer = ImpactAnalyzer(config=ImpactConfig(max_depth=10, max_paths_per_component=2))
                for raw_tgt, resolved_node in impact_seed_nodes[:2]:
                    node_id = str(resolved_node["id"])
                    try:
                        impact_res = analyzer.analyze(graph, [node_id])
                        direct_list = [
                            f"{c.qualified_name} ({c.file_path}:L{c.start_line or '?'})"
                            for c in impact_res.impacted_components
                            if c.impact_type == "direct"
                        ]
                        indirect_list = [
                            f"{c.qualified_name} (depth {c.depth})"
                            for c in impact_res.impacted_components
                            if c.impact_type == "indirect"
                        ]
                        test_list = [
                            f"{t.test_file}" + (f"::{t.test_function}" if t.test_function else "") + f" [{t.evidence_category}]"
                            for t in impact_res.relevant_tests[:5]
                        ]
                        facts = [
                            f"Change impact for '{resolved_node.get('qualified_name') or raw_tgt}' ({resolved_node.get('type')}, node_id={node_id}): "
                            f"direct_impacts={impact_res.summary.direct_impacts}, "
                            f"indirect_impacts={impact_res.summary.indirect_impacts}, "
                            f"affected_files={impact_res.summary.affected_files}, "
                            f"max_depth={impact_res.summary.maximum_depth}, "
                            f"structural_risk={impact_res.risk_assessment.level}.",
                        ]
                        if direct_list:
                            facts.append("Direct dependents: " + ", ".join(direct_list[:8]))
                        if indirect_list:
                            facts.append("Indirect dependents: " + ", ".join(indirect_list[:8]))
                        if impact_res.impacted_components and impact_res.impacted_components[0].paths:
                            sample_path = " -> ".join(impact_res.impacted_components[0].paths[0].nodes)
                            facts.append(f"Sample dependency path (dependent -> dependency): {sample_path}")
                        if impact_res.risk_assessment.reasons:
                            facts.append("Risk indicators: " + "; ".join(impact_res.risk_assessment.reasons[:4]))
                        if test_list:
                            facts.append("Potentially relevant tests (not executed): " + ", ".join(test_list))

                        first_tgt = impact_res.changed_targets[0]
                        candidates.append(
                            (
                                105,
                                EvidenceItem(
                                    evidence_id="",
                                    source_module="module4_impact",
                                    evidence_type="impact",
                                    file_path=first_tgt.file_path or "",
                                    qualified_name=first_tgt.qualified_name,
                                    symbol_type=first_tgt.node_type,
                                    start_line=max(1, int(first_tgt.start_line or 1)),
                                    end_line=max(1, int(first_tgt.start_line or 1)),
                                    summary_facts=facts,
                                    metadata={
                                        "risk_level": impact_res.risk_assessment.level,
                                        "impacted_count": impact_res.summary.total_impacted_components,
                                    },
                                ),
                            )
                        )
                        for lim in impact_res.limitations:
                            if isinstance(lim, dict):
                                desc = lim.get("message") or lim.get("reason") or lim.get("type") or str(lim)
                                limitations.append(str(desc))
                            else:
                                limitations.append(str(lim))
                        break
                    except AmbiguousTargetError as exc:
                        warnings.append(str(exc))
                    except (TargetNotFoundError, ImpactAnalysisError) as exc:
                        limitations.append(f"Module 4 impact lookup for '{raw_tgt}' skipped: {exc}")

    def _collect_quality_evidence(
        self,
        *,
        query_analysis: QueryAnalysis,
        focus_symbols: list[str],
        focus_files: list[str],
        candidates: list[tuple[int, EvidenceItem]],
        exclude_tests: bool = True,
        prefer_implementation: bool = False,
    ) -> None:
        assert self.quality_report is not None
        qr = self.quality_report
        wants_cycles = query_analysis.intent == "architecture_explanation" or any(
            kw in query_analysis.normalized_question for kw in ("cycle", "circular", "scc")
        )
        wants_global_hotspots = any(
            kw in query_analysis.normalized_question
            for kw in ("high complexity", "complex", "hotspot", "smell", "refactor", "worst")
        )
        metric_prio = (
            72
            if prefer_implementation
            else (
                92
                if query_analysis.intent in ("code_quality", "architecture_explanation", "refactoring_suggestion")
                else 68
            )
        )

        # Circular dependencies ONLY when architecture/cycles are asked about
        if qr.circular_dependencies and wants_cycles:
            for cyc in qr.circular_dependencies[:3]:
                fp = cyc.components[0] if cyc.components else ""
                if exclude_tests and fp and is_test_file_path(fp):
                    continue
                candidates.append(
                    (
                        99 if query_analysis.intent == "architecture_explanation" else 88,
                        EvidenceItem(
                            evidence_id="",
                            source_module="module5_quality",
                            evidence_type="architecture",
                            file_path=fp if fp.endswith(".py") else "",
                            qualified_name=" -> ".join(cyc.cycle_path[:4]),
                            symbol_type="cycle",
                            start_line=1,
                            end_line=1,
                            summary_facts=[
                                f"Circular dependency ({cyc.cycle_type}, severity={cyc.severity}): "
                                f"{' -> '.join(cyc.cycle_path)}",
                                f"Components: {', '.join(cyc.components)}",
                                f"Recommendation: {cyc.recommendation}",
                            ],
                        ),
                    )
                )

        # Complexity metrics: prioritize focused production modules unless user asks for global smells
        for cm in qr.complexity_metrics:
            if exclude_tests and is_test_file_path(cm.file_path):
                continue
            is_focused = cm.qualified_name in focus_symbols or cm.file_path in focus_files
            is_global_smell = (
                wants_global_hotspots
                and cm.complexity_category in ("high", "very_high")
            )
            if is_focused or is_global_smell:
                candidates.append(
                    (
                        metric_prio if is_focused else 66,
                        EvidenceItem(
                            evidence_id="",
                            source_module="module5_quality",
                            evidence_type="quality",
                            file_path=cm.file_path,
                            qualified_name=cm.qualified_name,
                            symbol_type="complexity_metric",
                            start_line=cm.start_line,
                            end_line=cm.end_line,
                            summary_facts=[
                                f"Cyclomatic complexity={cm.cyclomatic_complexity} ({cm.complexity_category}), "
                                f"max_nesting={cm.max_nesting_depth}, params={cm.parameter_count}, line_span={cm.line_span}.",
                            ],
                        ),
                    )
                )

        if query_analysis.intent == "architecture_explanation" or wants_global_hotspots:
            for hs_rank, hs in enumerate(qr.architecture_hotspots[:4], start=1):
                hs_file = hs.file_path or ""
                if exclude_tests and hs_file and is_test_file_path(hs_file):
                    continue
                is_focused_hs = hs.qualified_name in focus_symbols or hs_file in focus_files
                candidates.append(
                    (
                        metric_prio if is_focused_hs else 65,
                        EvidenceItem(
                            evidence_id="",
                            source_module="module5_quality",
                            evidence_type="architecture",
                            file_path=hs_file,
                            qualified_name=hs.qualified_name,
                            symbol_type="hotspot",
                            start_line=1,
                            end_line=1,
                            summary_facts=[
                                f"Architecture hotspot #{hs_rank} (score={hs.hotspot_score}, class={hs.classification}): {'; '.join(hs.indicators)}",
                                f"Recommendation: {hs.recommendation}",
                            ],
                        ),
                    )
                )

    def _collect_ast_evidence(
        self,
        *,
        focus_symbols: list[str],
        focus_files: list[str],
        candidates: list[tuple[int, EvidenceItem]],
        exclude_tests: bool = True,
    ) -> None:
        assert self.parse_result is not None
        for pf in self.parse_result.files:
            if exclude_tests and is_test_file_path(pf.file_path):
                continue
            if focus_files and pf.file_path not in focus_files:
                continue
            for fn in pf.functions:
                if focus_symbols and fn.qualified_name not in focus_symbols:
                    continue
                params = ", ".join(
                    f"{p.name}: {p.type_annotation}" if p.type_annotation else p.name
                    for p in fn.parameters
                )
                ret = f" -> {fn.return_type}" if fn.return_type else ""
                fn_kind = "async_function" if fn.is_async else ("method" if fn.method_kind else "function")
                candidates.append(
                    (
                        72,
                        EvidenceItem(
                            evidence_id="",
                            source_module="module2_ast",
                            evidence_type="ast_metadata",
                            file_path=pf.file_path,
                            qualified_name=fn.qualified_name,
                            symbol_type=fn_kind,
                            start_line=fn.start_line,
                            end_line=fn.end_line,
                            signature=f"{'async ' if fn.is_async else ''}def {fn.name}({params}){ret}",
                            docstring=fn.docstring,
                            summary_facts=[
                                f"AST parsed function '{fn.qualified_name}' ({pf.file_path}:L{fn.start_line}-L{fn.end_line}) with {len(fn.parameters)} parameter(s).",
                            ],
                        ),
                    )
                )

    @staticmethod
    def _format_evidence_metadata_header(item: EvidenceItem) -> str:
        lines = [
            f"[{item.evidence_id}] Source: {item.source_module} | Type: {item.evidence_type}",
            f"File: {item.file_path}:{item.start_line}-{item.end_line} | Symbol: {item.qualified_name} ({item.symbol_type})",
        ]
        if item.signature:
            lines.append(f"Signature: {item.signature}")
        if item.summary_facts:
            lines.append("Static Facts: " + " | ".join(item.summary_facts))
        return "\n".join(lines)

    def _format_evidence_block(self, item: EvidenceItem) -> str:
        header = self._format_evidence_metadata_header(item)
        if not item.excerpt:
            return header
        safe_excerpt = sanitize_code_for_prompt(item.excerpt)
        return (
            f"{header}\n"
            f"<UNTRUSTED_CODE_DATA id=\"{item.evidence_id}\" file=\"{item.file_path}\" "
            f"lines=\"{item.start_line}-{item.end_line}\">\n"
            f"{safe_excerpt}\n"
            "</UNTRUSTED_CODE_DATA>"
        )
