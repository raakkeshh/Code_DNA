import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { Activity, ArrowRight, Code2, Loader2, MessageSquare, RefreshCw } from 'lucide-react';
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import { apiClient } from '../api/client';
import { OnboardingView } from '../components/OnboardingView';
import { ErrorState, LoadingState } from '../components/StateViews';
import { StatusBadge, toneForSeverity } from '../components/StatusBadge';
import { useWorkspace } from '../context/WorkspaceContext';
import type { OverviewResponse } from '../types/api';
import { humanizeRepoStatus, humanizeStageName } from '../utils/stageLabels';

function describeHealthScore(score: number | null): { label: string; tone: 'success' | 'warning' | 'danger' | 'neutral' } {
  if (score === null) return { label: 'Unavailable', tone: 'neutral' };
  if (score >= 80) return { label: 'Healthy', tone: 'success' };
  if (score >= 60) return { label: 'Needs review', tone: 'warning' };
  return { label: 'At risk', tone: 'danger' };
}

export function OverviewPage() {
  const {
    activeRepoId,
    activeRepo,
    activeJob,
    loadingRepos,
    jobError,
    retryAnalysis,
    trackJob,
    refreshRepositories,
  } = useWorkspace();
  const [data, setData] = useState<OverviewResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [retrying, setRetrying] = useState(false);
  const [reuploading, setReuploading] = useState(false);
  const [recoveryErr, setRecoveryErr] = useState<string | null>(null);

  useEffect(() => {
    if (!activeRepoId || activeRepo?.status !== 'ready' || activeRepo?.artifacts_available === false) {
      setData(null);
      return;
    }
    let cancelled = false;
    setLoading(true);
    setError(null);
    apiClient
      .getOverview(activeRepoId)
      .then((res) => {
        if (!cancelled) setData(res);
      })
      .catch((err) => {
        if (!cancelled) setError(err instanceof Error ? err.message : 'Unable to load dashboard');
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [activeRepoId, activeRepo?.status, activeRepo?.snapshot_hash]);

  if (loadingRepos && !activeRepo) {
    return <LoadingState message="Loading workspace..." />;
  }

  if (!activeRepo) {
    return <OnboardingView />;
  }

  const handleRetryAction = async () => {
    if (!activeRepo || retrying) return;
    setRetrying(true);
    setRecoveryErr(null);
    try {
      await retryAnalysis(activeRepo.repo_id);
    } catch (err) {
      setRecoveryErr(err instanceof Error ? err.message : 'Unable to start analysis.');
    } finally {
      setRetrying(false);
    }
  };

  const handleReuploadZip = async (file: File | null) => {
    if (!activeRepo || !file || reuploading) return;
    if (!file.name.toLowerCase().endsWith('.zip')) {
      setRecoveryErr('Only .zip archives are supported.');
      return;
    }
    setReuploading(true);
    setRecoveryErr(null);
    try {
      const res = await apiClient.reuploadArchive(activeRepo.repo_id, file);
      trackJob(res.job);
      await refreshRepositories();
    } catch (err) {
      setRecoveryErr(err instanceof Error ? err.message : 'Unable to re-upload ZIP archive.');
    } finally {
      setReuploading(false);
    }
  };

  if (activeRepo.status === 'analyzing' || activeRepo.status === 'registered') {
    if (jobError) {
      return (
        <div className="mx-auto max-w-xl py-8">
          <ErrorState
            title={`Analysis interrupted for ${activeRepo.name}`}
            message={recoveryErr || jobError}
            action={
              <div className="flex flex-wrap items-center gap-2">
                {activeRepo.recovery_action !== 'reupload_zip' && (
                  <button
                    type="button"
                    disabled={retrying}
                    onClick={() => void handleRetryAction()}
                    className="inline-flex items-center gap-1.5 rounded-md border border-accent bg-accent px-3 py-1.5 text-xs font-medium text-white hover:bg-accent-hover disabled:opacity-50"
                  >
                    <RefreshCw className="h-3.5 w-3.5" />
                    <span>{retrying ? 'Retrying...' : 'Retry Analysis'}</span>
                  </button>
                )}
                <Link
                  to="/repositories"
                  className="inline-flex items-center rounded-md border border-border bg-surface px-3 py-1.5 text-xs font-medium text-ink hover:bg-subtle"
                >
                  Open Projects
                </Link>
              </div>
            }
          />
        </div>
      );
    }

    const pct =
      activeJob && activeJob.repo_id === activeRepo.repo_id ? activeJob.progress_percent : 15;
    const stageText =
      activeJob && activeJob.repo_id === activeRepo.repo_id
        ? humanizeStageName(activeJob.current_stage)
        : 'Preparing analysis';

    return (
      <div className="mx-auto max-w-xl py-10">
        <div className="rounded-lg border border-border bg-surface p-6">
          <div className="flex items-center justify-between">
            <h1 className="text-xl font-semibold text-ink">{activeRepo.name}</h1>
            <span className="inline-flex items-center gap-1.5 text-xs font-medium text-accent">
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
              {stageText}
            </span>
          </div>
          <p className="mt-1.5 text-sm text-muted">
            Your dashboard will appear automatically once analysis finishes.
          </p>
          <div className="mt-4 h-2 w-full overflow-hidden rounded-full bg-border">
            <div
              className="h-full bg-accent transition-all duration-300"
              style={{ width: `${Math.max(8, pct)}%` }}
            />
          </div>
          <div className="mt-2 text-right text-xs tabular-nums text-muted">{pct}%</div>
        </div>
      </div>
    );
  }

  if (activeRepo.status === 'failed') {
    const needsReupload = activeRepo.recovery_action === 'reupload_zip';
    return (
      <div className="mx-auto max-w-xl py-8 space-y-3">
        <ErrorState
          title={`Analysis failed for ${activeRepo.name}`}
          message={
            recoveryErr ||
            activeRepo.error_message ||
            jobError ||
            'The repository could not be analyzed.'
          }
          action={
            <div className="flex flex-wrap items-center gap-2">
              {needsReupload ? (
                <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-md border border-accent bg-accent px-3 py-1.5 text-xs font-medium text-white hover:bg-accent-hover">
                  <span>{reuploading ? 'Uploading...' : 'Re-upload .zip Archive'}</span>
                  <input
                    type="file"
                    accept=".zip,application/zip"
                    className="hidden"
                    disabled={reuploading}
                    onChange={(e) => void handleReuploadZip(e.target.files?.[0] || null)}
                  />
                </label>
              ) : (
                <button
                  type="button"
                  disabled={retrying}
                  onClick={() => void handleRetryAction()}
                  className="inline-flex items-center gap-1.5 rounded-md border border-accent bg-accent px-3 py-1.5 text-xs font-medium text-white hover:bg-accent-hover disabled:opacity-50"
                >
                  <RefreshCw className="h-3.5 w-3.5" />
                  <span>{retrying ? 'Retrying...' : 'Retry Analysis'}</span>
                </button>
              )}
              <Link
                to="/repositories"
                className="inline-flex items-center rounded-md border border-border bg-surface px-3 py-1.5 text-xs font-medium text-ink hover:bg-subtle"
              >
                Open Projects
              </Link>
            </div>
          }
        />
      </div>
    );
  }

  if (activeRepo.status === 'ready' && activeRepo.artifacts_available === false) {
    const isGitHub = activeRepo.source_type === 'github';
    return (
      <div className="mx-auto max-w-xl py-8">
        <ErrorState
          title={`Local files cleared for ${activeRepo.name}`}
          message={
            recoveryErr ||
            (isGitHub
              ? 'This instance uses ephemeral local storage and restarted. Restore and reanalyze the repository directly from its GitHub URL.'
              : 'This instance uses ephemeral local storage and restarted. Uploaded ZIP files cannot be recovered automatically; please re-upload your .zip archive to reanalyze.')
          }
          action={
            <div className="flex flex-wrap items-center gap-2">
              {isGitHub ? (
                <button
                  type="button"
                  disabled={retrying}
                  onClick={() => void handleRetryAction()}
                  className="inline-flex items-center gap-1.5 rounded-md border border-accent bg-accent px-3 py-1.5 text-xs font-medium text-white hover:bg-accent-hover disabled:opacity-50"
                >
                  <RefreshCw className="h-3.5 w-3.5" />
                  <span>{retrying ? 'Restoring...' : 'Restore & Reanalyze'}</span>
                </button>
              ) : (
                <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-md border border-accent bg-accent px-3 py-1.5 text-xs font-medium text-white hover:bg-accent-hover">
                  <span>{reuploading ? 'Uploading...' : 'Re-upload .zip Archive'}</span>
                  <input
                    type="file"
                    accept=".zip,application/zip"
                    className="hidden"
                    disabled={reuploading}
                    onChange={(e) => void handleReuploadZip(e.target.files?.[0] || null)}
                  />
                </label>
              )}
              <Link
                to="/repositories"
                className="inline-flex items-center rounded-md border border-border bg-surface px-3 py-1.5 text-xs font-medium text-ink hover:bg-subtle"
              >
                Open Projects
              </Link>
            </div>
          }
        />
      </div>
    );
  }

  if (loading) return <LoadingState message="Preparing project overview..." />;
  if (error) return <ErrorState message={error} />;
  if (!data || !data.repository) return null;

  const { stats } = data.repository;
  const health = describeHealthScore(stats.quality_score);
  const filesNeedingAttention = new Set(
    (data.top_hotspots || []).map((h) => h.file_path).filter(Boolean),
  ).size;

  return (
    <div className="space-y-8">
      {/* Project Header */}
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <div className="flex flex-wrap items-center gap-3">
            <h1 className="text-2xl font-semibold tracking-tight text-ink">
              {data.repository.name}
            </h1>
            <StatusBadge
              tone={toneForSeverity(data.repository.status)}
              label={humanizeRepoStatus(data.repository.status)}
            />
            {stats.search_mode && (
              <span
                title={stats.search_status_message || undefined}
                className="rounded border border-border bg-canvas px-2 py-0.5 text-[11px] font-medium text-muted"
              >
                {stats.search_mode === 'lexical_only'
                  ? 'Search: Lexical BM25'
                  : stats.search_mode === 'lexical_fallback'
                    ? 'Search: Lexical Fallback'
                    : stats.search_mode === 'unavailable'
                      ? 'Search Index Unavailable'
                      : 'Search: Hybrid'}
              </span>
            )}
          </div>
          <p className="mt-1 text-sm text-muted">
            Project health, prioritized risks, and recommended next steps.
          </p>
        </div>

        <Link
          to="/assistant"
          className="inline-flex items-center gap-1.5 rounded-md border border-accent bg-accent px-4 py-2 text-xs font-medium text-white transition-colors hover:bg-accent-hover"
        >
          <MessageSquare className="h-3.5 w-3.5" />
          <span>Ask about this codebase</span>
        </Link>
      </div>

      {/* Question 1: Is my repository healthy? */}
      <section className="grid grid-cols-1 gap-4 rounded-lg border border-border bg-surface p-6 sm:grid-cols-2 lg:grid-cols-4">
        <div>
          <div className="text-xs font-medium text-muted">Code Health Score</div>
          <div className="mt-2 flex items-baseline gap-2.5">
            <span className="text-3xl font-semibold tabular-nums text-ink">
              {stats.quality_score !== null ? stats.quality_score.toFixed(0) : '—'}
            </span>
            <span className="text-sm text-muted">/ 100</span>
            <StatusBadge tone={health.tone} label={health.label} />
          </div>
        </div>

        <div className="sm:border-l sm:border-border sm:pl-6">
          <div className="text-xs font-medium text-muted">Analyzed Files</div>
          <div className="mt-2 text-2xl font-semibold tabular-nums text-ink">
            {stats.total_python_files}
          </div>
          <div className="mt-1 text-xs text-muted">
            Python source files indexed
          </div>
        </div>

        <div className="lg:border-l lg:border-border lg:pl-6">
          <div className="text-xs font-medium text-muted">Circular Dependencies</div>
          <div className="mt-2 text-2xl font-semibold tabular-nums text-ink">
            {stats.circular_dependencies_count}
          </div>
          <Link to="/graph" className="mt-1 inline-block text-xs text-accent hover:underline">
            View dependency cycles
          </Link>
        </div>

        <div className="sm:border-l sm:border-border sm:pl-6">
          <div className="text-xs font-medium text-muted">Files Needing Attention</div>
          <div className="mt-2 text-2xl font-semibold tabular-nums text-ink">
            {filesNeedingAttention}
          </div>
          <Link to="/quality" className="mt-1 inline-block text-xs text-accent hover:underline">
            Inspect Code Health
          </Link>
        </div>
      </section>

      {/* Question 2: What needs my attention? */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
        <section className="rounded-lg border border-border bg-surface lg:col-span-7">
          <div className="flex items-center justify-between border-b border-border px-5 py-4">
            <div>
              <h2 className="text-sm font-semibold text-ink">What Needs Attention</h2>
              <p className="mt-0.5 text-xs text-muted">
                Highest-priority architectural hotspots ranked by complexity and coupling.
              </p>
            </div>
            <Link to="/quality" className="text-xs font-medium text-accent hover:underline">
              Full report
            </Link>
          </div>

          {data.top_hotspots.length === 0 ? (
            <div className="p-6 text-sm text-muted">
              No major hotspots flagged across this repository. Run a change impact check before modifying core modules.
            </div>
          ) : (
            <ul className="divide-y divide-border">
              {data.top_hotspots.slice(0, 5).map((hs) => (
                <li key={hs.node_id} className="px-5 py-4">
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <div className="min-w-0">
                      <Link
                        to={`/explorer?file=${encodeURIComponent(hs.file_path || '')}&line=1`}
                        className="font-mono text-xs font-semibold text-ink hover:text-accent hover:underline"
                      >
                        {hs.qualified_name}
                      </Link>
                      {hs.explanation && (
                        <p className="mt-1 text-xs leading-5 text-muted">{hs.explanation}</p>
                      )}
                    </div>
                    <Link
                      to={`/impact?target=${encodeURIComponent(hs.qualified_name)}`}
                      className="shrink-0 text-xs font-medium text-accent hover:underline"
                    >
                      Check impact
                    </Link>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </section>

        <section className="rounded-lg border border-border bg-surface p-5 lg:col-span-5">
          <h2 className="text-sm font-semibold text-ink">Function Complexity Profile</h2>
          <p className="mt-0.5 text-xs text-muted">
            Distribution of functions from straightforward to high-branching logic.
          </p>
          <div className="mt-5 h-56 w-full">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart
                data={data.complexity_distribution}
                margin={{ top: 8, right: 8, left: -16, bottom: 0 }}
              >
                <CartesianGrid stroke="#E3DFD5" strokeDasharray="3 3" vertical={false} />
                <XAxis
                  dataKey="category"
                  tick={{ fill: '#5F717A', fontSize: 11 }}
                  axisLine={{ stroke: '#E3DFD5' }}
                />
                <YAxis
                  tick={{ fill: '#5F717A', fontSize: 11 }}
                  axisLine={{ stroke: '#E3DFD5' }}
                  allowDecimals={false}
                />
                <Tooltip
                  contentStyle={{
                    backgroundColor: '#FFFFFF',
                    borderColor: '#E3DFD5',
                    borderRadius: '6px',
                    fontSize: '12px',
                    color: '#263C48',
                  }}
                />
                <Bar dataKey="count" fill="#B86A4B" radius={[4, 4, 0, 0]} />
              </BarChart>
            </ResponsiveContainer>
          </div>
        </section>
      </div>

      {/* Question 3: What can I do next? */}
      <section>
        <h2 className="mb-3 text-sm font-semibold text-ink">Recommended Next Steps</h2>
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
          <Link
            to="/impact"
            className="group flex items-start justify-between rounded-lg border border-border bg-surface p-4 transition-colors hover:border-accent"
          >
            <div>
              <div className="flex items-center gap-2 text-sm font-semibold text-ink">
                <Activity className="h-4 w-4 text-accent" />
                <span>Check Change Impact</span>
              </div>
              <p className="mt-1 text-xs text-muted">
                See affected files and tests before editing a file or function.
              </p>
            </div>
            <ArrowRight className="mt-0.5 h-4 w-4 text-muted transition-transform group-hover:translate-x-0.5 group-hover:text-accent" />
          </Link>

          <Link
            to="/explorer"
            className="group flex items-start justify-between rounded-lg border border-border bg-surface p-4 transition-colors hover:border-accent"
          >
            <div>
              <div className="flex items-center gap-2 text-sm font-semibold text-ink">
                <Code2 className="h-4 w-4 text-accent" />
                <span>Explore Code</span>
              </div>
              <p className="mt-1 text-xs text-muted">
                Browse files, search by behavior, and inspect dependencies inline.
              </p>
            </div>
            <ArrowRight className="mt-0.5 h-4 w-4 text-muted transition-transform group-hover:translate-x-0.5 group-hover:text-accent" />
          </Link>

          <Link
            to="/assistant"
            className="group flex items-start justify-between rounded-lg border border-border bg-surface p-4 transition-colors hover:border-accent"
          >
            <div>
              <div className="flex items-center gap-2 text-sm font-semibold text-ink">
                <MessageSquare className="h-4 w-4 text-accent" />
                <span>Ask CodeDNA</span>
              </div>
              <p className="mt-1 text-xs text-muted">
                Ask architectural or workflow questions backed by exact source citations.
              </p>
            </div>
            <ArrowRight className="mt-0.5 h-4 w-4 text-muted transition-transform group-hover:translate-x-0.5 group-hover:text-accent" />
          </Link>
        </div>
      </section>
    </div>
  );
}
