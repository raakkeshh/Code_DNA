import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import {
  Activity,
  ArrowLeft,
  ChevronDown,
  ChevronRight,
  FileCode2,
  Folder,
  GitBranch,
  PanelRightClose,
  PanelRightOpen,
  Search,
} from 'lucide-react';
import { apiClient } from '../api/client';
import { EmptyRepoState, ErrorState, LoadingState } from '../components/StateViews';
import { useWorkspace } from '../context/WorkspaceContext';
import type { FileDetailResponse, FileItem, SearchResponse } from '../types/api';
import { highlightPythonLine } from '../utils/pythonHighlight';

interface DirTreeNode {
  name: string;
  path: string;
  isDir: boolean;
  children: DirTreeNode[];
  file?: FileItem;
}

function buildDirectoryTree(files: FileItem[]): DirTreeNode[] {
  const root: DirTreeNode = { name: '', path: '', isDir: true, children: [] };
  for (const file of files) {
    const parts = file.file_path.split('/');
    let current = root;
    parts.forEach((part, idx) => {
      const isLast = idx === parts.length - 1;
      const partialPath = parts.slice(0, idx + 1).join('/');
      let child = current.children.find((c) => c.name === part && c.isDir === !isLast);
      if (!child) {
        child = {
          name: part,
          path: partialPath,
          isDir: !isLast,
          children: [],
          file: isLast ? file : undefined,
        };
        current.children.push(child);
      }
      current = child;
    });
  }
  const sortNodes = (nodes: DirTreeNode[]) => {
    nodes.sort((a, b) => (a.isDir === b.isDir ? a.name.localeCompare(b.name) : a.isDir ? -1 : 1));
    nodes.forEach((n) => sortNodes(n.children));
  };
  sortNodes(root.children);
  return root.children;
}

