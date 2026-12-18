"""Core package for CodeDNA."""

from core.architecture_analyzer import ArchitectureAnalyzer
from core.code_chunker import ASTCodeChunker, normalize_identifier
from core.complexity_analyzer import ComplexityAnalyzer
from core.context_builder import ContextBuilder, SnapshotMismatchError
from core.embedding_engine import (
    EmbeddingEngine,
    EmbeddingError,
    EmbeddingModelError,
    EmbeddingValidationError,
)
from core.graph_builder import (
    DependencyGraph,
    DependencyGraphBuilder,
    load_analysis_from_json_file,
    load_analysis_payload,
    load_graph_from_json_file,
    load_graph_payload,
)
from core.impact_analyzer import (
    AmbiguousTargetError,
    ImpactAnalysisError,
    ImpactAnalyzer,
    ImpactConfig,
    TargetNotFoundError,
)
from core.llm_provider import (
    LLMConfigurationError,
    LLMConnectionError,
    LLMProviderError,
    LLMTimeoutError,
    MockLLMProvider,
    OllamaLLMProvider,
    OpenAICompatibleLLMProvider,
    create_llm_provider,
)
from core.models import ChunkingConfig, EmbeddingConfig, LLMConfig, QualityConfig
from core.parser import CodeParser, parse_file, parse_source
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
    build_rag_engine_from_saved_index,
    build_remote_dependency_graph,
    evaluate_rag_on_index,
    evaluate_saved_index,
    index_local_repository,
    index_remote_repository,
    load_quality_report_from_json_file,
    scan_remote_repository,
    search_saved_index,
)
from core.prompt_builder import PromptBuilder
from core.quality_analyzer import QualityAnalyzer
from core.query_analyzer import QueryAnalyzer
from core.rag_engine import RAGConfig, RAGEngine
from core.rag_evaluator import evaluate_rag_dataset
from core.repository import RepositoryManager, validate_github_url
from core.response_validator import ResponseValidator
from core.risk_analyzer import RiskAnalyzer, RiskThresholds
from core.scanner import RepositoryScanner
from core.semantic_search import (
    BM25CodeIndex,
    SearchConfig,
    SemanticSearchEngine,
    evaluate_search_dataset,
)
from core.symbol_resolver import SymbolResolver, SymbolTable
from core.vector_store import (
    IndexCorruptedError,
    IndexIncompatibleError,
    IndexLimitError,
    IndexNotFoundError,
    VectorStore,
    VectorStoreError,
    delete_saved_index,
    list_saved_indexes,
)

__all__ = [
    "ASTCodeChunker",
    "AmbiguousTargetError",
    "ArchitectureAnalyzer",
    "BM25CodeIndex",
    "ChunkingConfig",
    "CodeParser",
    "ComplexityAnalyzer",
    "ContextBuilder",
    "DependencyGraph",
    "DependencyGraphBuilder",
    "EmbeddingConfig",
    "EmbeddingEngine",
    "EmbeddingError",
    "EmbeddingModelError",
    "EmbeddingValidationError",
    "ImpactAnalysisError",
    "ImpactAnalyzer",
    "ImpactConfig",
    "IndexCorruptedError",
    "IndexIncompatibleError",
    "IndexLimitError",
    "IndexNotFoundError",
    "LLMConfig",
    "LLMConfigurationError",
    "LLMConnectionError",
    "LLMProviderError",
    "LLMTimeoutError",
    "MockLLMProvider",
    "OllamaLLMProvider",
    "OpenAICompatibleLLMProvider",
    "PromptBuilder",
    "QualityAnalyzer",
    "QualityConfig",
    "QueryAnalyzer",
    "RAGConfig",
    "RAGEngine",
    "RepositoryManager",
    "RepositoryScanner",
    "ResponseValidator",
    "RiskAnalyzer",
    "RiskThresholds",
    "SearchConfig",
    "SemanticSearchEngine",
    "SnapshotMismatchError",
    "SymbolResolver",
    "SymbolTable",
    "TargetNotFoundError",
    "VectorStore",
    "VectorStoreError",
    "analyze_change_impact_from_graph",
    "analyze_local_change_impact",
    "analyze_local_quality",
    "analyze_local_repository",
    "analyze_quality_from_graph",
    "analyze_remote_change_impact",
    "analyze_remote_quality",
    "analyze_remote_repository",
    "ask_repository_question",
    "build_dependency_graph_from_json",
    "build_local_dependency_graph",
    "build_rag_engine_from_saved_index",
    "build_remote_dependency_graph",
    "create_llm_provider",
    "delete_saved_index",
    "evaluate_rag_dataset",
    "evaluate_rag_on_index",
    "evaluate_saved_index",
    "index_local_repository",
    "index_remote_repository",
    "list_saved_indexes",
    "load_analysis_from_json_file",
    "load_analysis_payload",
    "load_graph_from_json_file",
    "load_graph_payload",
    "load_quality_report_from_json_file",
    "normalize_identifier",
    "parse_file",
    "parse_source",
    "scan_remote_repository",
    "search_saved_index",
    "validate_github_url",
]
