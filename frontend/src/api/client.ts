import type {
  AuthSessionResponse,
  FileDetailResponse,
  FileItem,
  GraphViewResponse,
  ImpactResponse,
  JobRecord,
  OverviewResponse,
  ProviderStatus,
  QualityReportResponse,
  RAGResponse,
  RepositoryRecord,
  SearchResponse,
  StorageSummaryResponse,
  SymbolItem,
  UserPublic,
} from '../types/api';

const TOKEN_STORAGE_KEY = 'codedna_api_token';

let inMemoryCsrfToken = '';
let onUnauthorizedHandler: (() => void) | null = null;

export function setCsrfToken(token: string): void {
  inMemoryCsrfToken = (token || '').trim();
}

export function clearCsrfToken(): void {
  inMemoryCsrfToken = '';
}

export function setOnUnauthorizedCallback(cb: (() => void) | null): void {
  onUnauthorizedHandler = cb;
}

function readCookieCsrfFallback(): string {
  try {
    const parts = document.cookie.split(';');
    for (const part of parts) {
      const [k, ...rest] = part.trim().split('=');
      if (k === 'codedna_csrf') {
        return decodeURIComponent(rest.join('='));
      }
    }
  } catch {
    // ignore
  }
  return '';
}

export function resolveApiBaseUrl(): string {
  const configured = (import.meta.env.VITE_API_BASE_URL as string | undefined)?.trim();
  if (!configured) {
    return '/api';
  }
  const clean = configured.replace(/\/+$/, '');
  return clean.endsWith('/api') ? clean : `${clean}/api`;
}

const API_BASE_URL = resolveApiBaseUrl();

