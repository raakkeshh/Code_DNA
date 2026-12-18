import React, { useEffect, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { ChevronDown, ChevronRight } from 'lucide-react';
import { apiClient } from '../api/client';
import { CytoscapeCanvas } from '../components/CytoscapeCanvas';
import { EmptyRepoState, ErrorState } from '../components/StateViews';
import { StatusBadge, toneForSeverity } from '../components/StatusBadge';
import { useWorkspace } from '../context/WorkspaceContext';
import type { FileItem, ImpactResponse, SymbolItem } from '../types/api';

const SAFE_DEFAULTS = {
  max_depth: 10,
  include_heuristic: false,
  expand_container_targets: true,
};

function buildPlainExplanation(res: ImpactResponse): string {
  const direct = res.summary?.direct_impacts ?? 0;
  const indirect = res.summary?.indirect_impacts ?? 0;
  const files = res.summary?.affected_files ?? 0;
  const total = res.summary?.total_impacted_components ?? 0;
  if (total === 0) {
    return 'No internal dependents were found for this component across statically resolved imports, calls, or inheritance links.';
  }
  return `Modifying this component may structurally affect ${files} file${files === 1 ? '' : 's'} across ${direct} direct and ${indirect} indirect dependent component${total === 1 ? '' : 's'}. Structural exposure indicates code paths to review, not a guaranteed runtime failure.`;
}

export function ImpactAnalysisPage() {
  const {
    activeRepoId,
    activeRepo,
    getImpactCache,
    saveImpactCache,
    updateImpactCacheUI,
  } = useWorkspace();
  const [searchParams] = useSearchParams();
  const urlTarget = searchParams.get('target') || '';

  const [targetInput, setTargetInput] = useState(urlTarget);
  const [symbols, setSymbols] = useState<SymbolItem[]>([]);
  const [files, setFiles] = useState<FileItem[]>([]);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<ImpactResponse | null>(null);
  const [selectedGraphNode, setSelectedGraphNode] = useState<string | null>(null);
  const [showComponents, setShowComponents] = useState(true);
  const [showTests, setShowTests] = useState(false);

  const snapshotHash = activeRepo?.snapshot_hash || '';

  // Hydrate cached Change Impact state cleanly across project switches / returns
  useEffect(() => {
    if (!activeRepoId || activeRepo?.status !== 'ready') {
      setResult(null);
      return;
    }

    const cached = getImpactCache(activeRepoId, snapshotHash);
    if (urlTarget) {
      setTargetInput(urlTarget);
      if (cached && cached.targetInput === urlTarget) {
        setResult(cached.result);
        setShowComponents(cached.expandedSections.components);
        setShowTests(cached.expandedSections.tests);
      } else {
        setResult(null);
      }
      return;
    }

    if (cached) {
      setTargetInput(cached.targetInput);
      setResult(cached.result);
      setShowComponents(cached.expandedSections.components);
      setShowTests(cached.expandedSections.tests);
      setError(null);
      if (cached.scrollY > 0) {
        window.requestAnimationFrame(() => window.scrollTo(0, cached.scrollY));
      }
    } else {
      setTargetInput('');
      setResult(null);
      setShowComponents(true);
      setShowTests(false);
      setError(null);
    }
  }, [activeRepoId, activeRepo?.status, snapshotHash, urlTarget, getImpactCache]);

  // Persist scroll position into valid existing cache without extending expiration timestamp
  useEffect(() => {
    if (!activeRepoId || !result) return;
    const handleScroll = () => {
      updateImpactCacheUI(activeRepoId, snapshotHash, { scrollY: window.scrollY });
    };
    window.addEventListener('scroll', handleScroll, { passive: true });
    return () => {
      updateImpactCacheUI(activeRepoId, snapshotHash, { scrollY: window.scrollY });
      window.removeEventListener('scroll', handleScroll);
    };
  }, [activeRepoId, snapshotHash, result, updateImpactCacheUI]);

  useEffect(() => {
    if (!activeRepoId || activeRepo?.status !== 'ready') return;
    let cancelled = false;
    Promise.all([
      apiClient.listSymbols(activeRepoId, '', '', 250),
      apiClient.listFiles(activeRepoId),
    ])
      .then(([symRes, fileRes]) => {
        if (cancelled) return;
        setSymbols(symRes.symbols || []);
        setFiles(fileRes.files || []);
      })
      .catch(() => {
        // non-fatal suggestions
      });
    return () => {
      cancelled = true;
    };
  }, [activeRepoId, activeRepo?.status]);

  if (!activeRepo || activeRepo.status !== 'ready') {
    return <EmptyRepoState />;
  }

  const handleToggleComponents = () => {
    const next = !showComponents;
    setShowComponents(next);
    updateImpactCacheUI(activeRepoId, snapshotHash, {
      expandedSections: { components: next, tests: showTests },
    });
  };

  const handleToggleTests = () => {
    const next = !showTests;
    setShowTests(next);
    updateImpactCacheUI(activeRepoId, snapshotHash, {
      expandedSections: { components: showComponents, tests: next },
    });
  };

  const handleAnalyze = async (e: React.FormEvent) => {
    e.preventDefault();
    const requestRepoId = activeRepoId;
    const requestSnapshot = snapshotHash;
    const targets = targetInput
      .split(',')
      .map((s) => s.trim())
      .filter(Boolean);
    if (targets.length === 0) return;

    setRunning(true);
    setError(null);
    try {
      const res = await apiClient.runImpact(requestRepoId, {
        targets,
        ...SAFE_DEFAULTS,
      });
      // Prevent stale async response overwrite if user switched projects mid-flight
      if (requestRepoId !== activeRepoId) return;
      setResult(res);
      setSelectedGraphNode(null);
      setShowComponents(true);
      setShowTests(false);
      saveImpactCache({
        repoId: requestRepoId,
        snapshotHash: requestSnapshot,
        targetInput: targetInput.trim(),
        result: res,
        expandedSections: { components: true, tests: false },
        scrollY: 0,
      });
    } catch (err) {
      if (requestRepoId !== activeRepoId) return;
      setError(err instanceof Error ? err.message : 'Unable to check change impact.');
      setResult(null);
    } finally {
      setRunning(false);
    }
  };

  const directList = (result?.impacted_components || []).filter((c) => c.impact_type === 'direct');
  const indirectList = (result?.impacted_components || []).filter((c) => c.impact_type !== 'direct');

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight text-ink">Change Impact</h1>
        <p className="mt-1 text-sm text-muted">
          Select a file or function to see what else in your codebase relies on it before you make changes.
        </p>
      </div>

      <form onSubmit={handleAnalyze} className="rounded-lg border border-border bg-surface p-5">
        <label htmlFor="impact-target-input" className="block text-xs font-medium text-ink">
          File or function to modify
        </label>
        <div className="mt-2 flex flex-col gap-2.5 sm:flex-row">
          <input
            id="impact-target-input"
            type="text"
            list="impact-target-options"
            value={targetInput}
            onChange={(e) => setTargetInput(e.target.value)}
            placeholder="e.g. backend/app/services/storage_service.py or auth.validate_user"
            className="flex-1 rounded-md border border-border bg-canvas px-3.5 py-2.5 font-mono text-xs text-ink focus:border-accent focus:outline-none"
            required
          />
          <datalist id="impact-target-options">
            {files.map((f) => (
              <option key={`file:${f.file_path}`} value={f.file_path} />
            ))}
            {symbols.map((s) => (
              <option key={s.node_id} value={s.qualified_name} />
            ))}
          </datalist>
          <button
            type="submit"
            disabled={running}
            className="rounded-md border border-accent bg-accent px-5 py-2.5 text-sm font-medium text-white transition-colors hover:bg-accent-hover disabled:opacity-50"
          >
            {running ? 'Checking...' : 'Check Impact'}
          </button>
        </div>
      </form>

      {error && <ErrorState message={error} />}

      {result && (
        <div className="space-y-6">
          <section className="rounded-lg border border-border bg-surface p-6 space-y-5">
            <div className="flex flex-wrap items-center justify-between gap-4">
              <div className="flex items-center gap-3">
                <span className="text-xs font-medium uppercase tracking-wide text-muted">
                  Structural Risk
                </span>
                <StatusBadge
                  tone={toneForSeverity(result.risk_assessment?.level)}
                  label={(result.risk_assessment?.level || 'unknown').toUpperCase()}
                />
              </div>
            </div>

            <p className="text-sm leading-6 text-ink">{buildPlainExplanation(result)}</p>

            <div className="grid grid-cols-1 gap-4 border-t border-border pt-5 sm:grid-cols-3">
              <div>
                <div className="text-xs text-muted">Affected Files</div>
                <div className="mt-1 text-2xl font-semibold tabular-nums text-ink">
                  {result.summary?.affected_files ?? 0}
                </div>
              </div>
              <div>
                <div className="text-xs text-muted">Direct Dependents</div>
                <div className="mt-1 text-2xl font-semibold tabular-nums text-ink">
                  {result.summary?.direct_impacts ?? 0}
                </div>
              </div>
              <div>
                <div className="text-xs text-muted">Indirect Dependents</div>
                <div className="mt-1 text-2xl font-semibold tabular-nums text-ink">
                  {result.summary?.indirect_impacts ?? 0}
                </div>
              </div>
            </div>

            {Array.isArray(result.summary?.affected_file_paths) &&
              result.summary.affected_file_paths.length > 0 && (
                <div className="border-t border-border pt-4">
                  <div className="mb-2 text-xs font-semibold text-ink">Affected Files</div>
                  <div className="flex flex-wrap gap-1.5">
                    {result.summary.affected_file_paths.map((fp) => (
                      <Link
                        key={fp}
                        to={`/explorer?file=${encodeURIComponent(fp)}&line=1&from=impact`}
                        onClick={() =>
                          updateImpactCacheUI(activeRepoId, snapshotHash, { scrollY: window.scrollY })
                        }
                        className="rounded-md border border-border bg-canvas px-2.5 py-1 font-mono text-[11px] text-ink transition-colors hover:border-accent hover:text-accent"
                      >
                        {fp}
                      </Link>
                    ))}
                  </div>
                </div>
              )}
          </section>

          {result.subgraph?.nodes?.length > 0 && (
            <section>
              <h2 className="mb-2.5 text-sm font-semibold text-ink">Impact Dependency Map</h2>
              <CytoscapeCanvas
                nodes={result.subgraph.nodes}
                edges={result.subgraph.edges}
                selectedNodeId={selectedGraphNode}
                layoutName="breadthfirst"
                heightClass="h-[420px]"
                onSelectNode={(node) => setSelectedGraphNode(node?.id || null)}
              />
            </section>
          )}

          <section className="rounded-lg border border-border bg-surface">
            <button
              type="button"
              onClick={handleToggleComponents}
              className="flex w-full items-center justify-between px-5 py-4 text-left text-sm font-semibold text-ink hover:bg-canvas/50"
            >
              <span>Direct & Indirect Dependents ({result.impacted_components.length})</span>
              {showComponents ? (
                <ChevronDown className="h-4 w-4 text-muted" />
              ) : (
                <ChevronRight className="h-4 w-4 text-muted" />
              )}
            </button>

            {showComponents && (
              <div className="border-t border-border divide-y divide-border">
                {result.impacted_components.length === 0 ? (
                  <p className="px-5 py-4 text-xs text-muted">
                    No direct or indirect internal dependents discovered.
                  </p>
                ) : (
                  [...directList, ...indirectList].map((comp) => (
                    <div key={comp.node_id} className="px-5 py-3.5 text-xs">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <Link
                          to={`/explorer?file=${encodeURIComponent(comp.file_path || '')}&line=${comp.start_line || 1}&from=impact`}
                          onClick={() =>
                            updateImpactCacheUI(activeRepoId, snapshotHash, { scrollY: window.scrollY })
                          }
                          className="font-mono font-medium text-ink hover:text-accent hover:underline"
                        >
                          {comp.qualified_name}
                        </Link>
                        <StatusBadge
                          tone={comp.impact_type === 'direct' ? 'warning' : 'neutral'}
                          label={comp.impact_type === 'direct' ? 'Direct' : `Indirect (step ${comp.depth})`}
                        />
                      </div>
                      {comp.paths?.[0]?.nodes && (
                        <div className="mt-1 font-mono text-[11px] text-muted">
                          {comp.paths[0].nodes.join(' → ')}
                        </div>
                      )}
                    </div>
                  ))
                )}
              </div>
            )}
          </section>

          <section className="rounded-lg border border-border bg-surface">
            <button
              type="button"
              onClick={handleToggleTests}
              className="flex w-full items-center justify-between px-5 py-4 text-left text-sm font-semibold text-ink hover:bg-canvas/50"
            >
              <span>Recommended Tests to Review ({result.relevant_tests?.length || 0})</span>
              {showTests ? (
                <ChevronDown className="h-4 w-4 text-muted" />
              ) : (
                <ChevronRight className="h-4 w-4 text-muted" />
              )}
            </button>

            {showTests && (
              <div className="border-t border-border p-5 text-xs">
                {!result.relevant_tests || result.relevant_tests.length === 0 ? (
                  <p className="text-muted">No matching test files identified statically.</p>
                ) : (
                  <ul className="space-y-2">
                    {result.relevant_tests.map((t, i) => (
                      <li key={i} className="rounded-md border border-border bg-canvas px-3.5 py-2.5">
                        <Link
                          to={`/explorer?file=${encodeURIComponent(t.test_file)}&line=1&from=impact`}
                          onClick={() =>
                            updateImpactCacheUI(activeRepoId, snapshotHash, { scrollY: window.scrollY })
                          }
                          className="font-mono font-medium text-ink hover:text-accent hover:underline"
                        >
                          {t.test_file}
                          {t.test_function ? `::${t.test_function}` : ''}
                        </Link>
                        <p className="mt-1 text-muted">{t.reason}</p>
                      </li>
                    ))}
                  </ul>
                )}
                <p className="mt-3 text-[11px] text-muted">
                  Tests are identified from static references and naming conventions — run your test suite to verify behavior.
                </p>
              </div>
            )}
          </section>
        </div>
      )}
    </div>
  );
}
