export interface UserPublic {
  user_id: string;
  name: string;
  email: string;
  created_at: string;
  updated_at: string;
}

export interface AuthSessionResponse {
  user: UserPublic;
  csrf_token: string;
  preferences: Record<string, unknown>;
}

export interface StorageSummaryResponse {
  total_projects: number;
  total_analyzed_files: number;
  repository_storage_bytes: number;
  artifact_storage_bytes: number;
  total_storage_bytes: number;
}

export interface RepositoryStatsSummary {
  total_python_files: number;
  total_source_bytes: number;
  functions_count: number;
  classes_count: number;
  methods_count: number;
  graph_nodes: number;
  graph_edges: number;
  circular_dependencies_count: number;
  quality_score: number | null;
  hotspots_count: number;
  indexed_chunks_count: number;
  coverage_status: string;
  search_mode?: string;
  search_status_message?: string | null;
}

export interface RepositoryRecord {
  repo_id: string;
  owner_id?: string;
  name: string;
  owner: string;
  source_type: 'github' | 'archive' | 'sample';
  url: string;
  storage_reference?: string;
  status: 'registered' | 'analyzing' | 'ready' | 'failed' | 'deleting';
  artifacts_available?: boolean;
  source_available?: boolean;
  recovery_action?: 'none' | 'reanalyze_github' | 'reupload_zip';
  snapshot_hash: string;
  commit_sha: string | null;
  branch: string | null;
  created_at: string;
  updated_at: string;
  last_analyzed_at: string | null;
  last_job_id: string | null;
  error_message: string | null;
  warnings: string[];
  stats: RepositoryStatsSummary;
}

export interface JobStageProgress {
  stage:
    | 'queued'
    | 'cloning'
    | 'scanning'
    | 'parsing'
    | 'graph_construction'
    | 'quality_analysis'
    | 'indexing'
    | 'ready'
    | 'failed';
  progress_percent: number;
  message: string;
}

export interface JobRecord {
  job_id: string;
  repo_id: string;
  status: 'queued' | 'running' | 'completed' | 'failed';
  current_stage: string;
  progress_percent: number;
  stage_history: JobStageProgress[];
  created_at: string;
  started_at: string | null;
  updated_at?: string | null;
  heartbeat_at?: string | null;
  finished_at: string | null;
  error: string | null;
  warnings: string[];
}

export interface OverviewResponse {
  repository: RepositoryRecord;
  complexity_distribution: Array<{ category: string; key: string; count: number }>;
  component_breakdown: Array<{ type: string; count: number }>;
  top_hotspots: Array<{
    node_id: string;
    name: string;
    qualified_name: string;
    node_type: string;
    file_path: string | null;
    hotspot_score: number;
    indicators: string[];
    explanation: string;
    recommendation: string;
  }>;
  recent_jobs: JobRecord[];
  warnings: string[];
}

export interface FileItem {
  file_path: string;
  file_name: string;
  line_count: number;
  size_bytes: number;
  sha256: string;
  functions_count: number;
  classes_count: number;
  imports_count: number;
  parse_status: string;
}

export interface FileDetailResponse {
  repo_id: string;
  file_path: string;
  module_name: string;
  line_count: number;
  size_bytes: number;
  sha256: string;
  source_code: string;
  functions: Array<{
    name: string;
    qualified_name: string;
    start_line: number;
    end_line: number;
    parameters: Array<{ name: string; type_annotation: string | null; default_value: string | null }>;
    return_type: string | null;
    decorators: string[];
    docstring: string | null;
    is_async: boolean;
    method_kind: string | null;
  }>;
  classes: Array<{
    name: string;
    qualified_name: string;
    start_line: number;
    end_line: number;
    parent_classes: string[];
    decorators: string[];
    methods: string[];
    class_attributes: string[];
    docstring: string | null;
  }>;
  imports: Array<{
    module: string | null;
    symbol: string | null;
    alias: string | null;
    import_type: string;
    relative_level: number;
    line_number: number;
  }>;
  variables: Array<{
    name: string;
    scope: string;
    line_number: number;
    type_annotation: string | null;
    category: string;
  }>;
  function_calls: Array<{
    caller_qualified_name: string;
    callee_name: string;
    line_number: number;
    call_type: string;
  }>;
  incoming_dependencies: Array<Record<string, unknown>>;
  outgoing_dependencies: Array<Record<string, unknown>>;
}

export interface SymbolItem {
  node_id: string;
  name: string;
  qualified_name: string;
  type: string;
  file_path: string;
  start_line: number | null;
  end_line: number | null;
  parent_scope: string | null;
}

export interface GraphNodeDTO {
  id: string;
  name: string;
  qualified_name?: string;
  type: string;
  file_path?: string | null;
  start_line?: number | null;
  end_line?: number | null;
  is_internal?: boolean;
  in_cycle?: boolean;
  degree?: number;
  impact_depth?: number;
  impact_role?: 'target' | 'direct' | 'indirect';
}

export interface GraphEdgeDTO {
  id: string;
  source: string;
  target: string;
  relationship: string;
  relationships?: string[];
  edge_count?: number;
  resolution_status?: string;
  in_cycle?: boolean;
}

export interface GraphViewResponse {
  repo_id: string;
  view_mode: 'file' | 'symbol';
  total_graph_nodes: number;
  total_graph_edges: number;
  returned_nodes: number;
  returned_edges: number;
  truncated: boolean;
  nodes: GraphNodeDTO[];
  edges: GraphEdgeDTO[];
  cycle_node_ids: string[];
  summary: Record<string, unknown>;
}

