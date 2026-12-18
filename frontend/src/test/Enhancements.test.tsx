import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AppRoutes } from '../App';
import { MarkdownAnswer } from '../components/MarkdownAnswer';
import { AuthProvider } from '../context/AuthContext';
import { WorkspaceProvider } from '../context/WorkspaceContext';

const MOCK_USER = {
  user_id: 'user-enh-1',
  name: 'Rakesh Tester',
  email: 'rakesh.test@example.com',
  created_at: '2026-12-17T00:00:00Z',
  updated_at: '2026-12-17T00:00:00Z',
};

const MOCK_SESSION = {
  user: MOCK_USER,
  csrf_token: 'csrf-enh-token',
  preferences: {},
};

const MOCK_REPO = {
  repo_id: 'repo-enh-1',
  owner_id: 'user-enh-1',
  name: 'sample_app',
  owner: 'local',
  source_type: 'archive' as const,
  url: 'archive://sample_app.zip',
  storage_reference: 'users/user-enh-1/projects/repo-enh-1',
  status: 'ready' as const,
  snapshot_hash: 'snap_v1_hash',
  commit_sha: null,
  branch: null,
  created_at: '2026-12-17T00:00:00Z',
  updated_at: '2026-12-17T00:00:00Z',
  last_analyzed_at: '2026-12-17T00:00:00Z',
  last_job_id: 'job-enh-1',
  error_message: null,
  warnings: [],
  stats: {
    total_python_files: 2,
    total_source_bytes: 512,
    functions_count: 3,
    classes_count: 1,
    methods_count: 1,
    graph_nodes: 6,
    graph_edges: 5,
    circular_dependencies_count: 0,
    quality_score: 90.0,
    hotspots_count: 0,
    indexed_chunks_count: 4,
    coverage_status: 'computed',
  },
};

