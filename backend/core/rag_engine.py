"""Centralized RAG orchestration engine combining Modules 2–7 (Module 7).

Workflow:
    User question
      -> QueryAnalyzer (deterministic intent + entity extraction)
      -> ContextBuilder (Modules 2-6 multi-source evidence retrieval + snapshot/budget checks)
      -> Evidence Sufficiency Gate (out-of-scope & weak-match rejection)
      -> PromptBuilder (intent-guided prompt with untrusted-code isolation)
      -> LLMProvider (mock | ollama | openai_compatible | retrieval_only)
      -> ResponseValidator (provenance audit + bounded repair retry or safe fallback)
      -> Grounded RAGResponse JSON
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
from pathlib import Path
import re
import time
from typing import Iterator

logger = logging.getLogger(__name__)

from core.context_builder import ContextBuilder, SnapshotMismatchError
from core.graph_builder import DependencyGraph
from core.llm_provider import (
    LLMProvider,
    LLMProviderError,
    MockLLMProvider,
    create_llm_provider,
)
from core.models import (
    BatchParseResult,
    BuiltContext,
    CitationValidationResult,
    EvidenceCitation,
    LLMConfig,
    QualityAnalysisResult,
    QueryAnalysis,
    RAGResponse,
)
from core.prompt_builder import PromptBuilder
from core.query_analyzer import QueryAnalyzer
from core.response_validator import ResponseValidator
from core.semantic_search import SemanticSearchEngine

INSUFFICIENT_EVIDENCE_MESSAGE = (
    "There is not enough repository evidence to answer this reliably."
)

_GREETING_RE = re.compile(
    r"^\s*(?:hi|hello|hey|greetings|good\s+(?:morning|afternoon|evening)|thanks|thank\s+you)[\s!.,?]*$",
    re.IGNORECASE,
)

_GREETING_ANSWER = (
    "Hello! Ask me about how this repository is organized, how specific files or functions work, "
    "what might be impacted by a change, or which code health issues need attention."
)


@dataclass(slots=True)
class RAGConfig:
    """Configuration for retrieval, sufficiency checks, prompting, and repair."""

    top_k: int = 5
    search_mode: str = "hybrid"
    max_context_tokens: int = 2600
    max_evidence_items: int = 12
    min_semantic_similarity: float = 0.28
    strict_snapshot_check: bool = False
    max_history_turns: int = 3
    max_repair_attempts: int = 1
    exclude_tests_by_default: bool = False

    def __post_init__(self) -> None:
        if self.top_k <= 0:
            raise ValueError("top_k must be positive.")
        if self.search_mode not in ("semantic", "lexical", "hybrid"):
            raise ValueError(f"Unsupported search_mode: {self.search_mode!r}")
        if self.max_context_tokens <= 0 or self.max_evidence_items <= 0:
            raise ValueError("max_context_tokens and max_evidence_items must be positive.")
        if self.max_repair_attempts < 0:
            raise ValueError("max_repair_attempts must be non-negative.")


class RAGEngine:
    """Coordinates query analysis, multi-source retrieval, LLM generation, and citation checks."""

    def __init__(
        self,
        *,
        search_engine: SemanticSearchEngine | None = None,
        dependency_graph: DependencyGraph | None = None,
        quality_report: QualityAnalysisResult | None = None,
        parse_result: BatchParseResult | None = None,
        llm_provider: LLMProvider | None = None,
        llm_config: LLMConfig | None = None,
        rag_config: RAGConfig | None = None,
        query_analyzer: QueryAnalyzer | None = None,
        prompt_builder: PromptBuilder | None = None,
        response_validator: ResponseValidator | None = None,
        dotenv_path: str | Path = ".env",
    ) -> None:
        self.rag_config = rag_config or RAGConfig()
        self.llm_config = llm_config or LLMConfig(provider="mock", model_name="mock-codedna-v1")
        if llm_provider is not None:
            self.llm_provider: LLMProvider | None = llm_provider
        else:
            self.llm_provider = create_llm_provider(self.llm_config, dotenv_path=dotenv_path)

        self.search_engine = search_engine
        self.dependency_graph = dependency_graph
        self.quality_report = quality_report
        self.parse_result = parse_result

        self.query_analyzer = query_analyzer or QueryAnalyzer()
        self.context_builder = ContextBuilder(
            search_engine=search_engine,
            dependency_graph=dependency_graph,
            quality_report=quality_report,
            parse_result=parse_result,
            strict_snapshot_check=self.rag_config.strict_snapshot_check,
            default_token_budget=self.rag_config.max_context_tokens,
            default_max_evidence=self.rag_config.max_evidence_items,
        )
        self.prompt_builder = prompt_builder or PromptBuilder(
            max_history_turns=self.rag_config.max_history_turns
        )
        self.response_validator = response_validator or ResponseValidator()
        self.history: list[dict[str, str]] = []
        self.last_search_response: object | None = None
        self.last_stream_response: RAGResponse | None = None

    def ask(
        self,
        question: str,
        *,
        retrieval_only: bool = False,
        use_history: bool = False,
        top_k: int | None = None,
        search_mode: str | None = None,
        exclude_tests: bool | None = None,
    ) -> RAGResponse:
        """Execute the full RAG workflow for a single developer question."""
        ret_start = time.perf_counter()

        if _GREETING_RE.match(str(question or "")):
            return RAGResponse(
                status="success",
                question=str(question).strip(),
                detected_intent="greeting",
                answer=_GREETING_ANSWER,
                evidence_sufficiency="sufficient",
                citation_validation=CitationValidationResult(
                    is_valid=True,
                    status="not_applicable",
                    notes=["Conversational greeting handled directly."],
                ),
                provider_metadata=self._provider_meta(retrieval_only=retrieval_only),
            )

        known_files, known_symbols = self._collect_known_entities()
        qa = self.query_analyzer.analyze(
            question,
            known_files=known_files,
            known_symbols=known_symbols,
        )

        if qa.retrieval_strategy == "reject":
            return RAGResponse(
                status="insufficient_evidence",
                question=str(question),
                detected_intent=qa.intent,
                query_analysis=qa,
                answer=INSUFFICIENT_EVIDENCE_MESSAGE,
                evidence_sufficiency="insufficient",
                provider_metadata=self._provider_meta(retrieval_only=retrieval_only),
                warnings=qa.warnings,
            )

        try:
            built_ctx, search_resp = self.context_builder.build(
                qa,
                top_k=top_k or self.rag_config.top_k,
                search_mode=search_mode or self.rag_config.search_mode,
                exclude_tests=(
                    exclude_tests
                    if exclude_tests is not None
                    else self.rag_config.exclude_tests_by_default
                ),
            )
            self.last_search_response = search_resp
        except SnapshotMismatchError as exc:
            return RAGResponse(
                status="error",
                question=qa.original_question,
                detected_intent=qa.intent,
                query_analysis=qa,
                answer=f"Snapshot validation error: {exc}",
                evidence_sufficiency="insufficient",
                provider_metadata=self._provider_meta(retrieval_only=retrieval_only),
                warnings=[str(exc)],
            )

        retrieval_ms = round((time.perf_counter() - ret_start) * 1000.0, 2)
        sufficiency, suff_reasons = self._assess_evidence_sufficiency(qa, built_ctx)

        limitations = list(built_ctx.limitations)
        limitations.append(
            "Semantic similarity scores are relative ranking indicators rather than calibrated relevance probabilities."
        )
        warnings = list(dict.fromkeys(qa.warnings + built_ctx.warnings + suff_reasons))

        relevant_files = list(
            dict.fromkeys(item.file_path for item in built_ctx.evidence_items if item.file_path)
        )
        relevant_symbols = list(
            dict.fromkeys(
                item.qualified_name
                for item in built_ctx.evidence_items
                if item.qualified_name
            )
        )

        # Out-of-scope or missing evidence rejection before generation
        if sufficiency == "insufficient":
            return RAGResponse(
                status="insufficient_evidence",
                question=qa.original_question,
                detected_intent=qa.intent,
                query_analysis=qa,
                answer=INSUFFICIENT_EVIDENCE_MESSAGE,
                citations=[],
                relevant_files=[],
                relevant_symbols=[],
                verified_findings=[],
                recommendations=[
                    "Rephrase the question using repository file paths, class names, or function names."
                ],
                evidence_sufficiency="insufficient",
                available_sources=built_ctx.available_sources,
                missing_sources=built_ctx.missing_sources,
                evidence_items=[],
                citation_validation=CitationValidationResult(
                    is_valid=True,
                    status="not_applicable",
                    notes=["Generation skipped due to insufficient repository evidence."],
                ),
                provider_metadata=self._provider_meta(retrieval_only=retrieval_only),
                retrieval_latency_ms=retrieval_ms,
                generation_latency_ms=0.0,
                warnings=warnings,
                limitations=list(dict.fromkeys(limitations)),
            )

        verified_findings = self._extract_verified_findings(built_ctx)
        recommendations = self._extract_recommendations(qa, built_ctx)

        # Retrieval-only mode (explicit flag or provider='retrieval_only')
        if retrieval_only or self.llm_provider is None or self.llm_config.provider == "retrieval_only":
            ret_answer = self._format_retrieval_only_answer(qa, built_ctx)
            ret_citations = [
                EvidenceCitation(
                    evidence_id=item.evidence_id,
                    file_path=item.file_path,
                    qualified_name=item.qualified_name,
                    start_line=item.start_line,
                    end_line=item.end_line,
                    claim_snippet=f"Retrieved from {item.source_module}",
                )
                for item in built_ctx.evidence_items
            ]
            return RAGResponse(
                status="retrieval_only",
                question=qa.original_question,
                detected_intent=qa.intent,
                query_analysis=qa,
                answer=ret_answer,
                citations=ret_citations,
                relevant_files=relevant_files,
                relevant_symbols=relevant_symbols,
                verified_findings=verified_findings,
                recommendations=recommendations,
                evidence_sufficiency=sufficiency,
                available_sources=built_ctx.available_sources,
                missing_sources=built_ctx.missing_sources,
                evidence_items=built_ctx.evidence_items,
                citation_validation=CitationValidationResult(
                    is_valid=True,
                    status="verified",
                    valid_citations=ret_citations,
                    notes=["Retrieval-only mode returned direct traceable evidence without LLM generation."],
                ),
                provider_metadata=self._provider_meta(retrieval_only=True),
                retrieval_latency_ms=retrieval_ms,
                generation_latency_ms=0.0,
                warnings=warnings,
                limitations=list(dict.fromkeys(limitations)),
            )

        # Prompt construction & bounded LLM generation
        sys_prompt, user_prompt = self.prompt_builder.build(
            question=qa.original_question,
            query_analysis=qa,
            built_context=built_ctx,
            history=self.history if use_history else None,
        )

        gen_start = time.perf_counter()
        try:
            llm_resp = self.llm_provider.generate(
                system_prompt=sys_prompt,
                user_prompt=user_prompt,
                temperature=self.llm_config.temperature,
                max_tokens=self.llm_config.max_tokens,
            )
            warnings.extend(llm_resp.warnings)
        except LLMProviderError as exc:
            gen_ms = round((time.perf_counter() - gen_start) * 1000.0, 2)
            logger.warning("LLM generation failed; falling back to evidence summary: %s", exc)
            fallback_citations = [
                EvidenceCitation(
                    evidence_id=item.evidence_id,
                    file_path=item.file_path,
                    qualified_name=item.qualified_name,
                    start_line=item.start_line,
                    end_line=item.end_line,
                    claim_snippet="Fallback retrieved evidence (LLM provider failed).",
                )
                for item in built_ctx.evidence_items
            ]
            warnings.append(f"LLM generation failed ({exc}); returning evidence-only fallback.")
            return RAGResponse(
                status="partial",
                question=qa.original_question,
                detected_intent=qa.intent,
                query_analysis=qa,
                answer=self._format_retrieval_only_answer(qa, built_ctx),
                citations=fallback_citations,
                relevant_files=relevant_files,
                relevant_symbols=relevant_symbols,
                verified_findings=verified_findings,
                recommendations=recommendations,
                evidence_sufficiency=sufficiency,
                available_sources=built_ctx.available_sources,
                missing_sources=built_ctx.missing_sources,
                evidence_items=built_ctx.evidence_items,
                citation_validation=CitationValidationResult(
                    is_valid=True,
                    status="not_applicable",
                    valid_citations=fallback_citations,
                    notes=["Provider failed; returned deterministic evidence summary instead."],
                ),
                provider_metadata=self._provider_meta(retrieval_only=False, error=str(exc)),
                retrieval_latency_ms=retrieval_ms,
                generation_latency_ms=gen_ms,
                warnings=list(dict.fromkeys(warnings)),
                limitations=list(dict.fromkeys(limitations)),
            )

        validation = self.response_validator.validate(llm_resp.text, built_ctx)
        final_answer = llm_resp.text

        # Bounded citation repair retry when unknown IDs or uncited file claims appear
        repair_attempts = 0
        while not validation.is_valid and repair_attempts < self.rag_config.max_repair_attempts:
            repair_attempts += 1
            valid_ids = ", ".join(item.evidence_id for item in built_ctx.evidence_items)
            repair_prompt = (
                f"{user_prompt}\n\n"
                f"<CITATION_REPAIR_NOTICE>\n"
                f"Your previous draft cited invalid IDs ({validation.invalid_evidence_ids}) or "
                f"unretrieved files ({validation.uncited_file_mentions}). "
                f"Rewrite strictly using ONLY these valid evidence IDs: [{valid_ids}].\n"
                f"</CITATION_REPAIR_NOTICE>"
            )
            try:
                repaired_resp = self.llm_provider.generate(
                    system_prompt=sys_prompt,
                    user_prompt=repair_prompt,
                    temperature=0.0,
                    max_tokens=self.llm_config.max_tokens,
                )
                candidate_val = self.response_validator.validate(
                    repaired_resp.text, built_ctx, was_repaired=True
                )
                if candidate_val.is_valid or len(candidate_val.invalid_evidence_ids) < len(
                    validation.invalid_evidence_ids
                ):
                    final_answer = repaired_resp.text
                    validation = candidate_val
            except LLMProviderError as exc:
                warnings.append(f"Citation repair attempt failed: {exc}")
                break

        gen_ms = round((time.perf_counter() - gen_start) * 1000.0, 2)

        if built_ctx.truncated_count > 0:
            limitations.append(
                f"Context budget omitted or trimmed {built_ctx.truncated_count} lower-priority candidate evidence item(s)."
            )

        if not validation.is_valid:
            warnings.append(
                "Response validation detected unsupported citations or missing provenance; "
                "marked status='unverified' alongside retrieved evidence."
            )
            status = "unverified"
        elif sufficiency == "partial":
            status = "partial"
        else:
            status = "success"

        if use_history and validation.is_valid:
            self.history.append(
                {
                    "snapshot_id": built_ctx.snapshot_id,
                    "question": qa.original_question,
                    "answer": final_answer,
                }
            )
            if len(self.history) > self.rag_config.max_history_turns:
                self.history = self.history[-self.rag_config.max_history_turns :]

        return RAGResponse(
            status=status,
            question=qa.original_question,
            detected_intent=qa.intent,
            query_analysis=qa,
            answer=final_answer,
            citations=validation.valid_citations,
            relevant_files=relevant_files,
            relevant_symbols=relevant_symbols,
            verified_findings=verified_findings,
            recommendations=recommendations,
            evidence_sufficiency=sufficiency,
            available_sources=built_ctx.available_sources,
            missing_sources=built_ctx.missing_sources,
            evidence_items=built_ctx.evidence_items,
            citation_validation=validation,
            provider_metadata=self._provider_meta(
                retrieval_only=False,
                finish_reason=llm_resp.finish_reason,
                prompt_tokens=llm_resp.prompt_tokens,
                completion_tokens=llm_resp.completion_tokens,
            ),
            retrieval_latency_ms=retrieval_ms,
            generation_latency_ms=gen_ms,
            warnings=list(dict.fromkeys(warnings)),
            limitations=list(dict.fromkeys(limitations)),
        )

    def stream_ask(
        self,
        question: str,
        *,
        retrieval_only: bool = False,
        use_history: bool = False,
        top_k: int | None = None,
        search_mode: str | None = None,
        exclude_tests: bool | None = None,
        include_status_markers: bool = True,
        repair_on_stream_end: bool = False,
    ) -> Iterator[str]:
        """Stream LLM answer tokens safely with sufficiency checks and final validation.

        When ``include_status_markers`` is True (CLI/internal default), emits
        preliminary and validation markers around the streamed body. Web clients pass
        ``include_status_markers=False`` and ``repair_on_stream_end=True`` so only
        clean Markdown tokens stream to the UI before the validated final response.
        """
        ret_start = time.perf_counter()
        self.last_stream_response = None

        if _GREETING_RE.match(str(question or "")):
            self.last_stream_response = RAGResponse(
                status="success",
                question=str(question).strip(),
                detected_intent="greeting",
                answer=_GREETING_ANSWER,
                evidence_sufficiency="sufficient",
                citation_validation=CitationValidationResult(
                    is_valid=True,
                    status="not_applicable",
                    notes=["Conversational greeting handled directly."],
                ),
                provider_metadata=self._provider_meta(retrieval_only=retrieval_only),
            )
            yield _GREETING_ANSWER
            return

        known_files, known_symbols = self._collect_known_entities()
        qa = self.query_analyzer.analyze(
            question,
            known_files=known_files,
            known_symbols=known_symbols,
        )

        if qa.retrieval_strategy == "reject":
            self.last_stream_response = RAGResponse(
                status="insufficient_evidence",
                question=str(question),
                detected_intent=qa.intent,
                query_analysis=qa,
                answer=INSUFFICIENT_EVIDENCE_MESSAGE,
                evidence_sufficiency="insufficient",
                provider_metadata=self._provider_meta(retrieval_only=retrieval_only),
                warnings=qa.warnings,
            )
            yield INSUFFICIENT_EVIDENCE_MESSAGE
            return

        try:
            built_ctx, search_resp = self.context_builder.build(
                qa,
                top_k=top_k or self.rag_config.top_k,
                search_mode=search_mode or self.rag_config.search_mode,
                exclude_tests=(
                    exclude_tests
                    if exclude_tests is not None
                    else self.rag_config.exclude_tests_by_default
                ),
            )
            self.last_search_response = search_resp
        except SnapshotMismatchError as exc:
            err_msg = f"Snapshot validation error: {exc}"
            self.last_stream_response = RAGResponse(
                status="error",
                question=qa.original_question,
                detected_intent=qa.intent,
                query_analysis=qa,
                answer=err_msg,
                evidence_sufficiency="insufficient",
                provider_metadata=self._provider_meta(retrieval_only=retrieval_only, error=str(exc)),
                warnings=[str(exc)],
            )
            yield err_msg
            return

        retrieval_ms = round((time.perf_counter() - ret_start) * 1000.0, 2)
        sufficiency, suff_reasons = self._assess_evidence_sufficiency(qa, built_ctx)
        limitations = list(built_ctx.limitations)
        limitations.append(
            "Semantic similarity scores are relative ranking indicators rather than calibrated relevance probabilities."
        )
        warnings = list(dict.fromkeys(qa.warnings + built_ctx.warnings + suff_reasons))

        if sufficiency == "insufficient":
            self.last_stream_response = RAGResponse(
                status="insufficient_evidence",
                question=qa.original_question,
                detected_intent=qa.intent,
                query_analysis=qa,
                answer=INSUFFICIENT_EVIDENCE_MESSAGE,
                evidence_sufficiency="insufficient",
                available_sources=built_ctx.available_sources,
                missing_sources=built_ctx.missing_sources,
                citation_validation=CitationValidationResult(
                    is_valid=True,
                    status="not_applicable",
                    notes=["Generation skipped due to insufficient repository evidence."],
                ),
                provider_metadata=self._provider_meta(retrieval_only=retrieval_only),
                retrieval_latency_ms=retrieval_ms,
                generation_latency_ms=0.0,
                warnings=warnings,
                limitations=list(dict.fromkeys(limitations)),
            )
            yield INSUFFICIENT_EVIDENCE_MESSAGE
            return

        relevant_files = list(
            dict.fromkeys(item.file_path for item in built_ctx.evidence_items if item.file_path)
        )
        relevant_symbols = list(
            dict.fromkeys(
                item.qualified_name for item in built_ctx.evidence_items if item.qualified_name
            )
        )
        verified_findings = self._extract_verified_findings(built_ctx)
        recommendations = self._extract_recommendations(qa, built_ctx)

        if retrieval_only or self.llm_provider is None or self.llm_config.provider == "retrieval_only":
            ret_answer = self._format_retrieval_only_answer(qa, built_ctx)
            ret_citations = [
                EvidenceCitation(
                    evidence_id=item.evidence_id,
                    file_path=item.file_path,
                    qualified_name=item.qualified_name,
                    start_line=item.start_line,
                    end_line=item.end_line,
                    claim_snippet=f"Retrieved from {item.source_module}",
                )
                for item in built_ctx.evidence_items
            ]
            self.last_stream_response = RAGResponse(
                status="retrieval_only",
                question=qa.original_question,
                detected_intent=qa.intent,
                query_analysis=qa,
                answer=ret_answer,
                citations=ret_citations,
                relevant_files=relevant_files,
                relevant_symbols=relevant_symbols,
                verified_findings=verified_findings,
                recommendations=recommendations,
                evidence_sufficiency=sufficiency,
                available_sources=built_ctx.available_sources,
                missing_sources=built_ctx.missing_sources,
                evidence_items=built_ctx.evidence_items,
                citation_validation=CitationValidationResult(
                    is_valid=True,
                    status="verified",
                    valid_citations=ret_citations,
                    notes=["Retrieval-only mode returned direct traceable evidence without LLM generation."],
                ),
                provider_metadata=self._provider_meta(retrieval_only=True),
                retrieval_latency_ms=retrieval_ms,
                generation_latency_ms=0.0,
                warnings=warnings,
                limitations=list(dict.fromkeys(limitations)),
            )
            yield ret_answer
            return

        sys_prompt, user_prompt = self.prompt_builder.build(
            question=qa.original_question,
            query_analysis=qa,
            built_context=built_ctx,
            history=self.history if use_history else None,
        )

        if include_status_markers:
            yield "[PRELIMINARY - UNVERIFIED STREAM START]\n"
        gen_start = time.perf_counter()
        chunks: list[str] = []
        try:
            for chunk in self.llm_provider.stream_generate(
                system_prompt=sys_prompt,
                user_prompt=user_prompt,
                temperature=self.llm_config.temperature,
                max_tokens=self.llm_config.max_tokens,
            ):
                chunks.append(chunk)
                yield chunk
        except LLMProviderError as exc:
            gen_ms = round((time.perf_counter() - gen_start) * 1000.0, 2)
            logger.warning("Streaming LLM generation failed; falling back to evidence summary: %s", exc)
            fallback = self._format_retrieval_only_answer(qa, built_ctx)
            fallback_citations = [
                EvidenceCitation(
                    evidence_id=item.evidence_id,
                    file_path=item.file_path,
                    qualified_name=item.qualified_name,
                    start_line=item.start_line,
                    end_line=item.end_line,
                    claim_snippet="Fallback retrieved evidence (streaming provider failed).",
                )
                for item in built_ctx.evidence_items
            ]
            warnings.append(f"Streaming LLM generation failed ({exc}); returning evidence-only fallback.")
            self.last_stream_response = RAGResponse(
                status="partial",
                question=qa.original_question,
                detected_intent=qa.intent,
                query_analysis=qa,
                answer=fallback,
                citations=fallback_citations,
                relevant_files=relevant_files,
                relevant_symbols=relevant_symbols,
                verified_findings=verified_findings,
                recommendations=recommendations,
                evidence_sufficiency=sufficiency,
                available_sources=built_ctx.available_sources,
                missing_sources=built_ctx.missing_sources,
                evidence_items=built_ctx.evidence_items,
                citation_validation=CitationValidationResult(
                    is_valid=True,
                    status="not_applicable",
                    valid_citations=fallback_citations,
                    notes=["Streaming provider failed; returned deterministic evidence summary instead."],
                ),
                provider_metadata=self._provider_meta(retrieval_only=False, error=str(exc)),
                retrieval_latency_ms=retrieval_ms,
                generation_latency_ms=gen_ms,
                warnings=list(dict.fromkeys(warnings)),
                limitations=list(dict.fromkeys(limitations)),
            )
            if include_status_markers:
                yield f"\n\n[STREAM ERROR: {exc} — Evidence-only fallback]\n{fallback}"
            else:
                yield fallback
            return

        streamed_text = "".join(chunks)
        validation = self.response_validator.validate(streamed_text, built_ctx)
        final_answer = streamed_text

        if repair_on_stream_end:
            repair_attempts = 0
            while not validation.is_valid and repair_attempts < self.rag_config.max_repair_attempts:
                repair_attempts += 1
                valid_ids = ", ".join(item.evidence_id for item in built_ctx.evidence_items)
                repair_prompt = (
                    f"{user_prompt}\n\n"
                    f"<CITATION_REPAIR_NOTICE>\n"
                    f"Your previous draft cited invalid IDs ({validation.invalid_evidence_ids}) or "
                    f"unretrieved files ({validation.uncited_file_mentions}). "
                    f"Rewrite strictly using ONLY these valid evidence IDs: [{valid_ids}].\n"
                    f"</CITATION_REPAIR_NOTICE>"
                )
                try:
                    repaired_resp = self.llm_provider.generate(
                        system_prompt=sys_prompt,
                        user_prompt=repair_prompt,
                        temperature=0.0,
                        max_tokens=self.llm_config.max_tokens,
                    )
                    candidate_val = self.response_validator.validate(
                        repaired_resp.text, built_ctx, was_repaired=True
                    )
                    if candidate_val.is_valid or len(candidate_val.invalid_evidence_ids) < len(
                        validation.invalid_evidence_ids
                    ):
                        final_answer = repaired_resp.text
                        validation = candidate_val
                except LLMProviderError as exc:
                    warnings.append(f"Citation repair attempt failed: {exc}")
                    break

        gen_ms = round((time.perf_counter() - gen_start) * 1000.0, 2)
        if not validation.is_valid:
            warnings.append(
                "Streamed response failed final citation validation; marked status='unverified'."
            )
            status = "unverified"
        elif sufficiency == "partial":
            status = "partial"
        else:
            status = "success"

        final_response = RAGResponse(
            status=status,
            question=qa.original_question,
            detected_intent=qa.intent,
            query_analysis=qa,
            answer=final_answer,
            citations=validation.valid_citations,
            relevant_files=relevant_files,
            relevant_symbols=relevant_symbols,
            verified_findings=verified_findings,
            recommendations=recommendations,
            evidence_sufficiency=sufficiency,
            available_sources=built_ctx.available_sources,
            missing_sources=built_ctx.missing_sources,
            evidence_items=built_ctx.evidence_items,
            citation_validation=validation,
            provider_metadata=self._provider_meta(retrieval_only=False, finish_reason="stream_end"),
            retrieval_latency_ms=retrieval_ms,
            generation_latency_ms=gen_ms,
            warnings=list(dict.fromkeys(warnings)),
            limitations=list(dict.fromkeys(limitations)),
        )
        if use_history and validation.is_valid:
            self.history.append(
                {
                    "snapshot_id": built_ctx.snapshot_id,
                    "question": qa.original_question,
                    "answer": final_answer,
                }
            )
            if len(self.history) > self.rag_config.max_history_turns:
                self.history = self.history[-self.rag_config.max_history_turns :]
        self.last_stream_response = final_response
        if include_status_markers:
            trailer_issues: list[str] = []
            if validation.invalid_evidence_ids:
                trailer_issues.append(f"invalid_ids={validation.invalid_evidence_ids}")
            if validation.uncited_file_mentions:
                trailer_issues.append(f"uncited_files={validation.uncited_file_mentions}")
            if validation.invalid_line_references:
                trailer_issues.append(f"invalid_lines={validation.invalid_line_references}")
            if validation.mismatched_symbols:
                trailer_issues.append(f"mismatched_symbols={validation.mismatched_symbols}")
            issue_text = f" | {'; '.join(trailer_issues)}" if trailer_issues else ""
            yield (
                f"\n\n[VALIDATION: {validation.status} | citations={len(validation.valid_citations)} | "
                f"is_valid={validation.is_valid}{issue_text}]"
            )

    def _collect_known_entities(self) -> tuple[set[str], set[str]]:
        files: set[str] = set()
        symbols: set[str] = set()
        if self.search_engine is not None:
            for c in self.search_engine.vector_store.chunks:
                if c.file_path:
                    files.add(c.file_path)
                if c.qualified_name:
                    symbols.add(c.qualified_name)
        if self.dependency_graph is not None:
            for _nid, data in self.dependency_graph.nx_graph.nodes(data=True):
                if not data.get("is_internal", True):
                    continue
                if data.get("file_path"):
                    files.add(str(data["file_path"]))
                if data.get("qualified_name"):
                    symbols.add(str(data["qualified_name"]))
        return files, symbols

    def _assess_evidence_sufficiency(
        self,
        qa: QueryAnalysis,
        built_ctx: BuiltContext,
    ) -> tuple[str, list[str]]:
        reasons: list[str] = []
        if not built_ctx.evidence_items:
            reasons.append("No relevant repository evidence items were retrieved.")
            return ("insufficient", reasons)

        # Graph/Impact/AST direct matches always provide grounded structural evidence
        has_structural_evidence = any(
            item.source_module in ("module2_ast", "module3_graph", "module4_impact", "module5_quality")
            for item in built_ctx.evidence_items
        )
        has_exact_match = any(
            item.retrieval_score == 1.0 or item.file_path in qa.explicit_files
            for item in built_ctx.evidence_items
        )

        sim_scores = [
            item.semantic_similarity
            for item in built_ctx.evidence_items
            if item.semantic_similarity is not None
        ]
        max_sim = max(sim_scores) if sim_scores else None
        q_kw = set(qa.keywords)
        ev_text_lower = " ".join(
            f"{i.qualified_name} {i.file_path} {i.docstring or ''}".lower()
            for i in built_ctx.evidence_items[:5]
        )
        kw_hits = sum(1 for kw in q_kw if kw in ev_text_lower)

        if qa.intent == "out_of_scope" and not has_exact_match and not has_structural_evidence:
            reasons.append(
                f"Query intent was classified as out_of_scope with max semantic similarity="
                f"{max_sim if max_sim is not None else 'N/A'}."
            )
            return ("insufficient", reasons)

        if (
            not has_exact_match
            and not has_structural_evidence
            and max_sim is not None
            and max_sim < self.rag_config.min_semantic_similarity
            and kw_hits == 0
        ):
            reasons.append(
                f"Retrieved chunks had weak similarity (max cosine={max_sim:.3f} < "
                f"{self.rag_config.min_semantic_similarity:.2f}) and zero keyword overlap."
            )
            return ("insufficient", reasons)

        if built_ctx.missing_sources and qa.intent in (
            "change_impact",
            "risk_analysis",
            "dependency_analysis",
            "code_quality",
        ):
            if (
                qa.intent in ("change_impact", "risk_analysis")
                and "module4_impact" in built_ctx.missing_sources
            ) or (
                qa.intent == "dependency_analysis"
                and "module3_graph" in built_ctx.missing_sources
            ):
                reasons.append(
                    f"Partial evidence only: missing recommended source(s) {built_ctx.missing_sources} for '{qa.intent}'."
                )
                return ("partial", reasons)

        return ("sufficient", reasons)

    @staticmethod
    def _extract_verified_findings(built_ctx: BuiltContext) -> list[str]:
        findings: list[str] = []
        for item in built_ctx.evidence_items[:8]:
            if item.summary_facts:
                findings.append(
                    f"[{item.evidence_id}] {item.qualified_name} ({item.file_path}:L{item.start_line}-L{item.end_line}): "
                    + " ".join(item.summary_facts[:2])
                )
        return findings

    @staticmethod
    def _extract_recommendations(
        qa: QueryAnalysis,
        built_ctx: BuiltContext,
    ) -> list[str]:
        recs: list[str] = []
        if qa.is_ambiguous:
            recs.append(
                "Specify an explicit file path or qualified symbol name to narrow the analysis."
            )
        if built_ctx.missing_sources:
            recs.append(
                f"Attach {', '.join(built_ctx.missing_sources)} reports for deeper static verification."
            )
        if qa.intent in ("change_impact", "risk_analysis", "test_recommendation"):
            recs.append(
                "Review direct callers and run relevant unit tests locally before merging changes."
            )
        return recs

    @staticmethod
    def _format_retrieval_only_answer(
        qa: QueryAnalysis,
        built_ctx: BuiltContext,
    ) -> str:
        lines = [
            "### Retrieval-Only Evidence Summary",
            "The language model is currently unavailable or disabled, so here are the most relevant sections found in the repository:",
            "",
        ]
        for item in built_ctx.evidence_items:
            facts = f" — {' '.join(item.summary_facts)}" if item.summary_facts else ""
            lines.append(
                f"- **[{item.evidence_id}]** `{item.qualified_name}` (`{item.file_path}:L{item.start_line}-L{item.end_line}`){facts}"
            )
        return "\n".join(lines)

    def _provider_meta(
        self,
        *,
        retrieval_only: bool,
        finish_reason: str | None = None,
        prompt_tokens: int | None = None,
        completion_tokens: int | None = None,
        error: str | None = None,
    ) -> dict[str, object]:
        return {
            "provider": "retrieval_only" if retrieval_only else self.llm_config.provider,
            "model_name": "none" if retrieval_only else self.llm_config.model_name,
            "finish_reason": finish_reason,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "error": error,
        }
