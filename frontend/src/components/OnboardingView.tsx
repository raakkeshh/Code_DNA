import React, { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { Activity, FolderGit2, GitBranch, Loader2, ShieldAlert, Upload, X } from 'lucide-react';
import { apiClient } from '../api/client';
import { useWorkspace } from '../context/WorkspaceContext';
import { humanizeStageName, USER_PIPELINE_STEPS } from '../utils/stageLabels';

const MAX_ZIP_BYTES = 20 * 1024 * 1024;

function formatFileSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export function OnboardingView() {
  const {
    repositories,
    activeJob,
    setActiveRepoId,
    refreshRepositories,
    trackJob,
  } = useWorkspace();

  const [githubUrl, setGithubUrl] = useState('');
  const [showUpload, setShowUpload] = useState(false);
  const [archiveFile, setArchiveFile] = useState<File | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [pendingRepoId, setPendingRepoId] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (!pendingRepoId || !activeJob || activeJob.repo_id !== pendingRepoId) return;
    if (activeJob.status === 'completed') {
      setPendingRepoId(null);
      setActiveRepoId(activeJob.repo_id);
      void refreshRepositories();
    } else if (activeJob.status === 'failed') {
      setPendingRepoId(null);
      setError(activeJob.error || 'Analysis could not be completed for this repository.');
    }
  }, [activeJob, pendingRepoId, setActiveRepoId, refreshRepositories]);

  const handleFileSelected = (file: File | null) => {
    setError(null);
    if (!file) {
      setArchiveFile(null);
      return;
    }
    if (!file.name.toLowerCase().endsWith('.zip')) {
      setArchiveFile(null);
      if (fileInputRef.current) fileInputRef.current.value = '';
      setError('Only ZIP archives (.zip) are supported. Compress your project into a .zip file before uploading.');
      return;
    }
    if (file.size === 0) {
      setArchiveFile(null);
      if (fileInputRef.current) fileInputRef.current.value = '';
      setError('Selected ZIP archive is empty.');
      return;
    }
    if (file.size > MAX_ZIP_BYTES) {
      setArchiveFile(null);
      if (fileInputRef.current) fileInputRef.current.value = '';
      setError('Selected ZIP exceeds the 20 MB upload limit.');
      return;
    }
    setArchiveFile(file);
  };

  const handleGitHubSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!githubUrl.trim()) return;
    setSubmitting(true);
    setError(null);
    try {
      const res = await apiClient.registerGitHub(githubUrl.trim(), true);
      setActiveRepoId(res.repository.repo_id);
      setPendingRepoId(res.repository.repo_id);
      trackJob(res.job);
      setGithubUrl('');
      await refreshRepositories();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to analyze this repository URL.');
    } finally {
      setSubmitting(false);
    }
  };

  const handleUploadSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!archiveFile) return;
    setSubmitting(true);
    setError(null);
    try {
      const res = await apiClient.uploadArchive(archiveFile, undefined, true);
      setActiveRepoId(res.repository.repo_id);
      setPendingRepoId(res.repository.repo_id);
      trackJob(res.job);
      setArchiveFile(null);
      if (fileInputRef.current) fileInputRef.current.value = '';
      await refreshRepositories();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to upload archive.');
    } finally {
      setSubmitting(false);
    }
  };

  const handleLoadSample = async () => {
    setSubmitting(true);
    setError(null);
    try {
      const res = await apiClient.loadSampleRepository('impact_project');
      setActiveRepoId(res.repository.repo_id);
      setPendingRepoId(res.repository.repo_id);
      trackJob(res.job);
      await refreshRepositories();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to load sample repository.');
    } finally {
      setSubmitting(false);
    }
  };

  const isTrackingJob =
    activeJob &&
    activeJob.repo_id === pendingRepoId &&
    (activeJob.status === 'queued' || activeJob.status === 'running');

  return (
    <div className="mx-auto max-w-3xl py-8 sm:py-14">
      <div className="text-center">
        <h1 className="text-3xl font-semibold tracking-tight text-ink sm:text-4xl">
          Understand your code before you change it.
        </h1>
        <p className="mx-auto mt-3 max-w-xl text-base text-muted">
          Analyze Python repositories, discover dependencies, identify code issues and understand the impact of changes.
        </p>
      </div>

      {/* Central repository input */}
      <div className="mt-8 rounded-lg border border-border bg-surface p-5 sm:p-6">
        {!showUpload ? (
          <form onSubmit={handleGitHubSubmit} className="space-y-3">
            <label htmlFor="onboarding-github-url" className="block text-xs font-medium text-ink">
              Public GitHub Repository
            </label>
            <div className="flex flex-col gap-2.5 sm:flex-row">
              <input
                id="onboarding-github-url"
                type="url"
                value={githubUrl}
                onChange={(e) => setGithubUrl(e.target.value)}
                placeholder="https://github.com/owner/repository"
                className="flex-1 rounded-md border border-border bg-canvas px-3.5 py-2.5 text-sm text-ink placeholder:text-muted/70 focus:border-accent focus:outline-none"
                required
              />
              <button
                type="submit"
                disabled={submitting || Boolean(isTrackingJob)}
                className="inline-flex items-center justify-center rounded-md border border-accent bg-accent px-5 py-2.5 text-sm font-medium text-white transition-colors hover:bg-accent-hover disabled:opacity-50"
              >
                {submitting ? 'Starting...' : 'Analyze Repository'}
              </button>
            </div>
          </form>
        ) : (
          <form onSubmit={handleUploadSubmit} className="space-y-3">
            <label htmlFor="onboarding-upload-file" className="block text-xs font-medium text-ink">
              Python Project ZIP Archive
            </label>
            <div className="flex flex-col gap-2.5 sm:flex-row sm:items-center">
              <input
                ref={fileInputRef}
                id="onboarding-upload-file"
                type="file"
                accept=".zip,application/zip"
                onChange={(e) => handleFileSelected(e.target.files?.[0] || null)}
                className="flex-1 text-xs text-muted file:mr-3 file:rounded-md file:border file:border-border file:bg-canvas file:px-3 file:py-2 file:text-xs file:font-medium file:text-ink hover:file:bg-subtle"
              />
              <button
                type="submit"
                disabled={submitting || !archiveFile || Boolean(isTrackingJob)}
                className="inline-flex items-center justify-center rounded-md border border-accent bg-accent px-5 py-2.5 text-sm font-medium text-white transition-colors hover:bg-accent-hover disabled:opacity-50"
              >
                {submitting ? 'Uploading...' : 'Upload & Analyze'}
              </button>
            </div>
            {archiveFile && (
              <div className="flex items-center justify-between rounded-md border border-border bg-canvas px-3 py-1.5 text-xs">
                <span className="truncate font-mono text-ink">
                  {archiveFile.name} ({formatFileSize(archiveFile.size)})
                </span>
                <button
                  type="button"
                  onClick={() => handleFileSelected(null)}
                  aria-label="Remove selected ZIP file"
                  className="ml-2 rounded p-0.5 text-muted hover:text-ink"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              </div>
            )}
            <p className="text-[11px] text-muted">
              Only ZIP archives are supported. Compress your project into a .zip file before uploading. Individual files and other archive formats are not accepted.
            </p>
          </form>
        )}

        <div className="mt-4 flex flex-wrap items-center justify-between gap-3 border-t border-border pt-3.5 text-xs text-muted">
          <div className="flex flex-wrap items-center gap-4">
            <button
              type="button"
              onClick={() => {
                setError(null);
                setShowUpload((v) => !v);
              }}
              className="inline-flex items-center gap-1.5 font-medium text-ink hover:text-accent"
            >
              <Upload className="h-3.5 w-3.5" />
              <span>{showUpload ? 'Use GitHub URL instead' : 'Upload Repository'}</span>
            </button>
            <button
              type="button"
              onClick={handleLoadSample}
              disabled={submitting || Boolean(isTrackingJob)}
              className="font-medium text-muted hover:text-ink disabled:opacity-50"
            >
              Try sample project
            </button>
          </div>

          {repositories.length > 0 && (
            <Link
              to="/repositories"
              className="inline-flex items-center gap-1 font-medium text-accent hover:underline"
            >
              <FolderGit2 className="h-3.5 w-3.5" />
              <span>Existing projects ({repositories.length})</span>
            </Link>
          )}
        </div>

        {isTrackingJob && activeJob && (
          <div className="mt-4 rounded-md border border-border bg-canvas p-3.5">
            <div className="flex items-center justify-between text-xs font-medium text-ink">
              <span className="inline-flex items-center gap-2">
                <Loader2 className="h-3.5 w-3.5 animate-spin text-accent" />
                {humanizeStageName(activeJob.current_stage)}
              </span>
              <span className="tabular-nums text-muted">{activeJob.progress_percent}%</span>
            </div>
            <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-border">
              <div
                className="h-full bg-accent transition-all duration-300"
                style={{ width: `${Math.max(5, activeJob.progress_percent)}%` }}
              />
            </div>
            <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-muted">
              {USER_PIPELINE_STEPS.map((step) => (
                <span
                  key={step.key}
                  className={
                    humanizeStageName(activeJob.current_stage) === step.label
                      ? 'font-medium text-ink'
                      : ''
                  }
                >
                  {step.label}
                </span>
              ))}
            </div>
          </div>
        )}

        {error && (
          <p className="mt-3 rounded-md border border-[#E8C4C1] bg-[#FBF0EF] px-3 py-2 text-xs text-danger">
            {error}
          </p>
        )}
      </div>

      {/* Three concise core capabilities */}
      <div className="mt-10 grid grid-cols-1 gap-6 sm:grid-cols-3">
        <div>
          <div className="flex items-center gap-2 text-sm font-semibold text-ink">
            <GitBranch className="h-4 w-4 text-accent" />
            <span>Understand your architecture</span>
          </div>
          <p className="mt-1.5 text-sm leading-6 text-muted">
            Visualize file and symbol relationships across your codebase without reading every file manually.
          </p>
        </div>
        <div>
          <div className="flex items-center gap-2 text-sm font-semibold text-ink">
            <ShieldAlert className="h-4 w-4 text-accent" />
            <span>Discover code problems</span>
          </div>
          <p className="mt-1.5 text-sm leading-6 text-muted">
            Surface circular dependencies, high complexity, and tightly coupled modules in priority order.
          </p>
        </div>
        <div>
          <div className="flex items-center gap-2 text-sm font-semibold text-ink">
            <Activity className="h-4 w-4 text-accent" />
            <span>Predict potential change impact</span>
          </div>
          <p className="mt-1.5 text-sm leading-6 text-muted">
            Trace downstream files, functions, and tests before modifying critical code.
          </p>
        </div>
      </div>
    </div>
  );
}
