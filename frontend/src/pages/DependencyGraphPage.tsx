import { useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { apiClient } from '../api/client';
import { CytoscapeCanvas } from '../components/CytoscapeCanvas';
import { EmptyRepoState, ErrorState, LoadingState } from '../components/StateViews';
import { StatusBadge } from '../components/StatusBadge';
import { useWorkspace } from '../context/WorkspaceContext';
import type { GraphNodeDTO, GraphViewResponse } from '../types/api';

const SAFE_MAX_NODES = 120;
const DEFAULT_RELATIONSHIPS = ['IMPORTS', 'CALLS', 'INHERITS'];

export function DependencyGraphPage() {
  const { activeRepoId, activeRepo } = useWorkspace();
  const navigate = useNavigate();

  const [viewMode, setViewMode] = useState<'file' | 'symbol'>('file');
  const [highlightCycles, setHighlightCycles] = useState(true);
  const [layoutName, setLayoutName] = useState<'cose' | 'breadthfirst' | 'concentric'>('cose');
  const [search, setSearch] = useState('');
  const [selectedNode, setSelectedNode] = useState<GraphNodeDTO | null>(null);
  const [graphData, setGraphData] = useState<GraphViewResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!activeRepoId || activeRepo?.status !== 'ready') return;
    let cancelled = false;
    setLoading(true);
    setError(null);
    apiClient
      .getGraph(activeRepoId, {
        view: viewMode,
        relationships: DEFAULT_RELATIONSHIPS,
        search,
        maxNodes: SAFE_MAX_NODES,
        includeContainment: false,
      })
      .then((res) => {
        if (!cancelled) {
          setGraphData(res);
          setSelectedNode(null);
        }
      })
      .catch((err) => {
        if (!cancelled) setError(err instanceof Error ? err.message : 'Unable to load dependencies');
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [activeRepoId, activeRepo?.status, viewMode, search]);

  const nodeById = useMemo(() => {
    const map = new Map<string, GraphNodeDTO>();
    (graphData?.nodes || []).forEach((n) => map.set(n.id, n));
    return map;
  }, [graphData]);

  const nodeRelations = useMemo(() => {
    if (!selectedNode || !graphData) return { dependsOn: [], usedBy: [] };
    const dependsOn: string[] = [];
    const usedBy: string[] = [];
    for (const edge of graphData.edges) {
      if (edge.source === selectedNode.id) {
        const tgt = nodeById.get(edge.target);
        dependsOn.push(tgt?.qualified_name || tgt?.name || edge.target);
      }
      if (edge.target === selectedNode.id) {
        const src = nodeById.get(edge.source);
        usedBy.push(src?.qualified_name || src?.name || edge.source);
      }
    }
    return {
      dependsOn: Array.from(new Set(dependsOn)),
      usedBy: Array.from(new Set(usedBy)),
    };
  }, [selectedNode, graphData, nodeById]);

  if (!activeRepo || activeRepo.status !== 'ready') {
    return <EmptyRepoState />;
  }

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-ink">Dependencies</h1>
          <p className="mt-1 text-sm text-muted">
            Interactive map of how files and components rely on each other. Click any node to inspect connections.
          </p>
        </div>

        {graphData?.truncated && (
          <StatusBadge
            tone="warning"
            label={`Showing ${graphData.returned_nodes} most connected nodes (filter with search to focus)`}
          />
        )}
      </div>

      {/* Focused toolbar */}
      <div className="flex flex-wrap items-center gap-3 rounded-lg border border-border bg-surface p-3 text-xs">
        <div className="flex rounded-md border border-border bg-canvas p-0.5">
          <button
            type="button"
            onClick={() => setViewMode('file')}
            className={`rounded px-3 py-1.5 font-medium transition-colors ${
              viewMode === 'file' ? 'bg-ink text-white' : 'text-muted hover:text-ink'
            }`}
          >
            Files
          </button>
          <button
            type="button"
            onClick={() => setViewMode('symbol')}
            className={`rounded px-3 py-1.5 font-medium transition-colors ${
              viewMode === 'symbol' ? 'bg-ink text-white' : 'text-muted hover:text-ink'
            }`}
          >
            Components
          </button>
        </div>

        <input
          type="text"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          placeholder="Search node..."
          className="w-56 rounded-md border border-border bg-canvas px-3 py-1.5 text-xs text-ink focus:border-accent focus:outline-none"
        />

        <select
          aria-label="Graph layout"
          value={layoutName}
          onChange={(e) => setLayoutName(e.target.value as 'cose' | 'breadthfirst' | 'concentric')}
          className="rounded-md border border-border bg-canvas px-2.5 py-1.5 text-xs text-ink focus:border-accent focus:outline-none"
        >
          <option value="cose">Force Layout</option>
          <option value="breadthfirst">Hierarchy Layout</option>
          <option value="concentric">Concentric Layout</option>
        </select>

        <label className="ml-auto flex items-center gap-2 text-ink cursor-pointer">
          <input
            type="checkbox"
            checked={highlightCycles}
            onChange={(e) => setHighlightCycles(e.target.checked)}
            className="accent-[#B86A4B]"
          />
          <span>Highlight Circular Dependencies</span>
        </label>
      </div>

      {error && <ErrorState message={error} />}
      {loading && !graphData ? (
        <LoadingState message="Building dependency map..." />
      ) : (
        graphData && (
          <div className="relative">
            {graphData.nodes.length === 0 ? (
              <div className="rounded-lg border border-border bg-surface p-12 text-center text-sm text-muted">
                No dependencies match the current search.
              </div>
            ) : (
              <div className="grid grid-cols-1 gap-5 xl:grid-cols-12">
                <div className={selectedNode ? 'xl:col-span-8' : 'xl:col-span-12'}>
                  <CytoscapeCanvas
                    nodes={graphData.nodes}
                    edges={graphData.edges}
                    selectedNodeId={selectedNode?.id || null}
                    highlightCycles={highlightCycles}
                    layoutName={layoutName}
                    onSelectNode={setSelectedNode}
                    heightClass="h-[580px]"
                  />
                </div>

                {selectedNode && (
                  <aside className="rounded-lg border border-border bg-surface p-5 text-xs xl:col-span-4 space-y-4">
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0">
                        <div className="text-[11px] font-medium uppercase tracking-wide text-muted">
                          Selected Component
                        </div>
                        <div className="mt-1 break-all font-mono text-sm font-semibold text-ink">
                          {selectedNode.qualified_name || selectedNode.name}
                        </div>
                      </div>
                      <button
                        type="button"
                        onClick={() => setSelectedNode(null)}
                        className="rounded px-1.5 py-0.5 text-muted hover:bg-subtle hover:text-ink"
                      >
                        Close
                      </button>
                    </div>

                    {selectedNode.in_cycle && (
                      <StatusBadge tone="danger" label="Part of a circular dependency" />
                    )}

                    <div>
                      <div className="font-semibold text-ink">
                        Depends on ({nodeRelations.dependsOn.length})
                      </div>
                      {nodeRelations.dependsOn.length === 0 ? (
                        <p className="mt-1 text-muted">No outgoing internal dependencies shown.</p>
                      ) : (
                        <ul className="mt-1.5 max-h-36 space-y-1 overflow-y-auto">
                          {nodeRelations.dependsOn.map((name) => (
                            <li
                              key={name}
                              className="truncate rounded border border-border bg-canvas px-2.5 py-1 font-mono text-[11px] text-ink"
                            >
                              {name}
                            </li>
                          ))}
                        </ul>
                      )}
                    </div>

                    <div>
                      <div className="font-semibold text-ink">
                        Used by ({nodeRelations.usedBy.length})
                      </div>
                      {nodeRelations.usedBy.length === 0 ? (
                        <p className="mt-1 text-muted">No incoming internal dependents shown.</p>
                      ) : (
                        <ul className="mt-1.5 max-h-36 space-y-1 overflow-y-auto">
                          {nodeRelations.usedBy.map((name) => (
                            <li
                              key={name}
                              className="truncate rounded border border-border bg-canvas px-2.5 py-1 font-mono text-[11px] text-ink"
                            >
                              {name}
                            </li>
                          ))}
                        </ul>
                      )}
                    </div>

                    <div className="flex flex-col gap-2 border-t border-border pt-3">
                      <button
                        type="button"
                        onClick={() =>
                          navigate(
                            `/impact?target=${encodeURIComponent(
                              selectedNode.qualified_name || selectedNode.file_path || selectedNode.id,
                            )}`,
                          )
                        }
                        className="rounded-md border border-accent bg-accent px-3 py-2 font-medium text-white transition-colors hover:bg-accent-hover"
                      >
                        Check Change Impact
                      </button>
                      {selectedNode.file_path && (
                        <button
                          type="button"
                          onClick={() =>
                            navigate(
                              `/explorer?file=${encodeURIComponent(selectedNode.file_path || '')}&line=${
                                selectedNode.start_line || 1
                              }`,
                            )
                          }
                          className="rounded-md border border-border bg-surface px-3 py-2 font-medium text-ink hover:bg-subtle"
                        >
                          Open in Explore Code
                        </button>
                      )}
                    </div>
                  </aside>
                )}
              </div>
            )}
          </div>
        )
      )}
    </div>
  );
}
