import React, { useState } from 'react';
import { Link } from 'react-router-dom';
import { apiClient } from '../api/client';
import { EmptyRepoState, ErrorState } from '../components/StateViews';
import { StatusBadge } from '../components/StatusBadge';
import { useWorkspace } from '../context/WorkspaceContext';
import type { SearchResponse } from '../types/api';

export function SemanticSearchPage() {
  const { activeRepoId, activeRepo } = useWorkspace();

  const [query, setQuery] = useState('');
  const [mode, setMode] = useState<'hybrid' | 'semantic' | 'lexical'>('hybrid');
  const [topK, setTopK] = useState(8);
  const [excludeTests, setExcludeTests] = useState(true);
  const [symbolType, setSymbolType] = useState('');
  const [filePrefix, setFilePrefix] = useState('');
  const [searching, setSearching] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [response, setResponse] = useState<SearchResponse | null>(null);

  if (!activeRepo || activeRepo.status !== 'ready') {
    return <EmptyRepoState />;
  }

  const handleSearch = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!query.trim()) return;
    setSearching(true);
    setError(null);
    try {
      const res = await apiClient.searchCode(activeRepoId, {
        query: query.trim(),
        mode,
        top_k: topK,
        exclude_tests: excludeTests,
        symbol_type: symbolType || null,
        file_path_prefix: filePrefix.trim() || null,
      });
      setResponse(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Semantic search failed');
    } finally {
      setSearching(false);
    }
  };

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-lg font-semibold text-ink">Semantic & Hybrid Code Search</h1>
        <p className="text-sm text-muted">
          Search AST-aligned chunks with Reciprocal Rank Fusion across vector cosine similarity and BM25. Cosine similarity is a relative ranking signal, not a calibrated probability.
        </p>
      </div>

      <form onSubmit={handleSearch} className="rounded-md border border-border bg-surface p-4 space-y-3">
        <div className="flex flex-wrap gap-2">
          <input
            type="text"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search by natural language or symbol (e.g. Where are token signatures verified?)"
            className="min-w-[260px] flex-1 rounded border border-border bg-canvas px-3 py-1.5 text-sm text-ink focus:border-accent focus:outline-none"
            required
          />
          <button
            type="submit"
            disabled={searching}
            className="rounded border border-accent bg-accent px-4 py-1.5 text-xs font-medium text-white hover:bg-accent-hover disabled:opacity-50"
          >
            {searching ? 'Searching...' : 'Search'}
          </button>
        </div>

        <div className="flex flex-wrap items-center gap-3 text-xs text-ink">
          <label className="flex items-center gap-1.5">
            <span className="text-muted">Mode</span>
            <select
              value={mode}
              onChange={(e) => setMode(e.target.value as 'hybrid' | 'semantic' | 'lexical')}
              className="rounded border border-border bg-canvas px-2 py-1"
            >
              <option value="hybrid">Hybrid (RRF)</option>
              <option value="semantic">Semantic (Vector)</option>
              <option value="lexical">Lexical (BM25)</option>
            </select>
          </label>
          <label className="flex items-center gap-1.5">
            <span className="text-muted">Top-K</span>
            <select
              value={topK}
              onChange={(e) => setTopK(Number(e.target.value))}
              className="rounded border border-border bg-canvas px-2 py-1"
            >
              <option value={5}>5</option>
              <option value={8}>8</option>
              <option value={15}>15</option>
            </select>
          </label>
          <select
            aria-label="Symbol type filter"
            value={symbolType}
            onChange={(e) => setSymbolType(e.target.value)}
            className="rounded border border-border bg-canvas px-2 py-1"
          >
            <option value="">All symbol types</option>
            <option value="function">Function</option>
            <option value="method">Method</option>
            <option value="class">Class</option>
            <option value="async_function">Async Function</option>
          </select>
          <input
            type="text"
            value={filePrefix}
            onChange={(e) => setFilePrefix(e.target.value)}
            placeholder="File prefix (e.g. core/)"
            className="w-40 rounded border border-border bg-canvas px-2.5 py-1 text-xs"
          />
          <label className="flex items-center gap-1.5 cursor-pointer">
            <input
              type="checkbox"
              checked={excludeTests}
              onChange={(e) => setExcludeTests(e.target.checked)}
              className="accent-[#526B58]"
            />
            <span>Exclude tests</span>
          </label>
        </div>
      </form>

      {error && <ErrorState message={error} />}

      {response && (
        <div className="space-y-3">
          <div className="flex flex-wrap items-center justify-between text-xs text-muted">
            <span>
              {response.results.length} result(s) via <strong className="text-ink">{response.index_backend}</strong> (
              {response.latency_ms} ms)
            </span>
          </div>

          {response.results.length === 0 ? (
            <div className="rounded-md border border-border bg-surface p-6 text-sm text-muted">
              No matching code chunks exceeded the filter thresholds.
            </div>
          ) : (
            response.results.map((hit) => (
              <article key={hit.chunk_id} className="rounded-md border border-border bg-surface p-4 space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-mono text-xs font-semibold text-muted">#{hit.rank}</span>
                    <Link
                      to={`/explorer?file=${encodeURIComponent(hit.file_path)}&line=${hit.start_line}`}
                      className="font-mono text-xs font-semibold text-accent hover:underline"
                    >
                      {hit.qualified_name}
                    </Link>
                    <StatusBadge tone="neutral" label={hit.symbol_type} />
                  </div>
                  <div className="flex items-center gap-2 font-mono text-[11px] text-muted">
                    <span>
                      {hit.file_path}:L{hit.start_line}-L{hit.end_line}
                    </span>
                    {hit.semantic_similarity !== null && (
                      <span className="rounded border border-border bg-canvas px-1.5 py-0.5 text-ink">
                        cos={hit.semantic_similarity.toFixed(3)}
                      </span>
                    )}
                    {hit.lexical_score !== null && (
                      <span className="rounded border border-border bg-canvas px-1.5 py-0.5 text-ink">
                        bm25={hit.lexical_score.toFixed(2)}
                      </span>
                    )}
                  </div>
                </div>
                <pre className="max-h-52 overflow-x-auto rounded border border-border bg-canvas p-3 font-mono text-xs leading-5 text-ink">
                  {hit.source_excerpt}
                </pre>
              </article>
            ))
          )}
        </div>
      )}
    </div>
  );
}
