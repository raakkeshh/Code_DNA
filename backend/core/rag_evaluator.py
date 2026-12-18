"""Deterministic RAG retrieval, citation, intent, and sufficiency evaluator (Module 7).

Separates objective symbol-level metrics, file-level metrics, raw retrieval vs.
final context rankings, intent accuracy, provenance citation validity/coverage,
out-of-scope rejection rate, sufficiency accuracy, latencies, and provider
failure counts from human-reviewed or LLM-judged prose quality.
"""

from __future__ import annotations

from typing import Any

from core.models import RAGEvaluationResult
from core.rag_engine import RAGEngine


def _dedupe_ranked(items: list[str]) -> list[str]:
    """Return unique non-empty strings preserving first-seen rank order."""
    out: list[str] = []
    seen: set[str] = set()
    for val in items:
        if val and val not in seen:
            seen.add(val)
            out.append(val)
    return out


def _compute_ir_metrics(
    pairs: list[tuple[list[str], set[str]]],
) -> dict[str, Any]:
    """Compute unclipped IR metrics on deduplicated predictions and ground-truth labels.

    Returns ``status='not_applicable'`` with ``None`` metrics when ``pairs`` is empty
    so unlabeled questions never distort retrieval denominators.
    """
    n = len(pairs)
    if n == 0:
        return {
            "evaluated_queries": 0,
            "status": "not_applicable",
            "recall_at_1": None,
            "recall_at_3": None,
            "recall_at_5": None,
            "precision_at_1": None,
            "precision_at_3": None,
            "precision_at_5": None,
            "hit_rate_at_1": None,
            "hit_rate_at_3": None,
            "hit_rate_at_5": None,
            "mrr": None,
        }

    r1 = r3 = r5 = 0.0
    p1 = p3 = p5 = 0.0
    h1 = h3 = h5 = 0.0
    mrr = 0.0

    for ranked_raw, truth_raw in pairs:
        truth = {t for t in truth_raw if t}
        ranked = _dedupe_ranked(ranked_raw)
        if not truth:
            continue

        top1 = ranked[:1]
        top3 = ranked[:3]
        top5 = ranked[:5]

        hits1 = sum(1 for item in top1 if item in truth)
        hits3 = sum(1 for item in top3 if item in truth)
        hits5 = sum(1 for item in top5 if item in truth)

        r1 += hits1 / len(truth)
        r3 += hits3 / len(truth)
        r5 += hits5 / len(truth)

        p1 += hits1 / 1.0
        p3 += hits3 / 3.0
        p5 += hits5 / 5.0

        h1 += 1.0 if hits1 > 0 else 0.0
        h3 += 1.0 if hits3 > 0 else 0.0
        h5 += 1.0 if hits5 > 0 else 0.0

        first_rank = next((idx for idx, item in enumerate(ranked, start=1) if item in truth), None)
        if first_rank is not None:
            mrr += 1.0 / first_rank

    return {
        "evaluated_queries": n,
        "status": "evaluated",
        "recall_at_1": round(r1 / n, 4),
        "recall_at_3": round(r3 / n, 4),
        "recall_at_5": round(r5 / n, 4),
        "precision_at_1": round(p1 / n, 4),
        "precision_at_3": round(p3 / n, 4),
        "precision_at_5": round(p5 / n, 4),
        "hit_rate_at_1": round(h1 / n, 4),
        "hit_rate_at_3": round(h3 / n, 4),
        "hit_rate_at_5": round(h5 / n, 4),
        "mrr": round(mrr / n, 4),
    }


