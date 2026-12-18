import React, { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  Check,
  ChevronDown,
  ChevronRight,
  Copy,
  Loader2,
  Plus,
  RotateCcw,
  Send,
  Square,
} from 'lucide-react';
import { ApiError, apiClient } from '../api/client';
import { MarkdownAnswer } from '../components/MarkdownAnswer';
import { EmptyRepoState, ErrorState } from '../components/StateViews';
import { useWorkspace } from '../context/WorkspaceContext';
import type { RAGResponse } from '../types/api';

const SUGGESTED_QUESTIONS = [
  'How is this codebase structured overall?',
  'Which files have the highest maintenance complexity?',
  'What happens if the core service or validation logic changes?',
  'Where should I start reading to understand the main workflow?',
];

function formatFriendlyAssistantError(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.status === 429) {
      return 'Too many requests right now. Please wait a moment and try again.';
    }
    if (err.status >= 500 || err.status === 403) {
      return 'The assistant is temporarily unavailable.';
    }
    const clean = err.message.trim();
    if (clean && !clean.startsWith('Request failed (HTTP')) {
      return clean;
    }
    return 'Unable to connect to the assistant. Please try again.';
  }
  return 'Unable to connect to the assistant. Please try again.';
}

export function AIAssistantPage({
  enableStreaming = false,
}: {
  enableStreaming?: boolean;
} = {}) {
  const { activeRepoId, activeRepo, getChatCache, saveChatCache, clearChatCacheForRepo } =
    useWorkspace();
  const snapshotHash = activeRepo?.snapshot_hash || '';
  const scopeKey = `${activeRepoId}::${snapshotHash}`;

  const [question, setQuestion] = useState('');
  const [asking, setAsking] = useState(false);
  const [streamingQuestion, setStreamingQuestion] = useState('');
  const [streamingAnswer, setStreamingAnswer] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [lastSubmitted, setLastSubmitted] = useState('');
  const [history, setHistory] = useState<RAGResponse[]>([]);
  const [copiedIdx, setCopiedIdx] = useState<number | null>(null);
  const [expandedSources, setExpandedSources] = useState<Record<number, boolean>>({});
  const abortRef = useRef<AbortController | null>(null);
  const mountedRef = useRef(true);
  const activeScopeRef = useRef(scopeKey);
  const hydratedScopeRef = useRef<string>('');
  const latestStateRef = useRef({
    history,
    question,
    lastSubmitted,
    error,
    expandedSources,
    scrollY: 0,
  });

  latestStateRef.current = {
    history,
    question,
    lastSubmitted,
    error,
    expandedSources,
    scrollY: typeof window !== 'undefined' ? window.scrollY : latestStateRef.current.scrollY,
  };

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      const currentScope = activeScopeRef.current;
      const [repoId, snap = ''] = currentScope.split('::');
      const cur = latestStateRef.current;
      if (
        repoId &&
        hydratedScopeRef.current === currentScope &&
        (cur.history.length > 0 || cur.question || cur.lastSubmitted || cur.error)
      ) {
        saveChatCache({
          repoId,
          snapshotHash: snap,
          history: cur.history,
          question: cur.question,
          lastSubmitted: cur.lastSubmitted,
          error: cur.error,
          expandedSources: cur.expandedSources,
          scrollY: typeof window !== 'undefined' ? window.scrollY : cur.scrollY,
        });
      }
    };
  }, [saveChatCache]);

  // Hydrate conversation state when opening Ask CodeDNA or switching repository/snapshot
  useEffect(() => {
    activeScopeRef.current = scopeKey;
    hydratedScopeRef.current = '';

    if (!activeRepoId) {
      setHistory([]);
      setQuestion('');
      setLastSubmitted('');
      setError(null);
      setExpandedSources({});
      setAsking(false);
      return;
    }

    const cached = getChatCache(activeRepoId, snapshotHash);
    if (cached) {
      setHistory(cached.history);
      setQuestion(cached.question);
      setLastSubmitted(cached.lastSubmitted);
      setError(cached.error);
      setExpandedSources(cached.expandedSources);
      hydratedScopeRef.current = scopeKey;
      if (cached.scrollY > 0 && typeof window !== 'undefined' && typeof window.scrollTo === 'function') {
        window.requestAnimationFrame(() => {
          window.scrollTo({ top: cached.scrollY });
        });
      }
    } else {
      setHistory([]);
      setQuestion('');
      setLastSubmitted('');
      setError(null);
      setExpandedSources({});
      hydratedScopeRef.current = scopeKey;
    }
    setAsking(false);
  }, [activeRepoId, snapshotHash, scopeKey, getChatCache]);

  // Sync chat changes into in-memory workspace cache so navigation preserves conversation
  useEffect(() => {
    if (!activeRepoId || hydratedScopeRef.current !== scopeKey) return;
    if (history.length === 0 && !question && !lastSubmitted && !error) {
      return;
    }
    saveChatCache({
      repoId: activeRepoId,
      snapshotHash,
      history,
      question,
      lastSubmitted,
      error,
      expandedSources,
      scrollY: typeof window !== 'undefined' ? window.scrollY : 0,
    });
  }, [
    activeRepoId,
    snapshotHash,
    scopeKey,
    history,
    question,
    lastSubmitted,
    error,
    expandedSources,
    saveChatCache,
  ]);

  if (!activeRepo || activeRepo.status !== 'ready') {
    return <EmptyRepoState />;
  }

  const submitQuestion = async (qText: string) => {
    const trimmed = qText.trim();
    if (!trimmed) return;

    const reqRepoId = activeRepoId;
    const reqSnap = snapshotHash;
    const reqScope = `${reqRepoId}::${reqSnap}`;

    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    let timedOut = false;
    let stoppedByUser = false;
    const timeoutId = window.setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, 90_000);

    setAsking(true);
    setStreamingQuestion(trimmed);
    setStreamingAnswer('');
    setError(null);
    setLastSubmitted(trimmed);

    try {
      const sMode = activeRepo.stats?.search_mode;
      const isLexical = sMode === 'lexical_only' || sMode === 'lexical_fallback';
      const askPayload = {
        question: trimmed,
        search_mode: (isLexical ? 'lexical' : 'hybrid') as 'lexical' | 'hybrid',
        use_history: true,
      };
      const res = enableStreaming
        ? await apiClient.streamAskAssistant(reqRepoId, askPayload, {
            signal: controller.signal,
            onChunk: (chunk) => {
              if (mountedRef.current && activeScopeRef.current === reqScope) {
                setStreamingAnswer((prev) => prev + chunk);
              }
            },
          })
        : await apiClient.askAssistant(reqRepoId, askPayload, controller.signal);
      const existing = getChatCache(reqRepoId, reqSnap);
      const nextHistory = [...(existing ? existing.history : latestStateRef.current.history), res];
      saveChatCache({
        repoId: reqRepoId,
        snapshotHash: reqSnap,
        history: nextHistory,
        question: '',
        lastSubmitted: trimmed,
        error: null,
        expandedSources: existing ? existing.expandedSources : latestStateRef.current.expandedSources,
        scrollY: typeof window !== 'undefined' ? window.scrollY : 0,
      });

      if (mountedRef.current && activeScopeRef.current === reqScope) {
        setHistory(nextHistory);
        setQuestion('');
        setStreamingQuestion('');
        setStreamingAnswer('');
      }
    } catch (err) {
      if ((err instanceof DOMException || err instanceof Error) && err.name === 'AbortError') {
        if (!timedOut) {
          stoppedByUser = true;
          return;
        }
      }
      const message = timedOut
        ? 'Unable to connect to the assistant. Please try again.'
        : formatFriendlyAssistantError(err);
      const existing = getChatCache(reqRepoId, reqSnap);
      saveChatCache({
        repoId: reqRepoId,
        snapshotHash: reqSnap,
        history: existing ? existing.history : latestStateRef.current.history,
        question: existing ? existing.question : latestStateRef.current.question,
        lastSubmitted: trimmed,
        error: message,
        expandedSources: existing ? existing.expandedSources : latestStateRef.current.expandedSources,
        scrollY: typeof window !== 'undefined' ? window.scrollY : 0,
      });
      if (mountedRef.current && activeScopeRef.current === reqScope) {
        setError(message);
        setStreamingQuestion('');
        setStreamingAnswer('');
      }
    } finally {
      window.clearTimeout(timeoutId);
      if (abortRef.current === controller) {
        abortRef.current = null;
      }
      if (stoppedByUser || mountedRef.current) {
        setAsking(false);
        setStreamingQuestion('');
        setStreamingAnswer('');
      }
    }
  };

  const handleStop = () => {
    abortRef.current?.abort();
    abortRef.current = null;
    setAsking(false);
    setStreamingQuestion('');
    setStreamingAnswer('');
  };

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    void submitQuestion(question);
  };

  const handleCopy = async (text: string, idx: number) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedIdx(idx);
      window.setTimeout(() => setCopiedIdx(null), 1800);
    } catch {
      // Ignore clipboard unavailability in headless environments
    }
  };

  const toggleSources = (idx: number) => {
    setExpandedSources((prev) => ({ ...prev, [idx]: !prev[idx] }));
  };

  return (
    <div className="mx-auto flex max-w-3xl flex-col space-y-6">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-ink">Ask CodeDNA</h1>
          <p className="mt-1 text-sm text-muted">
            Ask questions about <span className="font-medium text-ink">{activeRepo.name}</span> backed by source citations.
            {(activeRepo.stats?.search_mode === 'lexical_only' ||
              activeRepo.stats?.search_mode === 'lexical_fallback') && (
              <span className="ml-2 text-xs text-muted">(Lexical BM25 retrieval active)</span>
            )}
          </p>
        </div>

        {history.length > 0 && (
          <button
            type="button"
            onClick={() => {
              handleStop();
              setHistory([]);
              setQuestion('');
              setLastSubmitted('');
              setError(null);
              setExpandedSources({});
              clearChatCacheForRepo(activeRepoId);
            }}
            className="inline-flex items-center gap-1.5 rounded-md border border-border bg-surface px-3 py-1.5 text-xs font-medium text-ink hover:bg-subtle"
          >
            <Plus className="h-3.5 w-3.5" />
            <span>New conversation</span>
          </button>
        )}
      </div>

      {/* Empty Conversation State with concise starter prompts */}
      {history.length === 0 && !asking && (
        <div className="rounded-lg border border-border bg-surface p-6">
          <div className="text-sm font-medium text-ink">Suggested questions</div>
          <div className="mt-3 grid grid-cols-1 gap-2 sm:grid-cols-2">
            {SUGGESTED_QUESTIONS.map((prompt) => (
              <button
                key={prompt}
                type="button"
                onClick={() => void submitQuestion(prompt)}
                className="rounded-md border border-border bg-canvas px-3.5 py-2.5 text-left text-xs text-ink transition-colors hover:border-accent"
              >
                {prompt}
              </button>
            ))}
          </div>
        </div>
      )}

      {/* Conversation Messages */}
      {history.length > 0 && (
        <div className="space-y-5">
          {history.map((turn, idx) => {
            const hasFallbackError = Boolean(turn.provider_metadata?.error);
            const sourcesOpen = Boolean(expandedSources[idx]);
            const sourceCount = turn.evidence_items?.length || 0;
            const citations = turn.citations || [];

            return (
              <div key={`${idx}-${turn.question}`} className="space-y-3">
                {/* User Message */}
                <div className="flex justify-end">
                  <div className="max-w-[85%] rounded-lg bg-ink px-4 py-2.5 text-sm text-white">
                    {turn.question}
                  </div>
                </div>

                {/* Assistant Message */}
                <div className="rounded-lg border border-border bg-surface p-5 space-y-4">
                  {hasFallbackError && (
                    <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-[#E6CFA8] bg-[#FAF3E6] px-3.5 py-2 text-xs text-warning">
                      <span>
                        Live AI generation is temporarily unavailable. Showing relevant source sections found in your repository instead.
                      </span>
                      <button
                        type="button"
                        onClick={() => void submitQuestion(turn.question)}
                        disabled={asking}
                        className="inline-flex items-center gap-1 rounded border border-warning bg-surface px-2.5 py-1 font-medium text-warning hover:bg-canvas"
                      >
                        <RotateCcw className="h-3 w-3" />
                        <span>Retry</span>
                      </button>
                    </div>
                  )}

                  <MarkdownAnswer content={turn.answer} citations={citations} />

                  {/* Compact Citations, Collapsible Sources & Copy */}
                  <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border pt-3 text-xs">
                    <div className="flex flex-wrap items-center gap-1.5">
                      {citations.map((cit) => (
                        <Link
                          key={`${cit.evidence_id}-${cit.file_path}-${cit.start_line}`}
                          to={`/explorer?file=${encodeURIComponent(cit.file_path)}&line=${cit.start_line || 1}`}
                          className="rounded-md border border-border bg-canvas px-2 py-0.5 font-mono text-[11px] text-accent hover:border-accent"
                        >
                          {cit.file_path}:{cit.start_line}
                        </Link>
                      ))}

                      {sourceCount > 0 && (
                        <button
                          type="button"
                          onClick={() => toggleSources(idx)}
                          className="inline-flex items-center gap-1 rounded-md px-2 py-0.5 text-[11px] font-medium text-muted hover:bg-subtle hover:text-ink"
                        >
                          {sourcesOpen ? (
                            <ChevronDown className="h-3 w-3" />
                          ) : (
                            <ChevronRight className="h-3 w-3" />
                          )}
                          <span>Sources ({sourceCount})</span>
                        </button>
                      )}
                    </div>

                    <button
                      type="button"
                      onClick={() => void handleCopy(turn.answer, idx)}
                      aria-label="Copy response"
                      className="inline-flex items-center gap-1 rounded-md border border-border bg-canvas px-2.5 py-1 text-[11px] text-ink hover:bg-subtle"
                    >
                      {copiedIdx === idx ? (
                        <>
                          <Check className="h-3 w-3 text-success" />
                          <span>Copied</span>
                        </>
                      ) : (
                        <>
                          <Copy className="h-3 w-3" />
                          <span>Copy</span>
                        </>
                      )}
                    </button>
                  </div>

                  {sourcesOpen && sourceCount > 0 && (
                    <div className="space-y-2 border-t border-border pt-3">
                      {turn.evidence_items.map((item) => (
                        <div
                          key={item.evidence_id}
                          className="rounded-md border border-border bg-canvas p-3 text-xs space-y-1.5"
                        >
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <span className="font-mono font-medium text-ink">
                              {item.qualified_name}
                            </span>
                            {item.file_path && (
                              <Link
                                to={`/explorer?file=${encodeURIComponent(item.file_path)}&line=${item.start_line || 1}`}
                                className="font-mono text-[11px] text-accent hover:underline"
                              >
                                {item.file_path}:L{item.start_line}–L{item.end_line}
                              </Link>
                            )}
                          </div>
                          {item.excerpt && (
                            <pre className="max-h-28 overflow-auto rounded border border-border bg-surface p-2 font-mono text-[11px] text-ink">
                              {item.excerpt}
                            </pre>
                          )}
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}

      {asking && (
        <div className="space-y-3">
          {streamingQuestion && (
            <div className="flex justify-end">
              <div className="max-w-[85%] rounded-lg bg-ink px-4 py-2.5 text-sm text-white">
                {streamingQuestion}
              </div>
            </div>
          )}
          <div className="rounded-lg border border-border bg-surface p-5 space-y-3">
            {streamingAnswer ? (
              <MarkdownAnswer content={streamingAnswer} />
            ) : (
              <div className="flex items-center gap-2 text-sm text-muted">
                <Loader2 className="h-4 w-4 animate-spin text-accent" />
                <span>Analyzing repository context...</span>
              </div>
            )}
            {streamingAnswer && (
              <div className="flex items-center gap-1.5 text-xs text-muted">
                <Loader2 className="h-3 w-3 animate-spin text-accent" />
                <span>Generating response...</span>
              </div>
            )}
          </div>
        </div>
      )}

      {error && (
        <ErrorState
          title="Unable to answer right now"
          message={error}
          action={
            lastSubmitted ? (
              <button
                type="button"
                onClick={() => void submitQuestion(lastSubmitted)}
                className="inline-flex items-center gap-1.5 rounded-md border border-danger bg-white px-3 py-1.5 text-xs font-medium text-danger hover:bg-canvas"
              >
                <RotateCcw className="h-3.5 w-3.5" />
                <span>Retry</span>
              </button>
            ) : undefined
          }
        />
      )}

      {/* Composer */}
      <form
        onSubmit={handleSubmit}
        className="sticky bottom-4 rounded-lg border border-border bg-surface p-3"
      >
        <div className="flex items-center gap-2">
          <input
            type="text"
            value={question}
            onChange={(e) => setQuestion(e.target.value)}
            placeholder="Ask a question about this repository..."
            className="flex-1 rounded-md border border-border bg-canvas px-3.5 py-2.5 text-sm text-ink placeholder:text-muted/70 focus:border-accent focus:outline-none"
            disabled={asking}
          />
          {asking ? (
            <button
              type="button"
              onClick={handleStop}
              className="inline-flex items-center gap-1.5 rounded-md border border-border bg-subtle px-4 py-2.5 text-xs font-medium text-ink hover:bg-border/60"
            >
              <Square className="h-3.5 w-3.5" />
              <span>Stop</span>
            </button>
          ) : (
            <button
              type="submit"
              disabled={!question.trim()}
              className="inline-flex items-center gap-1.5 rounded-md border border-accent bg-accent px-4 py-2.5 text-xs font-medium text-white transition-colors hover:bg-accent-hover disabled:opacity-50"
            >
              <Send className="h-3.5 w-3.5" />
              <span>Send</span>
            </button>
          )}
        </div>
      </form>
    </div>
  );
}
