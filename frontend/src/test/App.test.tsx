import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AppRoutes } from '../App';
import { resolveApiBaseUrl } from '../api/client';
import { ErrorBoundary } from '../components/ErrorBoundary';
import { AuthProvider } from '../context/AuthContext';
import { WorkspaceProvider } from '../context/WorkspaceContext';

const MOCK_AUTH_SESSION = {
  user: {
    user_id: 'user-test-1',
    name: 'Test Engineer',
    email: 'engineer@example.com',
    created_at: '2026-12-17T00:00:00Z',
    updated_at: '2026-12-17T00:00:00Z',
  },
  csrf_token: 'csrf-test-token',
  preferences: {},
};

const MOCK_REPO = {
  repo_id: 'sample-search_project',
  name: 'search_project',
  owner: 'sample',
  source_type: 'sample',
  url: 'sample://search_project',
  status: 'ready',
  snapshot_hash: 'abcd1234ef567890',
  commit_sha: null,
  branch: null,
  created_at: '2026-12-17T00:00:00Z',
  updated_at: '2026-12-17T00:00:00Z',
  last_analyzed_at: '2026-12-17T00:00:00Z',
  last_job_id: 'job-1',
  error_message: null,
  warnings: [],
  stats: {
    total_python_files: 3,
    total_source_bytes: 1200,
    functions_count: 5,
    classes_count: 1,
    methods_count: 2,
    graph_nodes: 11,
    graph_edges: 14,
    circular_dependencies_count: 0,
    quality_score: 91.5,
    hotspots_count: 0,
    indexed_chunks_count: 8,
    coverage_status: 'computed',
  },
};

const MOCK_OVERVIEW = {
  repository: MOCK_REPO,
  complexity_distribution: [{ category: 'Low (1-5)', key: 'low', count: 5 }],
  component_breakdown: [{ type: 'Files', count: 3 }],
  top_hotspots: [],
  recent_jobs: [],
  warnings: [],
};

const MOCK_PROVIDERS = {
  default_provider: 'openai_compatible',
  default_model: 'openai/gpt-oss-120b',
  ollama_base_url: 'http://localhost:11434',
  ollama_reachable: false,
  ollama_models: [],
  allow_remote_llm: true,
  openai_base_url: 'https://api.groq.com/openai/v1',
  openai_key_configured: true,
  embedding_model: 'sentence-transformers/all-MiniLM-L6-v2',
  embedding_device: 'cpu',
  api_auth_enabled: false,
  model_locked: true,
};

function renderWithRoute(initialEntry = '/') {
  return render(
    <MemoryRouter initialEntries={[initialEntry]}>
      <AuthProvider>
        <WorkspaceProvider>
          <AppRoutes />
        </WorkspaceProvider>
      </AuthProvider>
    </MemoryRouter>,
  );
}