export interface ImpactResponse {
  status: string;
  changed_targets: Array<{
    query: string;
    node_id: string;
    name: string;
    qualified_name: string;
    node_type: string;
    file_path: string | null;
    start_line: number | null;
  }>;
  impacted_components: Array<{
    node_id: string;
    name: string;
    qualified_name: string;
    node_type: string;
    file_path: string | null;
    start_line: number | null;
    depth: number;
    impact_type: 'direct' | 'indirect';
    confidence_category: string;
    paths: Array<{
      nodes: string[];
      node_ids: string[];
      relationships: string[];
      confidence_category: string;
    }>;
  }>;
  summary: {
    changed_targets_count: number;
    expanded_seeds_count?: number;
    total_impacted_components: number;
    direct_impacts: number;
    indirect_impacts: number;
    affected_files: number;
    affected_file_paths?: string[];
    affected_functions?: number;
    affected_classes?: number;
    affected_methods?: number;
    maximum_depth: number;
    eligible_internal_components?: number;
    blast_radius_denominator?: number;
    blast_radius_percentage?: number;
    affected_component_percentage?: number;
    risk_level?: string;
  };
  risk_assessment: {
    level: string;
    score: number;
    reasons: string[];
    factors?: Record<string, unknown>;
    disclaimer?: string;
  };
  relevant_tests: Array<{
    test_file: string;
    test_function: string | null;
    evidence_category: string;
    reason: string;
  }>;
  limitations: Array<Record<string, unknown> | string>;
  subgraph: {
    nodes: GraphNodeDTO[];
    edges: GraphEdgeDTO[];
  };
}

export interface QualityReportResponse {
  status: string;
  coverage: Record<string, string>;
  summary: {
    analyzed_files: number;
    analyzed_functions: number;
    analyzed_classes: number;
    average_complexity: number | null;
    maximum_complexity: number | null;
    high_complexity_functions: number;
    circular_dependency_groups: number;
    highly_coupled_modules: number;
    dependency_density: number;
    potentially_unused_imports: number;
    potentially_unreferenced_components: number;
    architecture_hotspots: number;
    total_findings: number;
    findings_by_severity: Record<string, number>;
    quality_score: number | null;
    quality_score_status: string;
  };
  circular_dependencies: Array<{
    cycle_id: string;
    cycle_type: string;
    components: string[];
    cycle_path: string[];
    severity: string;
    recommendation: string;
  }>;
  coupling_metrics: Array<{
    file_path: string;
    fan_in: number;
    fan_out: number;
    external_dependencies: number;
    is_highly_coupled: boolean;
  }>;
  architecture_hotspots: Array<{
    node_id: string;
    qualified_name: string;
    node_type: string;
    file_path: string | null;
    hotspot_score: number;
    indicators: string[];
    explanation: string;
    recommendation: string;
  }>;
  complexity_metrics: Array<{
    name: string;
    qualified_name: string;
    file_path: string;
    start_line: number;
    end_line: number;
    cyclomatic_complexity: number;
    complexity_category: string;
    max_nesting_depth: number;
    parameter_count: number;
    line_span: number;
  }>;
  complexity_total: number;
  findings: Array<{
    finding_id: string;
    rule_id: string;
    category: string;
    severity: string;
    confidence: string;
    qualified_name: string;
    file_path: string | null;
    start_line: number | null;
    end_line: number | null;
    metric_value: number | string;
    threshold: number | string;
    message: string;
    recommendation: string;
  }>;
  findings_total: number;
  warnings: string[];
  limitations: string[];
}

export interface SearchResponse {
  status: string;
  query: string;
  search_mode: string;
  index_backend: string;
  latency_ms: number;
  total_candidates_considered: number;
  results: Array<{
    rank: number;
    chunk_id: string;
    qualified_name: string;
    file_path: string;
    symbol_type: string;
    start_line: number;
    end_line: number;
    semantic_similarity: number | null;
    lexical_score: number | null;
    retrieval_score: number;
    source_excerpt: string;
    docstring: string | null;
    explanation: string;
  }>;
  warnings: string[];
  limitations: string[];
}

export interface EvidenceCitation {
  evidence_id: string;
  file_path: string;
  qualified_name: string;
  start_line: number;
  end_line: number;
  claim_snippet: string;
}

export interface EvidenceItem {
  evidence_id: string;
  source_module: string;
  evidence_type: string;
  file_path: string;
  qualified_name: string;
  symbol_type: string;
  start_line: number;
  end_line: number;
  excerpt: string;
  summary_facts: string[];
}

export interface RAGResponse {
  status: string;
  question: string;
  detected_intent: string;
  answer: string;
  citations: EvidenceCitation[];
  relevant_files: string[];
  relevant_symbols: string[];
  verified_findings: string[];
  recommendations: string[];
  evidence_sufficiency: string;
  available_sources: string[];
  missing_sources: string[];
  evidence_items: EvidenceItem[];
  citation_validation: {
    is_valid: boolean;
    status: string;
    notes: string[];
  } | null;
  provider_metadata: {
    provider: string;
    model_name: string;
    error?: string | null;
  };
  retrieval_latency_ms: number;
  generation_latency_ms: number;
  warnings: string[];
  limitations: string[];
}

export interface ProviderStatus {
  default_provider: string;
  default_model: string;
  ollama_base_url: string;
  ollama_reachable: boolean;
  ollama_models: string[];
  allow_remote_llm: boolean;
  openai_base_url: string;
  openai_key_configured: boolean;
  embedding_model: string;
  embedding_device: string;
  retrieval_mode?: string;
  api_auth_enabled: boolean;
}