export function CodeExplorerPage() {
  const { activeRepoId, activeRepo, getImpactCache } = useWorkspace();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const requestedFile = searchParams.get('file') || '';
  const requestedLine = Number(searchParams.get('line') || '0');
  const fromImpact = searchParams.get('from') === 'impact';
  const hasImpactCache = Boolean(
    activeRepoId && getImpactCache(activeRepoId, activeRepo?.snapshot_hash || ''),
  );
  const searchMode = activeRepo?.stats?.search_mode;
  const isLexicalOnly = searchMode === 'lexical_only' || searchMode === 'lexical_fallback';

  const [files, setFiles] = useState<FileItem[]>([]);
  const [searchInput, setSearchInput] = useState('');
  const [semanticHits, setSemanticHits] = useState<SearchResponse['results'] | null>(null);
  const [searchingSemantic, setSearchingSemantic] = useState(false);
  const [expandedDirs, setExpandedDirs] = useState<Set<string>>(new Set());
  const [selectedFile, setSelectedFile] = useState<string>('');
  const [detail, setDetail] = useState<FileDetailResponse | null>(null);
  const [detailsOpen, setDetailsOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const highlightedLineRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!activeRepoId || activeRepo?.status !== 'ready') return;
    let cancelled = false;
    setLoading(true);
    setSemanticHits(null);
    apiClient
      .listFiles(activeRepoId)
      .then((fileRes) => {
        if (cancelled) return;
        setFiles(fileRes.files);
        const dirs = new Set<string>();
        fileRes.files.forEach((f) => {
          const parts = f.file_path.split('/');
          for (let i = 1; i < parts.length; i += 1) {
            dirs.add(parts.slice(0, i).join('/'));
          }
        });
        setExpandedDirs(dirs);
        const initialFile =
          requestedFile && fileRes.files.some((f) => f.file_path === requestedFile)
            ? requestedFile
            : fileRes.files[0]?.file_path || '';
        setSelectedFile(initialFile);
      })
      .catch((err) => {
        if (!cancelled) setError(err instanceof Error ? err.message : 'Unable to load files');
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [activeRepoId, activeRepo?.status, requestedFile]);

  useEffect(() => {
    if (!activeRepoId || !selectedFile || activeRepo?.status !== 'ready') return;
    let cancelled = false;
    apiClient
      .getFileDetail(activeRepoId, selectedFile)
      .then((res) => {
        if (!cancelled) setDetail(res);
      })
      .catch((err) => {
        if (!cancelled) setError(err instanceof Error ? err.message : 'Unable to load file source');
      });
    return () => {
      cancelled = true;
    };
  }, [activeRepoId, selectedFile, activeRepo?.status]);

  useEffect(() => {
    if (!detail || !requestedLine || requestedLine <= 0) return;
    if (typeof highlightedLineRef.current?.scrollIntoView === 'function') {
      highlightedLineRef.current.scrollIntoView({ behavior: 'smooth', block: 'center' });
    }
  }, [detail, requestedLine]);

  const filteredFiles = useMemo(() => {
    const q = searchInput.trim().toLowerCase();
    if (!q) return files;
    return files.filter((f) => f.file_path.toLowerCase().includes(q));
  }, [files, searchInput]);

  const tree = useMemo(() => buildDirectoryTree(filteredFiles), [filteredFiles]);

  if (!activeRepo || activeRepo.status !== 'ready') {
    return <EmptyRepoState />;
  }
  if (loading && files.length === 0) return <LoadingState message="Loading source files..." />;
  if (error) return <ErrorState message={error} />;

  const toggleDir = (path: string) => {
    setExpandedDirs((prev) => {
      const next = new Set(prev);
      if (next.has(path)) next.delete(path);
      else next.add(path);
      return next;
    });
  };

  const openFileAtLine = (filePath: string, line = 1) => {
    setSelectedFile(filePath);
    setSearchParams({ file: filePath, line: String(line) });
  };

  const handleSemanticSearch = async (e: React.FormEvent) => {
    e.preventDefault();
    const q = searchInput.trim();
    if (!q) {
      setSemanticHits(null);
      return;
    }
    setSearchingSemantic(true);
    try {
      const res = await apiClient.searchCode(activeRepoId, {
        query: q,
        mode: isLexicalOnly ? 'lexical' : 'hybrid',
        top_k: 8,
        exclude_tests: false,
      });
      setSemanticHits(res.results);
    } catch {
      setSemanticHits([]);
    } finally {
      setSearchingSemantic(false);
    }
  };

  const renderTree = (nodes: DirTreeNode[], depth = 0): React.ReactNode =>
    nodes.map((node) => {
      if (node.isDir) {
        const isOpen = expandedDirs.has(node.path) || Boolean(searchInput.trim());
        return (
          <div key={node.path}>
            <button
              type="button"
              onClick={() => toggleDir(node.path)}
              style={{ paddingLeft: `${depth * 12 + 8}px` }}
              className="flex w-full items-center gap-1.5 rounded-md py-1 pr-2 text-left text-xs text-ink hover:bg-subtle/70"
            >
              {isOpen ? (
                <ChevronDown className="h-3.5 w-3.5 text-muted" />
              ) : (
                <ChevronRight className="h-3.5 w-3.5 text-muted" />
              )}
              <Folder className="h-3.5 w-3.5 text-accent" />
              <span className="truncate font-medium">{node.name}</span>
            </button>
            {isOpen && renderTree(node.children, depth + 1)}
          </div>
        );
      }
      const active = node.path === selectedFile;
      return (
        <button
          key={node.path}
          type="button"
          onClick={() => openFileAtLine(node.path, 1)}
          style={{ paddingLeft: `${depth * 12 + 22}px` }}
          className={`flex w-full items-center gap-1.5 rounded-md py-1.5 pr-2 text-left text-xs transition-colors ${
            active ? 'bg-ink font-medium text-white' : 'text-ink hover:bg-subtle/70'
          }`}
        >
          <FileCode2 className="h-3.5 w-3.5 shrink-0" />
          <span className="truncate font-mono">{node.name}</span>
        </button>
      );
    });

  const sourceLines = detail ? detail.source_code.split(/\r?\n/) : [];

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-ink">Explore Code</h1>
          <p className="mt-1 text-sm text-muted">
            Read source files, search by name or behavior, and jump straight to dependencies or impact checks.
          </p>
        </div>
        {(fromImpact || hasImpactCache) && (
          <button
            type="button"
            onClick={() => navigate('/impact')}
            className="inline-flex items-center gap-1.5 rounded-md border border-border bg-surface px-3 py-1.5 text-xs font-medium text-ink hover:bg-subtle transition-colors"
          >
            <ArrowLeft className="h-3.5 w-3.5 text-accent" />
            Back to Change Impact
          </button>
        )}
      </div>

      <div className="grid grid-cols-1 gap-5 lg:grid-cols-12">
        {/* Left: Searchable File Tree + Integrated Semantic Search */}
        <aside className="space-y-3 lg:col-span-3">
          <form onSubmit={handleSemanticSearch} className="rounded-lg border border-border bg-surface p-3 space-y-2.5">
            <div className="relative flex items-center">
              <Search className="pointer-events-none absolute left-2.5 h-3.5 w-3.5 text-muted" />
              <input
                type="text"
                value={searchInput}
                onChange={(e) => {
                  setSearchInput(e.target.value);
                  if (!e.target.value.trim()) setSemanticHits(null);
                }}
                placeholder={
                  isLexicalOnly
                    ? 'Filter files or search by keywords...'
                    : 'Search files or ask what code does...'
                }
                className="w-full rounded-md border border-border bg-canvas py-1.5 pl-8 pr-2 text-xs text-ink focus:border-accent focus:outline-none"
              />
            </div>

            {searchInput.trim() && (
              <div className="flex items-center justify-between text-[11px]">
                <button
                  type="submit"
                  disabled={searchingSemantic}
                  className="font-medium text-accent hover:underline disabled:opacity-50"
                >
                  {searchingSemantic
                    ? 'Searching codebase...'
                    : isLexicalOnly
                      ? 'Search by keywords (Enter)'
                      : 'Search by behavior (Enter)'}
                </button>
                {semanticHits !== null && (
                  <button
                    type="button"
                    onClick={() => setSemanticHits(null)}
                    className="text-muted hover:text-ink"
                  >
                    Show files
                  </button>
                )}
              </div>
            )}
          </form>

          {semanticHits !== null ? (
            <div className="rounded-lg border border-border bg-surface p-3">
              <div className="mb-2 text-xs font-semibold text-ink">
                Matches ({semanticHits.length})
              </div>
              {semanticHits.length === 0 ? (
                <p className="text-xs text-muted">No matching code snippets found.</p>
              ) : (
                <div className="max-h-[520px] space-y-2 overflow-y-auto">
                  {semanticHits.map((hit) => (
                    <button
                      key={hit.chunk_id}
                      type="button"
                      onClick={() => openFileAtLine(hit.file_path, hit.start_line)}
                      className="block w-full rounded-md border border-border bg-canvas p-2.5 text-left transition-colors hover:border-accent"
                    >
                      <div className="truncate font-mono text-[11px] font-semibold text-ink">
                        {hit.qualified_name}
                      </div>
                      <div className="mt-0.5 font-mono text-[10px] text-muted">
                        {hit.file_path}:L{hit.start_line}
                      </div>
                    </button>
                  ))}
                </div>
              )}
            </div>
          ) : (
            <div className="rounded-lg border border-border bg-surface p-2.5">
              <div className="max-h-[560px] overflow-y-auto">{renderTree(tree)}</div>
            </div>
          )}
        </aside>

        {/* Center: Clean Source Viewer */}
        <section
          className={`overflow-hidden rounded-lg border border-border bg-surface ${
            detailsOpen ? 'lg:col-span-6' : 'lg:col-span-9'
          }`}
        >
          {!detail ? (
            <p className="p-8 text-sm text-muted">Select a file on the left to read its source code.</p>
          ) : (
            <>
              <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border bg-canvas px-4 py-2.5 text-xs">
                <span className="truncate font-mono font-medium text-ink" title={detail.file_path}>
                  {detail.file_path}
                </span>
                <div className="flex items-center gap-2">
                  <Link
                    to={`/impact?target=${encodeURIComponent(detail.file_path)}`}
                    className="inline-flex items-center gap-1 rounded-md border border-border bg-surface px-2.5 py-1 text-[11px] font-medium text-ink hover:border-accent hover:text-accent"
                  >
                    <Activity className="h-3 w-3" />
                    <span>Check Impact</span>
                  </Link>
                  <Link
                    to="/graph"
                    className="inline-flex items-center gap-1 rounded-md border border-border bg-surface px-2.5 py-1 text-[11px] font-medium text-ink hover:border-accent hover:text-accent"
                  >
                    <GitBranch className="h-3 w-3" />
                    <span>Dependencies</span>
                  </Link>
                  <button
                    type="button"
                    onClick={() => setDetailsOpen((o) => !o)}
                    className="inline-flex items-center gap-1 rounded-md border border-border bg-surface px-2.5 py-1 text-[11px] font-medium text-ink hover:bg-subtle"
                  >
                    {detailsOpen ? (
                      <>
                        <PanelRightClose className="h-3 w-3" />
                        <span>Hide Details</span>
                      </>
                    ) : (
                      <>
                        <PanelRightOpen className="h-3 w-3" />
                        <span>Details</span>
                      </>
                    )}
                  </button>
                </div>
              </div>

              <div className="max-h-[640px] overflow-auto bg-surface p-3 font-mono text-xs leading-6">
                {sourceLines.map((line, idx) => {
                  const lineNo = idx + 1;
                  const highlighted = requestedLine > 0 && lineNo === requestedLine;
                  return (
                    <div
                      key={lineNo}
                      ref={highlighted ? highlightedLineRef : undefined}
                      className={`flex gap-4 px-2 ${highlighted ? 'bg-[#FAF3E6]' : 'hover:bg-canvas/70'}`}
                    >
                      <span className="w-8 shrink-0 select-none text-right tabular-nums text-muted">
                        {lineNo}
                      </span>
                      <pre className="whitespace-pre text-ink">{highlightPythonLine(line)}</pre>
                    </div>
                  );
                })}
              </div>
            </>
          )}
        </section>

        {/* Right: Optional Collapsible Contextual Details */}
        {detailsOpen && detail && (
          <aside className="space-y-4 lg:col-span-3">
            <div className="rounded-lg border border-border bg-surface p-4 text-xs">
              <div className="font-semibold text-ink">
                Functions & Methods ({detail.functions.length})
              </div>
              <div className="mt-2.5 max-h-60 space-y-2 overflow-y-auto">
                {detail.functions.map((fn) => (
                  <div
                    key={`${fn.qualified_name}-${fn.start_line}`}
                    className="rounded-md border border-border bg-canvas p-2.5"
                  >
                    <button
                      type="button"
                      onClick={() => openFileAtLine(detail.file_path, fn.start_line)}
                      className="block w-full truncate text-left font-mono text-[11px] font-medium text-ink hover:text-accent"
                      title={fn.qualified_name}
                    >
                      {fn.name}({fn.parameters.map((p) => p.name).join(', ')})
                    </button>
                    <div className="mt-1 flex items-center justify-between text-[10px] text-muted">
                      <span>Lines {fn.start_line}–{fn.end_line}</span>
                      <Link
                        to={`/impact?target=${encodeURIComponent(fn.qualified_name)}`}
                        className="font-medium text-accent hover:underline"
                      >
                        Impact
                      </Link>
                    </div>
                  </div>
                ))}
                {detail.functions.length === 0 && (
                  <p className="text-muted">No functions in this file.</p>
                )}
              </div>
            </div>

            <div className="rounded-lg border border-border bg-surface p-4 text-xs">
              <div className="font-semibold text-ink">Related Dependencies</div>
              <div className="mt-2 max-h-56 space-y-1.5 overflow-y-auto text-[11px]">
                {detail.outgoing_dependencies.slice(0, 12).map((edge, idx) => (
                  <div key={idx} className="truncate rounded border border-border bg-canvas px-2.5 py-1.5">
                    <span className="text-muted">Uses </span>
                    <span className="font-mono text-ink">{String(edge.target_label || edge.target)}</span>
                  </div>
                ))}
                {detail.incoming_dependencies.slice(0, 12).map((edge, idx) => (
                  <div key={`in-${idx}`} className="truncate rounded border border-border bg-canvas px-2.5 py-1.5">
                    <span className="text-muted">Used by </span>
                    <span className="font-mono text-ink">{String(edge.source_label || edge.source)}</span>
                  </div>
                ))}
                {detail.incoming_dependencies.length === 0 &&
                  detail.outgoing_dependencies.length === 0 && (
                    <p className="text-muted">No internal file dependencies recorded.</p>
                  )}
              </div>
            </div>
          </aside>
        )}
      </div>
    </div>
  );
}
