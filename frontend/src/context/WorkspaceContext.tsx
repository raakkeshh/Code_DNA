import React, { createContext, useCallback, useContext, useEffect, useRef, useState } from 'react';
import { ApiError, apiClient } from '../api/client';
import type {
  ImpactResponse,
  JobRecord,
  ProviderStatus,
  RAGResponse,
  RepositoryRecord,
} from '../types/api';
import { useAuth } from './AuthContext';

export const IMPACT_CACHE_TTL_MS = 5 * 60 * 1000;

export interface ImpactCacheEntry {
  userId: string;
  repoId: string;
  snapshotHash: string;
  targetInput: string;
  result: ImpactResponse;
  expandedSections: {
    components: boolean;
    tests: boolean;
  };
  scrollY: number;
  createdAt: number;
  expiresAt: number;
}

export interface ChatCacheEntry {
  userId: string;
  repoId: string;
  snapshotHash: string;
  history: RAGResponse[];
  question: string;
  lastSubmitted: string;
  error: string | null;
  expandedSources: Record<number, boolean>;
  scrollY: number;
}

interface WorkspaceContextValue {
  repositories: RepositoryRecord[];
  activeRepoId: string;
  activeRepo: RepositoryRecord | null;
  activeJob: JobRecord | null;
  providerStatus: ProviderStatus | null;
  loadingRepos: boolean;
  repoError: string | null;
  jobError: string | null;
  setActiveRepoId: (repoId: string) => void;
  refreshRepositories: () => Promise<void>;
  refreshProviderStatus: () => Promise<void>;
  trackJob: (job: JobRecord | null) => void;
  clearJobError: () => void;
  retryAnalysis: (repoId: string) => Promise<void>;
  getImpactCache: (repoId: string, snapshotHash: string) => ImpactCacheEntry | null;
  saveImpactCache: (entry: Omit<ImpactCacheEntry, 'userId' | 'createdAt' | 'expiresAt'>) => void;
  updateImpactCacheUI: (
    repoId: string,
    snapshotHash: string,
    patch: { expandedSections?: { components: boolean; tests: boolean }; scrollY?: number },
  ) => void;
  clearImpactCacheForRepo: (repoId: string) => void;
  clearAllImpactCaches: () => void;
  getChatCache: (repoId: string, snapshotHash: string) => ChatCacheEntry | null;
  saveChatCache: (entry: Omit<ChatCacheEntry, 'userId'>) => void;
  clearChatCacheForRepo: (repoId: string) => void;
  clearAllChatCaches: () => void;
}

const WorkspaceContext = createContext<WorkspaceContextValue | null>(null);

function activeRepoStorageKey(userId: string): string {
  return `codedna_active_repo_${userId}`;
}