def evaluate_rag_dataset(
    engine: RAGEngine,
    dataset: list[dict[str, Any]],
    *,
    index_name: str = "",
    retrieval_only: bool = False,
) -> RAGEvaluationResult:
    """Evaluate a labeled dataset of CodeDNA questions end-to-end."""
    if not isinstance(dataset, list) or not dataset:
        raise ValueError("Evaluation dataset must be a non-empty list of question items.")

    ctx_symbol_pairs: list[tuple[list[str], set[str]]] = []
    raw_symbol_pairs: list[tuple[list[str], set[str]]] = []
    ctx_file_pairs: list[tuple[list[str], set[str]]] = []
    raw_file_pairs: list[tuple[list[str], set[str]]] = []

    labeled_component_count = 0
    component_hit_count = 0

    intent_evaluated = 0
    intent_matched_count = 0

    oos_count = 0
    oos_rejected = 0

    suff_correct = 0

    valid_citation_responses = 0
    citation_eligible_responses = 0
    citation_coverage_sum = 0.0
    provider_failures = 0

    ret_latencies: list[float] = []
    gen_latencies: list[float] = []
    per_question: list[dict[str, Any]] = []

    for row in dataset:
        question = str(row.get("question", "")).strip()
        if not question:
            continue

        expected_intent = str(row.get("expected_intent", "")).strip()
        exp_symbols = {str(s) for s in (row.get("expected_symbols") or []) if str(s)}
        exp_files = {str(f).replace("\\", "/") for f in (row.get("expected_files") or []) if str(f)}
        is_oos = bool(row.get("out_of_scope", False))

        resp = engine.ask(question, retrieval_only=retrieval_only)
        ret_latencies.append(resp.retrieval_latency_ms)
        gen_latencies.append(resp.generation_latency_ms)

        has_provider_error = bool(resp.provider_metadata.get("error")) or resp.status == "error"
        if has_provider_error:
            provider_failures += 1

        if expected_intent:
            intent_evaluated += 1
            if resp.detected_intent == expected_intent:
                intent_matched_count += 1

        # Sufficiency accuracy check (provider failures never count as adequate evidence)
        if is_oos:
            oos_count += 1
            if resp.status == "insufficient_evidence" and not has_provider_error:
                oos_rejected += 1
                suff_correct += 1
        else:
            if resp.status != "insufficient_evidence" and not has_provider_error:
                suff_correct += 1

            ctx_syms = _dedupe_ranked([it.qualified_name for it in resp.evidence_items if it.qualified_name])
            ctx_files = _dedupe_ranked(
                [it.file_path.replace("\\", "/") for it in resp.evidence_items if it.file_path]
            )

            search_resp = getattr(engine, "last_search_response", None)
            raw_results = getattr(search_resp, "results", None) if search_resp is not None else None
            raw_syms = (
                _dedupe_ranked([r.qualified_name for r in raw_results if getattr(r, "qualified_name", "")])
                if raw_results is not None
                else []
            )
            raw_files = (
                _dedupe_ranked(
                    [r.file_path.replace("\\", "/") for r in raw_results if getattr(r, "file_path", "")]
                )
                if raw_results is not None
                else []
            )

            if exp_symbols:
                ctx_symbol_pairs.append((ctx_syms, exp_symbols))
                if raw_results is not None:
                    raw_symbol_pairs.append((raw_syms, exp_symbols))
            if exp_files:
                ctx_file_pairs.append((ctx_files, exp_files))
                if raw_results is not None:
                    raw_file_pairs.append((raw_files, exp_files))

            if exp_symbols or exp_files:
                labeled_component_count += 1
                sym_hit = bool(exp_symbols and (set(ctx_syms) & exp_symbols))
                file_only_hit = bool((not exp_symbols) and exp_files and (set(ctx_files) & exp_files))
                if sym_hit or file_only_hit:
                    component_hit_count += 1

        # Citation validation & coverage (excluding OOS, skipped, and provider-error responses)
        cv = resp.citation_validation
        if (
            not is_oos
            and not has_provider_error
            and cv is not None
            and cv.status != "not_applicable"
        ):
            citation_eligible_responses += 1
            if cv.is_valid:
                valid_citation_responses += 1
            if resp.evidence_items:
                valid_cited_ids = {c.evidence_id for c in cv.valid_citations}
                present_ids = {it.evidence_id for it in resp.evidence_items if it.evidence_id}
                if present_ids:
                    citation_coverage_sum += len(valid_cited_ids & present_ids) / len(present_ids)

        per_question.append(
            {
                "id": row.get("id", ""),
                "question": question,
                "expected_intent": expected_intent,
                "detected_intent": resp.detected_intent,
                "intent_matched": (resp.detected_intent == expected_intent) if expected_intent else None,
                "status": resp.status,
                "provider_error": resp.provider_metadata.get("error"),
                "evidence_sufficiency": resp.evidence_sufficiency,
                "out_of_scope": is_oos,
                "expected_symbols": sorted(exp_symbols),
                "expected_files": sorted(exp_files),
                "retrieved_symbols": resp.relevant_symbols[:6],
                "citation_count": len(resp.citations),
                "citation_valid": cv.is_valid if cv else None,
                "retrieval_latency_ms": resp.retrieval_latency_ms,
                "generation_latency_ms": resp.generation_latency_ms,
            }
        )

    evaluated_total = len(per_question)
    if evaluated_total == 0:
        raise ValueError("Evaluation dataset contained zero non-empty questions.")

    symbol_metrics = _compute_ir_metrics(ctx_symbol_pairs)
    retrieval_symbol_metrics = _compute_ir_metrics(raw_symbol_pairs)
    file_metrics = _compute_ir_metrics(ctx_file_pairs)
    retrieval_file_metrics = _compute_ir_metrics(raw_file_pairs)

    summary_recall5 = (
        symbol_metrics["recall_at_5"]
        if symbol_metrics["recall_at_5"] is not None
        else file_metrics["recall_at_5"]
    )
    summary_mrr = (
        symbol_metrics["mrr"]
        if symbol_metrics["mrr"] is not None
        else file_metrics["mrr"]
    )

    provider_name = "retrieval_only" if retrieval_only else engine.llm_config.provider
    model_name = "none" if retrieval_only else engine.llm_config.model_name

    notes = [
        "Symbol-level and file-level metrics are computed separately on deduplicated targets and results, excluding unlabeled questions from denominators.",
        "Raw retrieval metrics (retrieval_symbol_metrics / retrieval_file_metrics) measure Module 6 search output; context metrics (symbol_metrics / file_metrics) measure final Module 7 evidence ranking.",
        "citation_coverage_rate measures the fraction of presented EvidenceItem [E#] blocks cited validly per eligible response (excluding out-of-scope, skipped, and provider-error responses).",
        "Human-reviewed or LLM-judged semantic prose quality requires an independent live LLM or manual rubric.",
    ]
    if provider_name == "mock":
        notes.append(
            "Evaluation ran with MockLLMProvider: citation validity reflects prompt provenance plumbing, NOT real-world LLM reasoning accuracy."
        )

    return RAGEvaluationResult(
        schema_version="1.1.0",
        index_name=index_name,
        provider=provider_name,
        model_name=model_name,
        dataset_size=evaluated_total,
        retrieval_recall_at_5=summary_recall5,
        retrieval_mrr=summary_mrr,
        symbol_metrics=symbol_metrics,
        retrieval_symbol_metrics=retrieval_symbol_metrics,
        file_metrics=file_metrics,
        retrieval_file_metrics=retrieval_file_metrics,
        intent_accuracy=(
            round(intent_matched_count / intent_evaluated, 4)
            if intent_evaluated > 0
            else None
        ),
        intent_evaluated_queries=intent_evaluated,
        citation_validity_rate=(
            round(valid_citation_responses / citation_eligible_responses, 4)
            if citation_eligible_responses > 0
            else None
        ),
        citation_coverage_rate=(
            round(citation_coverage_sum / citation_eligible_responses, 4)
            if citation_eligible_responses > 0
            else None
        ),
        component_hit_rate=(
            round(component_hit_count / labeled_component_count, 4)
            if labeled_component_count > 0
            else None
        ),
        out_of_scope_rejection_rate=(
            round(oos_rejected / oos_count, 4)
            if oos_count > 0
            else None
        ),
        sufficiency_accuracy=round(suff_correct / evaluated_total, 4),
        avg_retrieval_latency_ms=(
            round(sum(ret_latencies) / len(ret_latencies), 2)
            if ret_latencies
            else None
        ),
        avg_generation_latency_ms=(
            round(sum(gen_latencies) / len(gen_latencies), 2)
            if gen_latencies
            else None
        ),
        provider_failure_count=provider_failures,
        per_question_results=per_question,
        notes=notes,
    )