function renderApp(initialEntry = '/') {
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

describe('CodeDNA Module 15 Enhancements', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    window.localStorage.clear();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('redirects unauthenticated visitors to split-screen login with footer and password toggle', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes('/api/auth/me')) {
        return new Response(JSON.stringify({ detail: 'Authentication required' }), { status: 401 });
      }
      return new Response('{}', { status: 200 });
    });

    renderApp('/');
    await waitFor(() => {
      expect(screen.getByText('Understand your code. Change with confidence.')).toBeInTheDocument();
    });
    expect(screen.getByRole('heading', { name: 'Sign in to CodeDNA' })).toBeInTheDocument();

    // Footer present with required attribution & zero GitHub link
    expect(screen.getByText(/© 2026 CodeDNA\. All rights reserved\./i)).toBeInTheDocument();
    expect(screen.getByText(/Developed by Pandigunta Rakesh/i)).toBeInTheDocument();
    const linkedin = screen.getByRole('link', { name: /Pandigunta Rakesh on LinkedIn/i });
    expect(linkedin).toHaveAttribute('href', 'https://www.linkedin.com/in/pandigunta-rakesh-aa6456288/');
    expect(linkedin).toHaveAttribute('target', '_blank');
    const emailLink = screen.getByRole('link', { name: /Email Pandigunta Rakesh/i });
    expect(emailLink).toHaveAttribute('href', 'mailto:reddyrakesh5353@gmail.com');
    expect(screen.queryByRole('link', { name: /github/i })).not.toBeInTheDocument();

    // Password toggle works
    const pwInput = screen.getByLabelText('Password', { selector: 'input' });
    expect(pwInput).toHaveAttribute('type', 'password');
    fireEvent.click(screen.getByRole('button', { name: /Show password/i }));
    expect(pwInput).toHaveAttribute('type', 'text');

    // Switch to Sign Up tab validates and shows Create Account
    fireEvent.click(screen.getByRole('button', { name: 'Sign Up' }));
    expect(screen.getByRole('button', { name: 'Create Account' })).toBeInTheDocument();
  });

  it('persists Change Impact results across Explore Code navigation for 5 minutes and clears after expiry', async () => {
    let impactCallCount = 0;

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes('/api/auth/me')) {
        return new Response(JSON.stringify(MOCK_SESSION), { status: 200 });
      }
      if (url.includes('/api/repositories/repo-enh-1/files')) {
        return new Response(
          JSON.stringify({
            repo_id: 'repo-enh-1',
            total_files: 2,
            files: [
              {
                file_path: 'auth.py',
                file_name: 'auth.py',
                line_count: 10,
                size_bytes: 120,
                sha256: 'a1',
                functions_count: 1,
                classes_count: 0,
                imports_count: 0,
                parse_status: 'success',
              },
              {
                file_path: 'routes.py',
                file_name: 'routes.py',
                line_count: 10,
                size_bytes: 140,
                sha256: 'b1',
                functions_count: 1,
                classes_count: 0,
                imports_count: 1,
                parse_status: 'success',
              },
            ],
          }),
          { status: 200 },
        );
      }
      if (url.includes('/api/repositories/repo-enh-1/file')) {
        return new Response(
          JSON.stringify({
            repo_id: 'repo-enh-1',
            file_path: 'routes.py',
            module_name: 'routes',
            line_count: 3,
            size_bytes: 40,
            sha256: 'b1',
            source_code: 'from auth import verify\ndef endpoint():\n    return verify()',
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
      if (url.includes('/api/repositories/repo-enh-1/symbols')) {
        return new Response(JSON.stringify({ repo_id: 'repo-enh-1', total: 0, symbols: [] }), { status: 200 });
      }
      if (url.includes('/api/repositories/repo-enh-1/impact')) {
        impactCallCount += 1;
        return new Response(
          JSON.stringify({
            status: 'success',
            changed_targets: [
              {
                query: 'auth.py',
                node_id: 'file:auth.py',
                name: 'auth.py',
                qualified_name: 'auth',
                node_type: 'file',
                file_path: 'auth.py',
                start_line: 1,
              },
            ],
            impacted_components: [
              {
                node_id: 'func:routes.py:routes.endpoint@L2',
                name: 'endpoint',
                qualified_name: 'routes.endpoint',
                node_type: 'function',
                file_path: 'routes.py',
                start_line: 2,
                depth: 1,
                impact_type: 'direct',
                confidence_category: 'resolved_path',
                paths: [
                  {
                    nodes: ['routes.endpoint', 'auth'],
                    node_ids: ['func:routes.py:routes.endpoint@L2', 'file:auth.py'],
                    relationships: ['CALLS'],
                    confidence_category: 'resolved_path',
                  },
                ],
              },
            ],
            summary: {
              changed_targets_count: 1,
              expanded_seeds_count: 1,
              total_impacted_components: 1,
              direct_impacts: 1,
              indirect_impacts: 0,
              affected_files: 1,
              affected_file_paths: ['routes.py'],
              maximum_depth: 1,
              eligible_internal_components: 4,
              blast_radius_denominator: 4,
              blast_radius_percentage: 25.0,
            },
            risk_assessment: {
              level: 'medium',
              score: 3,
              reasons: ['1 direct dependent found.'],
              disclaimer: 'Static dependency paths only.',
            },
            relevant_tests: [],
            limitations: [],
            subgraph: { nodes: [], edges: [] },
          }),
          { status: 200 },
        );
      }
      if (url.includes('/api/repositories')) {
        return new Response(JSON.stringify({ repositories: [MOCK_REPO] }), { status: 200 });
      }
      return new Response('{}', { status: 200 });
    });

    vi.useFakeTimers({ shouldAdvanceTime: true });
    renderApp('/impact');

    await waitFor(() => {
      expect(screen.getByLabelText(/File or function to modify/i)).toBeInTheDocument();
    });

    fireEvent.change(screen.getByLabelText(/File or function to modify/i), {
      target: { value: 'auth.py' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Check Impact' }));

    await waitFor(() => {
      expect(screen.getByText('MEDIUM')).toBeInTheDocument();
      expect(screen.getByText('routes.endpoint')).toBeInTheDocument();
    });
    expect(impactCallCount).toBe(1);

    // Navigate to Explore Code via affected file link
    const affectedLink = screen.getByRole('link', { name: /routes\.py/i });
    fireEvent.click(affectedLink);

    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Explore Code' })).toBeInTheDocument();
      expect(screen.getByRole('button', { name: 'Back to Change Impact' })).toBeInTheDocument();
    });

    // Return via contextual Back to Change Impact button -> restored immediately WITHOUT second /impact call
    fireEvent.click(screen.getByRole('button', { name: 'Back to Change Impact' }));
    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Change Impact' })).toBeInTheDocument();
      expect(screen.getByText('MEDIUM')).toBeInTheDocument();
      expect(screen.getByText('routes.endpoint')).toBeInTheDocument();
    });
    expect(impactCallCount).toBe(1);

    // Advance past 5-minute TTL -> cache expires cleanly on next revisit
    act(() => {
      vi.advanceTimersByTime(5 * 60 * 1000 + 1500);
    });
    fireEvent.click(screen.getByRole('link', { name: 'Projects' }));
    fireEvent.click(screen.getByRole('link', { name: 'Change Impact' }));

    await waitFor(() => {
      expect(screen.queryByText('routes.endpoint')).not.toBeInTheDocument();
    });
  });

  it('enforces ZIP-only archive caution, exact deletion modal, and real Settings storage/logout', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes('/api/auth/me')) {
        return new Response(JSON.stringify(MOCK_SESSION), { status: 200 });
      }
      if (url.includes('/api/auth/storage-summary')) {
        return new Response(
          JSON.stringify({
            total_projects: 1,
            total_analyzed_files: 2,
            repository_storage_bytes: 512,
            artifact_storage_bytes: 2048,
            total_storage_bytes: 2560,
          }),
          { status: 200 },
        );
      }
      if (url.includes('/api/repositories')) {
        return new Response(JSON.stringify({ repositories: [MOCK_REPO] }), { status: 200 });
      }
      return new Response('{}', { status: 200 });
    });

    renderApp('/repositories');
    await waitFor(() => {
      expect(screen.getByRole('cell', { name: 'sample_app' })).toBeInTheDocument();
    });

    // Switch to Upload Archive tab and check ZIP-only caution & validation
    fireEvent.click(screen.getByRole('button', { name: /Upload Archive/i }));
    expect(
      screen.getByText(/Only ZIP archives are supported\. Compress your project into a \.zip file before uploading\./i),
    ).toBeInTheDocument();

    // Non-ZIP file rejected cleanly before upload
    const fileInput = screen.getByLabelText(/Select \.zip repository archive/i);
    const badTar = new File(['bad'], 'archive.tar.gz', { type: 'application/gzip' });
    fireEvent.change(fileInput, { target: { files: [badTar] } });
    expect(screen.getByText(/Only ZIP archives \(\.zip\) are supported/i)).toBeInTheDocument();

    // Delete modal shows exact required wording
    fireEvent.click(screen.getByRole('button', { name: /More actions for sample_app/i }));
    fireEvent.click(screen.getByRole('button', { name: 'Delete' }));
    expect(
      screen.getByText(
        /Delete this project\? Its stored repository, analysis results and indexes will be permanently removed from CodeDNA\. Your original GitHub repository will not be affected\./i,
      ),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));

    // Navigate to Settings and verify profile, storage summary, About CodeDNA, and Logout
    fireEvent.click(screen.getByRole('link', { name: 'Settings' }));
    await waitFor(() => {
      expect(screen.getByDisplayValue('Rakesh Tester')).toBeInTheDocument();
      expect(screen.getByText('v1.0.0')).toBeInTheDocument();
      expect(screen.getByText('512 B')).toBeInTheDocument();
      expect(screen.getByText('2.0 KB')).toBeInTheDocument();
      expect(screen.getByRole('link', { name: 'Manage Projects' })).toHaveAttribute('href', '/repositories');
    });

    fireEvent.click(screen.getByRole('button', { name: 'Logout' }));
    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Sign in to CodeDNA' })).toBeInTheDocument();
    });
  });

  it('preserves Ask CodeDNA chat history and expanded sources across page navigation', async () => {
    let askCount = 0;

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes('/api/auth/me')) {
        return new Response(JSON.stringify(MOCK_SESSION), { status: 200 });
      }
      if (url.includes('/api/repositories/repo-enh-1/ask')) {
        askCount += 1;
        return new Response(
          JSON.stringify({
            status: 'success',
            question: 'How does auth work?',
            detected_intent: 'code_explanation',
            answer: 'Authentication checks happen in `verify` [E1].',
            citations: [
              {
                evidence_id: 'E1',
                file_path: 'auth.py',
                qualified_name: 'auth.verify',
                start_line: 1,
                end_line: 5,
                claim_snippet: 'def verify():',
              },
            ],
            relevant_files: ['auth.py'],
            relevant_symbols: ['auth.verify'],
            verified_findings: [],
            recommendations: [],
            evidence_sufficiency: 'sufficient',
            available_sources: ['module2_ast'],
            missing_sources: [],
            evidence_items: [
              {
                evidence_id: 'E1',
                source_module: 'module6_search',
                evidence_type: 'source_code',
                file_path: 'auth.py',
                qualified_name: 'auth.verify',
                symbol_type: 'function',
                start_line: 1,
                end_line: 5,
                excerpt: 'def verify():\n    return True',
                summary_facts: [],
              },
            ],
            citation_validation: { is_valid: true, status: 'verified', notes: [] },
            provider_metadata: { provider: 'mock', model_name: 'mock-v1' },
            retrieval_latency_ms: 5.0,
            generation_latency_ms: 2.0,
            warnings: [],
            limitations: [],
          }),
          { status: 200 },
        );
      }
      if (url.includes('/api/repositories')) {
        return new Response(JSON.stringify({ repositories: [MOCK_REPO] }), { status: 200 });
      }
      return new Response('{}', { status: 200 });
    });

    renderApp('/assistant');
    await waitFor(() => {
      expect(screen.getByPlaceholderText(/Ask a question about this repository/i)).toBeInTheDocument();
    });

    // Submit question and expand Sources(1)
    fireEvent.change(screen.getByPlaceholderText(/Ask a question about this repository/i), {
      target: { value: 'How does auth work?' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));

    await waitFor(() => {
      expect(screen.getByText('How does auth work?')).toBeInTheDocument();
      expect(screen.getByText(/Authentication checks happen/i)).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole('button', { name: /Sources \(1\)/i }));
    expect(screen.getByText(/def verify\(\):\s+return True/i)).toBeInTheDocument();
    expect(askCount).toBe(1);

    // Navigate away to Projects and Settings, then return to Ask CodeDNA
    fireEvent.click(screen.getByRole('link', { name: 'Projects' }));
    await waitFor(() => {
      expect(screen.getByRole('cell', { name: 'sample_app' })).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole('link', { name: 'Ask CodeDNA' }));
    await waitFor(() => {
      expect(screen.getByText('How does auth work?')).toBeInTheDocument();
      expect(screen.getByText(/Authentication checks happen/i)).toBeInTheDocument();
      expect(screen.getByText(/auth\.verify/i)).toBeInTheDocument();
      expect(screen.getByText(/def verify\(\):\s+return True/i)).toBeInTheDocument();
    });
    expect(askCount).toBe(1);

    // New conversation clears chat and cache
    fireEvent.click(screen.getByRole('button', { name: 'New conversation' }));
    expect(screen.queryByText('How does auth work?')).not.toBeInTheDocument();
  });

  it('stops polling immediately on HTTP 404 job and surfaces Retry Analysis & ephemeral recovery controls', async () => {
    let jobPollCount = 0;
    let retried = false;

    const ANALYZING_REPO = {
      ...MOCK_REPO,
      status: 'analyzing' as const,
      last_job_id: 'job-missing-404',
    };

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes('/api/auth/me')) {
        return new Response(JSON.stringify(MOCK_SESSION), { status: 200 });
      }
      if (url.includes('/api/jobs/job-missing-404')) {
        jobPollCount += 1;
        return new Response(JSON.stringify({ detail: "Analysis job 'job-missing-404' not found." }), {
          status: 404,
        });
      }
      if (url.includes('/api/repositories/repo-enh-1/analyze')) {
        retried = true;
        return new Response(
          JSON.stringify({
            job_id: 'job-new-1',
            repo_id: 'repo-enh-1',
            status: 'completed',
            current_stage: 'ready',
            progress_percent: 100,
            stage_history: [],
            created_at: '2026-12-18T00:00:00Z',
            started_at: '2026-12-18T00:00:00Z',
            finished_at: '2026-12-18T00:00:02Z',
            error: null,
            warnings: [],
          }),
          { status: 200 },
        );
      }
      if (url.includes('/api/repositories/repo-enh-1/overview')) {
        return new Response(
          JSON.stringify({
            repository: MOCK_REPO,
            complexity_distribution: [],
            component_breakdown: [],
            top_hotspots: [],
            recent_jobs: [],
            warnings: [],
          }),
          { status: 200 },
        );
      }
      if (url.includes('/api/repositories')) {
        return new Response(
          JSON.stringify({
            repositories: [retried ? { ...MOCK_REPO, status: 'ready', artifacts_available: true } : ANALYZING_REPO],
          }),
          { status: 200 },
        );
      }
      return new Response('{}', { status: 200 });
    });

    renderApp('/');
    await waitFor(() => {
      expect(screen.getByText(/Analysis interrupted for sample_app/i)).toBeInTheDocument();
      expect(screen.getByRole('button', { name: 'Retry Analysis' })).toBeInTheDocument();
    });
    // Ensure polling halted after single 404 check rather than looping
    await new Promise((r) => setTimeout(r, 120));
    expect(jobPollCount).toBe(1);

    fireEvent.click(screen.getByRole('button', { name: 'Retry Analysis' }));
    await waitFor(() => {
      expect(retried).toBe(true);
    });
  });

  it('displays Restore & Reanalyze for wiped GitHub projects and lexical search mode indicator', async () => {
    const WIPED_GH = {
      ...MOCK_REPO,
      source_type: 'github' as const,
      url: 'https://github.com/octo/sample_app',
      status: 'ready' as const,
      artifacts_available: false,
      recovery_action: 'reanalyze_github' as const,
      stats: {
        ...MOCK_REPO.stats,
        search_mode: 'lexical_only',
      },
    };

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes('/api/auth/me')) {
        return new Response(JSON.stringify(MOCK_SESSION), { status: 200 });
      }
      if (url.includes('/api/repositories')) {
        return new Response(JSON.stringify({ repositories: [WIPED_GH] }), { status: 200 });
      }
      return new Response('{}', { status: 200 });
    });

    renderApp('/');
    await waitFor(() => {
      expect(screen.getByText(/Local files cleared for sample_app/i)).toBeInTheDocument();
      expect(screen.getByRole('button', { name: /Restore & Reanalyze/i })).toBeInTheDocument();
    });
  });

  it('defaults Ask CodeDNA to /ask JSON endpoint, clears loading on failure/stop, and renders full Markdown safely', async () => {
    let shouldFail = false;
    const requestedPaths: string[] = [];

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes('/api/auth/me')) {
        return new Response(JSON.stringify(MOCK_SESSION), { status: 200 });
      }
      if (url.includes('/api/repositories/repo-enh-1/ask')) {
        requestedPaths.push(url);
        if (shouldFail) {
          return new Response(JSON.stringify({ detail: 'The assistant is temporarily unavailable.' }), {
            status: 503,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        return new Response(
          JSON.stringify({
            status: 'success',
            question: 'Explain verify',
            detected_intent: 'code_explanation',
            answer:
              '<think>internal</think>### Auth Flow\n\nValidation runs in **[E1]** and partially cited [E3.\n\n| File | Symbol |\n|---|---|\n| `auth.py` | `verify` |\n\n```python\ndef verify():\n    return True\n```',
            citations: [
              {
                evidence_id: 'E1',
                file_path: 'auth.py',
                qualified_name: 'auth.verify',
                start_line: 3,
                end_line: 9,
                claim_snippet: 'def verify():',
              },
            ],
            relevant_files: ['auth.py'],
            relevant_symbols: ['auth.verify'],
            verified_findings: [],
            recommendations: [],
            evidence_sufficiency: 'sufficient',
            available_sources: ['module2_ast'],
            missing_sources: [],
            evidence_items: [],
            warnings: [],
            limitations: [],
            provider_metadata: { provider: 'openai_compatible', model_name: 'openai/gpt-oss-120b' },
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      if (url.includes('/api/repositories')) {
        return new Response(JSON.stringify({ repositories: [MOCK_REPO] }), { status: 200 });
      }
      return new Response('{}', { status: 200 });
    });

    renderApp('/assistant');
    const input = await screen.findByPlaceholderText(/Ask a question about this repository/i);
    fireEvent.change(input, { target: { value: 'Explain verify' } });
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));

    await waitFor(() => {
      expect(screen.getByText('Auth Flow')).toBeInTheDocument();
      expect(
        screen.getByText((_, node) => node?.tagName === 'PRE' && (node.textContent || '').includes('return True')),
      ).toBeInTheDocument();
      expect(screen.getAllByRole('link', { name: /auth\.py:3/i }).length).toBeGreaterThanOrEqual(1);
    });
    expect(requestedPaths.some((p) => p.endsWith('/ask'))).toBe(true);
    expect(requestedPaths.some((p) => p.endsWith('/ask/stream'))).toBe(false);
    expect(screen.queryByText('internal')).not.toBeInTheDocument();

    // Friendly error when assistant returns 503 + loading clears cleanly
    shouldFail = true;
    fireEvent.change(screen.getByPlaceholderText(/Ask a question about this repository/i), {
      target: { value: 'Trigger error' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
    await waitFor(() => {
      expect(screen.getByText('The assistant is temporarily unavailable.')).toBeInTheDocument();
      expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument();
      expect(screen.getByRole('button', { name: 'Send' })).toBeInTheDocument();
    });
  });

  it('never freezes across all successive prefixes, incomplete [E3 citations, tables, and long malformed Markdown', () => {
    const richSample = [
      '<think>hidden reasoning [E1]</think>',
      '### Architecture Overview',
      '',
      'Model execution runs in **[E1]** and logs metrics [E3 without closing yet.',
      '',
      '| Component | Role | Status |',
      '| --- | --- | --- |',
      '| `trainer.py` | Orchestration [E1] | Active |',
      '| `eval.py` | Validation [E2] | Pending |',
      '',
      '- First item with _italic_ and `inline_code`',
      '1. Numbered step with link [docs](https://example.com/docs)',
      '',
      '> Blockquote mentioning **[E1]** cleanly',
      '',
      '```python',
      'def run_epoch(step: int) -> bool:',
      '    return step > 0',
      '```',
    ].join('\n');

    const cits = [
      {
        evidence_id: 'E1',
        file_path: 'trainer.py',
        qualified_name: 'trainer.run_epoch',
        start_line: 10,
        end_line: 20,
        claim_snippet: 'def run_epoch',
      },
      {
        evidence_id: 'E2',
        file_path: 'eval.py',
        qualified_name: 'eval.score',
        start_line: 5,
        end_line: 12,
        claim_snippet: 'def score',
      },
    ];

    const started = performance.now();
    const { rerender } = render(
      <MemoryRouter>
        <MarkdownAnswer content="" citations={cits} />
      </MemoryRouter>,
    );

    // Every single character prefix (0..N) must parse and render cleanly without hanging
    for (let k = 1; k <= richSample.length; k += 1) {
      rerender(
        <MemoryRouter>
          <MarkdownAnswer content={richSample.slice(0, k)} citations={cits} />
        </MemoryRouter>,
      );
    }

    // Specific problematic partial/malformed inputs that triggered earlier table/citation hangs
    const edgeCases = [
      '[E',
      '[E3',
      'See details in **[E3',
      '| Lone | Table | Row |',
      '| Incomplete | Divider |\n| --- |',
      '## ',
      '###  \n| Cell |\n',
      '[link](https://example.com/partial',
      '```python\ndef broken():\n    x = "[E3"',
      '[E3'.repeat(250) + ' **unclosed '.repeat(120) + '\n| unclosed | row |',
    ];
    for (const payload of edgeCases) {
      rerender(
        <MemoryRouter>
          <MarkdownAnswer content={payload} citations={cits} />
        </MemoryRouter>,
      );
    }
    const elapsedMs = performance.now() - started;
    expect(elapsedMs).toBeLessThan(10_000);
    expect(screen.getAllByText(/unclosed/).length).toBeGreaterThan(0);
  });
});