export class ApiError extends Error {
  status: number;

  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

export function getStoredApiToken(): string {
  try {
    return window.localStorage.getItem(TOKEN_STORAGE_KEY) || '';
  } catch {
    return '';
  }
}

export function setStoredApiToken(token: string): void {
  try {
    if (token.trim()) {
      window.localStorage.setItem(TOKEN_STORAGE_KEY, token.trim());
    } else {
      window.localStorage.removeItem(TOKEN_STORAGE_KEY);
    }
  } catch {
    // Ignore storage restriction errors
  }
}

function buildRequestHeaders(init?: RequestInit): Headers {
  const headers = new Headers(init?.headers || {});
  const token = getStoredApiToken();
  if (token) {
    headers.set('Authorization', `Bearer ${token}`);
  }
  const method = (init?.method || 'GET').toUpperCase();
  if (['POST', 'PUT', 'PATCH', 'DELETE'].includes(method)) {
    const csrf = inMemoryCsrfToken || readCookieCsrfFallback();
    if (csrf) {
      headers.set('X-CSRF-Token', csrf);
    }
  }
  if (!(init?.body instanceof FormData) && !headers.has('Content-Type') && init?.body) {
    headers.set('Content-Type', 'application/json');
  }
  return headers;
}

async function apiFetch<T>(
  path: string,
  init?: RequestInit,
  options?: { skipUnauthorizedHook?: boolean },
): Promise<T> {
  const headers = buildRequestHeaders(init);

  const response = await fetch(`${API_BASE_URL}${path}`, {
    ...init,
    credentials: 'include',
    headers,
  });

  if (!response.ok) {
    if (response.status === 401 && !options?.skipUnauthorizedHook) {
      clearCsrfToken();
      onUnauthorizedHandler?.();
    }
    let detail = `Request failed (HTTP ${response.status})`;
    try {
      const payload = await response.json();
      if (payload && typeof payload.detail === 'string') {
        detail = payload.detail;
      }
    } catch {
      // keep status code fallback
    }
    throw new ApiError(detail, response.status);
  }

  return (await response.json()) as T;
}

export const apiClient = {
  getHealth: () =>
    apiFetch<{ status: string; service: string; version: string }>('/health', undefined, {
      skipUnauthorizedHook: true,
    }),

  // Authentication & Account APIs
  getMe: () =>
    apiFetch<AuthSessionResponse>('/auth/me', undefined, { skipUnauthorizedHook: true }),

  register: (payload: { name: string; email: string; password: string }) =>
    apiFetch<AuthSessionResponse>(
      '/auth/register',
      { method: 'POST', body: JSON.stringify(payload) },
      { skipUnauthorizedHook: true },
    ),

  login: (payload: { email: string; password: string }) =>
    apiFetch<AuthSessionResponse>(
      '/auth/login',
      { method: 'POST', body: JSON.stringify(payload) },
      { skipUnauthorizedHook: true },
    ),

  logout: () =>
    apiFetch<{ status: string }>(
      '/auth/logout',
      { method: 'POST' },
      { skipUnauthorizedHook: true },
    ),

  updateProfile: (payload: { name?: string; email?: string }) =>
    apiFetch<UserPublic>('/auth/profile', {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),

  changePassword: (payload: { current_password: string; new_password: string }) =>
    apiFetch<{ status: string }>('/auth/change-password', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  updatePreferences: (preferences: Record<string, unknown>) =>
    apiFetch<{ preferences: Record<string, unknown> }>('/auth/preferences', {
      method: 'PUT',
      body: JSON.stringify({ preferences }),
    }),

  getStorageSummary: () => apiFetch<StorageSummaryResponse>('/auth/storage-summary'),

  // Provider & Workspace APIs
  getProviderStatus: () => apiFetch<ProviderStatus>('/providers/status'),
  listRepositories: () => apiFetch<{ repositories: RepositoryRecord[] }>('/repositories'),

  registerGitHub: (githubUrl: string, autoAnalyze = true) =>
    apiFetch<{ repository: RepositoryRecord; job: JobRecord | null }>('/repositories/github', {
      method: 'POST',
      body: JSON.stringify({ github_url: githubUrl, auto_analyze: autoAnalyze }),
    }),

  uploadArchive: (file: File, name?: string, autoAnalyze = true) => {
    const formData = new FormData();
    formData.append('file', file);
    if (name?.trim()) {
      formData.append('name', name.trim());
    }
    formData.append('auto_analyze', autoAnalyze ? 'true' : 'false');
    return apiFetch<{ repository: RepositoryRecord; job: JobRecord | null }>('/repositories/upload', {
      method: 'POST',
      body: formData,
    });
  },

  loadSampleRepository: (fixture: 'search_project' | 'impact_project' | 'quality_project' = 'search_project') =>
    apiFetch<{ repository: RepositoryRecord; job: JobRecord }>(
      `/repositories/sample?fixture=${encodeURIComponent(fixture)}`,
      { method: 'POST' },
    ),

  triggerAnalysis: (repoId: string, rebuildIndex = true) =>
    apiFetch<JobRecord>(`/repositories/${encodeURIComponent(repoId)}/analyze`, {
      method: 'POST',
      body: JSON.stringify({ rebuild_index: rebuildIndex }),
    }),

  reuploadArchive: (repoId: string, file: File) => {
    const formData = new FormData();
    formData.append('file', file);
    return apiFetch<{ repository: RepositoryRecord; job: JobRecord }>(
      `/repositories/${encodeURIComponent(repoId)}/reupload`,
      {
        method: 'POST',
        body: formData,
      },
    );
  },

  deleteRepository: (repoId: string) =>
    apiFetch<{ status: string; repo_id: string }>(`/repositories/${encodeURIComponent(repoId)}`, {
      method: 'DELETE',
    }),

  getJob: (jobId: string) => apiFetch<JobRecord>(`/jobs/${encodeURIComponent(jobId)}`),
  getOverview: (repoId: string) =>
    apiFetch<OverviewResponse>(`/repositories/${encodeURIComponent(repoId)}/overview`),

  listFiles: (repoId: string) =>
    apiFetch<{ repo_id: string; total_files: number; files: FileItem[] }>(
      `/repositories/${encodeURIComponent(repoId)}/files`,
    ),

  getFileDetail: (repoId: string, filePath: string) =>
    apiFetch<FileDetailResponse>(
      `/repositories/${encodeURIComponent(repoId)}/file?path=${encodeURIComponent(filePath)}`,
    ),

  listSymbols: (repoId: string, search = '', symbolType = '', limit = 150) => {
    const params = new URLSearchParams();
    if (search.trim()) params.set('search', search.trim());
    if (symbolType.trim()) params.set('symbol_type', symbolType.trim());
    params.set('limit', String(limit));
    return apiFetch<{ repo_id: string; total: number; symbols: SymbolItem[] }>(
      `/repositories/${encodeURIComponent(repoId)}/symbols?${params.toString()}`,
    );
  },

  getGraph: (
    repoId: string,
    opts: {
      view: 'file' | 'symbol';
      relationships: string[];
      search?: string;
      focusNodeId?: string | null;
      maxNodes?: number;
      includeContainment?: boolean;
    },
  ) => {
    const params = new URLSearchParams();
    params.set('view', opts.view);
    params.set('relationships', opts.relationships.join(','));
    if (opts.search?.trim()) params.set('search', opts.search.trim());
    if (opts.focusNodeId) params.set('focus_node_id', opts.focusNodeId);
    if (opts.maxNodes) params.set('max_nodes', String(opts.maxNodes));
    if (opts.includeContainment) params.set('include_containment', 'true');
    return apiFetch<GraphViewResponse>(
      `/repositories/${encodeURIComponent(repoId)}/graph?${params.toString()}`,
    );
  },

  runImpact: (
    repoId: string,
    payload: {
      targets: string[];
      max_depth: number;
      include_heuristic: boolean;
      expand_container_targets: boolean;
    },
  ) =>
    apiFetch<ImpactResponse>(`/repositories/${encodeURIComponent(repoId)}/impact`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  getQuality: (
    repoId: string,
    opts?: { severity?: string; search?: string; sortBy?: string; sortDir?: string },
  ) => {
    const params = new URLSearchParams();
    if (opts?.severity) params.set('severity', opts.severity);
    if (opts?.search?.trim()) params.set('search', opts.search.trim());
    if (opts?.sortBy) params.set('sort_by', opts.sortBy);
    if (opts?.sortDir) params.set('sort_dir', opts.sortDir);
    params.set('limit', '200');
    return apiFetch<QualityReportResponse>(
      `/repositories/${encodeURIComponent(repoId)}/quality?${params.toString()}`,
    );
  },

  searchCode: (
    repoId: string,
    payload: {
      query: string;
      mode: 'hybrid' | 'semantic' | 'lexical';
      top_k: number;
      exclude_tests: boolean;
      symbol_type?: string | null;
      file_path_prefix?: string | null;
    },
  ) =>
    apiFetch<SearchResponse>(`/repositories/${encodeURIComponent(repoId)}/search`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  askAssistant: (
    repoId: string,
    payload: {
      question: string;
      top_k?: number;
      search_mode?: 'hybrid' | 'semantic' | 'lexical';
      exclude_tests?: boolean;
      use_history?: boolean;
    },
    signal?: AbortSignal,
  ) =>
    apiFetch<RAGResponse>(
      `/repositories/${encodeURIComponent(repoId)}/ask`,
      {
        method: 'POST',
        body: JSON.stringify(payload),
        signal,
      },
    ),

  streamAskAssistant: async (
    repoId: string,
    payload: {
      question: string;
      top_k?: number;
      search_mode?: 'hybrid' | 'semantic' | 'lexical';
      exclude_tests?: boolean;
      use_history?: boolean;
    },
    options?: {
      signal?: AbortSignal;
      onChunk?: (chunk: string) => void;
    },
  ): Promise<RAGResponse> => {
    const init: RequestInit = {
      method: 'POST',
      body: JSON.stringify(payload),
      signal: options?.signal,
    };
    const headers = buildRequestHeaders(init);
    const response = await fetch(
      `${API_BASE_URL}/repositories/${encodeURIComponent(repoId)}/ask/stream`,
      {
        ...init,
        credentials: 'include',
        headers,
      },
    );

    if (!response.ok) {
      if (response.status === 401) {
        clearCsrfToken();
        onUnauthorizedHandler?.();
      }
      let detail = `Request failed (HTTP ${response.status})`;
      try {
        const errPayload = await response.json();
        if (errPayload && typeof errPayload.detail === 'string') {
          detail = errPayload.detail;
        }
      } catch {
        // ignore JSON parse failure
      }
      throw new ApiError(detail, response.status);
    }

    if (!response.body) {
      return apiClient.askAssistant(repoId, payload, options?.signal);
    }

    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    let finalResponse: RAGResponse | null = null;

    const processLine = (line: string) => {
      const trimmed = line.trim();
      if (!trimmed) return;
      try {
        const evt = JSON.parse(trimmed) as {
          type?: string;
          content?: string;
          response?: RAGResponse;
          answer?: string;
          status?: string;
        };
        if (evt.type === 'chunk' && typeof evt.content === 'string') {
          options?.onChunk?.(evt.content);
        } else if (evt.type === 'final' && evt.response) {
          finalResponse = evt.response;
        } else if (typeof evt.answer === 'string' && typeof evt.status === 'string') {
          finalResponse = evt as unknown as RAGResponse;
        }
      } catch {
        // Ignore malformed NDJSON line fragments
      }
    };

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split('\n');
      buffer = lines.pop() ?? '';
      for (const line of lines) {
        processLine(line);
      }
    }
    buffer += decoder.decode();
    if (buffer.trim()) {
      processLine(buffer);
    }

    if (!finalResponse) {
      throw new ApiError('The assistant is temporarily unavailable.', 503);
    }
    return finalResponse;
  },
};
