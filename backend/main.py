"""CodeDNA CLI entry point."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from core.context_builder import SnapshotMismatchError
from core.embedding_engine import EmbeddingError
from core.graph_builder import GraphBuilderError
from core.impact_analyzer import (
    DEFAULT_MAX_IMPACT_DEPTH,
    DEFAULT_MAX_IMPACTED_NODES,
    DEFAULT_MAX_PATHS_PER_COMPONENT,
    ImpactAnalysisError,
    ImpactConfig,
)
from core.llm_provider import LLMProviderError
from core.models import ChunkingConfig, EmbeddingConfig, QualityConfig
from core.parser import CodeParser
from core.pipeline import (
    analyze_change_impact_from_graph,
    analyze_local_change_impact,
    analyze_local_quality,
    analyze_local_repository,
    analyze_quality_from_graph,
    analyze_remote_change_impact,
    analyze_remote_quality,
    analyze_remote_repository,
    ask_repository_question,
    build_dependency_graph_from_json,
    build_local_dependency_graph,
    build_remote_dependency_graph,
    evaluate_rag_on_index,
    evaluate_saved_index,
    index_local_repository,
    index_remote_repository,
    scan_remote_repository,
    search_saved_index,
)
from core.rag_engine import RAGConfig
from core.repository import RepositoryError
from core.vector_store import (
    DEFAULT_INDEX_ROOT,
    VectorStoreError,
    delete_saved_index,
    list_saved_indexes,
)


def list_workspace_items() -> None:
    """Preserve original CodeDNA directory listing behavior."""
    path = Path.cwd()
    for item in path.iterdir():
        print(item.name)


def _add_impact_options(cmd_parser: argparse.ArgumentParser) -> None:
    """Attach shared Module 4 impact configuration flags to a subparser."""
    cmd_parser.add_argument(
        "--target",
        action="append",
        required=True,
        dest="targets",
        help="Changed component (node ID, file path, or qualified name). Repeatable.",
    )
    cmd_parser.add_argument(
        "--max-depth",
        type=int,
        default=DEFAULT_MAX_IMPACT_DEPTH,
        help=f"Maximum reverse-BFS traversal depth (default: {DEFAULT_MAX_IMPACT_DEPTH}).",
    )
    cmd_parser.add_argument(
        "--max-impacted-nodes",
        type=int,
        default=DEFAULT_MAX_IMPACTED_NODES,
        help=f"Maximum impacted nodes before partial truncation (default: {DEFAULT_MAX_IMPACTED_NODES}).",
    )
    cmd_parser.add_argument(
        "--max-paths",
        type=int,
        default=DEFAULT_MAX_PATHS_PER_COMPONENT,
        help=f"Maximum shortest paths reported per component (default: {DEFAULT_MAX_PATHS_PER_COMPONENT}).",
    )
    cmd_parser.add_argument(
        "--include-heuristic",
        action="store_true",
        help="Include heuristic dependency edges during reverse-BFS traversal.",
    )
    cmd_parser.add_argument(
        "--no-expand",
        action="store_true",
        help="Do not expand file or class targets to their contained symbols at Depth 0.",
    )
    cmd_parser.add_argument(
        "--output",
        "-o",
        default=None,
        help="Optional output file path to save the impact analysis JSON.",
    )


def _add_quality_options(cmd_parser: argparse.ArgumentParser) -> None:
    """Attach shared Module 5 quality analysis flags to a subparser."""
    cmd_parser.add_argument(
        "--max-complexity",
        type=int,
        default=10,
        help="Cyclomatic complexity threshold for HIGH_COMPLEXITY findings (default: 10).",
    )
    cmd_parser.add_argument(
        "--severity",
        choices=("low", "medium", "high", "critical"),
        default=None,
        help="Optional severity filter for returned quality findings.",
    )
    cmd_parser.add_argument(
        "--include-heuristic",
        action="store_true",
        help="Include heuristic dependency edges in cycle and coupling analysis.",
    )
    cmd_parser.add_argument(
        "--output",
        "-o",
        default=None,
        help="Optional output file path to save the quality report JSON.",
    )


def _add_index_options(cmd_parser: argparse.ArgumentParser) -> None:
    """Attach shared Module 6 indexing flags to a subparser."""
    cmd_parser.add_argument(
        "--name",
        default=None,
        help="Logical name for the persisted search index (defaults to repository name).",
    )
    cmd_parser.add_argument(
        "--model",
        default="sentence-transformers/all-MiniLM-L6-v2",
        help="SentenceTransformer model identifier (default: sentence-transformers/all-MiniLM-L6-v2).",
    )
    cmd_parser.add_argument(
        "--index-root",
        default=str(DEFAULT_INDEX_ROOT),
        help=f"Root directory for persisted search indexes (default: {DEFAULT_INDEX_ROOT}).",
    )
    cmd_parser.add_argument(
        "--max-chunk-tokens",
        type=int,
        default=220,
        help="Approximate maximum tokens per AST chunk before splitting (default: 220).",
    )
    cmd_parser.add_argument(
        "--rebuild",
        action="store_true",
        help="Ignore cached chunk embeddings and rebuild all vectors from scratch.",
    )
    cmd_parser.add_argument(
        "--output",
        "-o",
        default=None,
        help="Optional output file path to save the index build summary JSON.",
    )


def build_cli() -> argparse.ArgumentParser:
    """Build CLI argument parser for CodeDNA utilities."""
    parser = argparse.ArgumentParser(
        prog="CodeDNA",
        description="CodeDNA static codebase analysis CLI.",
    )
    subparsers = parser.add_subparsers(dest="command")

    parse_cmd = subparsers.add_parser(
        "parse",
        help="Parse a single Python file using Module 2 AST parser and print JSON.",
    )
    parse_cmd.add_argument("file_path", help="Path to the Python file to parse.")
    parse_cmd.add_argument(
        "--root",
        default=".",
        help="Root directory used to enforce containment and relative paths (default: .).",
    )

    subparsers.add_parser(
        "demo",
        help="Run the Module 2 AST parser against tests/fixtures/sample_code.py.",
    )

    scan_cmd = subparsers.add_parser(
        "scan",
        help="Validate, clone, and scan a public GitHub repository (Module 1).",
    )
    scan_cmd.add_argument("url", help="Public HTTPS GitHub repository URL.")

    analyze_cmd = subparsers.add_parser(
        "analyze",
        help="Run full Module 1 + Module 2 analysis on a public GitHub repository.",
    )
    analyze_cmd.add_argument("url", help="Public HTTPS GitHub repository URL.")
    analyze_cmd.add_argument(
        "--output",
        "-o",
        default=None,
        help="Optional output file path to save the analysis JSON.",
    )

    analyze_local_cmd = subparsers.add_parser(
        "analyze-local",
        help="Run full Module 1 + Module 2 analysis on a local directory (offline).",
    )
    analyze_local_cmd.add_argument("path", help="Path to the local Python repository.")
    analyze_local_cmd.add_argument(
        "--output",
        "-o",
        default=None,
        help="Optional output file path to save the analysis JSON.",
    )

    graph_cmd = subparsers.add_parser(
        "graph",
        help="Build a Module 3 dependency graph from a public GitHub repository.",
    )
    graph_cmd.add_argument("url", help="Public HTTPS GitHub repository URL.")
    graph_cmd.add_argument(
        "--output",
        "-o",
        default=None,
        help="Optional output file path to save the dependency graph JSON.",
    )

    graph_local_cmd = subparsers.add_parser(
        "graph-local",
        help="Build a Module 3 dependency graph from a local Python directory (offline).",
    )
    graph_local_cmd.add_argument("path", help="Path to the local Python repository.")
    graph_local_cmd.add_argument(
        "--output",
        "-o",
        default=None,
        help="Optional output file path to save the dependency graph JSON.",
    )

    graph_json_cmd = subparsers.add_parser(
        "graph-from-json",
        help="Build a Module 3 dependency graph from an existing analysis JSON file.",
    )
    graph_json_cmd.add_argument("json_path", help="Path to existing analysis JSON.")
    graph_json_cmd.add_argument(
        "--output",
        "-o",
        default=None,
        help="Optional output file path to save the dependency graph JSON.",
    )

    impact_cmd = subparsers.add_parser(
        "impact",
        help="Run Module 4 change impact analysis on a public GitHub repository.",
    )
    impact_cmd.add_argument("url", help="Public HTTPS GitHub repository URL.")
    _add_impact_options(impact_cmd)

    impact_local_cmd = subparsers.add_parser(
        "impact-local",
        help="Run Module 4 change impact analysis on a local Python repository (offline).",
    )
    impact_local_cmd.add_argument("path", help="Path to the local Python repository.")
    _add_impact_options(impact_local_cmd)

    impact_graph_cmd = subparsers.add_parser(
        "impact-from-graph",
        help="Run Module 4 change impact analysis using an existing Module 3 graph JSON.",
    )
    impact_graph_cmd.add_argument("graph_path", help="Path to existing dependency graph JSON.")
    _add_impact_options(impact_graph_cmd)

    quality_cmd = subparsers.add_parser(
        "quality",
        help="Run Module 5 architecture and code quality analysis on a public GitHub repository.",
    )
    quality_cmd.add_argument("url", help="Public HTTPS GitHub repository URL.")
    _add_quality_options(quality_cmd)

    quality_local_cmd = subparsers.add_parser(
        "quality-local",
        help="Run Module 5 architecture and code quality analysis on a local repository (offline).",
    )
    quality_local_cmd.add_argument("path", help="Path to the local Python repository.")
    _add_quality_options(quality_local_cmd)

    quality_graph_cmd = subparsers.add_parser(
        "quality-from-graph",
        help="Run Module 5 graph-only architecture analysis on an existing Module 3 graph JSON.",
    )
    quality_graph_cmd.add_argument("graph_path", help="Path to existing dependency graph JSON.")
    _add_quality_options(quality_graph_cmd)

    index_cmd = subparsers.add_parser(
        "index",
        help="Clone, AST-chunk, embed, and persist a Module 6 search index for a GitHub repo.",
    )
    index_cmd.add_argument("url", help="Public HTTPS GitHub repository URL.")
    _add_index_options(index_cmd)

    index_local_cmd = subparsers.add_parser(
        "index-local",
        help="Scan, AST-chunk, embed, and persist a Module 6 search index for a local directory.",
    )
    index_local_cmd.add_argument("path", help="Path to the local Python repository.")
    _add_index_options(index_local_cmd)

    search_cmd = subparsers.add_parser(
        "search",
        help="Query a persisted Module 6 search index using semantic, lexical, or hybrid mode.",
    )
    search_cmd.add_argument("index_name", help="Name of the saved search index.")
    search_cmd.add_argument(
        "--query",
        "-q",
        required=True,
        help="Natural language query or identifier string.",
    )
    search_cmd.add_argument(
        "--top-k",
        type=int,
        default=5,
        help="Maximum number of ranked chunks to return (default: 5).",
    )
    search_cmd.add_argument(
        "--mode",
        choices=("semantic", "lexical", "hybrid"),
        default="hybrid",
        help="Retrieval mode (default: hybrid).",
    )
    search_cmd.add_argument(
        "--min-similarity",
        type=float,
        default=None,
        help="Optional minimum cosine similarity filter for semantic matches.",
    )
    search_cmd.add_argument(
        "--symbol-type",
        default=None,
        help="Filter by symbol type (function, async_function, method, nested_function, class, module).",
    )
    search_cmd.add_argument(
        "--file-prefix",
        default=None,
        help="Filter results to file paths starting with this repository-relative prefix.",
    )
    search_cmd.add_argument(
        "--qualified-prefix",
        default=None,
        help="Filter results by qualified symbol name prefix.",
    )
    search_cmd.add_argument(
        "--exclude-tests",
        action="store_true",
        help="Exclude test files from search results.",
    )
    search_cmd.add_argument(
        "--no-dedupe",
        action="store_true",
        help="Do not collapse multiple split subchunks from the same symbol.",
    )
    search_cmd.add_argument(
        "--model",
        default=None,
        help="Optional embedding model override (must match index manifest).",
    )
    search_cmd.add_argument(
        "--index-root",
        default=str(DEFAULT_INDEX_ROOT),
        help=f"Root directory for persisted search indexes (default: {DEFAULT_INDEX_ROOT}).",
    )
    search_cmd.add_argument(
        "--output",
        "-o",
        default=None,
        help="Optional output file path to save the search response JSON.",
    )

    eval_cmd = subparsers.add_parser(
        "evaluate-search",
        help="Evaluate semantic, lexical, and hybrid retrieval against a labeled JSON dataset.",
    )
    eval_cmd.add_argument("index_name", help="Name of the saved search index.")
    eval_cmd.add_argument(
        "--dataset",
        required=True,
        help="Path to JSON benchmark dataset with query and expected symbols/files.",
    )
    eval_cmd.add_argument(
        "--top-k",
        type=int,
        default=5,
        help="Evaluation cutoff K for Recall@K / Precision@K / nDCG@K (default: 5).",
    )
    eval_cmd.add_argument(
        "--model",
        default=None,
        help="Optional embedding model override (must match index manifest).",
    )
    eval_cmd.add_argument(
        "--index-root",
        default=str(DEFAULT_INDEX_ROOT),
        help=f"Root directory for persisted search indexes (default: {DEFAULT_INDEX_ROOT}).",
    )
    eval_cmd.add_argument(
        "--output",
        "-o",
        default=None,
        help="Optional output file path to save the evaluation report JSON.",
    )

    indexes_cmd = subparsers.add_parser(
        "indexes",
        help="List or delete persisted Module 6 search indexes.",
    )
    indexes_cmd.add_argument(
        "action",
        choices=("list", "delete"),
        help="Index management action.",
    )
    indexes_cmd.add_argument(
        "index_name",
        nargs="?",
        default=None,
        help="Index name (required for 'delete').",
    )
    indexes_cmd.add_argument(
        "--index-root",
        default=str(DEFAULT_INDEX_ROOT),
        help=f"Root directory for persisted search indexes (default: {DEFAULT_INDEX_ROOT}).",
    )

    def _add_rag_shared_options(cmd_parser: argparse.ArgumentParser) -> None:
        cmd_parser.add_argument(
            "--provider",
            choices=("mock", "ollama", "openai_compatible", "retrieval_only"),
            default=None,
            help="LLM provider backend (defaults to mock offline unless configured).",
        )
        cmd_parser.add_argument(
            "--model",
            default=None,
            help="LLM model identifier override.",
        )
        cmd_parser.add_argument(
            "--base-url",
            default=None,
            help="Optional LLM endpoint URL override.",
        )
        cmd_parser.add_argument(
            "--allow-remote",
            action="store_true",
            default=None,
            help="Explicitly opt in before transmitting evidence to a remote OpenAI-compatible API.",
        )
        cmd_parser.add_argument(
            "--retrieval-only",
            action="store_true",
            help="Skip LLM generation and return traceable multi-source evidence only.",
        )
        cmd_parser.add_argument(
            "--graph",
            default=None,
            help="Optional Module 3 dependency graph JSON path.",
        )
        cmd_parser.add_argument(
            "--analysis",
            default=None,
            help="Optional Module 2 AST analysis JSON path.",
        )
        cmd_parser.add_argument(
            "--quality",
            default=None,
            help="Optional Module 5 quality report JSON path.",
        )
        cmd_parser.add_argument(
            "--strict-snapshot",
            action="store_true",
            help="Reject mismatched snapshot IDs across search index and JSON reports.",
        )
        cmd_parser.add_argument(
            "--top-k",
            type=int,
            default=5,
            help="Maximum semantic/hybrid search results to include (default: 5).",
        )
        cmd_parser.add_argument(
            "--mode",
            choices=("hybrid", "semantic", "lexical"),
            default="hybrid",
            help="Retrieval search mode (default: hybrid).",
        )
        cmd_parser.add_argument(
            "--index-root",
            default=str(DEFAULT_INDEX_ROOT),
            help=f"Root directory for persisted search indexes (default: {DEFAULT_INDEX_ROOT}).",
        )
        cmd_parser.add_argument(
            "--output",
            "-o",
            default=None,
            help="Optional output file path to save the JSON report.",
        )

    ask_cmd = subparsers.add_parser(
        "ask",
        help="Ask an evidence-grounded Module 7 RAG question against a saved search index.",
    )
    ask_cmd.add_argument("index_name", help="Name of the saved search index.")
    ask_cmd.add_argument(
        "--query",
        "-q",
        required=True,
        help="Developer question about the indexed repository.",
    )
    _add_rag_shared_options(ask_cmd)

    eval_rag_cmd = subparsers.add_parser(
        "evaluate-rag",
        help="Evaluate Module 7 retrieval, provenance citation, and sufficiency on a JSON dataset.",
    )
    eval_rag_cmd.add_argument("index_name", help="Name of the saved search index.")
    eval_rag_cmd.add_argument(
        "--dataset",
        required=True,
        help="Path to labeled RAG evaluation dataset JSON.",
    )
    _add_rag_shared_options(eval_rag_cmd)

    return parser


def _emit_json_output(
    payload_json: str,
    output_path: str | None,
    *,
    label: str = "Analysis",
) -> None:
    if output_path:
        destination = Path(output_path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(payload_json + "\n", encoding="utf-8")
        print(f"{label} saved to {destination}")
    else:
        print(payload_json)


def _impact_config_from_args(args: argparse.Namespace) -> ImpactConfig:
    return ImpactConfig(
        max_depth=args.max_depth,
        max_impacted_nodes=args.max_impacted_nodes,
        max_paths_per_component=args.max_paths,
        include_heuristic=bool(args.include_heuristic),
        expand_container_targets=not bool(args.no_expand),
    )


def _quality_config_from_args(args: argparse.Namespace) -> QualityConfig:
    max_comp = max(1, int(args.max_complexity))
    return QualityConfig(
        low_complexity_max=min(5, max_comp),
        moderate_complexity_max=max_comp,
        high_complexity_max=max(20, max_comp * 2),
        include_heuristic_edges=bool(args.include_heuristic),
        severity_filter=args.severity,
    )


def main(argv: list[str] | None = None) -> int:
    """Run CodeDNA CLI or default directory listing when no args are given."""
    args_list = sys.argv[1:] if argv is None else argv
    if not args_list:
        list_workspace_items()
        return 0

    cli = build_cli()
    args = cli.parse_args(args_list)

    if args.command == "demo":
        sample_path = (
            Path(__file__).resolve().parent / "tests" / "fixtures" / "sample_code.py"
        )
        result = CodeParser().parse_file(
            sample_path, root_dir=Path(__file__).resolve().parent
        )
        print(result.to_json(indent=2))
        return 0 if result.status == "success" else 1

    if args.command == "parse":
        result = CodeParser().parse_file(args.file_path, root_dir=args.root)
        print(result.to_json(indent=2))
        return 0 if result.status == "success" else 1

    try:
        if args.command == "scan":
            repo_info, scan_result = scan_remote_repository(args.url)
            payload = {
                "repository": repo_info.to_dict(),
                "scan_summary": scan_result.to_summary_dict(),
            }
            print(json.dumps(payload, indent=2))
            return 0

        if args.command == "analyze":
            analysis = analyze_remote_repository(args.url)
            _emit_json_output(analysis.to_json(indent=2), args.output, label="Analysis")
            return 0

        if args.command == "analyze-local":
            analysis = analyze_local_repository(args.path)
            _emit_json_output(analysis.to_json(indent=2), args.output, label="Analysis")
            return 0

        if args.command == "graph":
            graph = build_remote_dependency_graph(args.url)
            _emit_json_output(
                graph.to_json(indent=2), args.output, label="Dependency graph"
            )
            return 0

        if args.command == "graph-local":
            graph = build_local_dependency_graph(args.path)
            _emit_json_output(
                graph.to_json(indent=2), args.output, label="Dependency graph"
            )
            return 0

        if args.command == "graph-from-json":
            graph = build_dependency_graph_from_json(args.json_path)
            _emit_json_output(
                graph.to_json(indent=2), args.output, label="Dependency graph"
            )
            return 0

        if args.command == "impact":
            report = analyze_remote_change_impact(
                args.url,
                args.targets,
                impact_config=_impact_config_from_args(args),
            )
            _emit_json_output(
                report.to_json(indent=2), args.output, label="Impact report"
            )
            return 0

        if args.command == "impact-local":
            report = analyze_local_change_impact(
                args.path,
                args.targets,
                impact_config=_impact_config_from_args(args),
            )
            _emit_json_output(
                report.to_json(indent=2), args.output, label="Impact report"
            )
            return 0

        if args.command == "impact-from-graph":
            report = analyze_change_impact_from_graph(
                args.graph_path,
                args.targets,
                impact_config=_impact_config_from_args(args),
            )
            _emit_json_output(
                report.to_json(indent=2), args.output, label="Impact report"
            )
            return 0

        if args.command == "quality":
            qreport = analyze_remote_quality(
                args.url,
                quality_config=_quality_config_from_args(args),
            )
            _emit_json_output(
                qreport.to_json(indent=2), args.output, label="Quality report"
            )
            return 0

        if args.command == "quality-local":
            qreport = analyze_local_quality(
                args.path,
                quality_config=_quality_config_from_args(args),
            )
            _emit_json_output(
                qreport.to_json(indent=2), args.output, label="Quality report"
            )
            return 0

        if args.command == "quality-from-graph":
            qreport = analyze_quality_from_graph(
                args.graph_path,
                quality_config=_quality_config_from_args(args),
            )
            _emit_json_output(
                qreport.to_json(indent=2), args.output, label="Quality report"
            )
            return 0

        if args.command == "index":
            build_res = index_remote_repository(
                args.url,
                index_name=args.name,
                index_root=args.index_root,
                embedding_config=EmbeddingConfig(model_name=args.model),
                chunking_config=ChunkingConfig(max_chunk_tokens=args.max_chunk_tokens),
                use_cache=not bool(args.rebuild),
            )
            _emit_json_output(
                json.dumps(build_res.to_dict(), indent=2),
                args.output,
                label="Search index build",
            )
            return 0

        if args.command == "index-local":
            build_res = index_local_repository(
                args.path,
                index_name=args.name,
                index_root=args.index_root,
                embedding_config=EmbeddingConfig(model_name=args.model),
                chunking_config=ChunkingConfig(max_chunk_tokens=args.max_chunk_tokens),
                use_cache=not bool(args.rebuild),
            )
            _emit_json_output(
                json.dumps(build_res.to_dict(), indent=2),
                args.output,
                label="Search index build",
            )
            return 0

        if args.command == "search":
            e_cfg = EmbeddingConfig(model_name=args.model) if args.model else None
            s_resp = search_saved_index(
                args.index_name,
                args.query,
                index_root=args.index_root,
                top_k=args.top_k,
                mode=args.mode,
                min_similarity=args.min_similarity,
                file_path_prefix=args.file_prefix,
                symbol_type=args.symbol_type,
                qualified_name_prefix=args.qualified_prefix,
                exclude_tests=bool(args.exclude_tests),
                embedding_config=e_cfg,
            )
            if args.no_dedupe:
                # Re-run with SearchQuery if --no-dedupe explicitly requested
                from core.models import SearchQuery

                sq = SearchQuery(
                    query=args.query,
                    top_k=args.top_k,
                    mode=args.mode,
                    min_similarity=args.min_similarity,
                    file_path_prefix=args.file_prefix,
                    symbol_type=args.symbol_type,
                    qualified_name_prefix=args.qualified_prefix,
                    exclude_tests=bool(args.exclude_tests),
                    deduplicate_components=False,
                )
                s_resp = search_saved_index(
                    args.index_name,
                    sq,
                    index_root=args.index_root,
                    embedding_config=e_cfg,
                )
            _emit_json_output(
                s_resp.to_json(indent=2),
                args.output,
                label="Search response",
            )
            return 0

        if args.command == "evaluate-search":
            dataset_path = Path(args.dataset)
            if not dataset_path.is_file():
                raise ValueError(f"Evaluation dataset file not found: {dataset_path}")
            dataset = json.loads(dataset_path.read_text(encoding="utf-8"))
            if not isinstance(dataset, list):
                raise ValueError("Evaluation dataset JSON must be a list of query objects.")
            e_cfg = EmbeddingConfig(model_name=args.model) if args.model else None
            ev_res = evaluate_saved_index(
                args.index_name,
                dataset,
                index_root=args.index_root,
                eval_top_k=args.top_k,
                embedding_config=e_cfg,
            )
            _emit_json_output(
                ev_res.to_json(indent=2),
                args.output,
                label="Search evaluation",
            )
            return 0

        if args.command == "indexes":
            if args.action == "list":
                manifests = list_saved_indexes(index_root=args.index_root)
                print(json.dumps(manifests, indent=2))
                return 0
            if args.action == "delete":
                if not args.index_name:
                    raise ValueError("Index name is required for 'indexes delete'.")
                deleted = delete_saved_index(args.index_name, index_root=args.index_root)
                if not deleted:
                    raise VectorStoreError(
                        f"Saved index {args.index_name!r} does not exist under {args.index_root}."
                    )
                print(f"Deleted search index {args.index_name!r}.")
                return 0

        if args.command == "ask":
            rag_cfg = RAGConfig(
                top_k=args.top_k,
                search_mode=args.mode,
                strict_snapshot_check=bool(args.strict_snapshot),
            )
            rag_resp = ask_repository_question(
                args.index_name,
                args.query,
                index_root=args.index_root,
                graph_json_path=args.graph,
                analysis_json_path=args.analysis,
                quality_json_path=args.quality,
                provider=args.provider,
                model_name=args.model,
                base_url=args.base_url,
                allow_remote=args.allow_remote,
                retrieval_only=bool(args.retrieval_only),
                top_k=args.top_k,
                search_mode=args.mode,
                rag_config=rag_cfg,
            )
            _emit_json_output(
                rag_resp.to_json(indent=2),
                args.output,
                label="RAG response",
            )
            return 0 if rag_resp.status != "error" else 1

        if args.command == "evaluate-rag":
            dataset_path = Path(args.dataset)
            if not dataset_path.is_file():
                raise ValueError(f"RAG evaluation dataset file not found: {dataset_path}")
            dataset = json.loads(dataset_path.read_text(encoding="utf-8"))
            if not isinstance(dataset, list):
                raise ValueError("RAG evaluation dataset JSON must be a list of question objects.")
            rag_cfg = RAGConfig(
                top_k=args.top_k,
                search_mode=args.mode,
                strict_snapshot_check=bool(args.strict_snapshot),
            )
            rag_eval = evaluate_rag_on_index(
                args.index_name,
                dataset,
                index_root=args.index_root,
                graph_json_path=args.graph,
                analysis_json_path=args.analysis,
                quality_json_path=args.quality,
                provider=args.provider,
                model_name=args.model,
                base_url=args.base_url,
                allow_remote=args.allow_remote,
                retrieval_only=bool(args.retrieval_only),
                rag_config=rag_cfg,
            )
            _emit_json_output(
                rag_eval.to_json(indent=2),
                args.output,
                label="RAG evaluation",
            )
            return 0
    except (
        RepositoryError,
        GraphBuilderError,
        ImpactAnalysisError,
        EmbeddingError,
        VectorStoreError,
        LLMProviderError,
        SnapshotMismatchError,
        ValueError,
    ) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    cli.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
