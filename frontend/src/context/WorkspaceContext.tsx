import React, { createContext, useCallback, useContext, useEffect, useRef, useState } from 'react';
import { apiClient } from '../api/client';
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
  setActiveRepoId: (repoId: string) => void;
  refreshRepositories: () => Promise<void>;
  refreshProviderStatus: () => Promise<void>;
  trackJob: (job: JobRecord | null) => void;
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

  // In-memory sensitive analysis & assistant chat caches keyed by `${userId}::${repoId}`
  const impactCacheRef = useRef<Map<string, ImpactCacheEntry>>(new Map());
  const chatCacheRef = useRef<Map<string, ChatCacheEntry>>(new Map());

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
      setLoadingRepos(false);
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

  // Poll any active background job cleanly until completion or failure
  useEffect(() => {
    if (!userId || !activeJob || (activeJob.status !== 'queued' && activeJob.status !== 'running')) {
      return;
    }
    const timer = window.setInterval(async () => {
      try {
        const updated = await apiClient.getJob(activeJob.job_id);
        setActiveJob(updated);
        if (updated.status === 'completed' || updated.status === 'failed') {
          clearImpactCacheForRepo(updated.repo_id);
          await refreshRepositories();
        }
      } catch {
        // stop quietly if job deleted
      }
    }, 800);
    return () => window.clearInterval(timer);
  }, [userId, activeJob, refreshRepositories, clearImpactCacheForRepo]);

  const activeRepo = repositories.find((r) => r.repo_id === activeRepoId) || null;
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
        setActiveRepoId,
        refreshRepositories,
        refreshProviderStatus,
        trackJob: setActiveJob,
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