describe('CodeDNA Redesigned Product UI', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    window.localStorage.clear();
  });

  it('renders onboarding welcome screen when no repositories exist', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes('/api/auth/me')) {
        return new Response(JSON.stringify(MOCK_AUTH_SESSION), { status: 200 });
      }
      if (url.includes('/api/repositories')) {
        return new Response(JSON.stringify({ repositories: [] }), { status: 200 });
      }
      if (url.includes('/api/providers/status')) {
        return new Response(JSON.stringify(MOCK_PROVIDERS), { status: 200 });
      }
      return new Response('{}', { status: 200 });
    });

    renderWithRoute('/');
    await waitFor(() => {
      expect(screen.getByText('Understand your code before you change it.')).toBeInTheDocument();
      expect(screen.getByRole('button', { name: 'Analyze Repository' })).toBeInTheDocument();
    });
  });

  it('renders Dashboard, Explore Code integrated search, Change Impact, and Ask CodeDNA without console clutter', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes('/api/auth/me')) {
        return new Response(JSON.stringify(MOCK_AUTH_SESSION), { status: 200 });
      }
      if (url.includes('/api/repositories/sample-search_project/files')) {
        return new Response(
          JSON.stringify({
            repo_id: 'sample-search_project',
            total_files: 1,
            files: [
              {
                file_path: 'auth_service.py',
                file_name: 'auth_service.py',
                line_count: 12,
                size_bytes: 200,
                sha256: 'abc',
                functions_count: 1,
                classes_count: 0,
                imports_count: 0,
                parse_status: 'success',
              },
            ],
          }),
          { status: 200 },
        );
      }
      if (url.includes('/api/repositories/sample-search_project/file')) {
        return new Response(
          JSON.stringify({
            repo_id: 'sample-search_project',
            file_path: 'auth_service.py',
            module_name: 'auth_service',
            line_count: 2,
            size_bytes: 42,
            sha256: 'abc',
            source_code: 'def verify_token_signature():\n    return True',
            functions: [],
            classes: [],
            imports: [],
            variables: [],
            function_calls: [],
            incoming_dependencies: [],
            outgoing_dependencies: [],
          }),
          { status: 200 },
        );
      }
      if (url.includes('/api/repositories/sample-search_project/symbols')) {
        return new Response(JSON.stringify({ repo_id: 'sample-search_project', total: 0, symbols: [] }), { status: 200 });
      }
      if (url.includes('/api/repositories/sample-search_project/impact')) {
        return new Response(
          JSON.stringify({
            status: 'success',
            changed_targets: [
              {
                query: 'auth_service.py',
                node_id: 'file:auth_service.py',
                name: 'auth_service.py',
                qualified_name: 'auth_service',
                node_type: 'file',
                file_path: 'auth_service.py',
                start_line: 1,
              },
            ],
            impacted_components: [
              {
                node_id: 'func:api.py:api.login@L1',
                name: 'login',
                qualified_name: 'api.login',
                node_type: 'function',
                file_path: 'api.py',
                start_line: 1,
                depth: 1,
                impact_type: 'direct',
                confidence_category: 'resolved_path',
                paths: [
                  {
                    nodes: ['api.login', 'auth_service'],
                    node_ids: ['func:api.py:api.login@L1', 'file:auth_service.py'],
                    relationships: ['CALLS'],
                    confidence_category: 'resolved_path',
                  },
                ],
              },
            ],
            summary: {
              changed_targets_count: 1,
              expanded_seeds_count: 2,
              total_impacted_components: 1,
              direct_impacts: 1,
              indirect_impacts: 0,
              affected_files: 1,
              affected_file_paths: ['api.py'],
              maximum_depth: 1,
              eligible_internal_components: 6,
              blast_radius_denominator: 4,
              blast_radius_percentage: 25.0,
            },
            risk_assessment: {
              level: 'medium',
              score: 3,
              reasons: ['1 direct dependent component found.'],
              disclaimer: 'Static dependency paths only.',
            },
            relevant_tests: [],
            limitations: [],
            subgraph: { nodes: [], edges: [] },
          }),
          { status: 200 },
        );
      }
      if (url.includes('/api/repositories/sample-search_project/overview')) {
        return new Response(JSON.stringify(MOCK_OVERVIEW), { status: 200 });
      }
      if (url.includes('/api/repositories/sample-search_project/search')) {
        return new Response(
          JSON.stringify({
            status: 'success',
            query: 'verify token',
            search_mode: 'hybrid',
            index_backend: 'faiss',
            latency_ms: 12.5,
            total_candidates_considered: 8,
            results: [
              {
                rank: 1,
                chunk_id: 'c1',
                qualified_name: 'auth_service.verify_token_signature',
                file_path: 'auth_service.py',
                symbol_type: 'function',
                start_line: 1,
                end_line: 12,
                semantic_similarity: 0.742,
                lexical_score: 4.2,
                retrieval_score: 0.032,
                source_excerpt: 'def verify_token_signature():\n    return True',
                docstring: null,
                explanation: 'Matched function',
              },
            ],
            warnings: [],
            limitations: [],
          }),
          { status: 200 },
        );
      }
      if (url.includes('/api/repositories/sample-search_project/ask')) {
        return new Response(
          JSON.stringify({
            status: 'success',
            question: 'Explain auth',
            detected_intent: 'code_explanation',
            answer: '**Token verification** runs in `verify_token_signature` [E1].',
            citations: [
              {
                evidence_id: 'E1',
                file_path: 'auth_service.py',
                qualified_name: 'auth_service.verify_token_signature',
                start_line: 1,
                end_line: 12,
                claim_snippet: 'def verify_token_signature',
              },
            ],
            relevant_files: ['auth_service.py'],
            relevant_symbols: ['auth_service.verify_token_signature'],
            verified_findings: ['Verified AST signature match'],
            recommendations: [],
            evidence_sufficiency: 'sufficient',
            available_sources: ['module2_ast', 'module3_graph'],
            missing_sources: [],
            evidence_items: [
              {
                evidence_id: 'E1',
                source_module: 'module6_search',
                evidence_type: 'source_code',
                file_path: 'auth_service.py',
                qualified_name: 'auth_service.verify_token_signature',
                symbol_type: 'function',
                start_line: 1,
                end_line: 12,
                excerpt: 'def verify_token_signature(): pass',
                summary_facts: [],
              },
            ],
            citation_validation: { is_valid: true, status: 'verified', notes: [] },
            provider_metadata: { provider: 'openai_compatible', model_name: 'openai/gpt-oss-120b' },
            retrieval_latency_ms: 14.0,
            generation_latency_ms: 1.0,
            warnings: [],
            limitations: [],
          }),
          { status: 200 },
        );
      }
      if (url.includes('/api/repositories')) {
        return new Response(JSON.stringify({ repositories: [MOCK_REPO] }), { status: 200 });
      }
      if (url.includes('/api/providers/status')) {
        return new Response(JSON.stringify(MOCK_PROVIDERS), { status: 200 });
      }
      return new Response('{}', { status: 200 });
    });

    renderWithRoute('/');
    await waitFor(() => {
      expect(screen.getByText('Code Health Score')).toBeInTheDocument();
      expect(screen.getByText('92')).toBeInTheDocument();
      expect(screen.getByText('Healthy')).toBeInTheDocument();
    });

    // Explore Code + integrated semantic search
    fireEvent.click(screen.getByRole('link', { name: 'Explore Code' }));
    const codeSearchInput = await screen.findByPlaceholderText(/Search files or ask what code does/i);
    fireEvent.change(codeSearchInput, { target: { value: 'verify token' } });
    fireEvent.click(screen.getByRole('button', { name: /Search by behavior/i }));
    await waitFor(() => {
      expect(screen.getByText('auth_service.verify_token_signature')).toBeInTheDocument();
    });

    // Ask CodeDNA (no model/provider dropdowns, safe Markdown, Copy + collapsible Sources)
    fireEvent.click(screen.getByRole('link', { name: 'Ask CodeDNA' }));
    expect(screen.queryByText(/Mock Provider Active/i)).not.toBeInTheDocument();
    expect(screen.queryByLabelText(/LLM provider mode/i)).not.toBeInTheDocument();

    fireEvent.change(screen.getByPlaceholderText(/Ask a question about this repository/i), {
      target: { value: 'Explain auth' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
    await waitFor(() => {
      expect(screen.getByText('Token verification')).toBeInTheDocument();
      expect(screen.getByRole('button', { name: 'Copy response' })).toBeInTheDocument();
      expect(screen.getByRole('button', { name: /Sources \(1\)/i })).toBeInTheDocument();
    });

    // Change Impact simplified 3-step flow
    fireEvent.click(screen.getByRole('link', { name: 'Change Impact' }));
    fireEvent.change(screen.getByLabelText(/File or function to modify/i), {
      target: { value: 'auth_service.py' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Check Impact' }));
    await waitFor(() => {
      expect(screen.getByText('MEDIUM')).toBeInTheDocument();
      expect(screen.getByText('api.login')).toBeInTheDocument();
    });
  });

  it('catches rendering crashes inside ErrorBoundary and resolves API base cleanly', () => {
    function Boom(): JSX.Element {
      throw new Error('simulated crash');
    }
    const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
    render(
      <ErrorBoundary>
        <Boom />
      </ErrorBoundary>,
    );
    expect(screen.getByText('Workspace View Error')).toBeInTheDocument();
    expect(screen.getByText('simulated crash')).toBeInTheDocument();
    errSpy.mockRestore();
    expect(resolveApiBaseUrl()).toBe('/api');
  });
});