export function WorkspaceProvider({ children }: { children: React.ReactNode }) {
  const { user } = useAuth();
  const userId = user?.user_id || '';

  const [repositories, setRepositories] = useState<RepositoryRecord[]>([]);
  const [activeRepoId, setActiveRepoIdState] = useState<string>('');
  const [activeJob, setActiveJob] = useState<JobRecord | null>(null);
  const [providerStatus, setProviderStatus] = useState<ProviderStatus | null>(null);
  const [loadingRepos, setLoadingRepos] = useState<boolean>(false);
  const [loadedForUserId, setLoadedForUserId] = useState<string>('');
  const [repoError, setRepoError] = useState<string | null>(null);
  const [jobError, setJobError] = useState<string | null>(null);

  // In-memory sensitive analysis & assistant chat caches keyed by `${userId}::${repoId}`
  const impactCacheRef = useRef<Map<string, ImpactCacheEntry>>(new Map());
  const chatCacheRef = useRef<Map<string, ChatCacheEntry>>(new Map());
  const probedJobIdsRef = useRef<Set<string>>(new Set());

  const trackJob = useCallback((job: JobRecord | null) => {
    setJobError(null);
    if (job) {
      probedJobIdsRef.current.delete(job.job_id);
    }
    setActiveJob(job);
  }, []);

  const clearJobError = useCallback(() => {
    setJobError(null);
  }, []);

  const clearAllChatCaches = useCallback(() => {
    chatCacheRef.current.clear();
  }, []);

  const clearChatCacheForRepo = useCallback(
    (repoId: string) => {
      if (!userId || !repoId) return;
      chatCacheRef.current.delete(`${userId}::${repoId}`);
    },
    [userId],
  );

  const getChatCache = useCallback(
    (repoId: string, snapshotHash: string): ChatCacheEntry | null => {
      if (!userId || !repoId) return null;
      const key = `${userId}::${repoId}`;
      const entry = chatCacheRef.current.get(key);
      if (!entry) return null;
      if (
        typeof entry !== 'object' ||
        entry.userId !== userId ||
        entry.repoId !== repoId ||
        entry.snapshotHash !== (snapshotHash || '') ||
        !Array.isArray(entry.history)
      ) {
        chatCacheRef.current.delete(key);
        return null;
      }
      return entry;
    },
    [userId],
  );

  const saveChatCache = useCallback(
    (payload: Omit<ChatCacheEntry, 'userId'>) => {
      if (!userId || !payload.repoId) return;
      const key = `${userId}::${payload.repoId}`;
      chatCacheRef.current.set(key, {
        ...payload,
        userId,
        snapshotHash: payload.snapshotHash || '',
      });
    },
    [userId],
  );

  const clearAllImpactCaches = useCallback(() => {
    impactCacheRef.current.clear();
    chatCacheRef.current.clear();
  }, []);

  const clearImpactCacheForRepo = useCallback(
    (repoId: string) => {
      if (!userId || !repoId) return;
      const key = `${userId}::${repoId}`;
      impactCacheRef.current.delete(key);
      chatCacheRef.current.delete(key);
    },
    [userId],
  );

  const getImpactCache = useCallback(
    (repoId: string, snapshotHash: string): ImpactCacheEntry | null => {
      if (!userId || !repoId) return null;
      const key = `${userId}::${repoId}`;
      const entry = impactCacheRef.current.get(key);
      if (!entry) return null;
      if (
        typeof entry !== 'object' ||
        entry.userId !== userId ||
        entry.repoId !== repoId ||
        entry.snapshotHash !== (snapshotHash || '') ||
        typeof entry.expiresAt !== 'number' ||
        !entry.result
      ) {
        impactCacheRef.current.delete(key);
        return null;
      }
      if (Date.now() >= entry.expiresAt) {
        impactCacheRef.current.delete(key);
        return null;
      }
      return entry;
    },
    [userId],
  );

  const saveImpactCache = useCallback(
    (payload: Omit<ImpactCacheEntry, 'userId' | 'createdAt' | 'expiresAt'>) => {
      if (!userId || !payload.repoId) return;
      const now = Date.now();
      const key = `${userId}::${payload.repoId}`;
      impactCacheRef.current.set(key, {
        ...payload,
        userId,
        createdAt: now,
        expiresAt: now + IMPACT_CACHE_TTL_MS,
      });
    },
    [userId],
  );

  const updateImpactCacheUI = useCallback(
    (
      repoId: string,
      snapshotHash: string,
      patch: { expandedSections?: { components: boolean; tests: boolean }; scrollY?: number },
    ) => {
      if (!userId || !repoId) return;
      const key = `${userId}::${repoId}`;
      const existing = impactCacheRef.current.get(key);
      if (!existing || existing.snapshotHash !== (snapshotHash || '') || Date.now() >= existing.expiresAt) {
        return;
      }
      // Preserve original expiresAt timestamp across navigation/UI updates
      impactCacheRef.current.set(key, {
        ...existing,
        expandedSections: patch.expandedSections ?? existing.expandedSections,
        scrollY: typeof patch.scrollY === 'number' ? patch.scrollY : existing.scrollY,
      });
    },
    [userId],
  );

  const setActiveRepoId = useCallback(
    (repoId: string) => {
      setActiveRepoIdState(repoId);
      if (!userId) return;
      try {
        const key = activeRepoStorageKey(userId);
        if (repoId) {
          window.localStorage.setItem(key, repoId);
        } else {
          window.localStorage.removeItem(key);
        }
      } catch {
        // ignore storage quota errors
      }
    },
    [userId],
  );

  const refreshRepositories = useCallback(async () => {
    if (!userId) {
      setRepositories([]);
      setActiveRepoIdState('');
      setLoadingRepos(false);
      return;
    }
    setLoadingRepos(true);
    try {
      const res = await apiClient.listRepositories();
      setRepositories(res.repositories);
      setRepoError(null);
      if (res.repositories.length > 0) {
        setActiveRepoIdState((prev) => {
          let stored = prev;
          if (!stored) {
            try {
              stored = window.localStorage.getItem(activeRepoStorageKey(userId)) || '';
            } catch {
              stored = '';
            }
          }
          const exists = res.repositories.some((r) => r.repo_id === stored);
          if (exists) return stored;
          const preferred =
            res.repositories.find((r) => r.status === 'ready') || res.repositories[0];
          try {
            window.localStorage.setItem(activeRepoStorageKey(userId), preferred.repo_id);
          } catch {
            // ignore
          }
          return preferred.repo_id;
        });
      } else {
        setActiveRepoId('');
      }
    } catch (err) {
      setRepoError(err instanceof Error ? err.message : 'Unable to load projects');
    } finally {
      setLoadedForUserId(userId);
      setLoadingRepos(false);
    }
  }, [userId, setActiveRepoId]);

  const refreshProviderStatus = useCallback(async () => {
    if (!userId) {
      setProviderStatus(null);
      return;
    }
    try {
      const status = await apiClient.getProviderStatus();
      setProviderStatus(status);
    } catch {
      // non-fatal
    }
  }, [userId]);

  // Clear all protected state and caches on logout, load fresh state on login
  useEffect(() => {
    if (!userId) {
      setRepositories([]);
      setActiveRepoIdState('');
      setActiveJob(null);
      setProviderStatus(null);
      setRepoError(null);
      setJobError(null);
      setLoadingRepos(false);
      probedJobIdsRef.current.clear();
      clearAllImpactCaches();
      return;
    }
    try {
      const saved = window.localStorage.getItem(activeRepoStorageKey(userId)) || '';
      if (saved) setActiveRepoIdState(saved);
    } catch {
      // ignore
    }
    void refreshRepositories();
    void refreshProviderStatus();
  }, [userId, refreshRepositories, refreshProviderStatus, clearAllImpactCaches]);

  const retryAnalysis = useCallback(
    async (repoId: string) => {
      setJobError(null);
      clearImpactCacheForRepo(repoId);
      const job = await apiClient.triggerAnalysis(repoId, true);
      trackJob(job);
      await refreshRepositories();
    },
    [clearImpactCacheForRepo, refreshRepositories, trackJob],
  );

  // Recover/check active job once when returning to a project still marked 'analyzing'
  const activeRepo = repositories.find((r) => r.repo_id === activeRepoId) || null;
  useEffect(() => {
    if (!userId || !activeRepo || activeRepo.status !== 'analyzing') {
      return;
    }
    if (activeJob && activeJob.repo_id === activeRepo.repo_id) {
      return;
    }
    const lastJobId = activeRepo.last_job_id;
    if (!lastJobId) {
      setJobError('Previous analysis job did not start cleanly. Retry analysis to run it again.');
      return;
    }
    if (probedJobIdsRef.current.has(lastJobId)) {
      return;
    }
    probedJobIdsRef.current.add(lastJobId);
    let cancelled = false;
    apiClient
      .getJob(lastJobId)
      .then((job) => {
        if (cancelled) return;
        if (job.status === 'failed') {
          setJobError(job.error || 'Analysis failed or was interrupted by a server restart.');
          void refreshRepositories();
        } else if (job.status === 'completed') {
          void refreshRepositories();
        } else {
          setActiveJob(job);
        }
      })
      .catch((err) => {
        if (cancelled) return;
        if (err instanceof ApiError && err.status === 404) {
          setJobError(
            'The previous analysis job is unavailable (the server may have restarted). Retry analysis to run again.',
          );
        } else {
          setJobError(
            err instanceof Error ? err.message : 'Unable to check analysis job status.',
          );
        }
        void refreshRepositories();
      });
    return () => {
      cancelled = true;
    };
  }, [userId, activeRepo, activeJob, refreshRepositories]);

  // Poll any active background job cleanly and terminate on 404, repeated failures, timeout, or completion
  const activeJobId = activeJob?.job_id || '';
  const activeJobStatus = activeJob?.status || '';
  useEffect(() => {
    if (!userId || !activeJobId || (activeJobStatus !== 'queued' && activeJobStatus !== 'running')) {
      return;
    }
    let cancelled = false;
    let inFlight = false;
    let consecutiveErrors = 0;
    const pollStartedAt = Date.now();
    const MAX_CLIENT_POLL_MS = 6 * 60 * 1000;

    const timer = window.setInterval(async () => {
      if (cancelled || inFlight) return;
      if (Date.now() - pollStartedAt > MAX_CLIENT_POLL_MS) {
        window.clearInterval(timer);
        setActiveJob(null);
        setJobError('Analysis timed out while waiting for server updates. Retry analysis to run again.');
        void refreshRepositories();
        return;
      }

      inFlight = true;
      try {
        const updated = await apiClient.getJob(activeJobId);
        if (cancelled) return;
        consecutiveErrors = 0;
        setActiveJob(updated);
        if (updated.status === 'completed' || updated.status === 'failed') {
          window.clearInterval(timer);
          if (updated.status === 'failed') {
            setJobError(updated.error || 'Repository analysis failed.');
          }
          clearImpactCacheForRepo(updated.repo_id);
          await refreshRepositories();
        }
      } catch (err) {
        if (cancelled) return;
        consecutiveErrors += 1;
        const isFatalHttp =
          err instanceof ApiError && (err.status === 404 || err.status === 401 || err.status === 403);
        if (isFatalHttp || consecutiveErrors >= 3) {
          window.clearInterval(timer);
          setActiveJob(null);
          if (err instanceof ApiError && err.status === 404) {
            setJobError(
              'The analysis job is no longer available (the server may have restarted or run out of memory). Retry analysis to run again.',
            );
          } else {
            setJobError(
              err instanceof Error
                ? `Lost connection while tracking analysis (${err.message}). Retry analysis when ready.`
                : 'Lost connection while tracking analysis.',
            );
          }
          void refreshRepositories();
        }
      } finally {
        inFlight = false;
      }
    }, 800);

    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [userId, activeJobId, activeJobStatus, refreshRepositories, clearImpactCacheForRepo]);

  const effectiveLoadingRepos = loadingRepos || (Boolean(userId) && loadedForUserId !== userId);

  return (
    <WorkspaceContext.Provider
      value={{
        repositories,
        activeRepoId,
        activeRepo,
        activeJob,
        providerStatus,
        loadingRepos: effectiveLoadingRepos,
        repoError,
        jobError,
        setActiveRepoId,
        refreshRepositories,
        refreshProviderStatus,
        trackJob,
        clearJobError,
        retryAnalysis,
        getImpactCache,
        saveImpactCache,
        updateImpactCacheUI,
        clearImpactCacheForRepo,
        clearAllImpactCaches,
        getChatCache,
        saveChatCache,
        clearChatCacheForRepo,
        clearAllChatCaches,
      }}
    >
      {children}
    </WorkspaceContext.Provider>
  );
}

export function useWorkspace(): WorkspaceContextValue {
  const ctx = useContext(WorkspaceContext);
  if (!ctx) {
    throw new Error('useWorkspace must be used inside WorkspaceProvider');
  }
  return ctx;
}
